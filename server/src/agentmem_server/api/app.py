from __future__ import annotations

import logging
import os
import socket
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from agentmem_server import __version__, telemetry
from agentmem_server.api.deps import Services
from agentmem_server.api.errors import install_error_handlers
from agentmem_server.api.limits import BodySizeLimit
from agentmem_server.api.routes import (
    changes,
    entities,
    erasure,
    inspection,
    jobs,
    maintenance,
    memory,
    policy,
    predicates,
    project,
)
from agentmem_server.config import Settings, get_settings, unknown_environment
from agentmem_server.db.pool import Database
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.extraction.factory import build_extractor
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.indexing import build_vector_index
from agentmem_server.services.jobs import JobWorker
from agentmem_server.services.runtime import Runtime

logger = logging.getLogger("agentmem")


def build_runtime(settings: Settings) -> Runtime:
    return Runtime(
        db=Database(settings),
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=build_extractor(settings.extraction),
        counter=build_counter(settings.retrieval.token_counter),
    )


def _build_index_in_background(runtime: Runtime) -> None:
    try:
        build_vector_index(runtime)
    except Exception:
        logger.warning("continuing without the vector index; status is reported on /health")


def create_app(runtime: Runtime | None = None) -> FastAPI:
    active = runtime or build_runtime(get_settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active.db.open()
        app.state.services = Services(active)
        for name in unknown_environment(os.environ):
            logger.warning("%s is not an agentmem setting and is ignored; check its spelling", name)
        if active.settings.retrieval.vector_index != "none" and active.vector_indexes.status != "ready":
            threading.Thread(
                target=_build_index_in_background, args=(active,), name="agentmem-vector-index", daemon=True
            ).start()
        stop = threading.Event()
        workers = [
            threading.Thread(
                target=JobWorker(active, f"{socket.gethostname()}:{os.getpid()}:{index}").run_forever,
                args=(stop,),
                name=f"agentmem-job-worker-{index}",
                daemon=True,
            )
            for index in range(active.settings.jobs.workers)
        ]
        for worker in workers:
            worker.start()
        try:
            yield
        finally:
            stop.set()
            for worker in workers:
                worker.join(timeout=active.settings.jobs.poll_seconds * 5)
            active.db.close()

    app = FastAPI(title="agentmem", version=__version__, lifespan=lifespan)
    telemetry.instrument_app(app, active.settings.telemetry)
    if active.settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=active.settings.cors_origins,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    app.add_middleware(BodySizeLimit, max_bytes=active.settings.max_request_bytes)
    install_error_handlers(app)

    @app.get("/health")
    def health() -> dict[str, str | None]:
        with active.db.read() as conn:
            conn.execute("SELECT 1")
        return {
            "status": "ok",
            "vector_index": active.vector_indexes.status,
            "vector_index_error": active.vector_indexes.error,
        }

    app.include_router(memory.router)
    app.include_router(inspection.router)
    app.include_router(entities.router)
    app.include_router(predicates.router)
    app.include_router(erasure.router)
    app.include_router(policy.router)
    app.include_router(maintenance.router)
    app.include_router(project.router)
    app.include_router(jobs.router)
    app.include_router(changes.router)
    return app
