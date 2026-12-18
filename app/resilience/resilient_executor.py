import asyncio
from contextlib import nullcontext
from collections import Counter
from random import random
from threading import Lock
from time import monotonic

from app.observability.logging import event
from app.observability.tracing import job_id, span
from app.models.chat import Completion
from app.providers.base import ErrorCode, ProviderError
from app.resilience.circuit_breaker import CircuitBreaker, State
from app.resilience.fallback_manager import candidates
from app.resilience.resilience_metrics import ResilienceMetrics
from app.resilience.resilience_models import Attempt, Execution, ResiliencePolicy
from app.resilience.retry_policy import retry_delay


class ResilientExecutor:
    def __init__(self, policy: ResiliencePolicy, clock=monotonic, sleep=asyncio.sleep, rng=random):
        self.policy, self.clock, self.sleep, self.rng = policy, clock, sleep, rng
        self.metrics = ResilienceMetrics()
        self._circuits = {}
        self._lock = Lock()

    def breakers(self):
        with self._lock:
            return tuple(self._circuits.values())

    def circuit(self, model):
        domain = (model.provider, model.model if self.policy.failure_domain == "provider_model" else None)
        with self._lock:
            if domain not in self._circuits:
                self._circuits[domain] = CircuitBreaker(self.policy, self.clock)
            return self._circuits[domain]

    def remaining(self, deadline):
        seconds = deadline - self.clock()
        if seconds <= 0:
            raise ProviderError(ErrorCode.TIMEOUT)
        return seconds

    async def execute(self, gateway, request, decision, request_id, started, allow_replay=True):
        trace = Execution(request_id, decision.selected_model)
        deadline = started + self.policy.request_deadline
        try:
            result = await self._run(gateway, request, decision, trace, deadline, allow_replay)
            self.metrics.successful_executions += 1
            trace.status = "success"
            return result, trace
        except TimeoutError:
            trace.status = ErrorCode.TIMEOUT
            raise ProviderError(ErrorCode.TIMEOUT) from None
        except ProviderError as exc:
            trace.status = exc.code
            raise
        except asyncio.CancelledError:
            trace.status = "cancelled"
            raise
        finally:
            trace.latency_ms = (self.clock() - started) * 1000
            self.metrics.recent.append(trace)

    async def _run(self, gateway, request, decision, trace, deadline, allow_replay):
        policy = self.policy
        counts = Counter()
        throttled = set()
        last = ProviderError(ErrorCode.PROVIDER_UNAVAILABLE)
        reason = None
        options = candidates(request, decision, gateway.models, gateway.router, policy.explicit_fallback)
        for name in options:
            if name != decision.selected_model:
                with span("fallback.decision", model=name, allowed=gateway.allow_fallback):
                    if not gateway.allow_fallback:
                        break
            while len(trace.attempts) < policy.max_attempts:
                self.remaining(deadline)
                resolved = request.model_copy(update={"model": name, "task": decision.task})
                try:
                    # Recheck current policy after each await, including backoff.
                    gateway.router.route(resolved, gateway.models)
                    model = gateway.models.resolve(name)
                except ProviderError as exc:
                    trace.skipped[name] = exc.code
                    reason = exc.code
                    break
                provider = model.provider
                if counts[provider] >= policy.max_attempts_per_provider or provider in throttled:
                    trace.skipped[name] = "provider exhausted"
                    break
                permit = (gateway.concurrency.provider(provider, self.remaining(deadline))
                          if gateway.concurrency else nullcontext())
                async with permit:
                    self.remaining(deadline)
                    gateway.check_access()
                    circuit = self.circuit(model)
                    ticket = circuit.acquire()
                    if ticket is None:
                        self.metrics.circuit_skips += 1
                        trace.skipped[name] = reason = "circuit unavailable"
                        break
                    try:
                        with span("resource.reserve", model=name) as hold:
                            reservation = gateway.governance.reserve(
                                trace.request_id, resolved, model, internal=bool(trace.attempts)
                            )
                            hold.set_attribute("attempt.id", reservation.reservation_id)
                    except Exception:
                        circuit.finish(ticket, None)
                        raise
                    try:
                        adapter = gateway.providers.get(provider)
                        self.remaining(deadline)
                    except Exception as exc:
                        gateway.governance.release(reservation.reservation_id)
                        circuit.finish(ticket, None)
                        if isinstance(exc, ProviderError) and exc.code == ErrorCode.PROVIDER_UNAVAILABLE:
                            trace.skipped[name] = reason = exc.code
                            last = exc
                            break
                        raise

                    attempt = Attempt(len(trace.attempts) + 1, reservation, provider, ticket[1],
                                      reason if name != trace.original_model else None)
                    trace.attempts.append(attempt)
                    counts[provider] += 1
                    self.metrics.attempts += 1
                    if len(trace.attempts) > 1 and trace.attempts[-2].reservation.model == name:
                        trace.attempts[-2].retry = True
                        self.metrics.retries += 1
                    try:
                        result = await self._invoke(gateway.governance, adapter, resolved, attempt,
                                                    circuit, ticket, deadline)
                    except ProviderError as exc:
                        last = exc
                        eligible = (allow_replay and exc.code in policy.retryable
                                    and attempt.status != "invalid" and len(trace.attempts) < policy.max_attempts)
                        with span("retry.decision", eligible=eligible, reason=exc.code.value,
                                  **{"attempt.id": attempt.attempt_id}):
                            if not eligible:
                                raise
                    else:
                        if name != trace.original_model:
                            self.metrics.fallbacks += 1
                        return result

                reason = last.code
                remaining = self.remaining(deadline)
                delay = retry_delay(policy, counts[provider], last.retry_after, self.rng)
                if (counts[provider] >= policy.max_attempts_per_provider
                        or circuit.state == State.OPEN or delay >= remaining):
                    if last.retry_after or last.code == ErrorCode.RATE_LIMITED:
                        throttled.add(provider)
                    break
                with span("retry.backoff", delay=delay, reason=last.code.value):
                    async with asyncio.timeout(remaining):
                        await self.sleep(delay)
        raise last

    async def _invoke(self, governance, adapter, request, attempt, circuit, ticket, deadline):
        start = self.clock()
        usage = verdict = None
        attempt.status = "failed"
        try:
            with span("provider.attempt", provider=attempt.provider, model=request.model,
                      **{"attempt.id": attempt.attempt_id, "attempt.number": attempt.number}):
                async with asyncio.timeout(min(self.policy.attempt_timeout, self.remaining(deadline))):
                    raw = await adapter.complete(request)
            attempt.status = "invalid"
            result = Completion.model_validate(raw.model_dump())
            usage = result.usage
            if not result.text:
                raise ProviderError(ErrorCode.PROVIDER_UNAVAILABLE)
            if self.clock() >= deadline or self.clock() - start >= self.policy.attempt_timeout:
                raise TimeoutError
            attempt.status = "success"
            verdict = True
            return result
        except asyncio.CancelledError:
            attempt.status = "cancelled"
            raise
        except TimeoutError:
            verdict = False
            attempt.failure = ErrorCode.TIMEOUT
            raise ProviderError(ErrorCode.TIMEOUT) from None
        except ProviderError as exc:
            usage = exc.usage or usage
            attempt.failure = exc.code
            if exc.code in (ErrorCode.PROVIDER_UNAVAILABLE, ErrorCode.TIMEOUT):
                verdict = False
            raise
        except Exception:
            attempt.status = "invalid"
            verdict = False
            attempt.failure = ErrorCode.PROVIDER_UNAVAILABLE
            raise ProviderError(attempt.failure) from None
        finally:
            attempt.latency_ms = (self.clock() - start) * 1000
            with span("usage.reconcile", **{"attempt.id": attempt.attempt_id}) as settlement:
                attempt.reservation = governance.reconcile(attempt.attempt_id, usage)
                settlement.set_attribute("accounting.status", attempt.reservation.status.value)
                settlement.set_attribute("usage.source", usage.source if usage else "unknown")
                event("attempt", attempt.reservation.request_id, attempt.failure or attempt.status,
                      job_id=job_id.get(), attempt_id=attempt.attempt_id)
            circuit.finish(ticket, verdict)
            if attempt.failure:
                self.metrics.failures[attempt.failure] += 1
