from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from agentmem_server.config import Settings
from agentmem_server.db.pool import Database
from agentmem_server.domain.enums import EpisodeKind
from agentmem_server.embeddings.base import Embedder
from agentmem_server.extraction.base import Extractor
from agentmem_server.retrieval.tokens import TokenCounter
from agentmem_server.store.entities import EntityThresholds, VectorWindow
from agentmem_server.store.vector_index import ENTITY_VECTORS, VectorIndexes


@dataclass
class Runtime:
    db: Database
    settings: Settings
    embedder: Embedder
    extractor: Extractor | None
    counter: TokenCounter
    vector_indexes: VectorIndexes = field(default_factory=VectorIndexes)

    @property
    def entity_thresholds(self) -> EntityThresholds:
        resolution = self.settings.resolution
        retrieval = self.settings.retrieval
        shape = self.vector_indexes.shape_for(self.embedder.model_id, ENTITY_VECTORS)
        window = (
            VectorWindow(
                shape=shape,
                min_rows=retrieval.vector_index_min_rows,
                overfetch=retrieval.vector_overfetch,
                growth=retrieval.vector_overfetch_growth,
                max_ef_search=retrieval.hnsw_max_ef_search,
            )
            if shape is not None
            else None
        )
        return EntityThresholds(
            trigram=resolution.entity_trigram_threshold,
            embedding=resolution.entity_embedding_threshold,
            margin=resolution.entity_match_margin,
            review_trigram=resolution.entity_review_trigram_threshold,
            review_embedding=resolution.entity_review_embedding_threshold,
            numbers_must_match=resolution.entity_numbers_must_match,
            semantic_limit=resolution.entity_semantic_candidates,
            index=window,
        )

    def with_retrieval(self, **changes: Any) -> Runtime:
        retrieval = self.settings.retrieval.model_copy(update=changes)
        return replace(self, settings=self.settings.model_copy(update={"retrieval": retrieval}))

    def trust_for(self, kind: EpisodeKind) -> int:
        return self.settings.resolution.trust_levels[kind]

    def embed_many(self, texts: Iterable[str]) -> dict[str, Sequence[float]]:
        unique = list(dict.fromkeys(text for text in texts if text))
        vectors = self.embedder.embed(unique)
        if len(vectors) != len(unique):
            raise RuntimeError("embedding provider returned the wrong number of vectors")
        return dict(zip(unique, vectors, strict=True))


def predicate_text(name: str, description: str) -> str:
    words = name.replace("_", " ")
    return f"{words}: {description}" if description else words
