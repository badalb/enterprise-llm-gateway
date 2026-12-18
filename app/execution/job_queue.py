import asyncio
from collections import deque

from app.providers.base import ErrorCode, ProviderError


class JobQueue:
    """Single event loop, bounded FIFO with immediate removal on cancellation."""

    def __init__(self, capacity):
        self.capacity = capacity
        self.pending = deque()
        self.ready = asyncio.Event()

    def put(self, key):
        if len(self.pending) >= self.capacity:
            raise ProviderError(ErrorCode.QUEUE_FULL)
        self.pending.append(key)
        self.ready.set()

    def remove(self, key):
        self.pending.remove(key)
        if not self.pending:
            self.ready.clear()

    async def get(self):
        while not self.pending:
            await self.ready.wait()
        key = self.pending.popleft()
        if not self.pending:
            self.ready.clear()
        return key
