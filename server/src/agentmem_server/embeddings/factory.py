from __future__ import annotations

from agentmem_server.config import EmbeddingSettings
from agentmem_server.embeddings.base import Embedder
from agentmem_server.embeddings.cache import CachingEmbedder
from agentmem_server.embeddings.fastembed_provider import FastEmbedEmbedder
from agentmem_server.embeddings.hashing import HashingEmbedder
from agentmem_server.embeddings.openai_compatible import OpenAICompatibleEmbedder
from agentmem_server.telemetry import TracedEmbedder


def build_embedder(settings: EmbeddingSettings) -> Embedder:
    traced = TracedEmbedder(_provider(settings))
    if settings.cache_entries == 0:
        return traced
    return CachingEmbedder(traced, settings.cache_entries)


def _provider(settings: EmbeddingSettings) -> Embedder:
    if settings.provider == "hashing":
        return HashingEmbedder(settings.hashing_dimensions, settings.hashing_ngram_sizes)
    if settings.provider == "openai_compatible":
        return OpenAICompatibleEmbedder(
            base_url=settings.base_url,
            api_key=settings.api_key.get_secret_value() if settings.api_key else None,
            model=settings.model,
            dimensions=settings.dimensions,
            timeout=settings.timeout_seconds,
        )
    return FastEmbedEmbedder(settings.model)
