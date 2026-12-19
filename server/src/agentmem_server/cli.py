from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from agentmem_server.config import get_settings
from agentmem_server.db.migrate import migrate
from agentmem_server.db.pool import connect
from agentmem_server.store.keys import issue_key
from agentmem_server.store.scopes import ensure_project


def _migrate() -> int:
    conn = connect(get_settings().database_url, vectors=False)
    try:
        applied = migrate(conn)
    finally:
        conn.close()
    print("applied: " + (", ".join(applied) if applied else "nothing new"))
    return 0


def _create_project(name: str, label: str) -> int:
    conn = connect(get_settings().database_url)
    try:
        with conn.transaction():
            project = ensure_project(conn, name)
            key = issue_key(conn, project.id, label)
    finally:
        conn.close()
    print(f"project: {project.name} ({project.id})")
    print(f"api key: {key}")
    print("The key is shown once. Store it somewhere safe.")
    return 0


def _index() -> int:
    from agentmem_server.api.app import build_runtime
    from agentmem_server.services.indexing import build_vector_index

    runtime = build_runtime(get_settings())
    runtime.db.open()
    try:
        spec = build_vector_index(runtime)
    finally:
        runtime.db.close()
    if spec is None:
        print("vector index is turned off (AGENTMEM_RETRIEVAL_VECTOR_INDEX=none)")
    else:
        print(f"vector index {spec.name} ready for {spec.model} ({spec.dimensions} dimensions)")
    return 0


def _serve(host: str, port: int) -> int:
    import uvicorn

    from agentmem_server.api.app import create_app

    uvicorn.run(create_app(), host=host, port=port)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentmem-server")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply database migrations")
    create = commands.add_parser("create-project", help="create a project and print a new API key")
    create.add_argument("name")
    create.add_argument("--label", default="default")
    commands.add_parser("index", help="build the vector index for the configured embedding model")
    serve = commands.add_parser("serve", help="run the HTTP API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    if args.command == "migrate":
        return _migrate()
    if args.command == "create-project":
        return _create_project(args.name, args.label)
    if args.command == "index":
        return _index()
    return _serve(args.host, args.port)


if __name__ == "__main__":
    sys.exit(main())
