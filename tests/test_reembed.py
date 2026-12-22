from __future__ import annotations

import uuid
from collections.abc import Sequence

import pytest
from agentmem_server import cli
from agentmem_server.config import EmbeddingSettings
from agentmem_server.domain.enums import Cardinality, EraseTargetKind
from agentmem_server.domain.erasure import EraseRequest
from agentmem_server.domain.errors import ProviderError
from agentmem_server.domain.reads import SearchRequest
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.embeddings.openai_compatible import OpenAICompatibleEmbedder
from agentmem_server.services.erasure import EraseService
from agentmem_server.services.reads import ReadService
from agentmem_server.services.reembed import ReembedService, vector_text
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, ensure_project

from .helpers import USER, remember


def _switched(runtime: Runtime, dimensions: int = 256) -> Runtime:
    settings = runtime.settings.model_copy(
        update={"embedding": EmbeddingSettings(provider="hashing", hashing_dimensions=dimensions)}
    )
    return Runtime(
        db=runtime.db,
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=None,
        counter=runtime.counter,
    )


@pytest.fixture
def filled(runtime: Runtime) -> Project:
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "reembed-" + uuid.uuid4().hex)
    remember(runtime, project, "hobby", value="landscape photography", cardinality=Cardinality.MANY)
    remember(runtime, project, "lives_in", "Hyderabad")
    remember(runtime, project, "lives_in", "Pune")
    return project


def _vector_hits(runtime: Runtime, project: Project, query: str) -> list[str]:
    hits = ReadService(runtime).search(project, USER, SearchRequest(query=query), WriteContext()).hits
    return [hit.fact.object.display for hit in hits if "vector" in hit.matched_by]


def test_after_a_model_switch_old_facts_have_no_vectors(runtime: Runtime, filled: Project):
    switched = _switched(runtime)
    coverage = ReembedService(switched, 64).coverage(filled)
    assert coverage["facts"][0] == 0 and coverage["facts"][1] > 0
    assert _vector_hits(switched, filled, "photografy hobby") == []


def test_reembedding_gives_every_fact_entity_and_predicate_a_vector(runtime: Runtime, filled: Project):
    switched = _switched(runtime)
    service = ReembedService(switched, 2)
    report = service.run(filled, drop_old=False)
    assert report.added["facts"] >= 3 and report.added["entities"] >= 3 and report.added["predicates"] == 2
    coverage = service.coverage(filled)
    assert all(covered == total for covered, total in coverage.values())
    assert "landscape photography" in _vector_hits(switched, filled, "photografy hobby")


def test_reembedding_twice_adds_nothing_the_second_time(runtime: Runtime, filled: Project):
    service = ReembedService(_switched(runtime), 64)
    service.run(filled, drop_old=False)
    again = service.run(filled, drop_old=False)
    assert again.added == {"facts": 0, "entities": 0, "predicates": 0}


def test_reembedding_keeps_old_vectors_unless_asked(runtime: Runtime, filled: Project):
    switched = _switched(runtime)
    ReembedService(switched, 64).run(filled, drop_old=False)
    old = ReembedService(runtime, 64).coverage(filled)
    assert old["facts"][0] == old["facts"][1]


def test_dropping_old_vectors_removes_only_other_models(runtime: Runtime, filled: Project):
    switched = _switched(runtime)
    report = ReembedService(switched, 64).run(filled, drop_old=True)
    assert report.dropped["facts"] > 0
    assert ReembedService(runtime, 64).coverage(filled)["facts"][0] == 0
    new = ReembedService(switched, 64).coverage(filled)
    assert new["facts"][0] == new["facts"][1]


def test_reembedding_one_project_leaves_others_alone(runtime: Runtime, filled: Project):
    with runtime.db.transaction(system=True) as conn:
        other = ensure_project(conn, "reembed-other-" + uuid.uuid4().hex)
    remember(runtime, other, "lives_in", "Goa")
    switched = _switched(runtime)
    ReembedService(switched, 64).run(filled, drop_old=True)
    assert ReembedService(switched, 64).coverage(other)["facts"][0] == 0
    assert ReembedService(runtime, 64).coverage(other)["facts"][0] > 0


def test_an_erased_fact_is_not_given_a_vector_again(runtime: Runtime, filled: Project):
    secret = remember(runtime, filled, "phone", value="98480 22338")
    EraseService(runtime).erase(
        filled, USER, EraseRequest(target=EraseTargetKind.FACT, fact_id=secret.facts[0].id), WriteContext()
    )
    switched = _switched(runtime)
    ReembedService(switched, 64).run(filled, drop_old=False)
    with runtime.db.read(filled.id) as conn:
        left = conn.execute("SELECT count(*) AS n FROM fact_embeddings WHERE fact_id = %s", (secret.facts[0].id,))
        assert left.fetchone()["n"] == 0


def test_the_project_filter_finds_one_project(runtime: Runtime, filled: Project):
    service = ReembedService(_switched(runtime), 64)
    assert [project.id for project in service.projects(filled.name)] == [filled.id]
    assert service.projects("no-such-project-" + uuid.uuid4().hex) == []


@pytest.mark.parametrize("batch", [0, -5])
def test_a_batch_below_one_is_refused(runtime: Runtime, batch: int):
    with pytest.raises(ValueError, match="batch"):
        ReembedService(runtime, batch)


def test_vector_text_is_accepted_by_postgres(runtime: Runtime):
    with runtime.db.read(system=True) as conn:
        row = conn.execute("SELECT vector_dims(%s::vector) AS n", (vector_text([0.1, -2.5e-08, 3.0]),)).fetchone()
    assert row["n"] == 3


class Shrunk:
    def __init__(self, model_id: str, size: int) -> None:
        self._model_id = model_id
        self._size = size

    @property
    def model_id(self) -> str:
        return self._model_id

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[1.0] + [0.0] * (self._size - 1) for _ in texts]


def test_a_model_that_changes_its_length_under_the_same_name_is_refused(runtime: Runtime, filled: Project):
    changed = Runtime(
        db=runtime.db,
        settings=runtime.settings,
        embedder=Shrunk(runtime.embedder.model_id, 8),
        extractor=None,
        counter=runtime.counter,
    )
    with pytest.raises(ProviderError, match="dimensions"):
        changed.embed_many(["where does Hareesh live"])


def test_a_batch_with_mixed_lengths_is_refused(runtime: Runtime):
    class Mixed(Shrunk):
        def embed(self, texts: Sequence[str]) -> list[list[float]]:
            return [[1.0] * (index + 2) for index, _ in enumerate(texts)]

    mixed = Runtime(
        db=runtime.db,
        settings=runtime.settings,
        embedder=Mixed("mixed:test", 3),
        extractor=None,
        counter=runtime.counter,
    )
    with pytest.raises(ProviderError, match="different lengths"):
        mixed.embed_many(["a", "b"])


def _openai(responses: list[dict[str, object]], dimensions: int | None = None) -> OpenAICompatibleEmbedder:
    import httpx

    embedder = OpenAICompatibleEmbedder(
        base_url="http://test", api_key=None, model="m", dimensions=dimensions, timeout=5.0
    )
    embedder._client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=responses.pop(0))),
        base_url="http://test",
    )
    return embedder


@pytest.mark.parametrize(
    "data",
    [
        [{"index": 0, "embedding": [1.0, 0.0]}, {"index": 0, "embedding": [0.0, 1.0]}],
        [{"index": 0, "embedding": [1.0, 0.0]}, {"index": 2, "embedding": [0.0, 1.0]}],
        [{"index": 0, "embedding": [1.0, 0.0]}, {"index": 1, "embedding": [0.0, 1.0, 0.0]}],
        [{"index": 0, "embedding": [1.0, 0.0]}],
    ],
)
def test_a_malformed_embedding_response_is_refused(data):
    with pytest.raises(ProviderError):
        _openai([{"data": data}]).embed(["a", "b"])


def test_an_embedding_response_of_the_wrong_requested_size_is_refused():
    with pytest.raises(ProviderError):
        _openai([{"data": [{"index": 0, "embedding": [1.0, 0.0]}]}], dimensions=3).embed(["a"])


def test_an_out_of_order_embedding_response_is_put_back_in_order():
    vectors = _openai([{"data": [{"index": 1, "embedding": [0.0, 2.0]}, {"index": 0, "embedding": [3.0, 0.0]}]}]).embed(
        ["a", "b"]
    )
    assert vectors == [[1.0, 0.0], [0.0, 1.0]]


def test_the_reembed_command_reports_and_fills(runtime: Runtime, filled: Project, database_url, monkeypatch, capsys):
    monkeypatch.setenv("AGENTMEM_DATABASE_URL", database_url)
    monkeypatch.setenv("AGENTMEM_EMBEDDING_PROVIDER", "hashing")
    monkeypatch.setenv("AGENTMEM_EMBEDDING_HASHING_DIMENSIONS", "128")
    monkeypatch.setenv("AGENTMEM_RETRIEVAL_TOKEN_COUNTER", "utf8-bytes")
    monkeypatch.setenv("AGENTMEM_RETRIEVAL_VECTOR_INDEX", "none")
    from agentmem_server.config import get_settings

    get_settings.cache_clear()
    try:
        assert cli.main(["reembed", "--project", filled.name, "--check"]) == 0
        assert " 0/" in capsys.readouterr().out
        assert cli.main(["reembed", "--project", filled.name, "--batch", "1"]) == 0
        assert "added vectors for" in capsys.readouterr().out
        assert cli.main(["reembed", "--project", filled.name, "--check"]) == 0
        assert " 0/" not in capsys.readouterr().out
        assert cli.main(["reembed", "--project", "no-such-" + uuid.uuid4().hex]) == 1
    finally:
        get_settings.cache_clear()
