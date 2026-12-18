from collections import OrderedDict

from app.caching.cache_metrics import CacheMetrics
from app.caching.cache_models import Entry


class ExactCache:
    """One LRU shared by both search paths, guarded by CacheManager."""

    def __init__(self, capacity: int, metrics: CacheMetrics):
        self.entries: OrderedDict[str, Entry] = OrderedDict()
        self.capacity = capacity
        self.metrics = metrics

    def expire(self, now: float):
        for key in [k for k, v in self.entries.items() if v.expires <= now]:
            del self.entries[key]
            self.metrics.expirations += 1

    def put(self, entry: Entry):
        self.entries[entry.query.key] = entry
        self.entries.move_to_end(entry.query.key)
        if len(self.entries) > self.capacity:
            self.entries.popitem(last=False)
            self.metrics.evictions += 1
