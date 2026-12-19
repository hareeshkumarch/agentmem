from __future__ import annotations

import hashlib
import logging
import threading
from dataclasses import dataclass, field

import psycopg
from psycopg import sql

from agentmem_server.db.pool import Connection

logger = logging.getLogger("agentmem.vector_index")


@dataclass(frozen=True)
class IndexSpec:
    model: str
    dimensions: int
    m: int
    ef_construction: int

    @property
    def name(self) -> str:
        return "fact_embeddings_hnsw_" + hashlib.sha256(self.model.encode()).hexdigest()[:16]


@dataclass
class VectorIndexes:
    status: str = "off"
    error: str | None = None
    _ready: dict[str, int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def dimensions_for(self, model: str) -> int | None:
        with self._lock:
            return self._ready.get(model)

    def mark_building(self) -> None:
        with self._lock:
            self.status = "building"
            self.error = None

    def mark_ready(self, model: str, dimensions: int) -> None:
        with self._lock:
            self._ready[model] = dimensions
            self.status = "ready"

    def mark_failed(self, error: str) -> None:
        with self._lock:
            self.status = "failed"
            self.error = error


def stored_dimensions(conn: Connection, model: str) -> int | None:
    row = conn.execute(
        "SELECT vector_dims(embedding) AS dims FROM fact_embeddings WHERE model = %s LIMIT 1", (model,)
    ).fetchone()
    return int(row["dims"]) if row is not None else None


def index_state(conn: Connection, name: str) -> str:
    row = conn.execute(
        "SELECT i.indisvalid AS valid FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid "
        "WHERE c.relname = %s AND c.relkind = 'i'",
        (name,),
    ).fetchone()
    if row is None:
        return "missing"
    return "valid" if row["valid"] else "invalid"


def ensure_index(conn: Connection, spec: IndexSpec) -> bool:
    if not conn.autocommit:
        raise ValueError("building a vector index concurrently needs an autocommit connection")
    state = index_state(conn, spec.name)
    if state == "valid":
        return False
    if state == "invalid":
        logger.warning("dropping invalid vector index %s left by an interrupted build", spec.name)
        conn.execute(sql.SQL("DROP INDEX CONCURRENTLY IF EXISTS {}").format(sql.Identifier(spec.name)))
    conn.execute(
        sql.SQL(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON fact_embeddings USING hnsw "
            "((embedding::vector({dims})) vector_cosine_ops) WITH (m = {m}, ef_construction = {ef}) "
            "WHERE model = {model}"
        ).format(
            name=sql.Identifier(spec.name),
            dims=sql.Literal(spec.dimensions),
            m=sql.Literal(spec.m),
            ef=sql.Literal(spec.ef_construction),
            model=sql.Literal(spec.model),
        )
    )
    if index_state(conn, spec.name) != "valid":
        raise psycopg.DataError(f"vector index {spec.name} was not built")
    return True
