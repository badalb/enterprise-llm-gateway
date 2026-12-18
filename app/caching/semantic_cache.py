from collections.abc import Iterable
from math import hypot

from app.caching.cache_models import Entry, Query
from app.caching.embedding_provider import Vector


def cosine_similarity(a: Vector, b: Vector) -> float:
    norm = hypot(*a) * hypot(*b)
    if not norm:
        return 0.0
    if a == b:
        return 1.0
    return sum(x * y for x, y in zip(a, b, strict=True)) / norm


def nearest(query: Query, entries: Iterable[Entry], threshold: float) -> Entry | None:
    best = None
    for entry in entries:
        other = entry.query
        if other.partition != query.partition or other.intent != query.intent:
            continue
        score = cosine_similarity(query.vector, other.vector)
        if score >= threshold:
            best, threshold = entry, score
    return best
