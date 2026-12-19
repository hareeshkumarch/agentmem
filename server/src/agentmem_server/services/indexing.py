from __future__ import annotations

import logging

from agentmem_server.db.pool import connect
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.vector_index import IndexSpec, ensure_index, stored_dimensions

logger = logging.getLogger("agentmem.indexing")


def index_spec(runtime: Runtime) -> IndexSpec:
    model = runtime.embedder.model_id
    with runtime.db.connection() as conn:
        dimensions = stored_dimensions(conn, model)
        conn.rollback()
    if dimensions is None:
        dimensions = len(runtime.embedder.embed(["vector index dimension probe"])[0])
    retrieval = runtime.settings.retrieval
    return IndexSpec(
        model=model, dimensions=dimensions, m=retrieval.hnsw_m, ef_construction=retrieval.hnsw_ef_construction
    )


def build_vector_index(runtime: Runtime) -> IndexSpec | None:
    if runtime.settings.retrieval.vector_index == "none":
        return None
    runtime.vector_indexes.mark_building()
    try:
        spec = index_spec(runtime)
        conn = connect(runtime.settings.database_url, vectors=False)
        try:
            conn.autocommit = True
            created = ensure_index(conn, spec)
        finally:
            conn.close()
    except Exception as exc:
        runtime.vector_indexes.mark_failed(f"{type(exc).__name__}: {exc}")
        logger.exception("vector index build failed; vector search uses exact scans until it succeeds")
        raise
    runtime.vector_indexes.mark_ready(spec.model, spec.dimensions)
    logger.info("vector index %s %s", spec.name, "built" if created else "already present")
    return spec
