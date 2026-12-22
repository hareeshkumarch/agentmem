# Getting started

This guide takes you from a fresh machine to a running agentmem server with your first memories in it. It covers two ways to run the server: Docker Compose (fewest steps) and a local Postgres with `uv` (best for working on the code). Every command here was run against this repository as written.

- [What you are setting up](#what-you-are-setting-up)
- [Prerequisites](#prerequisites)
- [1. Clone](#1-clone)
- [2a. Run with Docker Compose](#2a-run-with-docker-compose)
- [2b. Run with a local Postgres](#2b-run-with-a-local-postgres)
- [3. Create a project and an API key](#3-create-a-project-and-an-api-key)
- [4. First memories](#4-first-memories)
- [5. Look inside with the inspector](#5-look-inside-with-the-inspector)
- [6. Run the tests](#6-run-the-tests)
- [Configuration you are likely to change](#configuration-you-are-likely-to-change)
- [Troubleshooting](#troubleshooting)

Next: [using agentmem from an agent](using-with-agents.md), [choosing embedding and extraction models](models.md), [deploying to a server](deploy.md).

## What you are setting up

```
your agent or script ──HTTP──▶ agentmem API (FastAPI, port 8000) ──▶ Postgres 16 + pgvector
        │                              ▲
        └── Python SDK / MCP server ───┘        inspector (Next.js, port 3000) ──server-side──▶ API
```

- **Postgres** holds everything: facts with their two clocks, entities, sources, the read log and erase reports. It needs the `vector`, `pg_trgm`, `btree_gist` and `btree_gin` extensions.
- **The API server** (`agentmem-server`) does extraction, conflict resolution, search and erase. It also runs background jobs.
- **Clients** talk HTTP: the Python SDK (`agentmem`, sync and async), the MCP server (`agentmem-mcp`) for MCP-aware tools, or plain `curl` from any language.
- **The inspector** is an optional web UI to browse and fix memory.

A *project* is one app or deployment. It has its own API keys, and Postgres row-level security keeps projects apart. Inside a project, memory is organised by *scope*: `user`, then `agent` under the user, then `session` under the agent (see [scopes](using-with-agents.md#scopes-who-sees-what)).

## Prerequisites

| You need | For | Check |
|---|---|---|
| Git | cloning | `git --version` |
| Docker with Compose v2 | path 2a | `docker compose version` |
| Python 3.12+ and [uv](https://docs.astral.sh/uv/) | path 2b, the SDK, examples and tests | `uv --version` |
| Postgres 16 with pgvector 0.6 or later | path 2b | `psql --version` |
| Node.js 22 | the inspector only | `node --version` |

pgvector 0.7 or later is recommended (smaller half-precision indexes); 0.8 or later enables iterative index scans. The server works on 0.6 and logs that it is using full-precision indexes.

A model API key is **not** required. Without one, structured writes, search, context blocks, time travel and erase all work; only turning free text into facts needs an extraction model ([models.md](models.md)).

## 1. Clone

```bash
git clone --branch main https://github.com/hareeshkumarch/agentmem.git
cd agentmem
cp .env.example .env
```

`--branch main` matters: `main` is the current, tested code. `.env.example` starts with no extraction model, a local embedding model (`fastembed`, downloaded from Hugging Face on first start) and `tiktoken` token counting (downloads a table on first use). If the machine has no internet access, set `AGENTMEM_EMBEDDING_PROVIDER=hashing` and `AGENTMEM_RETRIEVAL_TOKEN_COUNTER=utf8-bytes` in `.env` and nothing is downloaded.

## 2a. Run with Docker Compose

```bash
docker compose up -d --build
curl -s http://localhost:8000/health
```

The first build takes a few minutes. Compose starts `pgvector/pgvector:pg16` (published on `127.0.0.1:5432` only) and the API on port 8000; the API container applies migrations every time it starts. `/health` answers like this once it is up:

```json
{"status":"ok","vector_index":"ready","vector_index_error":null}
```

`vector_index` reads `building` for a moment after start. Searches work during that time.

Useful commands:

```bash
docker compose logs -f api            # follow the API log
docker compose exec api uv run agentmem-server --help
docker compose down                   # stop; data stays in the pgdata volume
docker compose down -v                # stop and delete all data
```

`POSTGRES_PASSWORD` in `.env` sets the database password the first time the volume is created. Changing it later needs `docker compose down -v` (which deletes data) or an `ALTER ROLE` inside Postgres.

## 2b. Run with a local Postgres

Install the workspace with every optional part (local embedding model, tiktoken, Anthropic client, tracing) plus the SDK, MCP server and dev tools:

```bash
uv sync --all-packages --all-extras
```

A plain `uv sync` is enough for the SDK, the examples and the tests, but leaves out `fastembed` and `tiktoken`, which the default `.env` uses.

Create a database. The role that runs migrations needs to create the extensions (or have them created for it) and to create one role, `agentmem_app`, which the API switches to so row-level security applies. With a superuser at hand:

```bash
sudo -u postgres psql <<'SQL'
CREATE ROLE agentmem LOGIN CREATEROLE PASSWORD 'agentmem';
CREATE DATABASE agentmem OWNER agentmem;
\c agentmem
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE EXTENSION IF NOT EXISTS btree_gin;
SQL
```

That role is deliberately not a superuser: once the extensions exist, `CREATEROLE` and owning the database are enough. If you use different credentials, change `AGENTMEM_DATABASE_URL` in `.env`.

Apply migrations and start the API:

```bash
uv run agentmem-server migrate
uv run agentmem-server serve              # 127.0.0.1:8000; add --host 0.0.0.0 to listen on all interfaces
```

`agentmem-server` reads `.env` from the directory you run it in, and real environment variables win over the file. Other commands: `create-project`, `revoke-key`, `index` (build the vector index now instead of in the background), `reembed` (give existing facts vectors from a newly configured embedding model) and `worker` (run background job workers in their own process). The server logs a warning at startup for any `AGENTMEM_` variable it does not recognise, which catches misspelt settings.

## 3. Create a project and an API key

```bash
# Docker Compose
docker compose exec api uv run agentmem-server create-project demo
# local
uv run agentmem-server create-project demo
```

```
project: demo (6f0c…)
api key: am_…
The key is shown once. Store it somewhere safe.
```

Keep the key out of source control. To revoke one, pipe it in so it stays out of shell history:

```bash
printf '%s\n' "$KEY" | uv run agentmem-server revoke-key
```

Run `create-project` again with the same name to get another key for the same project (with `--label` to tell keys apart), or with a new name for a separate, fully isolated project.

## 4. First memories

Point the examples at your server:

```bash
export AGENTMEM_URL=http://localhost:8000
export AGENTMEM_API_KEY=am_...
uv run python examples/quickstart.py
```

```
write: supersede (single-valued predicate: the new value replaces the current one from its start time)
now: Asha lives in Hyderabad
on 2026-11-01: Asha lives in Pune
context (173 tokens):
  Memory as of 2026-12-22:

  Asha:
  - Asha prefers tea over coffee (source: manual)
  - Asha lives in Hyderabad (since 2026-12-02; source: manual; changed from Pune on 2026-12-02)
timeline of Asha, as the store believes it now:
  Asha lives in Pune: 2025-01-01 to 2026-12-02
  Asha lives in Hyderabad: 2026-12-02 to now
  Asha prefers tea over coffee: unknown start to now
  plus 1 earlier belief(s) kept for audit
forget Pune: verified=True, deleted={'facts': 2, 'entities': 1, 'episodes': 1, 'scopes': 0}
writing it again is refused: erased_content
```

That one script shows the core ideas: a new value for a single-valued fact closes the old one instead of overwriting it, you can ask what was true on any date, the context block is ready to paste into a prompt, and erase is real, checked and remembered.

The same calls with `curl` are in [`examples/http_quickstart.sh`](../examples/http_quickstart.sh). The full HTTP reference is the OpenAPI schema at `http://localhost:8000/docs` (interactive) and `/openapi.json`.

### Using the SDK from your own project

The SDK's PyPI name is `agentmem-store` (the import name stays `agentmem`). It is packaged but **not uploaded to PyPI yet**, so until the first release install it from this repository:

```bash
pip install "agentmem-store @ git+https://github.com/hareeshkumarch/agentmem@main#subdirectory=sdk"
# or
uv add "agentmem-store @ git+https://github.com/hareeshkumarch/agentmem@main#subdirectory=sdk"
```

Once it is released, `pip install agentmem-store` is enough. **`pip install agentmem` installs an unrelated project** that also uses the import name `agentmem`, so the two cannot share an environment.

It needs only `httpx` and `pydantic`. Then:

```python
from agentmem import Memory

with Memory("http://localhost:8000", api_key="am_...", user="asha", agent="assistant") as mem:
    mem.remember_fact("Asha", "lives_in", entity="Hyderabad", cardinality="one")
    print(mem.context("Where does Asha live?", token_budget=400).text)
```

## 5. Look inside with the inspector

```bash
cd inspector
npm ci
npm run build
AGENTMEM_URL=http://localhost:8000 AGENTMEM_API_KEY=am_... \
AGENTMEM_INSPECTOR_PASSWORD='choose a long passphrase' \
AGENTMEM_INSPECTOR_SESSION_SECRET=$(openssl rand -hex 32) \
npx next start -p 3000
```

Open `http://localhost:3000`, sign in with the passphrase, and use the memory explorer (facts as of any date), Ask (runs a search or context exactly as an agent would), runs and steps (what an agent read at each step), fact detail with provenance, entity timelines and edits, the operation log, erase with preview, duplicate review, jobs and the admission policy. The API key stays on the inspector's server and never reaches the browser. The README's [Inspector](../README.md#inspector) section lists every security setting.

## 6. Run the tests

```bash
uv run python tools/check_rules.py           # no regex imports, no docstrings
uv run ruff format --check . && uv run ruff check .
uv run mypy server/src sdk/src mcp/src benchmark examples
uv run pytest -q
```

The tests make a throwaway database per run. They use `AGENTMEM_TEST_ADMIN_URL` if set (for example `postgresql://agentmem:agentmem@localhost:5432/postgres`), then a Postgres on `localhost:5432` with the `agentmem` role, and otherwise start `pgvector/pgvector:pg16` through Docker, so Docker alone is enough. The role needs to create databases and extensions.

Inspector checks: `cd inspector && npm run typecheck && npm run lint && npm test`. The browser tests are described in the README's [Inspector](../README.md#inspector) section.

## Configuration you are likely to change

Every setting is an `AGENTMEM_*` environment variable or a line in `.env`; the README has the [full table](../README.md#configuration) and `server/src/agentmem_server/config.py` is the source of truth. The ones most people touch:

| Setting | Why you would change it |
|---|---|
| `AGENTMEM_DATABASE_URL` | Point at your Postgres |
| `AGENTMEM_EMBEDDING_PROVIDER`, `_MODEL`, `_BASE_URL`, `_API_KEY` | Pick the embedding model ([models.md](models.md)). Decide before loading real data |
| `AGENTMEM_EXTRACTION_PROVIDER`, `_MODEL`, `_BASE_URL`, `_API_KEY` | Turn free text into facts ([models.md](models.md)) |
| `AGENTMEM_RETRIEVAL_TOKEN_COUNTER` | `utf8-bytes` to avoid the tiktoken download |
| `AGENTMEM_JOBS_WORKERS` | Background workers inside the API (`0` to run `agentmem-server worker` separately) |
| `AGENTMEM_RATE_LIMIT_REQUESTS_PER_MINUTE` | Per-project rate limit, shared across API processes |
| `AGENTMEM_CORS_ORIGINS` | Browser origins allowed to call the API directly, as a JSON list |
| `AGENTMEM_TELEMETRY_EXPORTER` | `otlp` to send OpenTelemetry traces |

`GET /v1/project` (or `Memory.project()` in the SDK) shows what the running server actually uses: embedding model, extraction model or `null`, and token counter.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `the fastembed provider needs the 'fastembed' extra`, or `No module named 'tiktoken'` | Run `uv sync --all-packages --all-extras` (a plain `uv sync` leaves them out) |
| `uv run agentmem-server ...` ignores a setting in `.env` | Run it from the directory that holds `.env`. A real environment variable with the same name wins over the file |
| API container exits with `Could not load model BAAI/bge-small-en-v1.5 from any source` | The embedding model could not be downloaded. Allow access to Hugging Face, or set `AGENTMEM_EMBEDDING_PROVIDER=hashing` (offline, words only) or an embedding API |
| Exits while fetching from `openaipublic.blob.core.windows.net` | tiktoken could not download its table. Set `AGENTMEM_RETRIEVAL_TOKEN_COUNTER=utf8-bytes` |
| `docker compose up` says port 5432 is already allocated | A local Postgres already uses it. Stop it, or change the left side of the postgres `ports` entry (for example `127.0.0.1:5433:5432`) |
| `migrate` fails with `permission denied to create extension` | Create the four extensions as a superuser first (see 2b) |
| `migrate` fails with `permission denied to create role` or `to grant role "agentmem_app"` | Give the migrating role `CREATEROLE`, or as a superuser run `CREATE ROLE agentmem_app NOLOGIN NOBYPASSRLS` and `GRANT agentmem_app TO <migrating role> WITH ADMIN OPTION` |
| `401 unauthorized` | Missing or revoked key. Send `Authorization: Bearer am_...` |
| `503 provider_not_configured` from `remember` | No extraction model. Use `remember_fact`, send `extract=false` to keep the text only, or configure one ([models.md](models.md)) |
| `422 predicate 'x' is not registered` | Pass `cardinality="one"` or `"many"` with the fact, or register the predicate once with `Memory.register_predicate` |
| `409 conflict: predicate 'x' is many-valued` (or single-valued) | The predicate was first used with the other cardinality. Use the same one, or change it with `PATCH /v1/predicates/{name}` |
| `409 erased_content` | That content was erased in this scope. Send `allow_erased=True` if you really mean to store it again |
| `429 rate_limited` | The project's rate limit; the SDK waits for `Retry-After` and retries |
| Search finds facts by words but not by meaning | You are on the `hashing` embedder, or the embedding model changed after the facts were stored ([models.md](models.md#changing-the-embedding-model-later)) |
| `vector_index` stuck at `building` or showing an error | Check the API log. Build it by hand with `agentmem-server index`; searches use exact scans until it is ready |
