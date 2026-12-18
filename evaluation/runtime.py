"""Fresh in-process HTTP gateway for each golden case and for the demo."""
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe

import httpx
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core.config import Settings
from app.governance.governance_service import GovernanceService
from app.main import create_app
from app.models.chat import Usage
from app.providers.base import ErrorCode, ProviderError
from app.security.tenant_registry import SecurityPolicy


class Clock:
    now = 0.0

    def __call__(self):
        return self.now

    def utc(self):
        return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=self.now)

    async def sleep(self, seconds):
        self.now += seconds
        await asyncio.sleep(0)


def failure(value):
    if value is None:
        return None
    if isinstance(value, str):
        return ProviderError(ErrorCode(value))
    return ProviderError(ErrorCode(value["code"]), usage=Usage(**value["usage"]))


class Runtime:
    def __init__(self, config):
        policy = SecurityPolicy.load()
        self.keys = {name: token_urlsafe() for name in policy.tenants}
        settings = Settings(_env_file=None, trace_console=False, **{
            name.replace("-", "_") + "_key": key for name, key in self.keys.items()
        })
        for name, limits in config.get("limits", {}).items():
            rule = policy.tenants[name]
            rule.governance = rule.governance.model_validate_json(json.dumps(rule.governance.model_dump(mode="json") | limits))
        for name in config.get("disabled", []):
            policy.tenants[name].enabled = False
        self.clock = Clock()
        self.exporter = InMemorySpanExporter()
        self.app = create_app(settings, policy, self.exporter)
        self.state = self.app.state
        self.calls = []
        self.entered = asyncio.Event()
        for service in self.state.gateways.values():
            service.cache.clock = self.clock
            service.executor.clock = self.clock
            service.executor.sleep = self.clock.sleep
            service.executor.rng = lambda: 0.5
            service.executor.policy = service.executor.policy.model_copy(update=config.get("resilience", {}))
            service.governance = GovernanceService(service.governance.policy, self.clock,
                                                   self.clock.utc, scope=service.context.tenant)
        for provider in {m.provider for m in self.state.catalog.all_models()}:
            adapter = self.state.providers.get(provider)
            adapter.script.extend(failure(v) for v in config.get("scripts", {}).get(provider, []))
            original = adapter.complete

            async def record(request, call=original, name=provider):
                self.calls.append((request.model, name))
                if config.get("block") == name:
                    self.entered.set()
                    await asyncio.Event().wait()
                return await call(request)

            adapter.complete = record

    def snapshot(self):
        return self.state.telemetry.metrics.snapshot(self.app)

    async def send(self, method, path, tenant="engineering", **kwargs):
        headers = {"X-API-Key": self.keys[tenant]} if tenant else {}
        return await self.client.request(method, "/api/v1/" + path, headers=headers, **kwargs)

    async def wait_job(self, key, tenant):
        async with asyncio.timeout(2):
            while True:
                r = await self.send("GET", f"jobs/{key}", tenant)
                if r.status_code != 200 or r.json()["state"] not in ("QUEUED", "RUNNING"):
                    return r
                await asyncio.sleep(0)


@asynccontextmanager
async def runtime(config):
    run = Runtime(config)
    async with run.app.router.lifespan_context(run.app):
        run.state.jobs.clock = run.clock
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=run.app),
                                     base_url="http://evaluation") as run.client:
            yield run
    run.state.telemetry.provider.shutdown()
