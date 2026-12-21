from __future__ import annotations

import threading
from collections.abc import Sequence

import pytest
from agentmem_server.config import EmbeddingSettings
from agentmem_server.domain.errors import ProviderError
from agentmem_server.embeddings.cache import CachingEmbedder
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.embeddings.hashing import HashingEmbedder


class CountingEmbedder:
    def __init__(self) -> None:
        self.inner = HashingEmbedder(64, (3,))
        self.calls: list[list[str]] = []
        self.fail = False
        self.short = False

    @property
    def model_id(self) -> str:
        return self.inner.model_id

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.fail:
            raise ProviderError("provider down")
        vectors = self.inner.embed(texts)
        return vectors[:-1] if self.short else vectors


def test_repeated_texts_are_embedded_once_and_match_the_provider():
    counting = CountingEmbedder()
    cache = CachingEmbedder(counting, capacity=10)
    first = cache.embed(["alpha", "beta", "alpha"])
    second = cache.embed(["beta", "gamma"])
    assert counting.calls == [["alpha", "beta"], ["gamma"]]
    assert first == HashingEmbedder(64, (3,)).embed(["alpha", "beta", "alpha"])
    assert second == HashingEmbedder(64, (3,)).embed(["beta", "gamma"])
    stats = cache.stats()
    assert (stats.hits, stats.misses, stats.entries) == (1, 4, 3)


def test_least_recently_used_vectors_are_evicted():
    counting = CountingEmbedder()
    cache = CachingEmbedder(counting, capacity=2)
    cache.embed(["a"])
    cache.embed(["b"])
    cache.embed(["a"])
    cache.embed(["c"])
    cache.embed(["a", "b"])
    assert counting.calls == [["a"], ["b"], ["c"], ["b"]]
    assert cache.stats().entries == 2


def test_returned_vectors_cannot_change_the_cache():
    cache = CachingEmbedder(CountingEmbedder(), capacity=4)
    vector = cache.embed(["alpha"])[0]
    vector[0] = 99.0
    assert cache.embed(["alpha"])[0][0] != 99.0


def test_provider_failures_cache_nothing():
    counting = CountingEmbedder()
    cache = CachingEmbedder(counting, capacity=4)
    counting.fail = True
    with pytest.raises(ProviderError):
        cache.embed(["alpha"])
    counting.fail = False
    cache.embed(["alpha"])
    assert counting.calls == [["alpha"], ["alpha"]]


def test_a_short_provider_reply_is_an_error():
    counting = CountingEmbedder()
    counting.short = True
    cache = CachingEmbedder(counting, capacity=4)
    with pytest.raises(RuntimeError):
        cache.embed(["alpha", "beta"])
    assert cache.stats().entries == 0


def test_empty_input_does_not_call_the_provider():
    counting = CountingEmbedder()
    assert CachingEmbedder(counting, capacity=4).embed([]) == []
    assert counting.calls == []


def test_capacity_must_be_positive_and_zero_turns_the_cache_off():
    with pytest.raises(ValueError, match="at least one"):
        CachingEmbedder(CountingEmbedder(), capacity=0)
    plain = build_embedder(EmbeddingSettings(provider="hashing", cache_entries=0))
    cached = build_embedder(EmbeddingSettings(provider="hashing", cache_entries=8))
    assert not isinstance(plain, CachingEmbedder)
    assert isinstance(cached, CachingEmbedder)
    assert plain.embed(["same text"]) == cached.embed(["same text"])
    assert plain.model_id == cached.model_id


def test_concurrent_callers_get_the_same_vectors():
    counting = CountingEmbedder()
    cache = CachingEmbedder(counting, capacity=50)
    texts = [f"text {index % 20}" for index in range(200)]
    expected = HashingEmbedder(64, (3,)).embed(texts)
    results: list[list[list[float]]] = []
    lock = threading.Lock()

    def worker(offset: int) -> None:
        part = texts[offset:] + texts[:offset]
        got = cache.embed(part)
        with lock:
            results.append([got[(index - offset) % len(texts)] for index in range(len(texts))])

    threads = [threading.Thread(target=worker, args=(offset,)) for offset in range(0, 200, 25)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert all(result == expected for result in results)
    assert cache.stats().entries == 20
