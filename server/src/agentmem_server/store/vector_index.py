from __future__ import annotations

import hashlib
import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field

import psycopg
from psycopg import sql

from agentmem_server.db.pool import Connection

logger = logging.getLogger("agentmem.vector_index")


@dataclass(frozen=True)
class VectorTable:
    table: str
    key: str


FACT_VECTORS = VectorTable(table="fact_embeddings", key="fact_id")
ENTITY_VECTORS = VectorTable(table="entity_embeddings", key="entity_id")
VECTOR_TABLES = (FACT_VECTORS, ENTITY_VECTORS)


@dataclass(frozen=True)
class IndexSpec:
    model: str
    dimensions: int
    m: int
    ef_construction: int
    vectors: VectorTable = FACT_VECTORS

    @property
    def name(self) -> str:
        return f"{self.vectors.table}_hnsw_" + hashlib.sha256(self.model.encode()).hexdigest()[:16]


ITERATIVE_SCAN_SINCE = (0, 8, 0)


@dataclass
class VectorIndexes:
    status: str = "off"
    error: str | None = None
    iterative_scan: bool = False
    _ready: dict[tuple[str, str], int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def dimensions_for(self, model: str, vectors: VectorTable = FACT_VECTORS) -> int | None:
        with self._lock:
            return self._ready.get((vectors.table, model))

    def mark_building(self) -> None:
        with self._lock:
            self.status = "building"
            self.error = None

    def mark_ready(self, specs: Sequence[IndexSpec], *, iterative_scan: bool = False) -> None:
        with self._lock:
            for spec in specs:
                self._ready[(spec.vectors.table, spec.model)] = spec.dimensions
            self.iterative_scan = iterative_scan
            self.status = "ready"

    def mark_failed(self, error: str) -> None:
        with self._lock:
            self.status = "failed"
            self.error = error


def stored_dimensions(conn: Connection, model: str, vectors: VectorTable = FACT_VECTORS) -> int | None:
    row = conn.execute(
        sql.SQL("SELECT vector_dims(embedding) AS dims FROM {} WHERE model = %s LIMIT 1").format(
            sql.Identifier(vectors.table)
        ),
        (model,),
    ).fetchone()
    return int(row["dims"]) if row is not None else None


def extension_version(conn: Connection) -> tuple[int, ...] | None:
    row = conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'").fetchone()
    if row is None:
        return None
    parts = str(row["extversion"]).split(".")
    if not all(part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def supports_iterative_scan(conn: Connection) -> bool:
    version = extension_version(conn)
    return version is not None and version >= ITERATIVE_SCAN_SINCE


def estimated_rows(conn: Connection, vectors: VectorTable) -> float:
    row = conn.execute(
        "SELECT greatest(reltuples, 0) AS rows FROM pg_class WHERE oid = to_regclass(%s)", (vectors.table,)
    ).fetchone()
    return float(row["rows"]) if row is not None else 0.0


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
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {table} USING hnsw "
            "((embedding::vector({dims})) vector_cosine_ops) WITH (m = {m}, ef_construction = {ef}) "
            "WHERE model = {model}"
        ).format(
            name=sql.Identifier(spec.name),
            table=sql.Identifier(spec.vectors.table),
            dims=sql.Literal(spec.dimensions),
            m=sql.Literal(spec.m),
            ef=sql.Literal(spec.ef_construction),
            model=sql.Literal(spec.model),
        )
    )
    if index_state(conn, spec.name) != "valid":
        raise psycopg.DataError(f"vector index {spec.name} was not built")
    return True
