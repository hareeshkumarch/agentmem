from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from agentmem_server.config import get_settings
from agentmem_server.db.migrate import migrate
from agentmem_server.db.pool import connect
from agentmem_server.store.keys import issue_key, revoke_key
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
    if not name.strip():
        print("the project name cannot be blank", file=sys.stderr)
        return 2
    conn = connect(get_settings().database_url)
    try:
        with conn.transaction():
            existed = conn.execute("SELECT 1 FROM projects WHERE name = %s", (name.strip(),)).fetchone() is not None
            project = ensure_project(conn, name)
            key = issue_key(conn, project.id, label)
    finally:
        conn.close()
    if existed:
        print(f"project {project.name} already exists; issued another key for it")
    print(f"project: {project.name} ({project.id})")
    print(f"api key: {key}")
    print("The key is shown once. Store it somewhere safe.")
    return 0


def _revoke_key() -> int:
    raw = sys.stdin.readline().strip()
    if not raw:
        print("pass the API key to revoke on standard input", file=sys.stderr)
        return 2
    conn = connect(get_settings().database_url)
    try:
        with conn.transaction():
            revoked = revoke_key(conn, raw)
    finally:
        conn.close()
    if not revoked:
        print("no active key matches", file=sys.stderr)
        return 1
    print("revoked")
    return 0


def _index() -> int:
    from agentmem_server.api.app import build_runtime
    from agentmem_server.services.indexing import build_vector_index

    runtime = build_runtime(get_settings())
    runtime.db.open()
    try:
        specs = build_vector_index(runtime)
    finally:
        runtime.db.close()
    if not specs:
        print("vector index is turned off (AGENTMEM_RETRIEVAL_VECTOR_INDEX=none)")
    for spec in specs:
        print(f"vector index {spec.name} ready for {spec.model} ({spec.dimensions} dimensions)")
    return 0


def _reembed(project_name: str | None, batch: int, drop_old: bool, check: bool) -> int:
    from agentmem_server.api.app import build_runtime
    from agentmem_server.services.indexing import build_vector_index
    from agentmem_server.services.reembed import ReembedService

    runtime = build_runtime(get_settings())
    runtime.db.open()
    try:
        service = ReembedService(runtime, batch)
        projects = service.projects(project_name)
        if not projects:
            print(f"no project named {project_name}" if project_name else "no projects yet", file=sys.stderr)
            return 1
        print(f"embedding model: {runtime.embedder.model_id}")
        for project in projects:
            if check:
                for label, (covered, total) in service.coverage(project).items():
                    print(f"{project.name}: {label} {covered}/{total} have vectors for this model")
                continue
            report = service.run(project, drop_old=drop_old)
            added = ", ".join(f"{count} {label}" for label, count in report.added.items())
            print(f"{project.name}: added vectors for {added}")
            if report.dropped:
                dropped = ", ".join(f"{count} {label}" for label, count in report.dropped.items())
                print(f"{project.name}: removed other models' vectors for {dropped}")
        if not check:
            build_vector_index(runtime)
    finally:
        runtime.db.close()
    return 0


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _worker(count: int) -> int:
    import os
    import signal
    import socket
    import threading

    from agentmem_server import telemetry
    from agentmem_server.api.app import build_runtime
    from agentmem_server.services.jobs import JobWorker

    settings = get_settings()
    shutdown = telemetry.configure(settings.telemetry)
    runtime = build_runtime(settings)
    runtime.db.open()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    threads = [
        threading.Thread(
            target=JobWorker(runtime, f"{socket.gethostname()}:{os.getpid()}:{index}").run_forever, args=(stop,)
        )
        for index in range(count)
    ]
    for thread in threads:
        thread.start()
    print(f"{count} job worker(s) running; stop with Ctrl+C")
    for thread in threads:
        thread.join()
    runtime.db.close()
    shutdown()
    return 0


def _serve(host: str, port: int) -> int:
    import uvicorn

    from agentmem_server import telemetry
    from agentmem_server.api.app import create_app

    shutdown = telemetry.configure(get_settings().telemetry)
    try:
        uvicorn.run(create_app(), host=host, port=port)
    finally:
        shutdown()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentmem-server")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply database migrations")
    create = commands.add_parser("create-project", help="create a project and print a new API key")
    create.add_argument("name")
    create.add_argument("--label", default="default")
    commands.add_parser("revoke-key", help="revoke the API key read from standard input")
    commands.add_parser("index", help="build the vector index for the configured embedding model")
    worker = commands.add_parser("worker", help="run background job workers without the HTTP API")
    worker.add_argument("--count", type=_positive, default=1)
    reembed = commands.add_parser(
        "reembed", help="add vectors from the configured embedding model to facts, entities and predicates"
    )
    reembed.add_argument("--project", default=None, help="only this project (default: every project)")
    reembed.add_argument("--batch", type=_positive, default=256)
    reembed.add_argument("--drop-old", action="store_true", help="remove vectors made by other models afterwards")
    reembed.add_argument("--check", action="store_true", help="only report how many rows have vectors")
    serve = commands.add_parser("serve", help="run the HTTP API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    if args.command == "migrate":
        return _migrate()
    if args.command == "create-project":
        return _create_project(args.name, args.label)
    if args.command == "revoke-key":
        return _revoke_key()
    if args.command == "index":
        return _index()
    if args.command == "worker":
        return _worker(args.count)
    if args.command == "reembed":
        return _reembed(args.project, args.batch, args.drop_old, args.check)
    return _serve(args.host, args.port)


if __name__ == "__main__":
    sys.exit(main())
