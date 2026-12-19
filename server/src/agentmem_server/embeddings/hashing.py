from __future__ import annotations

import hashlib
from collections.abc import Sequence

from agentmem_server.domain.values import normalize_text
from agentmem_server.embeddings.base import l2_normalize


class HashingEmbedder:
    def __init__(self, dimensions: int, ngram_sizes: Sequence[int]) -> None:
        if dimensions <= 0:
            raise ValueError("dimensions must be positive")
        if not ngram_sizes or any(size <= 0 for size in ngram_sizes):
            raise ValueError("ngram sizes must be positive")
        self._dimensions = dimensions
        self._sizes = tuple(sorted(set(ngram_sizes)))

    @property
    def model_id(self) -> str:
        sizes = "-".join(str(size) for size in self._sizes)
        return f"hashing:char{sizes}:d{self._dimensions}"

    def _features(self, text: str) -> list[str]:
        features: list[str] = []
        for word in normalize_text(text).split():
            features.append("w:" + word)
            padded = f" {word} "
            for size in self._sizes:
                if len(padded) < size:
                    continue
                features.extend("c:" + padded[index : index + size] for index in range(len(padded) - size + 1))
        return features

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vector = [0.0] * self._dimensions
            for feature in self._features(text):
                digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
                bucket = int.from_bytes(digest[:4], "big") % self._dimensions
                sign = 1.0 if digest[4] & 1 else -1.0
                vector[bucket] += sign
            vectors.append(l2_normalize(vector))
        return vectors
