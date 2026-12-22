from __future__ import annotations

import contextvars
import threading
import weakref
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import numpy as np
import psycopg
from numpy.typing import NDArray
from pgvector.psycopg import register_vector
from psycopg import sql
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from agentmem_server.config import Settings
from agentmem_server.domain.values import stable_lock_key

Connection = psycopg.Connection[DictRow]


def vector_param(values: Sequence[float]) -> NDArray[np.float32]:
    return np.asarray(values, dtype=np.float32)


def _configure(statement_timeout_ms: int, role: str, jit: bool) -> Any:
    def configure(conn: psycopg.Connection[Any]) -> None:
        register_vector(conn)
        conn.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(int(statement_timeout_ms))))
        conn.execute(sql.SQL("SET jit = {}").format(sql.Literal("on" if jit else "off")))
        conn.execute("SET TIME ZONE 'UTC'")
        if role:
            conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
        conn.commit()

    return configure


class _Tenants:
    def __init__(self) -> None:
        self._applied: weakref.WeakKeyDictionary[Connection, tuple[UUID | None, bool]] = weakref.WeakKeyDictionary()
        self._lock = threading.Lock()

    def apply(self, conn: Connection, project_id: UUID | None, system: bool) -> None:
        wanted = (project_id, system)
        with self._lock:
            if self._applied.get(conn) == wanted:
                return
        conn.execute(
            "SELECT set_config('agentmem.project_id', %s, false), set_config('agentmem.system', %s, false)",
            (str(project_id) if project_id is not None else "", "on" if system else ""),
        )
        conn.commit()
        with self._lock:
            self._applied[conn] = wanted


class Database:
    def __init__(self, settings: Settings) -> None:
        self._pool: ConnectionPool[Connection] = ConnectionPool(
            settings.database_url,
            min_size=settings.pool_min_size,
            max_size=settings.pool_max_size,
            kwargs={"row_factory": dict_row, "autocommit": False},
            configure=_configure(settings.statement_timeout_ms, settings.database_role, settings.database_jit),
            open=False,
        )
        self._reader_size = settings.reader_pool_max_size
        self._readers: ConnectionPool[Connection] | None = (
            ConnectionPool(
                settings.database_url,
                min_size=0,
                max_size=self._reader_size,
                kwargs={"row_factory": dict_row, "autocommit": False},
                configure=_configure(settings.statement_timeout_ms, settings.database_role, settings.database_jit),
                open=False,
            )
            if self._reader_size > 0
            else None
        )
        self._workers: ThreadPoolExecutor | None = None
        self._tenants = _Tenants()

    def open(self) -> None:
        self._pool.open(wait=True)
        if self._readers is not None:
            self._readers.open(wait=True)
            self._workers = ThreadPoolExecutor(max_workers=self._reader_size, thread_name_prefix="agentmem-reader")

    def close(self) -> None:
        if self._workers is not None:
            self._workers.shutdown(wait=True)
            self._workers = None
        if self._readers is not None:
            self._readers.close()
        self._pool.close()

    @property
    def parallel_reads(self) -> bool:
        return self._workers is not None

    @contextmanager
    def connection(self, project_id: UUID | None = None, *, system: bool = False) -> Iterator[Connection]:
        with self._pool.connection() as conn:
            self._tenants.apply(conn, project_id, system)
            yield conn

    @contextmanager
    def read(self, project_id: UUID | None = None, *, system: bool = False) -> Iterator[Connection]:
        with self._pool.connection() as conn:
            self._tenants.apply(conn, project_id, system)
            with conn.transaction(force_rollback=True):
                yield conn

    @contextmanager
    def transaction(
        self, project_id: UUID | None = None, *, system: bool = False, exclusive: bool = False
    ) -> Iterator[Connection]:
        with self._pool.connection() as conn:
            self._tenants.apply(conn, project_id, system)
            with conn.transaction():
                if project_id is not None:
                    _enter_project(conn, project_id, exclusive=exclusive)
                yield conn

    @contextmanager
    def snapshot(self, project_id: UUID | None = None, *, system: bool = False) -> Iterator[Connection]:
        with self._pool.connection() as conn:
            self._tenants.apply(conn, project_id, system)
            with conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                yield conn

    def _in_snapshot[T](self, snapshot_id: str, tenant: tuple[UUID | None, bool], task: Callable[[Connection], T]) -> T:
        if self._readers is None:
            raise RuntimeError("parallel reads are turned off")
        with self._readers.connection() as conn:
            self._tenants.apply(conn, *tenant)
            with conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                conn.execute(sql.SQL("SET TRANSACTION SNAPSHOT {}").format(sql.Literal(snapshot_id)))
                return task(conn)

    def run_in_snapshot[T](self, conn: Connection, tasks: Mapping[str, Callable[[Connection], T]]) -> dict[str, T]:
        names = list(tasks)
        if self._workers is None or len(names) < 2:
            return {name: tasks[name](conn) for name in names}
        row = fetch_one(
            conn,
            "SELECT pg_export_snapshot() AS id, current_setting('agentmem.project_id', true) AS project,"
            " current_setting('agentmem.system', true) = 'on' AS system",
        )
        tenant = (UUID(row["project"]) if row["project"] else None, bool(row["system"]))
        snapshot_id = str(row["id"])
        pending: dict[str, Future[T]] = {
            name: self._workers.submit(
                contextvars.copy_context().run, self._in_snapshot, snapshot_id, tenant, tasks[name]
            )
            for name in names[1:]
        }
        try:
            first = tasks[names[0]](conn)
        finally:
            wait(pending.values())
        results = {names[0]: first, **{name: future.result() for name, future in pending.items()}}
        return {name: results[name] for name in names}


def _enter_project(conn: Connection, project_id: UUID, *, exclusive: bool) -> None:
    lock = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    conn.execute(
        sql.SQL("SELECT {}(%s)").format(sql.Identifier(lock)), (stable_lock_key("project-writes", str(project_id)),)
    )


def connect(database_url: str, *, vectors: bool = True) -> Connection:
    conn = psycopg.connect(database_url, row_factory=dict_row, autocommit=False)
    if vectors:
        register_vector(conn)
    conn.execute("SET TIME ZONE 'UTC'")
    conn.commit()
    return conn


class MissingRowError(RuntimeError):
    pass


def fetch_one(conn: Connection, query: Any, params: Any = None) -> DictRow:
    row = conn.execute(query, params).fetchone()
    if row is None:
        raise MissingRowError("query returned no row")
    return row
