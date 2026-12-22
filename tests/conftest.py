from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest
from agentmem import Memory
from agentmem_server.api.app import create_app
from agentmem_server.config import EmbeddingSettings, RetrievalSettings, Settings
from agentmem_server.db.migrate import migrate
from agentmem_server.db.pool import Database, connect
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.indexing import build_vector_index
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.keys import issue_key
from agentmem_server.store.scopes import Project, ensure_project
from fastapi.testclient import TestClient

from .helpers import ScriptedExtractor

LOCAL_ADMIN_URL = "postgresql://agentmem:agentmem@localhost:5432/postgres"
CONTAINER_IMAGE = os.environ.get("AGENTMEM_TEST_POSTGRES_IMAGE", "pgvector/pgvector:pg16")


def _reachable(url: str) -> bool:
    try:
        with psycopg.connect(url, connect_timeout=2):
            return True
    except psycopg.OperationalError:
        return False


@pytest.fixture(scope="session")
def admin_url() -> Iterator[str]:
    configured = os.environ.get("AGENTMEM_TEST_ADMIN_URL")
    if configured:
        yield configured
        return
    if _reachable(LOCAL_ADMIN_URL):
        yield LOCAL_ADMIN_URL
        return
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(
        CONTAINER_IMAGE, username="agentmem", password="agentmem", dbname="postgres", driver=None
    ) as container:
        yield container.get_connection_url()


def _database_url(admin: str, name: str) -> str:
    base, _, _ = admin.rpartition("/")
    return f"{base}/{name}"


@contextmanager
def _fresh_database(admin: str) -> Iterator[str]:
    name = "agentmem_test_" + uuid.uuid4().hex[:12]
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    url = _database_url(admin, name)
    conn = connect(url, vectors=False)
    migrate(conn)
    conn.close()
    try:
        yield url
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@contextmanager
def _runtime_for(url: str) -> Iterator[Runtime]:
    settings = make_settings(url)
    db = Database(settings)
    db.open()
    built = Runtime(
        db=db,
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=None,
        counter=build_counter(settings.retrieval.token_counter),
    )
    try:
        build_vector_index(built)
        yield built
    finally:
        db.close()


@pytest.fixture(scope="session")
def database_url(admin_url: str) -> Iterator[str]:
    with _fresh_database(admin_url) as url:
        yield url


def make_settings(database_url: str, **overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": database_url,
        "embedding": EmbeddingSettings(provider="hashing"),
        "retrieval": RetrievalSettings(token_counter="utf8-bytes", vector_index_min_rows=0),
    }
    base.update(overrides)
    return Settings.model_validate(base)


@pytest.fixture(scope="session")
def runtime(database_url: str) -> Iterator[Runtime]:
    with _runtime_for(database_url) as shared:
        yield shared


@pytest.fixture
def isolated_runtime(admin_url: str) -> Iterator[Runtime]:
    with _fresh_database(admin_url) as url, _runtime_for(url) as alone:
        yield alone


@pytest.fixture
def project(runtime: Runtime) -> Project:
    with runtime.db.transaction(system=True) as conn:
        return ensure_project(conn, "test-" + uuid.uuid4().hex)


@pytest.fixture
def extractor() -> ScriptedExtractor:
    return ScriptedExtractor()


@pytest.fixture
def client(database_url: str, extractor: ScriptedExtractor) -> Iterator[TestClient]:
    settings = make_settings(database_url)
    runtime = Runtime(
        db=Database(settings),
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=extractor,
        counter=build_counter(settings.retrieval.token_counter),
    )
    with TestClient(create_app(runtime)) as test_client:
        yield test_client


@pytest.fixture
def api_key(runtime: Runtime) -> str:
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "api-" + uuid.uuid4().hex)
        return issue_key(conn, project.id, "test")


@pytest.fixture
def memory(client: TestClient, api_key: str) -> Memory:
    return Memory(api_key=api_key, user="hareesh", agent="support-bot", http_client=client)
