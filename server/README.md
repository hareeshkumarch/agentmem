# agentmem-store-server

The server for [agentmem](https://github.com/hareeshkumarch/agentmem), a memory store for LLM agents where every fact knows when it was true, when the store learned it and where it came from. It is a FastAPI service on Postgres 16 with pgvector: a deterministic resolver for conflicting claims, hybrid search, token-budgeted context, real and checked erase, and background ingestion jobs.

## Install

```bash
pip install "agentmem-store-server[fastembed,tiktoken]"
```

Extras:

| Extra | Adds |
|---|---|
| `fastembed` | Local embedding models |
| `tiktoken` | Exact token counting for context blocks |
| `anthropic` | Claude as the extraction model |
| `otel` | OpenTelemetry tracing export |

## Run

It needs a Postgres 16 database with the `vector` extension available.

```bash
export AGENTMEM_DATABASE_URL=postgresql://agentmem:...@localhost:5432/agentmem
agentmem-server migrate
agentmem-server create-project demo      # prints an API key once
agentmem-server serve --host 127.0.0.1 --port 8000
```

`agentmem-server --help` lists the other commands (`revoke-key`, `index`, `reembed`, `worker`). The Docker Compose setup in the repository is the easiest way to get Postgres and the server running together; see the [getting started guide](https://github.com/hareeshkumarch/agentmem/blob/main/docs/getting-started.md) and the [deployment guide](https://github.com/hareeshkumarch/agentmem/blob/main/docs/deploy.md).

The client is a separate package, [`agentmem-store`](https://pypi.org/project/agentmem-store/). The memory inspector is a Next.js app in the repository and is not part of this package.
