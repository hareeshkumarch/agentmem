from __future__ import annotations

import logging
import math
import os
import socket
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from agentmem_server import telemetry
from agentmem_server.api.deps import Services
from agentmem_server.api.routes import admin, changes, inspect, jobs, memory
from agentmem_server.config import Settings, get_settings
from agentmem_server.db.pool import Database
from agentmem_server.domain.errors import AgentMemError, RateLimitedError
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

    app = FastAPI(title="agentmem", version="0.1.0", lifespan=lifespan)
    telemetry.instrument_app(app, active.settings.telemetry)
    if active.settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=active.settings.cors_origins,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.exception_handler(AgentMemError)
    async def handle_domain_error(request: Request, exc: AgentMemError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.warning("request to %s failed: %s", request.url.path, exc.code)
        headers = {"Retry-After": str(math.ceil(exc.retry_after))} if isinstance(exc, RateLimitedError) else None
        return JSONResponse(
            status_code=exc.status_code, content={"error": {"code": exc.code, "message": str(exc)}}, headers=headers
        )

    @app.get("/health")
    def health() -> dict[str, str | None]:
        with active.db.connection() as conn:
            conn.execute("SELECT 1")
            conn.rollback()
        return {
            "status": "ok",
            "vector_index": active.vector_indexes.status,
            "vector_index_error": active.vector_indexes.error,
        }

    app.include_router(memory.router)
    app.include_router(inspect.router)
    app.include_router(admin.router)
    app.include_router(jobs.router)
    app.include_router(changes.router)
    return app
