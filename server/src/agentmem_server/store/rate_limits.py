from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from agentmem_server.db.pool import Connection


@dataclass(frozen=True)
class Bucket:
    per_second: float
    burst: int


def take(conn: Connection, project_id: UUID, bucket: Bucket) -> float | None:
    refill = "least(%(burst)s, b.tokens + extract(epoch FROM clock_timestamp() - b.updated_at) * %(rate)s)"
    params = {"project": project_id, "burst": bucket.burst, "rate": bucket.per_second}
    taken = conn.execute(
        "INSERT INTO rate_buckets AS b (project_id, tokens, updated_at) "
        "VALUES (%(project)s, %(burst)s - 1, clock_timestamp()) "
        f"ON CONFLICT (project_id) DO UPDATE SET tokens = {refill} - 1, updated_at = clock_timestamp() "
        f"WHERE {refill} >= 1 RETURNING b.tokens",
        params,
    ).fetchone()
    if taken is not None:
        return None
    row = conn.execute(
        f"SELECT {refill} AS tokens FROM rate_buckets b WHERE b.project_id = %(project)s", params
    ).fetchone()
    available = float(row["tokens"]) if row is not None else 0.0
    return max(0.0, (1 - available) / bucket.per_second)
