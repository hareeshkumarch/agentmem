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

### Strict review changes at 20k facts (Dec 22)

The review on Dec 22 changed how search splits query words (now in Postgres, the same way stored statements are split), added a pass that keeps facts holding every rare query word, required whole-word matches for one- to three-letter names, and counted context lines once instead of re-rendering the block for every candidate. To check the cost, 20,000 facts were seeded once with the code before the review (`--keep`), then read three times with the old code and three times with the new code on that same database, alternating. Milliseconds, p50 / p95:

| Code | Search (three runs) | Context (three runs) | Search with exact vectors (p50) |
|---|---|---|---|
| before | 32.1 / 40.8, 32.5 / 42.9, 31.7 / 42.2 | 35.5 / 42.4, 34.9 / 41.4, 34.1 / 40.9 | 39.9, 39.3, 37.7 |
| after | 32.4 / 42.4, 33.5 / 41.5, 32.4 / 39.3 | 34.2 / 40.4, 36.5 / 43.0, 34.2 / 40.7 | 38.7, 39.2, 38.2 |

The difference is inside the run-to-run spread. `recall.py` on the same database scored identically before and after (precision at 10 0.630, top hit relevant 0.916, mean reciprocal rank 0.957 over 142 answerable questions), so the changes did not move answer quality on this synthetic data either. The synthetic questions contain no dotted words, other scripts or short names, which is where the changes matter; those cases are covered by `tests/test_strict_search.py` instead.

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

### Second latency pass at 100k facts (Dec 20)

Both databases were seeded fresh with 100,000 facts by 4 writers, one with the code on main at 423b19d (`latency-100k-pass2-before.json`) and one with this pass (`latency-100k-pass2-after.json`). The before seed shared the machine with profiling runs, so its write numbers may be a little high. `latency.py` now runs `VACUUM ANALYZE` instead of `ANALYZE` before timing reads, so reads are measured in the state autovacuum leaves a table in; the `-vacuumed` files are both databases measured again that way. Times in milliseconds, p50 / p95 / p99:

| | Before | After |
|---|---|---|
| Write | 31 / 78 / 93 | 29 / 50 / 62 |
| Writes per second (4 writers) | 103 | 129 |
| Search, right after seeding | 51 / 59 / 62 | 29 / 42 / 53 |
| Context, right after seeding | 54 / 63 / 70 | 33 / 43 / 54 |
| Search after `VACUUM ANALYZE` | 55 / 105 / 159 | 29 / 44 / 57 |
| Context after `VACUUM ANALYZE` | 57 / 67 / 80 | 28 / 41 / 47 |
| Search with exact vector scans | 69 / 82 / 90 | 49 / 60 / 62 |

Runs on this machine vary by a few milliseconds between repeats; the before database measured 49 to 55 ms at the search median across three runs.

What changed:

- Text ranking uses `ts_rank` on a stored `tsvector` (migration 0015) instead of `ts_rank_cd` on `to_tsvector(statement)` computed per row. The text step went from about 30 ms to about 11 ms. On the recall set below both rankings returned identical scores. Adding the stored column rewrites the facts table, which locks it while the migration runs.
- Embeddings are stored inline (migration 0016, `STORAGE MAIN`). A 512-dimension vector is just over the size where Postgres moves values out of the row, and reading them back from the TOAST table made exact scans slow. Rows written before this migration keep their old storage until `VACUUM FULL fact_embeddings, entity_embeddings, predicate_embeddings` rewrites them.
- Each pooled connection remembers which project it was last set to, so most checkouts skip two round trips. Context fetches sources and earlier values for all its facts in one query each instead of one query per fact.
- Resolving a new entity name used to join every entity in the project; it now starts from the candidate ids and reads alias trigram postings for the similarity check, with an exact `similarity()` recheck. At 100k facts this went from about 31 ms to about 10 ms, which is where most of the write p95 drop comes from.
- Search applies the resolver's rule that numbers in a name must appear in the query (`AGENTMEM_RESOLUTION_ENTITY_NUMBERS_MUST_MATCH`), so "Lena Byrne 10319" no longer pulls in facts about "Lena Byrne 1319".

On the fresh after database the vector step is now the slowest channel (about 16 ms, often two HNSW rounds), followed by text (14 ms) and entity lookup (13 ms). The next section replaces the rounds with one iterative index scan on pgvector 0.8.

### pgvector 0.8 and iterative index scans at 100k facts (Dec 20)

One database seeded with 100,000 facts (103,759 rows, 12,984 in the searched scope), measured first on pgvector 0.6.0, then upgraded in place to 0.8.1 with `ALTER EXTENSION vector UPDATE`. Same machine as above. The vector step alone was timed over 200 query vectors; search and context were timed with `latency.py --reuse`.

| | pgvector 0.6.0, over-fetch rounds | 0.8.1, over-fetch rounds | 0.8.1, iterative scan |
|---|---|---|---|
| Vector step p50 / p95 (ms) | 25 / 49 | 85 / 104 | 15 / 25 |
| Index rounds per search | 2.4 | 2.5 | 1 |
| Search p50 / p95 (ms) | 35 / 57 | 42 / 139 | 28 / 76 (24 / 32 in a repeat) |
| Context p50 / p95 (ms) | 41 / 99 | 42 / 136 | 30 / 42 |

Files: `latency-100k-pgvector-0.6.0-rounds.json`, `latency-100k-pgvector-0.8.1-rounds.json`, `latency-100k-pgvector-0.8.1-iterative.json`, `recall-100k-pgvector-0.8.1-iterative.json`.

- On 0.8.1 the planner prices an HNSW scan by its search window, so once the over-fetch reaches about 800 rows it chooses an exact scan and sort instead. The old code therefore got slower after the upgrade, and CI already runs 0.8.
- When the extension is 0.8 or later, the vector channel now runs one query that joins the facts filter into the index scan, with `hnsw.iterative_scan = relaxed_order`, so the index keeps walking until 50 rows pass the filter. A short result (too few matching facts, or `AGENTMEM_RETRIEVAL_HNSW_MAX_SCAN_TUPLES` reached) falls back to the exact scan. On older versions the over-fetch rounds are unchanged.
- The search window for iterative scans (`AGENTMEM_RETRIEVAL_HNSW_ITERATIVE_EF_SEARCH`, 800) was chosen by measurement. Counting the share of the vector step's 50 results that lie within the exact top 50's distance: 0.86 at 100, 0.88 at 400, 0.89 at 600, 0.91 at 800. The over-fetch rounds forced onto the index, as 0.6 runs them, score 0.89. At 1,000 the planner picks an exact scan again (1.0, 31 ms).
- The losses are on questions that name a person ("where does Person 1234 live"). The hashing embedder puts names that differ only in their digits very close together, and an HNSW graph walks such clusters poorly. Those questions are answered by the entity channel, which is why end-to-end recall is the same: precision at 10 0.6953, recall 1.0, reciprocal rank 0.9793, first hit right 0.9612, with iterative scans on or off. A real embedding model would need its own measurement.
- The drift suite scored 1,500 of 1,500 on 0.8.1 (the 900-scenario set of that day).

### Half-precision vector indexes at 100k facts (Dec 20)

Same database as the section above, on pgvector 0.8.1. The HNSW indexes now index `embedding::halfvec(dims)` by default (`AGENTMEM_RETRIEVAL_VECTOR_INDEX_PRECISION=half`). Stored embeddings stay full precision; only the index and the distance used to walk it are half precision.

| | Full precision | Half precision |
|---|---|---|
| Fact index size | 235 MB | 118 MB |
| Vector step p50 / p95, iterative scan (ms) | 15.8 / 26.7 | 11.7 / 19.6 |
| Share of results within the exact top 50's distance | 0.912 | 0.922 |
| Search p50 in two alternating runs (ms) | 24.7, 30.5 | 25.4, 24.1 |
| Context p50 in two alternating runs (ms) | 29.1, 30.2 | 27.8, 27.6 |

Recall is unchanged (precision at 10 0.6953, recall 1.0, reciprocal rank 0.9793, first hit right 0.9612) and the drift suite scored 1,700 of 1,700 (the 1,000-scenario set of that day). The vector step gets about a quarter faster, but end to end the gain is within the noise of this machine, because the other channels and reading the facts take most of the rest. The clearer gains are the halved index, which keeps more of it in memory as data grows, and the dimension limit: pgvector indexes `halfvec` up to 4,000 dimensions against 2,000 for `vector`, so larger embedding models can use the index. Switching precision builds the new index concurrently and then drops the old one. pgvector before 0.7 has no `halfvec`, so it keeps full precision.

Files: `latency-100k-pgvector-0.8.1-half.json`, `latency-100k-pgvector-0.8.1-full-repeat.json`, `latency-100k-pgvector-0.8.1-half-repeat.json`, `recall-100k-pgvector-0.8.1-half.json`.

### Ranking before loading facts (Dec 20)

Same database, half-precision indexes. A search used to load every fused candidate in full (about 100 facts with subject and object names) before ranking, then kept the top 10. It now reads only the columns that ranking and de-duplication use, ranks, and loads full facts for the results it returns. On 60 questions, search hits, scores and the whole context response were identical before and after (checked with exact vector scans and the recency weight off, so nothing moves between runs).

| | Before | After (two runs) |
|---|---|---|
| Search p50 / p95 (ms) | 25.4 / 35.1, 24.1 / 32.2 | 22.0 / 38.5, 20.9 / 28.1 |
| Context p50 / p95 (ms) | 27.8 / 39.1, 27.6 / 39.3 | 25.6 / 33.5, 23.6 / 30.6 |

Recall is unchanged and the drift suite scored 1,700 of 1,700 (the 1,000-scenario set of that day). Files: `latency-100k-light-ranking-1.json`, `latency-100k-light-ranking-2.json`.

A combined `(scope_id, search_vector)` GIN index for the full-text channel was also tried and gave no gain (6 to 9 ms either way, same results), so it was not added.

### End of Dec 20 on fresh databases

Two fresh 100k seeds with the code at the end of the day (pgvector 0.8.1, half-precision indexes, iterative scans, the resolver fixes for arrival order, trust and retraction), compared with the fresh seeds from earlier that day.

| | Morning, 0.6.0, 4 writers (`latency-100k-pass2-after.json`) | End of day, 4 writers | Afternoon, 0.6.0, 8 writers | End of day, 8 writers |
|---|---|---|---|---|
| Writes per second | 129 | 131 | 94.5 | 105 |
| Write p50 / p95 (ms) | 29.1 / 50.2 | 28.3 / 51.6 | 83.4 / 133.3 | 75.2 / 119.8 |
| Search p50 / p95 (ms) | 28.7 / 44.2 (vacuumed) | 27.4 / 34.2 | 45.0 / 76.5 | 23.5 / 34.9 |
| Context p50 / p95 (ms) | 27.6 / 41.4 (vacuumed) | 26.8 / 35.8 | 49.3 / 84.9 | 28.2 / 39.1 |

Writes cost the same as in the morning even though the resolver now checks trust and arrival order on every dated value, because those checks use the rows it already reads. With 8 writers on 4 CPUs the write times are mostly queueing. Searches measured right after seeding vary by several milliseconds between runs on this machine; the same-database comparisons in the sections above are the better guide to what each change did. Files: `latency-100k-fresh-end-of-day.json` (8 writers), `latency-100k-fresh-end-of-day-4-writers.json`.

### Mem0 on the same 100k facts (Dec 21)

`mem0_compare.py` loads the same 100,000 facts and 200 queries into Mem0 2.2.1's open-source pgvector store on the same Postgres server, with agentmem's hashing embedder injected and `infer=False` (no LLM key). Run it with `uv run --with mem0ai==2.2.1 python -m benchmark.mem0_compare --facts 100000`.

| | agentmem | Mem0 2.2.1 |
|---|---|---|
| Search p50 / p95 | 22.5 / 29.1 ms | 59.7 / 64.8 ms |
| Writes per second | 131 (4 writers), resolved and versioned | 414 (8 writers), plain inserts |

Mem0's user filter runs on a JSON field; once psycopg prepares the query, Postgres picks a sequential scan of all 100,000 rows. Results: `mem0-2.2.1-100k.json`, `latency-100k-reads-for-mem0-comparison.json`. The full write-up, with published numbers from Mem0, Zep, Letta, LangMem and Cognee, is in [docs/comparison.md](../docs/comparison.md).

### Fewer round trips per write, and following links (Dec 21)

A write used to make 21 statements and 6 transaction commands. Four changes cut that: the claim no longer opens a savepoint its callers already open, the admission policy is read inside the write's own transaction instead of on a second connection, an entity name with exactly one match is used without taking the creation lock, and a scope and the scopes above it are resolved in one query (`resolve_visible`) instead of two or more. That last change also speeds up every read.

On a fresh database with one writer, a write took 14.2 and 16.6 ms in two runs before and 7.5 and 8.3 ms after; statements per write went from 21.1 to 18.6, and transaction commands from 6 to 2.

Both runs below are fresh 100k databases with 4 writers, measured back to back on the same machine with nothing else running (`latency-100k-dec21-before.json`, `latency-100k-dec21-after.json`). The machine was slower on Dec 21 than on Dec 20, so compare these two with each other rather than with older runs.

| | Before (d0a5f7b) | After |
|---|---|---|
| Writes per second | 98.6 | 114.1 |
| Write p50 / p95 | 38.5 / 64.8 ms | 30.6 / 61.3 ms |

Reads were measured with both versions on the same 100k database, twice, in a different order each time (`reads-100k-dec21-*.json`):

| | Before | After, links on | After, links off |
|---|---|---|---|
| Search p50 | 33.9 to 34.4 ms | 30.6 to 33.6 ms | 31.1 to 34.5 ms |
| Context p50 | 38.6 to 38.9 ms | 34.5 to 35.1 ms | 32.5 to 37.8 ms |

The exact-vector variants moved by up to 10 ms between the two rounds on the same code, so they are not compared here.

`multihop.py` asks about the person someone reports to ("where does the manager of Asha Rao live") on 1,000 people and 2,900 facts, and about the person named ("where does Asha Rao live") as a control (`multihop-1000.json`):

| Link damping | One-hop answer in top 10 | Direct answer in top 10 | Direct answer first |
|---|---|---|---|
| links off | 1 of 200 | 200 of 200 | 199 |
| 0.5 | 9 | 200 | 200 |
| 0.6 | 55 | 200 | 200 |
| **0.7 (default)** | **188** | **200** | **176** |
| 0.8 | 193 | 200 | 130 |
| 1.0 | 199 | 200 | 120 |

0.7 is the default because it answers almost every one-hop question while the direct answer stays in the top 10 every time and first 176 times out of 200; when it is not first it is second. Search time stayed within run-to-run noise (22 to 25 ms p50). The drift suite stays at 2,300 of 2,300.

### 300k facts, and where search time grows (Dec 22)

Fresh seeds with the Dec 22 code, 4 writers, `hashing` embedder, HNSW half-precision index, link expansion on. Milliseconds, p50 / p95.

| Run | Facts written | Rows in searched scope | Writes per second | Write | Search | Context |
|---|---|---|---|---|---|---|
| `latency-100k-dec22.json` | 100,000 | 26,868 | 107 | 33 / 64 | 39 / 49 | 39 / 48 |
| `latency-300k-dec22.json` | 300,000 | 80,367 | 111 | 29 / 72 | 62 / 76 | 62 / 77 |

Writes do not slow down with size. Search does: three times the data made it about 1.6 times slower. Timing each step one after another on the 100k database (mean ms over the same 200 queries): full-text ranking 21, vector ranking 16, finding names in the query 11, entity facts 4, linked facts 1. The full-text step grows the most, because questions such as "who works at Northwind" share common words ("works", "at") with about a quarter of all facts, and every match is ranked.

Migration 0021 replaces the full-text index with one keyed by scope and text (`btree_gin`), so a search only walks matches in the scopes it can see. On the same 100k database (`latency-100k-dec22-reuse-before.json` against `latency-100k-dec22-scoped-text-index.json`) the example query above went from 26 ms to 10 ms, but whole searches only from 38 / 93 to 37 / 46 ms, because the channels run at the same time and the vector step is about as long. Matches inside the searched scope are still all ranked, so search keeps growing with the size of one user's own memory. Bounding that needs a ranking that skips very common words, which is not built.

### Full-text step that skips common words (Dec 22, later)

Row-level security made the scoped full-text index of migration 0021 unusable by the service: `@@` is not marked leakproof, so Postgres must check the project policy before it may test a row's words, and it never used the index for the word part. A query as the service role filtered every fact in the scope (seen in `EXPLAIN ANALYZE`); the 26 to 10 ms result above was measured without the policy. Rare words were the worst case, because `LIMIT` never stopped the scan early.

Migration 0023 adds `fact_terms`, one row per distinct word of each statement, kept in step by triggers on `facts` and removed with the fact by a cascading foreign key (erase verification counts it). Its lookup index carries `project_id`, so word lookups are index-only scans under the policy. The unused GIN index is dropped. The text step (`retrieval/lexical.py`) now:

1. counts how many of the newest 1,000 facts in the searched scopes hold each query word (`AGENTMEM_RETRIEVAL_TEXT_SAMPLE`);
2. treats a word held by more than 20% of them as common (`AGENTMEM_RETRIEVAL_TEXT_COMMON_SHARE`);
3. takes at most 200 facts per uncommon word as candidates (`AGENTMEM_RETRIEVAL_TEXT_TERM_CANDIDATES`), and scores each by the sum of BM25 inverse document frequencies of every query word it holds, common words included;
4. when no uncommon word matches, returns facts that hold all the common words.

So a search reads a bounded number of rows whatever the memory size: the sample, the candidates and their word lookups. A word missing from the sample still finds older facts, because it counts as uncommon.

Same 100k database, 100 benchmark questions, text step alone, milliseconds:

| | p50 | p95 | max |
|---|---|---|---|
| Old ranking (`ts_rank` over every match) | 21.4 | 27.3 | 45.3 |
| New text step | 7.9 | 10.8 | 45.9 |

On the same machine the other steps took 19 ms (vector, pgvector 0.6 over-fetch rounds) and 12 ms (names). Whole searches, alternating old and new code on the same database (`latency-100k-dec22-text-before-*.json`, `latency-100k-dec22-text-after-*.json`):

| | Run 1 | Run 2 |
|---|---|---|
| Search p50 / p95, before | 32.6 / 90.4 | 34.6 / 41.1 |
| Search p50 / p95, after | 31.0 / 40.9 | 30.5 / 38.9 |
| Context p50 / p95, before | 37.7 / 45.3 | 37.0 / 44.5 |
| Context p50 / p95, after | 33.3 / 43.7 | 34.3 / 44.6 |

End to end the gain is 2 to 4 ms because the steps run at the same time and the vector and name steps are now the longest. The word table costs space: 598,720 rows and 136 MB at 100k facts.

### Repeated runs and their spread (Dec 22)

Every number above comes from a single run. `repeat.py` runs `latency.py` several times on freshly seeded databases, one seed per run, and reports the mean, standard deviation and range of each measure:

```bash
uv run python -m benchmark.repeat --runs 3 --facts 20000 --queries 500 --out benchmark/results/latency-20k-repeat3-dec22.json
```

`latency-20k-repeat3-dec22.json`, 3 runs (seeds 7, 8, 9), 20,000 facts each, hashing embedder, same machine:

| Measure | Mean | Std dev | Range |
|---|---|---|---|
| Writes per second (8 writers) | 87.4 | 3.0 | 85.0 to 90.7 |
| Write p50 / p95 (ms) | 91.0 / 141.3 | 3.5 / 1.5 | 87.2 to 94.2 / 140.4 to 142.9 |
| Search p50 / p95 (ms) | 25.4 / 34.4 | 2.0 / 2.5 | 23.7 to 27.7 / 32.1 to 37.0 |
| Context p50 / p95 (ms) | 27.3 / 34.9 | 1.2 / 1.7 | 26.6 to 28.6 / 33.5 to 36.8 |
| Search with exact vectors p50 / p95 (ms) | 23.2 / 28.8 | 0.4 / 0.4 | 22.7 to 23.6 / 28.5 to 29.3 |

On this machine a difference of about 3 ms in search median, or 5 per second in write throughput, is inside the run-to-run spread, so earlier single-run comparisons with gains that small do not show a real change. Three runs is still a small sample, and the spread on a shared or larger machine will differ.

### Dropping matches that chance explains (Dec 22, later)

Before this change every query got k results, because the vector step always returns its nearest facts. Search now keeps a result only when there is evidence for it:

- **Words.** The text step answers only when a matched word is uncommon in the sampled facts, or when common words that rarely appear together appear together. A query of stop words alone gets nothing from it unless a name or an uncommon word grounds the query.
- **Names.** A name matched by the entity step grounds the query.
- **Meaning.** A fact found only by vector similarity has to stand out from chance. Search compares the query with the 200 newest facts in the searched scopes (`AGENTMEM_RETRIEVAL_RELEVANCE_NULL_SAMPLE`, 0 turns the cutoff off), takes their mean and spread, and keeps a vector-only fact when its similarity exceeds the normal quantile at which, over every row the vector index covers, about 0.01 unrelated facts would pass by chance (`AGENTMEM_RETRIEVAL_RELEVANCE_FALSE_HITS`). The floor adapts to the embedding model, because it is measured on the stored embeddings, and rises slowly as memory grows.
- **Small memories.** With fewer than 30 facts in a sample (`AGENTMEM_RETRIEVAL_STATISTICS_MIN_SAMPLE`) there is too little to judge, so no word counts as common and no vector result is dropped.

On the 100k database, 50 random letter strings of one to four words:

| | Queries with any result | Results returned |
|---|---|---|
| Before | 50 of 50 | 500 |
| After | 0 of 50 | 0 |

Recall on the 200 benchmark questions is identical before and after, and identical to the code before the text-step change: precision at 10 0.6262, recall 1.0, reciprocal rank 0.9586, first hit right 0.9262 (`recall-100k-dec22-before-cutoff.json`, `recall-100k-dec22-after-cutoff.json`).

Limits: the floor assumes the background similarities are roughly normal. The `hashing` stand-in embedder is not: a stop-word query such as "the and of" can share hashed features with one fact and pass. A query that half the memory answers equally well ("works at" when half the facts are jobs) returns nothing, because no result stands out.

### Following links more than one hop (Dec 22, later)

Link expansion now repeats up to `AGENTMEM_RETRIEVAL_LINK_HOPS` times (default 2). Each hop takes the best `link_seed_facts` facts reached by the hop before, follows their entity objects to facts about those entities, and gives each fact reached the damping times the strength of the fact it came from, so a fact two hops away counts 0.49 of its seed. Entities already expanded, and the subjects of the seed facts, are not expanded again, so a reporting loop ends. Each hop is one query bounded by the candidate pool; the second hop added about 1 ms per search on 1,000 people.

`multihop.py` now also gives managers a director and asks "where does the manager of the manager of X live" (`multihop-1000-two-hops-k10.json`, `multihop-1000-two-hops-k50.json`, 1,000 people, 2,990 facts, damping 0.7, 200 questions each):

| | Two-hop answer in top 10 | Two-hop answer in top 50 (mean rank) | One-hop answer in top 10 | Direct answer first |
|---|---|---|---|---|
| Links off | 0 | 0 | 0 | 196 |
| One hop | 0 | 8 (28.5) | 180 | 193 |
| Two hops | 1 | 200 (25.7) | 180 | 192 |

Two hops put the answer among the results every time, which is what a context call with a large k hands the model, but rarely in the top 10: facts about other people who share a first or last name with the person asked about rank above it. Ranking paths by the relation they follow is not built.

### The search fixes at 300k facts (Dec 22, later)

The 300k database (325,810 rows, 81,849 in the searched scope, pgvector 0.6.0 on this machine) was seeded with the code from before the three search changes, measured twice, then migrated and measured twice with the new code. Milliseconds, p50 / p95:

| | Run 1 | Run 2 |
|---|---|---|
| Search, before | 79.8 / 94.6 | 71.9 / 86.5 |
| Search, after | 53.8 / 86.8 | 54.4 / 86.3 |
| Context, before | 76.5 / 90.0 | 75.9 / 88.0 |
| Context, after | 55.5 / 74.1 | 55.7 / 75.7 |

Each step timed alone over the same 100 questions, p50 / p95:

| Step | 100k | 300k |
|---|---|---|
| Old text ranking | 30.9 / 37.5 | 73.4 / 85.4 |
| New text step | 11.4 / 16.3 | 12.1 / 19.2 |
| Vector (0.6 over-fetch rounds) | 22.4 / 32.7 | 22.8 / 40.3 |
| Names and their facts | 13.2 / 31.8 | 29.9 / 54.9 |

The text step no longer grows with memory size. The name step now does: a question with common name fragments reads tens of thousands of trigram postings (61,176 for one question at 300k) before the similarity check, so it is the longest step at 300k and the next thing to bound.

Its plan also showed Postgres compiling that query with JIT, which cost about 20 ms on one question. JIT pays off for long analytic queries, not for these, so service connections now set `jit = off` (`AGENTMEM_DATABASE_JIT=true` turns it back on). With it off: search 52.7 / 77.3, context 58.1 / 72.2 (`latency-300k-dec22-after-no-jit.json`).

Files: `latency-300k-dec22-before-*.json`, `latency-300k-dec22-after-*.json`.

### Facts tied to the people named come first (Dec 22, later)

Two-hop answers reached the results but rarely the top 10, because facts about other people sharing a first or last name ("Kofi Haddad 82" when the question names "Kofi Haddad 202") outscored them. When the name step resolves entities in the question, search now ranks first the facts whose subject is a named entity, or an entity reached from those facts by link expansion, or whose object is a named entity; everything else follows, each group by score. Link expansion then starts only from facts tied to the named entities, so it no longer follows links out of look-alikes. Every hit carries `anchored` to say which group it is in. `AGENTMEM_RETRIEVAL_ANCHOR_TO_NAMED_ENTITIES=false` turns this off.

`multihop.py` on the same seed, 1,000 people, damping 0.7, k = 10, 200 questions each (`multihop-1000-anchoring-off.json`, `multihop-1000-anchoring-on.json`):

| | Off | On |
|---|---|---|
| Two-hop answer in top 10 (two hops) | 1 | 200 (mean rank 8) |
| One-hop answer in top 10 | 179 | 183 |
| Direct answer first | 191 | 198 |
| Search p50 (ms, two hops) | 27.4 | 26.9 |

Recall on the 200 benchmark questions (20k facts) is identical with it off and on: precision at 10 0.6296, recall 1.0, reciprocal rank 0.9448, first hit right 0.8944. A wrong fuzzy name match would now push its facts to the front; the 0.6 similarity threshold and the rule that numbers in a name must appear in the question are what guard against that.

### Recall (`recall.py`)

```bash
uv run python -m benchmark.recall <database url kept by latency.py --keep> --out benchmark/results/recall-100k-after.json
```

It asks 200 questions built from the same templates as the latency queries and scores search and context against the current facts that answer each one: precision and recall at 10, reciprocal rank of the first right fact, whether the first hit is right, and for questions about a person, the share of the top 10 that is about that person. 149 of the 200 have an answer in the searched scope.

| | Before | After |
|---|---|---|
| Precision at 10 | 0.6262 | 0.6262 |
| Recall at 10 | 1.0 | 1.0 |
| Reciprocal rank | 0.9441 | 0.9441 |
| First hit right | 0.8993 | 0.8993 |
| Top 10 about the asked person | 0.2344 | 0.2344 |

The overall numbers are identical. Per question, 6 of the "employer and hobbies" questions moved, 3 up and 3 down, because every fact about the person is a match for the name and nothing in the hashing embedder links "employer" to `works_at`. A real embedding model is needed to measure that kind of intent.

## Extraction golden set (`extraction.py`)

`scenarios/extraction-golden.json` holds 46 hand-written conversations (125 episodes, 140 labelled claims) about moves, job changes, corrections, negations, relative dates ("last month", "two weeks ago"), many-valued facts, people other than the user, names in different spellings, sources of different trust, and small talk that should produce nothing. Each episode lists the claims a correct extractor would return, and each conversation lists what memory should hold at the end and at past dates.

```bash
uv run python -m benchmark.extraction --out benchmark/results/extraction-golden-labels.json
AGENTMEM_EXTRACTION_PROVIDER=anthropic ANTHROPIC_API_KEY=... uv run python -m benchmark.extraction --model --out results.json
```

Without `--model` the labels are fed through the real ingest path, which checks everything after extraction: resolution, entity matching, time handling and trust. `tests/test_extraction_golden.py` runs this for every conversation in CI. With `--model` the configured model extracts each episode instead, and the report adds claim precision, claim recall and how often a labelled start date was right to its stated precision, next to the same end-state checks. No model run has been recorded yet, because this environment has no model key.

`extraction-golden-labels.json` (labels replayed): 104 of 104 end-state checks right.

Two people with one name. The extraction request now lists the entities memory already holds that the episode's related facts mention, each with a short reference (E1, E2), next to those facts. A claim can point its subject or object at one of them, or say that it is a different entity that only shares the name. A pointed claim lands on that entity, following any merge made since the extraction read it. A claim marked as a different entity gets a new one, which every same-name entity is recorded against as a candidate pair, so the inspector's review list shows it and a person can still merge them. Claims in one episode that say the same name is new share one new entity. A reference that was not offered skips the claim with a note in the write result, instead of guessing. With neither, matching by name works as before. Case `two-people-one-name` checks a sister and a colleague both called Priya, then a later move for each; without the references the labels fail it. These checks use labels, so they show that the core keeps people apart when the extractor tells it to, not that a model will tell it reliably.

Undated facts. Earlier, a fact stated without a start date counted as true since an unknown time, so asking about a date before it was ever mentioned still returned it. Using the episode time as its start was tried and reverted, because it broke a later message that dates a change earlier ("I report to Rahul now, Ravi moved teams in January" after "my manager is Ravi"). Each fact now keeps the time it was first mentioned apart from its start date. An undated fact counts from its first mention, unless it had already ended before that mention ("I moved from Pune to Hyderabad on 2 December", said on the 9th), because then the message was reporting the past and the start stays unknown. The ordering of versions still treats an unknown start as unknown, so the Ravi then Rahul case keeps working. Case `undated-not-before-first-mention` checks this; on the code before the change the labels scored 98 of 101 (0.9703).

## Drift evaluation (`drift.py`)

```bash
uv run python -m benchmark.drift_scenarios --per-kind 100 --seed 11 --out benchmark/scenarios/drift-1300.jsonl
uv run python -m benchmark.drift --scenarios benchmark/scenarios/drift-1300.jsonl --out benchmark/results/drift-1300.json
```

Each scenario is a list of events (`remember`, `correct`, `retract`, and `mark`, which notes the time) followed by questions with expected answers. The runner replays every scenario into one project, so the subjects compete with each other in search, then answers each question with a search filtered to the question's predicate and keeps asserted facts about the named subject. Any JSON-lines file in this format can be replayed.

The last four kinds were added after property tests found the bugs they cover. Before the fixes, agentmem answered 0 of 200 on the first two and 100 of 200 on the last two: a retracted move left no value at all, an agent's later guess that arrived first stayed current after the user's earlier statement arrived, retracting the user's statement left the agent's guess contested instead of current, and a multi-valued value stated again later lost that date, so an earlier stop that arrived last removed it. The baseline gets some of these right only because the value it needs is also the last write.

The baseline is a latest-write log: it keeps every write, answers single-valued questions with the most recently written value and multi-valued ones with every value ever written, and has no valid time, trust or retraction handling. It stands in for an append-only memory that ranks by recency.

### Results (`drift-1300.json`, 1,300 scenarios, 2,300 questions)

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
| Current value when a value is restated and an older change arrives late | 100 / 100 | 0 / 100 |
| Past value inside that restated period | 100 / 100 | 100 / 100 |
| Current value when an ending arrives before the value it ends | 100 / 100 | 0 / 100 |
| Past value before that ending | 100 / 100 | 100 / 100 |
| Current value after a mistaken move is retracted | 100 / 100 | 0 / 100 |
| Past value inside the retracted move's period | 100 / 100 | 0 / 100 |
| Current value when an agent's later guess arrives before the user's earlier statement | 100 / 100 | 100 / 100 |
| Past value inside that guess's period | 100 / 100 | 100 / 100 |
| Current value after the user's statement is retracted and an agent's later guess remains | 100 / 100 | 100 / 100 |
| Past value before that guess started | 100 / 100 | 0 / 100 |
| Multi-valued: current values when a hobby is taken up again and the earlier stop arrives last | 100 / 100 | 100 / 100 |
| Multi-valued: values during that stop | 100 / 100 | 0 / 100 |
| Overall | 2,300 / 2,300 | 1,100 / 2,300 |

These scenarios test the temporal, trust and retraction rules on structured writes. They do not test extraction from free text or semantic recall with a real embedding model, and a perfect score here says nothing about either. The suite also runs in CI on a smaller set (`tests/test_drift_eval.py`).

### Bounding the name step: tried and not kept (Dec 22, later)

I tried bounding the name step the way the text step was bounded: read postings only for the query's rare trigrams, and for common ones fall back to an alias-length and prefix filter. It returned exactly the same entities as the full lookup (a Hypothesis test against the unbounded query passed), but at 300k it was slower, not faster: 37 ms at the median before, 53 ms with no candidate cap and 101 ms with a 200-candidate cap. Without a frequency order on the postings, the short-name path still read about 35,000 postings and checked about 20,000 candidates. I reverted it. The name step stays the slowest step at 300k (about 25 to 37 ms at the median). Likely next tries are alias postings ordered by frequency or word-level alias postings. The edge cases written for it stay in `tests/test_name_lookup.py`: a name made of common fragments, a numbered name among 40 look-alikes, a two-letter name, a rare name next to common ones, and a question with no name.
