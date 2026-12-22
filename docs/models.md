# Embedding and extraction models

agentmem uses two kinds of model, and both are optional:

- An **embedding model** turns facts, names and queries into vectors, so search can match by meaning. One is always configured; the choice is between a local model, an embedding API, or the offline `hashing` stand-in.
- An **extraction model** reads free text ("I moved to Hyderabad on 2 December") and proposes candidate facts. Code, not the model, then decides whether each one adds, replaces, backfills or conflicts with what memory holds. Without an extraction model you write facts directly with `remember_fact` and everything else still works.

`GET /v1/project` (`Memory.project()` in the SDK) shows what a running server uses.

## Embeddings

| `AGENTMEM_EMBEDDING_PROVIDER` | What it is | Use it when |
|---|---|---|
| `fastembed` (default) | A local ONNX model on the CPU, `BAAI/bge-small-en-v1.5` (384 dimensions) unless you set `AGENTMEM_EMBEDDING_MODEL`. Downloaded from Hugging Face the first time the server starts | You want meaning-based search with no API bill and no data leaving the machine |
| `openai_compatible` | Any server with an OpenAI-style `POST /embeddings` | You already pay for an embedding API, or run one yourself (Ollama, vLLM, LM Studio, a hosted provider) |
| `hashing` | Character n-grams hashed into 512 dimensions. No download, no network, deterministic | Tests, air-gapped machines, trying things out. It matches spelling, not meaning: "car" will not find "vehicle" |

Every latency figure in this repository was measured with `hashing`. A real model adds its own time per query on top.

### Local model (fastembed)

```bash
AGENTMEM_EMBEDDING_PROVIDER=fastembed
AGENTMEM_EMBEDDING_MODEL=BAAI/bge-small-en-v1.5
```

Any model in fastembed's list works. The download is cached in fastembed's cache folder; set `FASTEMBED_CACHE_PATH` to a persistent directory (a Docker volume in containers) so a restarted container does not download it again. Outside Docker the server needs the `fastembed` extra (`uv sync --all-packages --all-extras`); the Docker image includes it.

### An embedding API

OpenAI:

```bash
AGENTMEM_EMBEDDING_PROVIDER=openai_compatible
AGENTMEM_EMBEDDING_BASE_URL=https://api.openai.com/v1
AGENTMEM_EMBEDDING_MODEL=text-embedding-3-small
AGENTMEM_EMBEDDING_API_KEY=sk-...
# AGENTMEM_EMBEDDING_DIMENSIONS=512   # optional, for models that can return shorter vectors
```

Ollama on the same machine (from inside Docker, use `http://host.docker.internal:11434/v1` and, on Linux, add `extra_hosts: ["host.docker.internal:host-gateway"]` to the `api` service):

```bash
AGENTMEM_EMBEDDING_PROVIDER=openai_compatible
AGENTMEM_EMBEDDING_BASE_URL=http://localhost:11434/v1
AGENTMEM_EMBEDDING_MODEL=nomic-embed-text
```

The server sends `{"model": ..., "input": [...]}` (plus `dimensions` when set) and reads `data[].embedding`. Recently used embeddings are cached in memory per process (`AGENTMEM_EMBEDDING_CACHE_ENTRIES`, 4096 by default), so repeated names and queries are not sent twice.

Vector size limits come from pgvector's HNSW index: up to 4,000 dimensions with the default half-precision index (pgvector 0.7 or later), 2,000 with `AGENTMEM_RETRIEVAL_VECTOR_INDEX_PRECISION=full`.

### Changing the embedding model later

Pick the model before you load data you care about. Vectors are stored per model, so after a switch:

- new facts get vectors from the new model and are found as usual
- facts stored earlier have no vector for the new model, so the meaning-based channel cannot find them. The full-text and entity-name channels still can, and switching back brings their vectors back

`agentmem-server reembed` fills the gap. Run it with the new model configured, the same way you run the server:

```bash
agentmem-server reembed --check          # how many facts, entities and predicates have vectors for this model
agentmem-server reembed                  # add the missing vectors, project by project, then rebuild the index
agentmem-server reembed --project demo --batch 128 --drop-old
```

It works in batches and can be stopped and run again at any time: each batch only picks rows that still lack a vector for the current model, and an erased fact is never given one back. `--drop-old` removes vectors made by other models once the new ones are in, which frees space but makes switching back need another run. Facts written while it runs get vectors from the new model as usual.

If a provider starts returning vectors of a different length under the same model name, the server refuses them with `provider_error` rather than storing a mix. Give the new model its own name (for example set `AGENTMEM_EMBEDDING_DIMENSIONS`), then run `reembed`.

## Extraction

| `AGENTMEM_EXTRACTION_PROVIDER` | What it is |
|---|---|
| `none` (default in `.env.example`) | No extraction. `remember(text)` answers `503 provider_not_configured`; `remember(text, extract=False)` keeps the text as an episode without facts; `remember_fact` works |
| `anthropic` | Claude through the Anthropic API, with structured outputs |
| `openai_compatible` | Any server with an OpenAI-style `POST /chat/completions` that supports `response_format` of type `json_schema` |

### Anthropic

```bash
AGENTMEM_EXTRACTION_PROVIDER=anthropic
AGENTMEM_EXTRACTION_MODEL=claude-opus-5-5
AGENTMEM_EXTRACTION_API_KEY=sk-ant-...      # or leave unset and export ANTHROPIC_API_KEY
# AGENTMEM_EXTRACTION_EFFORT=low            # low, medium, high, xhigh or max, for models that take it
```

A cheaper, faster model is usually fine for extraction, because the hard decisions (conflicts, time, trust) are made by the resolver in code. Refusals fall back server-side unless `AGENTMEM_EXTRACTION_SERVER_FALLBACKS=false`.

### OpenAI-compatible

```bash
AGENTMEM_EXTRACTION_PROVIDER=openai_compatible
AGENTMEM_EXTRACTION_BASE_URL=https://api.openai.com/v1
AGENTMEM_EXTRACTION_MODEL=<a model that supports json_schema output>
AGENTMEM_EXTRACTION_API_KEY=sk-...
```

Local servers work the same way when they support JSON-schema output; check yours before relying on it.

### What the extractor is asked, and the knobs

For each episode the server sends the text, its time and the facts memory already holds that a search over the text finds related (up to `AGENTMEM_EXTRACTION_RELATED_FACT_LIMIT`, 20), and asks for candidate claims with evidence spans and confidence. Useful settings:

| Setting | Default | Effect |
|---|---|---|
| `AGENTMEM_EXTRACTION_MIN_CONFIDENCE` | `0.5` | Claims below it are skipped |
| `AGENTMEM_EXTRACTION_STORE_INFERRED` | `true` | `false` keeps only claims the text states outright |
| `AGENTMEM_EXTRACTION_NEW_PREDICATE_CARDINALITY` | `model` | Whether a predicate the model invents is single- or multi-valued: the model's guess, or always `one` / `many` |
| `AGENTMEM_EXTRACTION_TIMEOUT_SECONDS`, `_MAX_RETRIES` | `60`, `2` | Per call |

Each project can also set an admission policy (`PUT /v1/policy`, `Memory.set_policy(...)`, or the inspector's Policy screen): blocked or allowed predicates, a confidence floor, refusing inferred claims, refusing new predicates, and a cap on claims per episode.

Extraction runs inside the request. To keep an agent's reply fast, send it in the background with `remember_later` (`POST /v1/episodes/async`) and let the API's workers, or `agentmem-server worker` processes, do it.

## What has and has not been measured

- Extraction has been checked against a hand-labelled set (`benchmark/scenarios/extraction-golden.json`) through a scripted extractor. **No real model's extraction has been scored yet**, so quality depends on the model you pick.
- There is no public end-to-end score (LoCoMo or LongMemEval) yet. `benchmark/locomo.py` runs LoCoMo with your own Anthropic key against a local Postgres: download `locomo10.json` from the LoCoMo repository, then run `AGENTMEM_EXTRACTION_PROVIDER=anthropic ANTHROPIC_API_KEY=sk-ant-... uv run python -m benchmark.locomo --data locomo10.json --out results.json`. Expect a full run over the ten conversations to cost real money in model calls; start with `--conversations 1 --questions-per-conversation 20`.
- Recall and latency numbers in `benchmark/README.md` use the `hashing` embedder.
