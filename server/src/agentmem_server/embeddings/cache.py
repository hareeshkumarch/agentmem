from __future__ import annotations

import threading
from array import array
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass

from agentmem_server.embeddings.base import Embedder


@dataclass(frozen=True)
class CacheStats:
    entries: int
    capacity: int
    hits: int
    misses: int


class CachingEmbedder:
    def __init__(self, inner: Embedder, capacity: int) -> None:
        if capacity <= 0:
            raise ValueError("the embedding cache needs room for at least one vector")
        self._inner = inner
        self._capacity = capacity
        self._vectors: OrderedDict[str, array[float]] = OrderedDict()
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    def stats(self) -> CacheStats:
        with self._lock:
            return CacheStats(len(self._vectors), self._capacity, self._hits, self._misses)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        found: dict[str, list[float]] = {}
        with self._lock:
            for text in texts:
                stored = self._vectors.get(text)
                if stored is not None and text not in found:
                    self._vectors.move_to_end(text)
                    found[text] = stored.tolist()
            missing = [text for text in dict.fromkeys(texts) if text not in found]
            misses = sum(1 for text in texts if text not in found)
            self._hits += len(texts) - misses
            self._misses += misses
        if missing:
            fresh = self._inner.embed(missing)
            if len(fresh) != len(missing):
                raise RuntimeError("embedding provider returned the wrong number of vectors")
            with self._lock:
                for text, vector in zip(missing, fresh, strict=True):
                    self._vectors[text] = array("d", vector)
                    self._vectors.move_to_end(text)
                    found[text] = list(vector)
                while len(self._vectors) > self._capacity:
                    self._vectors.popitem(last=False)
        return [found[text] for text in texts]
