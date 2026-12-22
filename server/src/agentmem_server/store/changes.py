from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from agentmem_server.db.pool import Connection, fetch_one
from agentmem_server.domain.changes import ChangePage
from agentmem_server.domain.errors import ValidationFailedError
from agentmem_server.store.log import operation_from_row

SEPARATOR = "-"


MAX_BIGINT = 2**63 - 1


@dataclass(frozen=True, order=True)
class Cursor:
    xid: int
    seq: int

    def encode(self) -> str:
        return f"{self.xid}{SEPARATOR}{self.seq}"

    @staticmethod
    def decode(raw: str) -> Cursor:
        head, separator, tail = raw.strip().partition(SEPARATOR)
        parts = (head, tail)
        if not separator or not all(part.isascii() and part.isdigit() for part in parts):
            raise ValidationFailedError("since must be a memory version returned by agentmem")
        xid, seq = (int(part) for part in parts)
        if xid > MAX_BIGINT or seq > MAX_BIGINT:
            raise ValidationFailedError("since must be a memory version returned by agentmem")
        return Cursor(xid, seq)


def current_version(conn: Connection) -> Cursor:
    row = fetch_one(conn, "SELECT pg_snapshot_xmin(pg_current_snapshot())::text::bigint AS xmin")
    return Cursor(int(row["xmin"]), 0)


def changes_since(
    conn: Connection, project_id: UUID, scope_ids: Sequence[UUID] | None, since: Cursor, limit: int
) -> ChangePage:
    rows = conn.execute(
        "SELECT o.*, o.xid::text::bigint AS xid_number "
        "FROM operations o WHERE o.project_id = %s AND o.xid < pg_snapshot_xmin(pg_current_snapshot()) "
        "AND (o.xid, o.seq) > (%s::text::xid8, %s) "
        "AND (%s::uuid[] IS NULL OR o.scope_id IS NULL OR o.scope_id = ANY(%s::uuid[])) "
        "ORDER BY o.xid, o.seq LIMIT %s",
        (
            project_id,
            str(since.xid),
            since.seq,
            list(scope_ids) if scope_ids is not None else None,
            list(scope_ids) if scope_ids is not None else None,
            limit + 1,
        ),
    ).fetchall()
    more = len(rows) > limit
    page = rows[:limit]
    if more:
        last = page[-1]
        cursor = Cursor(int(last["xid_number"]), int(last["seq"]))
    else:
        cursor = max(since, current_version(conn))
    return ChangePage(changes=[operation_from_row(row) for row in page], cursor=cursor.encode(), more=more)
