# Deploying agentmem

agentmem is one stateless API process (any number of copies) in front of one Postgres. Everything that must be shared, including background jobs, rate limits and idempotency keys, lives in Postgres, so you can add API copies or job workers without extra infrastructure.

- [Pick a shape](#pick-a-shape)
- [A single server with Docker Compose](#a-single-server-with-docker-compose)
- [HTTPS in front of the API](#https-in-front-of-the-api)
- [Backups and restore](#backups-and-restore)
- [Upgrading](#upgrading)
- [Managed Postgres](#managed-postgres)
- [Container platforms](#container-platforms)
- [Scaling out](#scaling-out)
- [Deploying the inspector](#deploying-the-inspector)
- [Production checklist](#production-checklist)

## Pick a shape

| Shape | Good for | Notes |
|---|---|---|
| Your laptop, `docker compose up` | Personal memory, agent development | [getting-started.md](getting-started.md) |
| One VM with Docker Compose and the production override | A team, a side project, a demo that others use | This page, next section. Tested as written |
| The API container on a platform, plus managed Postgres | Hands-off operation | The container is the same; the database needs pgvector and a few rights |

## A single server with Docker Compose

On a Linux VM with Docker Engine and Compose v2.24 or later:

```bash
git clone --branch main https://github.com/hareeshkumarch/agentmem.git
cd agentmem
cp .env.example .env
```

Edit `.env`:

- set `POSTGRES_PASSWORD` to a long random value (`openssl rand -hex 24`) **before the first start**; it is applied when the database volume is created
- pick the embedding model now ([models.md](models.md)); changing it later leaves existing facts findable only by text and names
- add an extraction model and key if you want free text turned into facts

Start it with the production override, which publishes nothing but the API, and only on `127.0.0.1` so a reverse proxy can put HTTPS in front:

```bash
docker compose -f docker-compose.yml -f deploy/compose.prod.yml up -d --build
curl -s http://127.0.0.1:8000/health
docker compose -f docker-compose.yml -f deploy/compose.prod.yml exec api uv run --no-dev agentmem-server create-project my-app
```

[`deploy/compose.prod.yml`](../deploy/compose.prod.yml) changes four things compared with the development file:

- Postgres has no published port, so it is reachable only from the API container
- `POSTGRES_PASSWORD` is required; Compose refuses to start without it
- the API listens on `127.0.0.1:8000` only
- both containers restart on failure and on reboot, and the fastembed model is cached in a `models` volume so restarts do not download it again

To save typing, `export COMPOSE_FILE=docker-compose.yml:deploy/compose.prod.yml` and plain `docker compose ...` uses both files.

## HTTPS in front of the API

Any reverse proxy works. With [Caddy](https://caddyserver.com/) installed on the VM and a DNS name pointing at it, this `Caddyfile` gets a certificate and forwards to the API:

```
memory.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

Then clients use `https://memory.example.com` as the URL. Keep the API off the public interface; every request still needs an API key, but there is no reason to expose plain HTTP.

## Backups and restore

```bash
docker compose -f docker-compose.yml -f deploy/compose.prod.yml exec -T postgres pg_dump -U agentmem agentmem > agentmem-$(date +%F).sql
```

To restore into a fresh database, create the application role first (the dump grants rights to it but does not create roles), then load the dump:

```bash
docker compose -f docker-compose.yml -f deploy/compose.prod.yml up -d postgres
docker compose -f docker-compose.yml -f deploy/compose.prod.yml exec -T postgres psql -U agentmem -d agentmem \
  -c "CREATE ROLE agentmem_app NOLOGIN NOBYPASSRLS; GRANT agentmem_app TO agentmem WITH ADMIN OPTION;"
docker compose -f docker-compose.yml -f deploy/compose.prod.yml exec -T postgres psql -v ON_ERROR_STOP=1 -U agentmem -d agentmem < agentmem-2026-12-22.sql
docker compose -f docker-compose.yml -f deploy/compose.prod.yml up -d
```

The API's start-up migration then reports `nothing new`. Remember that erase covers the live database only: a backup taken before an erase still holds the erased data until it is rotated out, and every erase report says so.

## Upgrading

```bash
git pull
docker compose -f docker-compose.yml -f deploy/compose.prod.yml up -d --build
```

The container applies migrations on every start, under a Postgres advisory lock, so several copies starting together are safe. Outside Docker, run `uv run agentmem-server migrate` before starting the new version. Take a backup first; migrations only move forward.

## Managed Postgres

Any Postgres 16 that offers these will do (only Postgres 16 has been tested):

- the extensions `vector` (pgvector 0.6 or later; 0.7+ for half-precision indexes, 0.8+ for iterative index scans), `pg_trgm`, `btree_gist` and `btree_gin`, created by an administrator if the app role cannot
- a role for migrations that owns the database and either has `CREATEROLE` or has been granted an existing `agentmem_app` role (`NOLOGIN NOBYPASSRLS`) `WITH ADMIN OPTION` ([getting-started.md](getting-started.md#2b-run-with-a-local-postgres) shows both)
- **direct or session-mode connections.** The API sets the role and the current project on each pooled connection and shares snapshots between its own connections, which a transaction-mode pooler (PgBouncer in transaction mode and similar) breaks. Use the provider's direct connection string or its session-mode pooler

Set `AGENTMEM_DATABASE_URL` to that connection string and run `agentmem-server migrate` once (or let the container do it). Size the database's `max_connections` for every API copy's pools plus workers ([Scaling out](#scaling-out)).

## Container platforms

The repository's `Dockerfile` builds an image with the server, the local embedding model support, tiktoken, the Anthropic client and OpenTelemetry. Its command migrates and then serves on port 8000. On a platform that runs containers from a repository (Render, Railway, Fly.io, Google Cloud Run, AWS App Runner, Azure Container Apps and the like), the settings are the same everywhere:

| Setting | Value |
|---|---|
| Build | The `Dockerfile` at the repository root |
| Port | `8000` |
| Health check | `GET /health` |
| Environment | `AGENTMEM_DATABASE_URL`, the embedding and extraction settings from `.env.example`, and secrets as the platform's secret variables |
| Creating a project | A one-off command or shell: `uv run --no-dev agentmem-server create-project my-app` |

These platforms have not been tried with agentmem yet, so check two things on yours: that the container can download the embedding model on first start (or use an embedding API, or set `FASTEMBED_CACHE_PATH` to a persistent disk), and that the instance has enough memory to load the local model.

## Scaling out

- **More API copies.** Run as many as you like behind a load balancer; nothing is kept in process memory that must be shared. The embedding cache is per process.
- **Background jobs in their own processes.** Set `AGENTMEM_JOBS_WORKERS=0` on the API copies and run workers next to them:

  ```bash
  docker compose -f docker-compose.yml -f deploy/compose.prod.yml run -d --no-deps api uv run --no-dev agentmem-server worker --count 4
  ```

  Workers claim jobs with `SKIP LOCKED` leases, renew them while working, retry provider errors with backoff and move exhausted jobs to a dead-letter state you can retry from the inspector.
- **Database connections.** Each API copy and each `worker` process holds up to `AGENTMEM_POOL_MAX_SIZE` (10) plus `AGENTMEM_READER_POOL_MAX_SIZE` (8) connections; lower them on worker processes if connections are scarce. Set Postgres `max_connections` above the total.
- **Rate limits.** `AGENTMEM_RATE_LIMIT_REQUESTS_PER_MINUTE` and `AGENTMEM_RATE_LIMIT_BURST` are enforced per project in Postgres, so they hold across copies.
- **Size.** The design target is about 100,000 facts per project on one Postgres; see [benchmark/README.md](../benchmark/README.md) for measured latencies at 20k, 100k and 300k facts.

## Deploying the inspector

The inspector is a Next.js app that talks to the API from its own server with one project's key:

```bash
cd inspector
npm ci && npm run build
AGENTMEM_URL=https://memory.example.com AGENTMEM_API_KEY=am_... \
AGENTMEM_INSPECTOR_PASSWORD='a long passphrase' \
AGENTMEM_INSPECTOR_SESSION_SECRET=$(openssl rand -hex 32) \
AGENTMEM_INSPECTOR_TRUST_FORWARDED_FOR=true \
npx next start -p 3000
```

Put it behind the same reverse proxy on its own name, set `AGENTMEM_INSPECTOR_TRUST_FORWARDED_FOR=true` only when that proxy sets `X-Forwarded-For`, and keep it behind a VPN or single sign-on if anyone else could reach it: it has one shared passphrase, not user accounts. The README's [Inspector](../README.md#inspector) section lists all its settings.

## Production checklist

- [ ] Strong `POSTGRES_PASSWORD`, set before the first start; Postgres not published
- [ ] API behind HTTPS, listening on localhost or a private network only
- [ ] API keys kept server-side; the end user's `user` scope decided by your own sign-in
- [ ] One project per tenant that must never share a key
- [ ] Embedding model chosen before loading real data
- [ ] Rate limit set for anything public
- [ ] Nightly `pg_dump`, copied off the machine, and a restore tried once
- [ ] Traces or logs going somewhere you look (`AGENTMEM_TELEMETRY_EXPORTER=otlp`)
- [ ] Inspector, if deployed, behind a VPN or SSO
