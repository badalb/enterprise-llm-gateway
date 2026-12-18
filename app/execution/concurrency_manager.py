import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager

from app.observability.tracing import span
from app.providers.base import ErrorCode, ProviderError


class ConcurrencyManager:
    def __init__(self, global_limit, tenant_limits, provider_limit, timeout):
        self.global_slots = asyncio.Semaphore(global_limit)
        self.tenants = {k: asyncio.Semaphore(v) for k, v in tenant_limits.items()}
        self.providers = defaultdict(lambda: asyncio.Semaphore(provider_limit))
        self.timeout = timeout
        self.limits = global_limit, tenant_limits, provider_limit

    def utilization(self):
        total, tenants, provider = self.limits
        return {
            "global": 1 - self.global_slots._value / total,
            "tenant_peak": max(1 - slot._value / tenants[k] for k, slot in self.tenants.items()),
            "providers": {k: 1 - slot._value / provider for k, slot in self.providers.items()},
        }

    @asynccontextmanager
    async def _hold(self, slots, remaining):
        acquired = []
        try:
            try:
                with span("concurrency.acquire", level="provider" if len(slots) == 1 else "request"):
                    async with asyncio.timeout(min(self.timeout, remaining)):
                        for slot in slots:
                            await slot.acquire()
                            acquired.append(slot)
            except TimeoutError:
                code = ErrorCode.TIMEOUT if remaining <= self.timeout else ErrorCode.OVERLOADED
                raise ProviderError(code) from None
            yield
        finally:
            for slot in reversed(acquired):
                slot.release()

    def request(self, tenant, remaining):
        return self._hold((self.tenants[tenant], self.global_slots), remaining)

    def provider(self, name, remaining):
        return self._hold((self.providers[name],), remaining)
