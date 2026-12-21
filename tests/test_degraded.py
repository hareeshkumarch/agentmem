from __future__ import annotations

from collections.abc import Sequence

from agentmem_server.domain.errors import ProviderError
from agentmem_server.domain.reads import ContextRequest, SearchRequest
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project

from .helpers import USER, remember


class DownEmbedder:
    def __init__(self, model_id: str) -> None:
        self._model_id = model_id

    @property
    def model_id(self) -> str:
        return self._model_id

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raise ProviderError("embedding service unreachable")


def test_search_keeps_working_without_embeddings_and_says_so(runtime: Runtime, project: Project):
    remember(runtime, project, "lives_in", "Pune")
    down = Runtime(
        db=runtime.db,
        settings=runtime.settings,
        embedder=DownEmbedder(runtime.embedder.model_id),
        extractor=None,
        counter=runtime.counter,
        vector_indexes=runtime.vector_indexes,
    )
    reads = ReadService(down)
    result = reads.search(project, USER, SearchRequest(query="Hareesh lives in Pune"), WriteContext())
    assert [hit.fact.object.display for hit in result.hits] == ["Pune"]
    assert all("vector" not in hit.matched_by for hit in result.hits)
    assert result.degraded == ["vector search skipped: embedding service unreachable"]
    packed = reads.context(project, USER, ContextRequest(query="Pune", token_budget=300), WriteContext())
    assert "Pune" in packed.text and packed.degraded


def test_healthy_search_reports_nothing_degraded(runtime: Runtime, project: Project):
    remember(runtime, project, "lives_in", "Pune")
    result = ReadService(runtime).search(project, USER, SearchRequest(query="Pune"), WriteContext())
    assert result.degraded == []
