from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from agentmem_server.config import EmbeddingSettings, RetrievalSettings, Settings
from agentmem_server.db.migrate import migrate
from agentmem_server.db.pool import Database, connect
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.scopes import Project, ensure_project

ADMIN_URL = os.environ.get("AGENTMEM_TEST_ADMIN_URL", "postgresql://agentmem:agentmem@localhost:5432/postgres")


def _database_url(name: str) -> str:
    base, _, _ = ADMIN_URL.rpartition("/")
    return f"{base}/{name}"


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    name = "agentmem_test_" + uuid.uuid4().hex[:12]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _database_url(name)
    conn = connect(url, vectors=False)
    migrate(conn)
    conn.close()
    yield url
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def make_settings(database_url: str, **overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": database_url,
        "embedding": EmbeddingSettings(provider="hashing"),
        "retrieval": RetrievalSettings(token_counter="utf8-bytes"),
    }
    base.update(overrides)
    return Settings.model_validate(base)


@pytest.fixture(scope="session")
def runtime(database_url: str) -> Iterator[Runtime]:
    settings = make_settings(database_url)
    db = Database(settings)
    db.open()
    yield Runtime(
        db=db,
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=None,
        counter=build_counter(settings.retrieval.token_counter),
    )
    db.close()


@pytest.fixture
def project(runtime: Runtime) -> Project:
    with runtime.db.transaction() as conn:
        return ensure_project(conn, "test-" + uuid.uuid4().hex)
