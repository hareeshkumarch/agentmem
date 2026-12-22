from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from agentmem_server.config import Settings
from agentmem_server.db.pool import Database
from agentmem_server.domain.enums import EpisodeKind
from agentmem_server.domain.errors import ProviderError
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
    stored_lengths: dict[str, int | None] = field(default_factory=dict)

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
        lengths = {len(vector) for vector in vectors}
        if len(lengths) > 1:
            raise ProviderError(f"embedding provider returned vectors of different lengths {sorted(lengths)}")
        if lengths:
            self._check_length(lengths.pop())
        return dict(zip(unique, vectors, strict=True))

    def stored_length(self) -> int | None:
        model = self.embedder.model_id
        if model not in self.stored_lengths:
            with self.db.read(system=True) as conn:
                row = conn.execute(
                    "SELECT vector_dims(embedding) AS n FROM fact_embeddings WHERE model = %s LIMIT 1", (model,)
                ).fetchone()
            if row is None:
                return None
            self.stored_lengths[model] = int(row["n"])
        return self.stored_lengths[model]

    def _check_length(self, length: int) -> None:
        stored = self.stored_length()
        if stored is None:
            self.stored_lengths[self.embedder.model_id] = length
            return
        if stored != length:
            raise ProviderError(
                f"embedding model {self.embedder.model_id} now returns {length} dimensions but its stored vectors "
                f"have {stored}; give the new model its own name, then run agentmem-server reembed",
                retryable=False,
            )


def predicate_text(name: str, description: str) -> str:
    words = name.replace("_", " ")
    return f"{words}: {description}" if description else words
