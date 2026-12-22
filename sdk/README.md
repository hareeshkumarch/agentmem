# agentmem-store

Typed Python client (sync and async) for [agentmem](https://github.com/hareeshkumarch/agentmem), a memory store for LLM agents where every fact knows when it was true, when the store learned it and where it came from.

This package is the client only. It talks HTTP to an agentmem server, which runs on Postgres with pgvector; see the [getting started guide](https://github.com/hareeshkumarch/agentmem/blob/main/docs/getting-started.md) to run one with Docker Compose.

## Install

```bash
pip install agentmem-store
```

The import name is `agentmem`. An unrelated project on PyPI is called `agentmem` and uses the same import name, so the two cannot be installed in the same environment. `pip install agentmem` installs that other project, not this one.

## Use

```python
from datetime import UTC, datetime

from agentmem import Memory

with Memory("http://localhost:8000", api_key="am_...", user="asha", agent="assistant") as mem:
    mem.remember_fact("Asha", "lives_in", entity="Hyderabad", cardinality="one")
    print(mem.context("Where does Asha live?", token_budget=400).text)

    with mem.run("run-1") as run:
        run.search("where does the user live")
        run.remember("I moved from Pune to Hyderabad on 2 December")

    mem.search("where does the user live", as_of=datetime(2026, 11, 1, tzinfo=UTC))
```

`AsyncMemory` has the same methods as coroutines. Every write sends an `Idempotency-Key`, so retried calls are applied once.

## Links

- [Using agentmem with agents](https://github.com/hareeshkumarch/agentmem/blob/main/docs/using-with-agents.md)
- [Choosing models](https://github.com/hareeshkumarch/agentmem/blob/main/docs/models.md)
- [Source and issues](https://github.com/hareeshkumarch/agentmem)
