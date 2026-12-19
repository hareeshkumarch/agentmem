from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import numpy as np
import psycopg
from numpy.typing import NDArray
from pgvector.psycopg import register_vector
from psycopg import sql
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from agentmem_server.config import Settings

Connection = psycopg.Connection[DictRow]


def vector_param(values: Sequence[float]) -> NDArray[np.float32]:
    return np.asarray(values, dtype=np.float32)


def _configure(statement_timeout_ms: int) -> Any:
    def configure(conn: psycopg.Connection[Any]) -> None:
        register_vector(conn)
        conn.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(int(statement_timeout_ms))))
        conn.execute("SET TIME ZONE 'UTC'")
        conn.commit()

    return configure


class Database:
    def __init__(self, settings: Settings) -> None:
        self._pool: ConnectionPool[Connection] = ConnectionPool(
            settings.database_url,
            min_size=settings.pool_min_size,
            max_size=settings.pool_max_size,
            kwargs={"row_factory": dict_row, "autocommit": False},
            configure=_configure(settings.statement_timeout_ms),
            open=False,
        )

    def open(self) -> None:
        self._pool.open(wait=True)

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def connection(self) -> Iterator[Connection]:
        with self._pool.connection() as conn:
            yield conn

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        with self._pool.connection() as conn, conn.transaction():
            yield conn

    @contextmanager
    def snapshot(self) -> Iterator[Connection]:
        with self._pool.connection() as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            yield conn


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
