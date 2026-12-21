# How agentmem compares with other agent memory tools

Written 21 December 2026. Numbers marked **measured here** come from runs in this repository on one 4-CPU machine with Postgres 16 and pgvector 0.8.1 on the same host. Every other number is the named project's own published claim; it was not reproduced here.

## The short version

- **Search speed, same data, same database, same embedder:** agentmem answers a scoped search over 100,000 facts in **22.5 ms p50 / 29.1 ms p95**. Mem0 2.2.1's open-source pgvector store answers the same queries in **59.7 ms p50 / 64.8 ms p95**. Measured here.
- **Write speed:** Mem0 adds faster (414 writes/s vs 131) because with `infer=False` it only inserts a vector row. agentmem resolves every write against what it already knows (supersede, backfill, hold, retract, trust), versions it and logs it. With `infer=True`, Mem0 calls an LLM on every add to decide the same things.
- **Time and correctness:** agentmem is the only one of these that answers "what was true on date X" and "what did the agent know at step N" from stored valid time and recorded time, decided by code rather than by a model. Zep/Graphiti store valid time too, but an LLM decides when a fact is invalidated.
- **Where agentmem is behind:** no published end-to-end QA scores (LoCoMo, LongMemEval), no graph traversal or multi-hop retrieval, not measured with a real embedding model here, no hosted service, and a much smaller user base.

## What each tool is

| | agentmem | Mem0 (open source) | Zep / Graphiti | Letta | LangMem | Cognee |
|---|---|---|---|---|---|---|
| Storage | Postgres + pgvector | vector store (pgvector, Qdrant, ...) + optional graph | Neo4j or FalkorDB | Postgres or SQLite | LangGraph store | graph + vector stores |
| Who decides updates | deterministic resolver, rule logged | LLM chooses add / update / delete / noop | LLM detects contradictions, marks edges invalid | the agent edits its own memory blocks | LLM memory manager | LLM pipelines |
| Valid time (true in the world) | yes, on every fact | expiry date only | yes, on edges | no | no | no |
| Recorded time (when it was learned) | yes, queryable with `known_at` | no | yes, on edges | no | no | no |
| "As of date X" queries | yes | no | yes, with point-in-time filters | no | no | no |
| Retraction that restores the earlier value | yes, any order, property-tested | delete only | invalidation only | manual | manual | manual |
| Source trust ordering | yes | no | no | no | no | no |
| Verified erase with a report | yes | delete | delete | delete | delete | delete |
| Every read logged by run and step | yes | no | no | message history | no | no |
| Needs an LLM to store a fact | no (optional for extraction) | for conflict handling | yes | yes (agent loop) | yes | yes |
| Graph traversal / multi-hop | no | Mem0g variant | yes | no | no | yes |
| Hosted service | no | yes | yes | yes | no | yes |

"Manual" means the tool stores what the agent tells it; nothing restores an earlier value on its own.

## Speed

### Measured here, same workload

Both systems got the same 100,000 facts (8 writers, one user each, 12,500 people, seed 7), the same 200 queries, the same Postgres server, pgvector HNSW indexes, and agentmem's hashing embedder (512 dimensions) so the comparison measures the storage and search machinery rather than an embedding model. Searches are scoped to one user (about 12,500 of the facts).

| | agentmem | Mem0 2.2.1 |
|---|---|---|
| Search p50 / p95 | 22.5 / 29.1 ms | 59.7 / 64.8 ms |
| Search with exact vectors (no index) p50 / p95 | 35.7 / 39.0 ms | (its plans already scan, see below) |
| Context (search + token-budgeted packing) p50 / p95 | 25.9 / 33.2 ms | not offered |
| Channels per search | vector + full text + entity, fused | vector + keyword |
| Writes per second (seeding) | 131 with 4 writers, 105 with 8 | 414 with 8 |
| Write p50 / p95 | 28.3 / 51.6 ms (4 writers) | 18.7 / 25.8 ms |
| Work per write | resolve against history, version, log | insert one row |

Why Mem0's search is slower here: its pgvector store filters by `payload->>'user_id'`. After five runs psycopg prepares the query, and the generic plan Postgres picks is a sequential scan of all 100,000 rows with an exact sort (84 ms in `EXPLAIN ANALYZE`). When the HNSW index is used instead, the user filter is applied after the index scan and returned 8 rows instead of 10 in a spot check. agentmem keeps scope ids as a column, uses pgvector 0.8 iterative scans so a filtered search keeps scanning until it has enough rows, and reads light columns before loading the top facts.

Caveats: spaCy was not installed, so Mem0's lemmatized keyword search and entity boost ran in degraded form. Mem0 ran with `infer=False`, because `infer=True` needs an LLM key. Write numbers are not like-for-like: Mem0 inserts, agentmem resolves.

Reproduce: `uv run --with mem0ai==2.2.1 python -m benchmark.mem0_compare --facts 100000` and `uv run python -m benchmark.latency --facts 100000 --keep`, then `--reuse <url>` for the read numbers. Results: `benchmark/results/mem0-2.2.1-100k.json`, `benchmark/results/latency-100k-reads-for-mem0-comparison.json`, `benchmark/results/latency-100k-fresh-end-of-day-4-writers.json`.

### Published by the projects themselves

These are end-to-end numbers with LLM extraction and answering, measured by each project on its own setup; they are not comparable with the database-only numbers above.

- **Mem0 paper** ([arXiv 2504.19413](https://arxiv.org/abs/2504.19413), on LoCoMo): Mem0 search p50 0.148 s / p95 0.200 s and LLM-judge score 66.9; Mem0g 0.476 / 0.657 s and 68.4; Zep 0.513 / 0.778 s and 66.0; LangMem 17.99 / 59.82 s and 58.1; full context 72.9 with p95 17.1 s.
- **Mem0, 2026 update** (Mem0's own research page): LoCoMo 92.5, LongMemEval 94.4, BEAM 64.1 at 1M tokens and 48.6 at 10M. No latency given. It names temporal reasoning as the hardest category.
- **Zep paper** ([arXiv 2501.13956](https://arxiv.org/abs/2501.13956)): DMR 94.8% (gpt-4-turbo) and 98.2% (gpt-4o-mini); LongMemEval 71.2% at 2.58 s with gpt-4o against 28.9 s for full context. Zep later reported LoCoMo 75.1% with p95 search 0.632 s, and a later post 80.3% at 189 ms.
- **Letta** (its own blog): a filesystem-based agent reached 74.0% on LoCoMo with gpt-4o-mini.
- **Cognee** (its own 24-question HotPotQA test): Cognee 0.93, Graphiti 0.88, LightRAG 0.96, Mem0 0.72. No latency given.

## Correctness over time

agentmem's drift suite (`benchmark/drift.py`, 1,300 generated scenarios, 2,300 questions) checks moves, late news, as-of questions, retractions in any order, trust, multi-valued facts and corrections. agentmem answers 2,300 of 2,300; a store that keeps the latest write answers 1,100. This is a suite written for agentmem, so it shows that the time model works as designed, not how agentmem ranks on a public benchmark. None of the other tools publish a comparable test.

## Where agentmem is behind

1. **No public end-to-end scores.** LoCoMo and LongMemEval need an LLM for extraction and answering. Running them needs an API key and a budget, which is your call.
2. **No real embedding model measured here.** This machine cannot download model weights, so every number above uses the hashing embedder. A real model adds its own time per query and changes recall.
3. **Extraction quality is unmeasured.** The resolver is tested; how well the LLM turns conversation into claims is not.
4. **One hop only.** Since Dec 21, search follows the entity a top result points to ("Asha reports to Ravi", so Ravi's facts), which took one-hop questions from 1 to 186 of 200 in `benchmark/multihop.py`. Longer chains still need separate searches; Zep, Graphiti and Cognee walk a graph.
5. **Write throughput.** 131 resolved writes per second on 4 CPUs is enough for a team pilot, below a plain insert path.
6. **Postgres only, self-hosted only, Python SDK only.** The others offer hosted services, more stores and TypeScript clients.
7. **Small community.** No production users yet.

## What to do next, speed first

| # | Change | Status (Dec 21) |
|---|---|---|
| 1 | Cut database round trips per write | Done: 21 statements and 6 transaction commands per write became about 19 and 2. One writer alone: 14 to 17 ms per write became 7.5 to 8.3 ms. Four writers on 100k facts: 98.6 to 114.1 writes per second, p50 38.5 to 30.6 ms |
| 2 | Cache query embeddings by text and model | Done: an in-memory cache with a size limit (`AGENTMEM_EMBEDDING_CACHE_ENTRIES`). It saves little with the hashing embedder; the gain is with a real model, which could not be measured here |
| 3 | Cache search and context results | Not done, on purpose. `memory_version` is a cluster-wide transaction horizon that moves with every transaction, including the log entry each read writes, so it cannot key a cache. Results also depend on the clock: facts start and stop being current at their own times, and recency is part of the score. An exactly correct cache needs per-project change tracking and expiry at the next time boundary; a cache that can return stale memory would undo what agentmem is for |
| 4 | Measure with a real embedding model | Blocked here: this machine cannot reach Hugging Face, where fastembed downloads models. Needs that host allowed, or an embeddings API key |
| 5 | Skip channels that cannot match a query shape | Not started |
| 6 | Run LoCoMo and LongMemEval end to end | `benchmark/locomo.py` is ready and tested with a scripted model; the LoCoMo data downloads from GitHub. A real run needs a model API key and a budget. LongMemEval is hosted on Hugging Face, blocked here |
| 7 | Measure extraction quality on a labelled set | Not started |
| 8 | One-hop entity expansion in search | Done, see above |
| 9 | TypeScript SDK | Not started |
