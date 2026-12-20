from __future__ import annotations

import logging

from agentmem_server.db.pool import Connection, connect
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.vector_index import (
    FACT_VECTORS,
    VECTOR_TABLES,
    IndexSpec,
    VectorPrecision,
    VectorTable,
    drop_other_precisions,
    ensure_index,
    stored_dimensions,
    supports_half_precision,
    supports_iterative_scan,
)

logger = logging.getLogger("agentmem.indexing")


def index_spec(
    runtime: Runtime, vectors: VectorTable = FACT_VECTORS, precision: VectorPrecision = VectorPrecision.FULL
) -> IndexSpec:
    model = runtime.embedder.model_id
    with runtime.db.connection(system=True) as conn:
        dimensions = stored_dimensions(conn, model, vectors)
        conn.rollback()
    if dimensions is None:
        dimensions = len(runtime.embedder.embed(["vector index dimension probe"])[0])
    retrieval = runtime.settings.retrieval
    return IndexSpec(
        model=model,
        dimensions=dimensions,
        m=retrieval.hnsw_m,
        ef_construction=retrieval.hnsw_ef_construction,
        vectors=vectors,
        precision=precision,
    )


def build_vector_index(runtime: Runtime) -> list[IndexSpec]:
    if runtime.settings.retrieval.vector_index == "none":
        return []
    runtime.vector_indexes.mark_building()
    built: list[IndexSpec] = []
    iterative = False
    try:
        conn = connect(runtime.settings.database_url, vectors=False)
        try:
            conn.autocommit = True
            precision = _precision(runtime, conn)
            for vectors in VECTOR_TABLES:
                spec = index_spec(runtime, vectors, precision)
                created = ensure_index(conn, spec)
                built.append(spec)
                logger.info("vector index %s %s", spec.name, "built" if created else "already present")
                for name in drop_other_precisions(conn, spec):
                    logger.info("dropped vector index %s, which used another precision", name)
            iterative = runtime.settings.retrieval.hnsw_iterative_scan != "off" and supports_iterative_scan(conn)
        finally:
            conn.close()
    except Exception as exc:
        runtime.vector_indexes.mark_failed(f"{type(exc).__name__}: {exc}")
        logger.exception("vector index build failed; vector search uses exact scans until it succeeds")
        raise
    runtime.vector_indexes.mark_ready(built, iterative_scan=iterative)
    return built


def _precision(runtime: Runtime, conn: Connection) -> VectorPrecision:
    wanted = VectorPrecision(runtime.settings.retrieval.vector_index_precision)
    if wanted is VectorPrecision.HALF and not supports_half_precision(conn):
        logger.warning("pgvector before 0.7 has no half-precision vectors; using full-precision indexes")
        return VectorPrecision.FULL
    return wanted
