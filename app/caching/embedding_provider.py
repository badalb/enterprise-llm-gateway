import re
from typing import Protocol

Vector = tuple[float, ...]


class EmbeddingProvider(Protocol):
    def embed(self, text: str) -> Vector: ...


class MockEmbeddingProvider:
    concepts = (
        "semantic", "exact", "caching", "machine learning|ml", "artificial intelligence|ai",
        "python", "redis", "http", "dns", "photosynthesis", "gravity",
        "llms?|large language models?", "benefits|why use", "risks",
    )

    def embed(self, text: str) -> Vector:
        concepts = tuple(float(bool(re.search(rf"\b(?:{term})\b", text, re.I)))
                         for term in self.concepts)
        # A small phrasing feature keeps related questions close but distinguishable.
        phrasing = 0.2 if re.search(r"\b(explain|define)\b", text, re.I) else 0.0
        return (*concepts, phrasing)
