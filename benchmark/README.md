# Benchmarks

Two harnesses, both run against a fresh Postgres database that they create and drop.

## Latency (`latency.py`)

```bash
uv run python benchmark/latency.py --facts 100000 --queries 200 --workers 4 --keep --out benchmark/results/latency-100k-before.json
uv run python benchmark/latency.py --reuse <database url printed in the result> --facts 100000 --queries 200 --out benchmark/results/latency-100k-after.json
```

`--reuse` skips seeding and only measures reads on a database kept by `--keep`, so before-and-after runs see identical data. `--reader-pool 0` runs the search channels one after another, and `--fuzzy-statements` turns whole-statement fuzzy matching back on.

It writes synthetic facts through the service layer from several threads (people, cities, companies and hobbies, with both single-valued and multi-valued predicates), runs `ANALYZE`, then times `search` and `context` for the same queries twice: once with the HNSW index and once with exact vector scans on the same data. The JSON records the environment and whether the vector query plan used the index.

### Results

Machine: 4 CPUs, 15.7 GiB RAM, x86_64, Postgres 16.16 with pgvector 0.6.0 on the same host, Python 3.13, `hashing` embedder (512 dimensions), 4 writer threads. Times are milliseconds measured in the client, including the database round trips.

| Run | Facts written | Rows in searched scope | Write p50 / p95 / p99 | Writes per second | Search p50 / p95 / p99 | Context p50 / p95 / p99 |
|---|---|---|---|---|---|---|
| `latency-10k-hnsw.json` | 10,000 | 2,686 | 30 / 61 / 72 | 120 | 59 / 75 / 85 | 63 / 78 / 85 |
| `latency-10k-exact.json` | 10,000 | 2,686 | 31 / 60 / 71 | 122 | 54 / 67 / 71 | 63 / 76 / 79 |
| `latency-100k.json` (HNSW) | 100,000 | 26,868 | 31 / 76 / 92 | 105 | 257 / 326 / 355 | 264 / 345 / 390 |
| same data, exact vectors | | | | | 317 / 378 / 402 | 322 / 384 / 418 |
| `latency-100k-before.json` (HNSW) | 100,000 | 26,868 | 24 / 61 / 73 | 132 | 213 / 268 / 286 | 226 / 280 / 319 |
| `latency-100k-after.json` (HNSW), same database | | | | | 60 / 84 / 125 | 62 / 73 / 76 |
| same data, exact vectors | | | | | 66 / 78 / 85 | 68 / 79 / 85 |
| `latency-100k-row-security.json` (HNSW), fresh seed with row-level security | 100,000 | 26,868 | 27 / 82 / 97 | 109 | 73 / 96 / 100 | 77 / 101 / 112 |
| same data, exact vectors | | | | | 105 / 120 / 125 | 103 / 121 / 128 |
| `latency-100k-name-index.json` (HNSW), same database after migrations 0013 and 0014 | | | | | 53 / 85 / 148 | 55 / 63 / 70 |
| same data, exact vectors | | | | | 72 / 85 / 96 | 74 / 89 / 95 |

### Search speed-up at 100k facts (Dec 20)

`latency-100k-before.json` was seeded fresh with the code at d53fce8, kept, and then measured again with each change on the same database. Search times, p50 / p95 in milliseconds:

| Fuzzy statements | Channels | Search | Result file |
|---|---|---|---|
| on | one after another | 216 / 270 | `latency-100k-variant-sequential-fuzzy.json` (the old behaviour) |
| off | one after another | 111 / 132 | `latency-100k-variant-sequential.json` |
| on | at the same time | 145 / 175 | `latency-100k-variant-parallel-fuzzy.json` |
| off | at the same time | 60 / 84 | `latency-100k-after.json` (the new default) |

Before the change, one search spent about 95 ms on whole-statement fuzzy matching, 47 ms on vectors, 43 ms on full-text and 41 ms finding entity names, measured channel by channel on this database. The build plan calls for vector, full-text and entity-name search; whole-statement fuzzy matching was an extra, so it is now off by default (`AGENTMEM_RETRIEVAL_FUZZY_STATEMENTS=true` turns it back on). Names are still matched fuzzily through the entity channel. The remaining channels now run at the same time: the search exports its REPEATABLE READ snapshot and each channel imports it on a connection from a separate reader pool (`AGENTMEM_READER_POOL_MAX_SIZE`, default 8; 0 runs them one after another).

What changed in the results, on the 200 benchmark queries scored against the facts that answer them: precision at 10 stayed at 0.566, and the top hit was relevant for 139 queries, down from 143. 74% of the top-10 results are the same as before. Parallel and one-after-another runs returned identical top-10 lists for all 200 queries.

What the numbers show:

- Writes stay near 31 ms at the median from 10k to 100k facts. The first 100k run did not: entity resolution scanned every alias and entity embedding, about 240 ms per write at 34k entities, and seeding slowed to about 35 writes per second. Resolution now uses the trigram index and an HNSW index on entity embeddings, and the rerun above seeded at 105 writes per second.
- At 10k facts the HNSW path is slightly slower than an exact scan, which is why the index is only used once the table has `AGENTMEM_RETRIEVAL_VECTOR_INDEX_MIN_ROWS` rows (20,000 by default). At 100k the index saves about 60 ms per search.
- Before Dec 20, search at 100k was dominated by lexical work, not vectors. Timing each channel on a 30k-fact database: fuzzy trigram matching about 54 ms, exact vector ranking about 30 ms, full-text about 18 ms, entity mention lookup about 15 ms. The fuzzy channel uses a word-similarity threshold of 0.2, which is too loose for the trigram index, so Postgres scans the scope. With `AGENTMEM_RETRIEVAL_FUZZY_THRESHOLD=0.4` the same query used the index and took about 6 ms. The default stays at 0.2 because the effect on recall has not been measured.
- The 10k runs were made before the entity index change; the 100k run includes it.

### Row-level security and entity-name lookup at 100k facts (Dec 20)

Turning on row-level security (migration 0012) made search about 13 ms slower at the median (60 to 73 ms) and exact vector scans about 40 ms slower. The policies called `current_setting` on every row they checked. Migration 0014 wraps those calls in subqueries, so Postgres evaluates them once per query.

Entity-name lookup used to compare the query with every alias in the visible scopes. Migration 0013 adds `entity_alias_trigrams`, one row per alias trigram, kept in step with `entity_aliases` by a trigger. A lookup now reads the postings for the query's trigrams, keeps aliases whose shared trigrams could reach the threshold, and checks only those with `word_similarity`. Because `word_similarity` is the share of an alias's trigrams found in one stretch of the query, an alias that shares fewer trigrams with the whole query cannot pass, so the answers are the same as the full scan.

```bash
uv run python -m benchmark.name_lookup <database url kept by latency.py --keep> --out benchmark/results/name-lookup-100k.json
```

`name-lookup-100k.json`, 200 benchmark queries on the same 100k database (43,415 aliases), with migration 0014 in place for both:

| Lookup | p50 | p95 | max |
|---|---|---|---|
| Full `word_similarity` scan (the old query) | 42 ms | 51 ms | 91 ms |
| Trigram postings with exact recheck | 9 ms | 14 ms | 17 ms |

Both returned the same entities for all 200 queries. With the per-row policies still in place, the full scan took 55 ms at the median. The synthetic names reuse 12 first and 10 last names, so common trigrams point at thousands of aliases; real names are usually more varied. Search p99 in `latency-100k-name-index.json` is 148 ms because of a few slow outliers that the p95 does not show.

## Drift evaluation (`drift.py`)

```bash
uv run python -m benchmark.drift_scenarios --per-kind 100 --seed 11 --out benchmark/scenarios/drift-700.jsonl
uv run python -m benchmark.drift --scenarios benchmark/scenarios/drift-700.jsonl --out benchmark/results/drift-700.json
```

Each scenario is a list of events (`remember`, `correct`, `retract`, and `mark`, which notes the time) followed by questions with expected answers. The runner replays every scenario into one project, so the subjects compete with each other in search, then answers each question with a search filtered to the question's predicate and keeps asserted facts about the named subject. Any JSON-lines file in this format can be replayed.

The baseline is a latest-write log: it keeps every write, answers single-valued questions with the most recently written value and multi-valued ones with every value ever written, and has no valid time, trust or retraction handling. It stands in for an append-only memory that ranks by recency.

### Results (`drift-700.json`, 700 scenarios, 1,100 questions)

| Question | agentmem | Latest-write baseline |
|---|---|---|
| Current value after moves | 100 / 100 | 100 / 100 |
| Value at a past date (`as_of`) | 200 / 200 | 0 / 200 |
| Current value when older news arrives late | 100 / 100 | 0 / 100 |
| Past value when older news arrives late | 100 / 100 | 100 / 100 |
| After a retraction | 100 / 100 | 0 / 100 |
| User statement against a later agent guess | 100 / 100 | 0 / 100 |
| Multi-valued after one retraction | 100 / 100 | 0 / 100 |
| After a correction | 100 / 100 | 100 / 100 |
| Current value after a later change | 100 / 100 | 100 / 100 |
| What memory held at an earlier moment (`known_at`) | 100 / 100 | 100 / 100 |
| Overall | 1,100 / 1,100 | 500 / 1,100 |

These scenarios test the temporal, trust and retraction rules on structured writes. They do not test extraction from free text or semantic recall with a real embedding model, and a perfect score here says nothing about either. The suite also runs in CI on a smaller set (`tests/test_drift_eval.py`).
