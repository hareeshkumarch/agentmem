from __future__ import annotations

import hashlib
import secrets
from uuid import UUID

from agentmem_server.db.pool import Connection, fetch_one
from agentmem_server.domain.errors import AuthenticationError
from agentmem_server.store.scopes import Project, load_project

KEY_PREFIX = "am_"


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def issue_key(conn: Connection, project_id: UUID, label: str) -> str:
    raw = KEY_PREFIX + secrets.token_urlsafe(32)
    fetch_one(
        conn,
        "INSERT INTO api_keys (project_id, key_hash, label) VALUES (%s, %s, %s) RETURNING id",
        (project_id, hash_key(raw), label),
    )
    return raw


def project_for_key(conn: Connection, raw: str) -> Project:
    row = conn.execute(
        "SELECT project_id FROM api_keys WHERE key_hash = %s AND revoked_at IS NULL", (hash_key(raw),)
    ).fetchone()
    if row is None:
        raise AuthenticationError("unknown or revoked API key")
    return load_project(conn, row["project_id"])


def revoke_key(conn: Connection, raw: str) -> bool:
    return (
        conn.execute(
            "UPDATE api_keys SET revoked_at = now() WHERE key_hash = %s AND revoked_at IS NULL",
            (hash_key(raw),),
        ).rowcount
        == 1
    )
