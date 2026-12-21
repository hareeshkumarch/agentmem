from __future__ import annotations

import io

import pytest
from agentmem_server import cli
from agentmem_server.domain.errors import AuthenticationError
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.keys import issue_key, project_for_key
from agentmem_server.store.scopes import ensure_project


def test_revoke_key_reads_the_key_from_stdin(runtime: Runtime, database_url: str, monkeypatch, capsys):
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "cli-revoke")
        key = issue_key(conn, project.id, "test")
    monkeypatch.setenv("AGENTMEM_DATABASE_URL", database_url)
    monkeypatch.setattr("sys.stdin", io.StringIO(key + "\n"))
    assert cli.main(["revoke-key"]) == 0
    assert capsys.readouterr().out.strip() == "revoked"
    with runtime.db.transaction(system=True) as conn, pytest.raises(AuthenticationError):
        project_for_key(conn, key)
    monkeypatch.setattr("sys.stdin", io.StringIO(key + "\n"))
    assert cli.main(["revoke-key"]) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    assert cli.main(["revoke-key"]) == 2
