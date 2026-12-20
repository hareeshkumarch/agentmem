from __future__ import annotations

import hashlib
import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum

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


class VectorPrecision(StrEnum):
    FULL = "full"
    HALF = "half"

    @property
    def type_name(self) -> str:
        return "halfvec" if self is VectorPrecision.HALF else "vector"

    def cast(self, dimensions: int) -> sql.Composed:
        return sql.SQL("{}({})").format(sql.SQL(self.type_name), sql.Literal(dimensions))


@dataclass(frozen=True)
class IndexShape:
    dimensions: int
    precision: VectorPrecision = VectorPrecision.FULL

    @property
    def cast(self) -> sql.Composed:
        return self.precision.cast(self.dimensions)


@dataclass(frozen=True)
class IndexSpec:
    model: str
    dimensions: int
    m: int
    ef_construction: int
    vectors: VectorTable = FACT_VECTORS
    precision: VectorPrecision = VectorPrecision.FULL

    @property
    def name(self) -> str:
        return index_name(self.vectors, self.model, self.precision)

    @property
    def shape(self) -> IndexShape:
        return IndexShape(self.dimensions, self.precision)


def index_name(vectors: VectorTable, model: str, precision: VectorPrecision) -> str:
    kind = "_half" if precision is VectorPrecision.HALF else ""
    return f"{vectors.table}_hnsw{kind}_" + hashlib.sha256(model.encode()).hexdigest()[:16]


ITERATIVE_SCAN_SINCE = (0, 8, 0)
HALF_PRECISION_SINCE = (0, 7, 0)


@dataclass
class VectorIndexes:
    status: str = "off"
    error: str | None = None
    iterative_scan: bool = False
    _ready: dict[tuple[str, str], IndexShape] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def shape_for(self, model: str, vectors: VectorTable = FACT_VECTORS) -> IndexShape | None:
        with self._lock:
            return self._ready.get((vectors.table, model))

    def dimensions_for(self, model: str, vectors: VectorTable = FACT_VECTORS) -> int | None:
        shape = self.shape_for(model, vectors)
        return shape.dimensions if shape is not None else None

    def mark_building(self) -> None:
        with self._lock:
            self.status = "building"
            self.error = None

    def mark_ready(self, specs: Sequence[IndexSpec], *, iterative_scan: bool = False) -> None:
        with self._lock:
            for spec in specs:
                self._ready[(spec.vectors.table, spec.model)] = spec.shape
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


def supports_half_precision(conn: Connection) -> bool:
    version = extension_version(conn)
    return version is not None and version >= HALF_PRECISION_SINCE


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
            "((embedding::{cast}) {ops}) WITH (m = {m}, ef_construction = {ef}) "
            "WHERE model = {model}"
        ).format(
            name=sql.Identifier(spec.name),
            table=sql.Identifier(spec.vectors.table),
            cast=spec.shape.cast,
            ops=sql.Identifier(spec.precision.type_name + "_cosine_ops"),
            m=sql.Literal(spec.m),
            ef=sql.Literal(spec.ef_construction),
            model=sql.Literal(spec.model),
        )
    )
    if index_state(conn, spec.name) != "valid":
        raise psycopg.DataError(f"vector index {spec.name} was not built")
    return True


def drop_other_precisions(conn: Connection, spec: IndexSpec) -> list[str]:
    if not conn.autocommit:
        raise ValueError("dropping a vector index concurrently needs an autocommit connection")
    dropped: list[str] = []
    for precision in VectorPrecision:
        name = index_name(spec.vectors, spec.model, precision)
        if precision is spec.precision or index_state(conn, name) == "missing":
            continue
        conn.execute(sql.SQL("DROP INDEX CONCURRENTLY IF EXISTS {}").format(sql.Identifier(name)))
        dropped.append(name)
    return dropped
