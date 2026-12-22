# agentmem

A memory store for LLM agents where every fact knows when it was true, when the store learned it and where it came from, with deletes that are real and checked.

## What it does

- **Two clocks on every fact.** Valid time (when it was true in the world) and recorded time (when the store believed it). Updates close old facts instead of overwriting them, so "where did they live on 1 November?" and "what did the agent believe at step 12?" both have correct answers.
- **The model proposes, code decides.** An LLM extracts candidate claims; a deterministic resolver decides whether each one adds, supersedes, backfills, holds as contested, closes, corrects or changes nothing, and logs the rule it used.
- **Mistakes can be taken back, in any order.** A value from a less trusted source never takes over from a more trusted value that started earlier, whichever arrives first; it is kept as contested, and takes over if the trusted value is retracted. Retracting a value that replaced another reopens the earlier value up to the next one, and retracting a statement that something stopped being true reopens what it ended. Property tests check that single- and multi-valued values, endings, trust levels and a retraction give the same history as a simple reference timeline, whatever order the claims arrive in.
- **One current value, enforced by Postgres.** For single-valued predicates an exclusion constraint makes two overlapping current values impossible, even with a bug in Python.
- **Deletes are real and checked.** Erase blocks writes to the project while it runs, refuses to touch facts the caller cannot see, and matches text erases on whole words ("Sam" does not take "Samsung" with it). It removes the fact, every version of it, its embedding, its source text (or redacts the exact span when the source supports other facts), facts derived only from it and orphaned entities, then probes the database and writes a report.
- **Every read is logged** with its run and step, which powers "what did the agent know at step N".
- **Slow ingestion can run in the background.** `POST /v1/episodes/async` answers 202 with a job right away. Workers (in the API process, or `agentmem-server worker`) claim jobs with `SKIP LOCKED` leases, call the model with no transaction open, retry transient provider errors with backoff, send exhausted jobs to a dead-letter state, and honour cancellation up to the moment writes are applied. A job that committed before its worker died is never applied twice.
- **Agents can tell when memory changed.** Every search and context response carries a `memory_version`. `GET /v1/changes?since=<version>` lists the operations after it, page by page, scoped to what the caller can see. The cursor only moves past transactions that have finished, so a slow writer is delivered late rather than skipped (at least once; a change can appear in two adjacent windows).
- **Each project decides what gets remembered.** A versioned admission policy (`PUT /v1/policy`) can block or allow predicates, set a confidence floor, refuse inferred claims, stop extraction from inventing new predicates and cap claims per episode. Every version is kept, changes are logged, and each ingest records which version it ran under.
- **Agents can share what they learned.** `POST /v1/facts/{id}/publish` copies a current fact from an agent's scope to the user or project scope above it, through the same resolver, and logs where it came from. `X-Agentmem-Parent-Run` links sub-agent runs to the run that started them.
- **People and things can be tidied by hand.** `PATCH /v1/entities/{id}` renames an entity or changes its type and keeps the old name as an alias, `POST /v1/entities/{id}/aliases` and `DELETE /v1/entities/{id}/aliases/{alias}` add and remove other names (a name that already belongs to another entity is refused, so two people are never silently joined), and `POST /v1/entity-candidates/keep-apart` clears a look-alike pair from review. `GET /v1/entities/{id}/profile` shows what memory holds about one entity and where it is mentioned, at any `as_of` or `known_at`, following merges. Renames, alias changes and merges are made from the scope that owns the entity, so one user cannot rename or merge something other users share, or move their facts onto a private entity. Every edit is logged as an operation.
- **Retries are safe.** Write endpoints accept an `Idempotency-Key` header. The response is stored in the same transaction as the write, so a retry with the same key and body returns the first result (marked `Idempotent-Replayed: true`) without applying anything again, even when the retries arrive at the same moment. The SDK sends a fresh key per call and retries lost responses and 502/504 a bounded number of times.

## Layout

| Path | Contents |
|---|---|
| `server/` | FastAPI service, Postgres schema, resolver, retrieval, erase and inspection services |
| `sdk/` | Typed Python client (`Memory`, `AsyncMemory`) with a run context that tags every call with run and step |
| `mcp/` | MCP server with twelve tools for any MCP client |
| `inspector/` | Next.js memory inspector: facts over time, runs and steps, provenance, operation log, erase, duplicate review, jobs and policy |
| `tests/` | Unit, integration, property (Hypothesis), API, SDK and MCP tests against real Postgres |
| `tools/check_rules.py` | AST check that no Python file imports `re` or contains a docstring |
| `benchmark/` | Latency harness, drift evaluation and a like-for-like Mem0 run, with recorded results ([benchmark/README.md](benchmark/README.md)) |
| `examples/` | Runnable examples, tested by `tests/test_examples.py` ([examples/README.md](examples/README.md)) |
| `deploy/compose.prod.yml` | Production override for Docker Compose ([docs/deploy.md](docs/deploy.md)) |
| `docs/` | Getting started, agents and personal use, models, deployment |
| `docs/comparison.md` | How agentmem compares with Mem0, Zep/Graphiti, Letta, LangMem and Cognee, and what to do next ([docs/comparison.md](docs/comparison.md)) |
| `tools/inspector_smoke.py` | Seeds a project through the SDK and calls every inspector action and page through the inspector's proxy |

## Get started

| Guide | What it covers |
|---|---|
| [docs/getting-started.md](docs/getting-started.md) | Prerequisites, cloning, running with Docker Compose or a local Postgres, API keys, first memories, the inspector, tests, troubleshooting |
| [docs/using-with-agents.md](docs/using-with-agents.md) | Wiring memory into an agent loop, scopes, writing and reading, corrections and erase, runs and steps, memory as tools, MCP clients, multi-agent setups, personal-use and agent-development recipes, security |
| [docs/models.md](docs/models.md) | Choosing embedding and extraction models (local, OpenAI-compatible, Anthropic, offline) and what has and has not been measured |
| [docs/deploy.md](docs/deploy.md) | A production Docker Compose setup, HTTPS, backups and restore, upgrades, managed Postgres, container platforms, scaling |
| [examples/](examples/README.md) | Runnable scripts: a quick tour, an agent loop, a personal memory CLI and a `curl` walk-through, all tested in CI |

## Quick start

No model API key is needed for this.

```bash
git clone --branch main https://github.com/hareeshkumarch/agentmem.git
cd agentmem
cp .env.example .env
docker compose up -d --build
docker compose exec api uv run agentmem-server create-project demo   # prints an API key once

export AGENTMEM_API_KEY=am_...
uv sync
uv run python examples/quickstart.py
```

The SDK is packaged for PyPI as `agentmem-store` (import name `agentmem`) but has not been uploaded yet, so `pip install agentmem-store` will work only after the first release. Until then install it with `pip install "agentmem-store @ git+https://github.com/hareeshkumarch/agentmem@main#subdirectory=sdk"`. `pip install agentmem` installs an unrelated project that uses the same import name. The server and the MCP server are packaged as `agentmem-store-server` and `agentmem-store-mcp`; [docs/releasing.md](docs/releasing.md) covers publishing.

```python
from datetime import UTC, datetime

from agentmem import Memory

mem = Memory("http://localhost:8000", api_key=KEY, user="hareesh", agent="support-bot")

with mem.run("run-1") as run:
    run.remember("I moved from Pune to Hyderabad on 2 December")  # step 1: needs an extraction model
    print(run.context("Where does the user live?", token_budget=800).text)  # step 2: logged read

mem.search("where does the user live", as_of=datetime(2026, 11, 1, tzinfo=UTC))  # past answer
mem.forget(entity="12 Baker Street", reason="user asked")  # erase with report
```

Facts can also be written directly, skipping extraction:

```python
mem.remember_fact("Hareesh", "lives_in", entity="Hyderabad", cardinality="one", valid_from=...)
```

### MCP

```json
{
  "mcpServers": {
    "agentmem": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/agentmem", "agentmem-mcp"],
      "env": {"AGENTMEM_URL": "http://localhost:8000", "AGENTMEM_API_KEY": "am_...", "AGENTMEM_USER": "you"}
    }
  }
}
```

Tools: `memory_search`, `memory_context` (a token-budgeted block), `memory_remember`, `memory_remember_fact` (one structured fact, no extraction), `memory_remember_later` and `memory_job` (background saves), `memory_correct`, `memory_retract`, `memory_publish` (share with the user or project scope), `memory_changes` (change feed with a cursor), `memory_forget` and `memory_history`. Each MCP session becomes a run, and each tool call a step, so MCP reads show up in the inspector.

### Inspector

```bash
cd inspector && npm ci && npm run build
AGENTMEM_URL=http://localhost:8000 AGENTMEM_API_KEY=$KEY \
AGENTMEM_INSPECTOR_PASSWORD='choose a long passphrase' \
AGENTMEM_INSPECTOR_SESSION_SECRET=$(openssl rand -hex 32) \
npx next start -p 3000
```

The inspector refuses to serve anything but its sign-in page until `AGENTMEM_INSPECTOR_PASSWORD` and a session secret of at least 32 characters are set. Signing in sets an HttpOnly, SameSite=Strict cookie signed with HMAC-SHA-256 that lasts `AGENTMEM_INSPECTOR_SESSION_HOURS` (12 by default). Every page and every proxied API call checks it, changes from another origin are refused, and after `AGENTMEM_INSPECTOR_MAX_FAILURES` wrong passwords (5) sign-in is locked for `AGENTMEM_INSPECTOR_LOCKOUT_MINUTES` (15). Behind a reverse proxy that sets `X-Forwarded-For`, set `AGENTMEM_INSPECTOR_TRUST_FORWARDED_FOR=true` so the lockout is counted per client instead of for everyone.

Screens: memory explorer (facts as of any time, with a compare date, a disputed-only filter and paging past the first 500 facts), Ask (runs `search` or `context` exactly as an agent would and shows each hit's score and the channels that found it, or the context block and its token count), runs and a step slider, fact detail with provenance and a valid-time against recorded-time chart, entity timeline with rename, other names and the facts that mention it, operation log, erase with preview and typed confirmation, duplicate review with merge, undo and keep apart, jobs with cancel and retry, and a versioned admission policy. Every action goes through `/api/am/v1/...`, a server-side proxy that adds the API key, so the key never reaches the browser.

End-to-end tests walk the three demo flows from the plan (why did it say I live in Pune, what did the agent know on 1 November, forget my address) plus the Ask screen in a real browser. CI runs them on every push and keeps full-page screenshots as the `inspector-e2e` artifact. Locally, after `npx playwright install chromium`:

```bash
AGENTMEM_DATABASE_URL=... AGENTMEM_EMBEDDING_PROVIDER=hashing \
AGENTMEM_INSPECTOR_PASSWORD='...' AGENTMEM_INSPECTOR_SESSION_SECRET=$(openssl rand -hex 32) tools/e2e_stack.sh
cd inspector && E2E_PASSWORD='...' npm run test:e2e
```

With the API and inspector running, `uv run python tools/inspector_smoke.py --api http://localhost:8000 --key $KEY --ui http://localhost:3000 --password '...'` signs in, checks every call and page against the live service, and signs out.

### API errors

Every error has the same shape, with an HTTP status that matches it:

```json
{"error": {"code": "validation_failed",
           "message": "query.limit: Input should be a valid integer, unable to parse string as an integer",
           "details": [{"location": ["query", "limit"],
                        "message": "Input should be a valid integer, unable to parse string as an integer",
                        "type": "int_parsing"}]}}
```

`details` appears only for request validation, and `retryable` only on `provider_error`, where it says whether the same request can succeed later (a timeout or an overloaded model) or not (a refused or malformed answer); the SDK retries only the first kind. Codes include `unauthorized`, `not_found`, `conflict`, `erased_content`, `cancelled`, `validation_failed`, `policy_rejected`, `rate_limited` (with `Retry-After`), `provider_not_configured`, `provider_error` and `internal_error`; unexpected errors are logged on the server and never echo internals. The OpenAPI schema at `/openapi.json` lists the error responses for every route.

API keys can be revoked with `agentmem-server revoke-key`, which reads the key from standard input so it stays out of shell history.

## Configuration

Everything is set through `AGENTMEM_*` environment variables or a `.env` file in the directory the server starts in; real environment variables win (see `server/src/agentmem_server/config.py`). [docs/getting-started.md](docs/getting-started.md#configuration-you-are-likely-to-change) lists the ones most people change and [docs/models.md](docs/models.md) covers model settings.

| Setting | Default | Notes |
|---|---|---|
| `AGENTMEM_EMBEDDING_PROVIDER` | `fastembed` | `fastembed` (local model), `openai_compatible`, or `hashing` (lexical character n-grams, offline; used by the tests) |
| `AGENTMEM_EMBEDDING_CACHE_ENTRIES` | `4096` | Recently used embeddings kept in memory per process, keyed by exact text, so repeated queries, names and predicates skip the model; `0` turns the cache off |
| `AGENTMEM_EXTRACTION_PROVIDER` | `none` | `anthropic` or `openai_compatible`; with `none`, episodes are stored but `extract=true` returns 503 |
| `AGENTMEM_EXTRACTION_MODEL` | `claude-opus-5-5` | Anthropic requests use structured outputs and server-side refusal fallbacks (`AGENTMEM_EXTRACTION_SERVER_FALLBACKS=false` turns them off) |
| `AGENTMEM_RETRIEVAL_TOKEN_COUNTER` | `tiktoken:o200k_base` | or `utf8-bytes`, a strict upper bound that needs no download |
| `AGENTMEM_RESOLUTION_TRUST_LEVELS` | manual 4, user 3, tool/document 2, agent 1 | Trust decides conflicts, not recency |
| `AGENTMEM_RETRIEVAL_VECTOR_INDEX` | `hnsw` | Builds an HNSW index per embedding model in the background at startup (or run `agentmem-server index`); `/health` reports its state. On pgvector 0.8 or later a search walks the index until enough facts pass its filters (`AGENTMEM_RETRIEVAL_HNSW_ITERATIVE_SCAN`, `relaxed_order` by default, `off` to disable); older versions over-fetch in rounds. Either way it falls back to an exact scan when filters leave too few results. Indexes are half precision (`AGENTMEM_RETRIEVAL_VECTOR_INDEX_PRECISION=half`, pgvector 0.7 or later), which halves their size and allows up to 4,000 dimensions; `full` keeps full precision. `none` keeps exact scans only |
| `AGENTMEM_JOBS_WORKERS` | `1` | Job workers inside the API process; `0` leaves jobs to `agentmem-server worker` processes. `AGENTMEM_JOBS_MAX_ATTEMPTS`, `..._BACKOFF_SECONDS` and `..._LEASE_SECONDS` tune retries. A running job renews its lease every `..._HEARTBEAT_SECONDS` (60), so a long extraction is not handed to a second worker; a worker whose lease was taken stops before writing |
| `AGENTMEM_DATABASE_ROLE` | `agentmem_app` | Role the API's connections switch to so row-level security applies; empty keeps the connecting user |
| `AGENTMEM_READER_POOL_MAX_SIZE` | `8` | Extra read connections used to run a search's vector, full-text and entity channels at the same time on one shared snapshot; `0` runs them one after another |
| `AGENTMEM_RETRIEVAL_LINK_SEED_FACTS` | `5` | Search follows the entity that each of the top results points to (Asha reports to Ravi, so Ravi's facts) and adds those facts with `AGENTMEM_RETRIEVAL_LINK_DAMPING` (0.7) of the pointing result's strength; `0` turns it off |
| `AGENTMEM_RETRIEVAL_FUZZY_STATEMENTS` | `false` | Adds whole-statement trigram matching as a fourth search channel. It helps with typos outside names but cost about 90 ms per search at 100k facts |
| `AGENTMEM_TELEMETRY_EXPORTER` | `none` | `otlp` sends OpenTelemetry traces to the endpoint in the standard `OTEL_EXPORTER_OTLP_*` variables, `console` prints them. Needs the `otel` extra (included in the Docker image). See Tracing below |
| `AGENTMEM_RATE_LIMIT_REQUESTS_PER_MINUTE` | `0` (off) | Per-project token bucket kept in Postgres, so it holds across API processes; `AGENTMEM_RATE_LIMIT_BURST` (default 60) sets the bucket size. Refused requests get 429 with `Retry-After`, which the SDK waits for (capped by `RetryPolicy.max_wait_seconds`) |
| `AGENTMEM_IDEMPOTENCY_RETENTION_HOURS` | `24` | How long a stored response answers retries; `POST /v1/maintenance/expire` purges older keys |
| `AGENTMEM_MAX_REQUEST_BYTES` | `16777216` (16 MiB) | Larger request bodies get 413. Text fields refuse NUL characters, numbers must be finite, scalar values are capped at 4,000 characters and blank user, agent or session names are refused, all with 422 |

## Project isolation in Postgres

Every table that holds project data has row-level security turned on and forced. A policy lets a row through only when its `project_id` matches the project the connection is working for, which the server sets on every connection it takes from the pool. The API's pool switches to the `agentmem_app` role (`AGENTMEM_DATABASE_ROLE`), which is not a superuser and cannot bypass row security, so even a query that forgets its project filter sees only the current project. The policies read the current project through a subquery, so Postgres works it out once per query instead of once per row. New rows take the current project by default, and composite foreign keys stop a row in one project from pointing at another project's scope, entity, fact or episode.

A few tasks have to look across projects and say so explicitly: finding the project for an API key, claiming the next background job, and building vector indexes. Tests check that every table with a `project_id` column is protected, so a new table without a policy fails CI.

Migration 0012 creates the `agentmem_app` role, so the user that runs `agentmem-server migrate` needs permission to create roles. Migrations and index builds connect as that user, not through the pool.

## Tracing

With `AGENTMEM_TELEMETRY_EXPORTER=otlp` (or `console`), `agentmem-server serve` and `agentmem-server worker` emit OpenTelemetry traces:

- one server span per HTTP request (the health check is left out), from the FastAPI instrumentation
- `agentmem.search` and `agentmem.context`, with a child `agentmem.search.channel` span per channel, also when channels run on reader threads
- `agentmem.remember`, `remember_many`, `correct`, `retract`, `publish`, `ingest`, `erase` and `agentmem.job`
- `agentmem.embed` and `agentmem.extract` around every embedding and extraction call
- one span per SQL statement from the psycopg instrumentation (`AGENTMEM_TELEMETRY_DATABASE_SPANS=false` turns these off)

Spans carry counts, ids, model names and SQL text with placeholders. They never carry query text, fact values, SQL parameters or the API key, and a test checks this. The request URL, including any query string such as a scope name, does go to the trace backend, and an erase does not reach data already exported there.

## Development

```bash
uv sync
uv run python tools/check_rules.py
uv run ruff format --check . && uv run ruff check .
uv run mypy server/src sdk/src mcp/src benchmark examples
uv run pytest -q
```

Tests create a throwaway database per run. They use `AGENTMEM_TEST_ADMIN_URL` when it is set, then a Postgres on `localhost:5432` with the `agentmem` role if one answers, and otherwise start `pgvector/pgvector:pg16` in Docker through testcontainers, so Docker alone is enough. The role needs to create databases and the `vector`, `btree_gist`, `btree_gin` and `pg_trgm` extensions. CI runs the suite both against a Postgres service and with Docker only.

## Honest limits

- Erase covers the live database. Backups, replicas, provider logs and copies the calling app made are outside it; every erase report says so.
- Sizing target is one Postgres with about 100,000 facts per project. Fresh runs on Dec 22 on a 4-CPU machine with the stand-in hashing embedder: at 100k facts, writes about 33 ms at the median and 64 ms at p95 with 4 writers, and searches about 39 / 49 ms; at 300k facts, writes 29 / 72 ms and searches 62 / 76 ms. Search grows with the data (see benchmark/README.md). Writes run synchronously inside the request.
- Extraction has only been tested with hand-written labels (benchmark/README.md, extraction golden set); no real model run has been scored yet. Two people with the same name are kept apart only when the extractor says so: it marks a namesake of someone memory holds as new, and gives two new people with one name in a single episode different local refs. Without those marks, one name is one person. A fact stated without a start date counts as true from when it was first mentioned, unless it had already ended by then ("I moved from Pune"), in which case its start stays unknown.
- Two writers that introduce near-identical new names at the same moment (say "Jon Smith" and "John Smith") can each create an entity, because each name takes its own lock. Later writes see both and flag them for review.
- The change feed waits for the oldest running transaction in the whole Postgres cluster, so a long transaction anywhere on the server delays it.
- Only successful responses are stored for idempotency, so a retry after an error runs again. A retry that arrives while the first request with the same key is still running waits for it inside one server process; across several server processes each runs once before one of them wins, so an extracting ingest can call the model twice. Erase stores its response with the verification step, after the deletion has committed.
- The inspector has one shared password per deployment, not user accounts, and it acts with one project's API key. Sessions end when they expire or when the session secret changes; one session cannot be revoked on its own. The sign-in lockout is kept in memory, so it resets on restart and is per process.
- Finding entities named in a search query reads an inverted list of alias trigrams, keeps aliases that share enough trigrams with the query to possibly pass the word-similarity threshold, and checks those with the exact `word_similarity` test (`strict_word_similarity` for aliases of one to three characters, so "Al" is not found inside "always"), so the answers match a full scan with the same tests (9 ms at the median at 100k facts and 43k aliases, against 42 ms for the scan). Its cost still grows with how many aliases share common trigrams with the query, so many near-identical names make it slower. Entity resolution on writes uses the trigram and HNSW indexes.
- A search can hold three database connections at once (four with fuzzy statements on): its own plus readers from the reader pool, which is shared and capped. Size Postgres `max_connections` for the API pool plus the reader pool.
- Periods stored before Dec 20 by a backfill have no end reason, so retracting the value that followed one of them does not reopen it.
- Vectors are stored per embedding model. After switching models, earlier facts are found only by text and names until `agentmem-server reembed` has given them vectors from the new model ([docs/models.md](docs/models.md#changing-the-embedding-model-later)). Search does not warn while that is pending.
- The `hashing` embedder is lexical only. Use `fastembed` or an embedding API for semantic recall. Every published latency here uses the hashing embedder; a real model adds its own time per query that has not been measured yet.
- Search follows one link from its top results (Asha reports to Ravi, so Ravi's facts). Longer chains need more searches. With links on, a direct answer that used to be first is second about one time in eight in `benchmark/multihop.py`.
- There is no read cache. `memory_version` cannot key one, and results depend on the clock (facts start and stop being current at their own times), so a cache would need per-project change tracking to stay correct.
- No public end-to-end score yet (LoCoMo, LongMemEval). `benchmark/locomo.py` runs LoCoMo once a model API key is set.
- Fact search uses iterative index scans on pgvector 0.8. Entity resolution's embedding lookup still over-fetches in rounds with a distance cut-off, because an iterative scan with a distance cut-off can walk far past the useful matches. On 0.8.1 at 64k entities it took 2.3 ms at the median and 17 ms at p95 for names already stored, and 2.3 / 2.7 ms for new names.

## License

MIT. See [LICENSE](LICENSE).
