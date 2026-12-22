# Using agentmem with agents, and for yourself

This guide is about wiring agentmem into something: an agent you are building, a coding assistant that speaks MCP, or your own day-to-day notes. It assumes a server is running and you have an API key ([getting-started.md](getting-started.md)). Every code sample here was run against a live server.

- [The pattern: read before answering, write after the turn](#the-pattern-read-before-answering-write-after-the-turn)
- [Scopes: who sees what](#scopes-who-sees-what)
- [Writing memory](#writing-memory)
- [Reading memory](#reading-memory)
- [Fixing and forgetting](#fixing-and-forgetting)
- [Runs and steps: what did the agent know?](#runs-and-steps-what-did-the-agent-know)
- [Memory as tools for a tool-calling model](#memory-as-tools-for-a-tool-calling-model)
- [MCP: Claude Desktop, Claude Code, Cursor and others](#mcp-claude-desktop-claude-code-cursor-and-others)
- [Several agents, one user](#several-agents-one-user)
- [Keeping a cache in step: the change feed](#keeping-a-cache-in-step-the-change-feed)
- [Async code](#async-code)
- [Recipes for personal use](#recipes-for-personal-use)
- [Recipes for agent development](#recipes-for-agent-development)
- [Security checklist](#security-checklist)
- [Limits to plan around](#limits-to-plan-around)

## The pattern: read before answering, write after the turn

Most agents need two calls per turn:

1. **Before the model answers**, ask memory for a block of text about the user's message and put it in the prompt: `context(query, token_budget=...)`. It returns the most relevant current facts, grouped by person or thing, with dates and sources, cut to fit the budget.
2. **After the turn**, save what the user said: `remember(text)` (or `remember_later(text)` so the reply is not held up by extraction).

```python
import os
from agentmem import Memory

mem = Memory(os.environ["AGENTMEM_URL"], api_key=os.environ["AGENTMEM_API_KEY"], user="user-42", agent="support-bot")


def call_your_model(system: str, user_message: str) -> str:
    return "stub reply"  # your LLM call goes here


def handle(run, user_message: str) -> str:
    memory = run.context(user_message, token_budget=800)
    system = "You are a helpful assistant.\n\n<memory>\n" + memory.text + "\n</memory>"
    reply = call_your_model(system, user_message)
    run.remember(user_message, kind="user_message", extract=False)  # extract=True once a model is set up
    return reply


with mem.run("conversation-2026-12-22") as run:
    print(handle(run, "My order number is 1234 and I prefer email"))
```

Each call inside `mem.run(...)` is tagged with the run id and a step number, so the inspector can later show exactly what the agent read at each step.

A complete, tested version with a real model call, a conversation history and optional background saving is [`examples/agent_loop.py`](../examples/agent_loop.py):

```bash
printf 'I moved to Hyderabad\nWhere do I live?\n\n' | uv run python examples/agent_loop.py                         # prints the prompt it would send
ANTHROPIC_API_KEY=sk-ant-... uv run python examples/agent_loop.py --model claude-opus-5-5 --background                # real replies
```

What to save, and how:

| Source | Call | Why |
|---|---|---|
| What the user says | `remember(text, kind="user_message")` | The main source of facts. Trust 3 |
| A tool or API result you trust | `remember(text, kind="tool_result")` or `remember_fact(..., source_kind="tool_result")` | Trust 2 |
| A document | `kind="document"` | Trust 2 |
| The agent's own conclusions | `kind="agent_message"` | Trust 1: a user statement later always wins |
| Something you set by hand | `remember_fact(...)` (defaults to `manual`) | Trust 4 |

Trust, not recency, settles conflicts: a lower-trust value never replaces a higher-trust one that started earlier; it is kept as *contested* and takes over only if the trusted value is retracted. Levels are configurable (`AGENTMEM_RESOLUTION_TRUST_LEVELS`).

## Scopes: who sees what

Every call carries a scope: `user`, `agent` and `session`, each optional and nested in that order under the project. **Writes go to the deepest scope you name. Reads see that scope and every scope above it, never below or beside it.**

Checked on a live server:

```python
travel = Memory(url, api_key=key, user="sam", agent="travel")
cooking = Memory(url, api_key=key, user="sam", agent="cooking")
sam = Memory(url, api_key=key, user="sam")
lee = Memory(url, api_key=key, user="lee")

seat = travel.remember_fact("Sam", "prefers_seat", value="aisle", cardinality="one")  # travel agent's scope
sam.remember_fact("Sam", "allergic_to", value="peanuts", cardinality="many")  # Sam's user scope
```

| Who searches "Sam" | Sees |
|---|---|
| `travel` (user sam, agent travel) | allergic to peanuts, prefers aisle seat |
| `cooking` (user sam, agent cooking) | allergic to peanuts |
| `sam` (user only) | allergic to peanuts |
| `lee` | nothing |

After `travel.publish(seat.facts[0].id, to="user")`, `cooking` sees the seat preference too. Use `session` for memory that should live only inside one conversation.

Rule of thumb: put each end user in `user`, each agent or product feature in `agent`, and publish what every agent should know.

## Writing memory

| Call | HTTP | Needs an extraction model | Use for |
|---|---|---|---|
| `remember(text, ...)` | `POST /v1/episodes` | Yes (or `extract=False` to store the text only) | Chat messages, notes, documents |
| `remember_later(text, ...)` | `POST /v1/episodes/async` | Yes | The same, without making the caller wait; returns a job (`wait_for_job`, `job`, `cancel_job`, `retry_job`) |
| `remember_fact(subject, predicate, entity=... or value=..., cardinality=...)` | `POST /v1/facts` | No | Facts you already have in structured form |
| `remember_facts([...], atomic=True)` | `POST /v1/facts/batch` | No | Importing many facts at once |

```python
from datetime import UTC, datetime

mem.remember_fact(
    "Asha", "lives_in", entity="Hyderabad", cardinality="one", valid_from=datetime(2026, 12, 2, tzinfo=UTC)
)
mem.remember_fact("Asha", "prefers", value="tea over coffee", cardinality="many")
mem.remember_facts(
    [
        {"subject": "Mom", "predicate": "birthday", "object": {"value": "1965-03-14"}, "cardinality": "one"},
        {"subject": "Dr. Rao", "predicate": "role", "object": {"value": "family dentist"}, "cardinality": "one"},
    ]
)
```

- `entity=` when the object is a person, place or thing that can have facts of its own; `value=` for plain values (text, numbers, booleans).
- `cardinality="one"` means a new value replaces the old one from its start time (where someone lives); `"many"` keeps values side by side (what they like). A predicate gets its cardinality the first time it is used, and a later write that passes the other one is refused with `409 conflict`; change it on purpose with `PATCH /v1/predicates/{name}`. Register predicates up front with `Memory.register_predicate(name, cardinality, ttl_seconds=...)` to give them an expiry or a description.
- `valid_from` is when it became true in the world. Leave it out and the store uses the time it was first stated. All datetimes need a timezone.
- Every write accepts an `Idempotency-Key` header and the SDK sends one per call, so retries never apply a write twice.
- What a project is allowed to remember can be limited with an admission policy ([models.md](models.md#what-the-extractor-is-asked-and-the-knobs)).

## Reading memory

| Call | HTTP | Returns |
|---|---|---|
| `context(query, token_budget=...)` | `POST /v1/context` | `text` ready for a prompt, `tokens`, the `facts` used, how many were `omitted` |
| `search(query, k=...)` | `POST /v1/search` | Ranked hits with `score` and `matched_by` (vector, text, entity, link) |
| `facts(...)` | `GET /v1/facts` | Plain listing with filters and paging |
| `history(fact_id)`, `timeline(entity_id)`, `entity_profile(entity_id)` | `GET` | How one fact or one person changed over time |

Both `search` and `context` take:

- `as_of=` to answer as of a date in the world ("where did they live on 1 November?")
- `known_at=` to answer with what the store believed at a moment ("what did the agent know yesterday at 10:00?")
- `predicates=`, `entity_ids=`, `statuses=` filters, and `include_history=True` on `search` for ended values too

Search combines meaning (vectors), full-text, names it recognises in the question, and one or two hops along links between people and things (Asha reports to Ravi, so Ravi's facts). Once a scope holds enough facts to judge by (`AGENTMEM_RETRIEVAL_STATISTICS_MIN_SAMPLE`, 30), search drops matches whose scores look like chance, so a question about something memory has never heard of returns nothing. In a nearly empty store the nearest fact can still come back, so do not treat a hit as proof of relevance there.

## Fixing and forgetting

```python
fact = mem.remember_fact("user-42", "prefers_contact", value="email", cardinality="one").facts[0]
fixed = mem.correct(fact.id, value="phone", statement="The user prefers phone calls")  # wrong from the start
mem.retract(fixed.changes[0].result_fact_id, reason="said by mistake")  # never true at all
```

- **correct** replaces a value that was wrong from the start, keeping the old one in history.
- **retract** says a fact was never true; anything it replaced comes back.
- **forget** (`POST /v1/erase`) really deletes: the fact, all its versions, embeddings, source text (or just the exact span when the source holds other facts), facts derived only from it and orphaned entities. It then probes the database and returns a report with `verified`. Preview first with `preview_forget(...)`. Targets: `fact_id`, `entity`, `entity_id`, `episode_id`, `text`, or `everything=True` for the whole scope. After an erase, writing the same content again in that scope is refused with `409 erased_content` unless you pass `allow_erased=True`.
- Erase covers the live database only. Backups, replicas, model-provider logs and copies your app made are outside it, and every report says so.

## Runs and steps: what did the agent know?

```python
with mem.run("conversation-2026-12-22") as run:  # run id of your choice, or one is generated
    run.context("...", token_budget=800)  # step 1
    run.remember("...", extract=False)  # step 2
    sub = run.child()  # a sub-agent's run, linked to this one

view = mem.step("conversation-2026-12-22", 1)  # what was known and read at step 1
mem.runs()  # recent runs
mem.operations(run_id="conversation-2026-12-22")  # every change the run made
```

Over HTTP, send `X-Agentmem-Run`, `X-Agentmem-Step` and `X-Agentmem-Parent-Run` headers. The inspector's Runs screen has a step slider over the same data, which is the fastest way to answer "why did the agent say that?".

## Memory as tools for a tool-calling model

If your model decides for itself when to look things up, give it memory as tools. This works with any tool-calling API; the schemas below use the Anthropic `input_schema` field name (OpenAI calls it `parameters`).

```python
MEMORY_TOOLS = [
    {
        "name": "memory_search",
        "description": "Look up what long-term memory holds about the user. Use before answering questions about them.",
        "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    },
    {
        "name": "memory_save",
        "description": "Save one durable fact about the user, such as a preference or a date.",
        "input_schema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string"},
                "predicate": {"type": "string", "description": "snake_case relation, e.g. prefers or lives_in"},
                "value": {"type": "string"},
                "single_valued": {"type": "boolean", "description": "true if a new value replaces the old one"},
            },
            "required": ["subject", "predicate", "value", "single_valued"],
        },
    },
]


def run_memory_tool(mem: Memory, name: str, arguments: dict) -> str:
    if name == "memory_search":
        return mem.context(arguments["query"], token_budget=600).text or "nothing stored about that"
    if name == "memory_save":
        written = mem.remember_fact(
            arguments["subject"],
            arguments["predicate"],
            value=arguments["value"],
            cardinality="one" if arguments["single_valued"] else "many",
            source_kind="agent_message",
        )
        return "; ".join(change.explanation for change in written.changes)
    raise ValueError(f"unknown tool {name}")
```

Saving with `source_kind="agent_message"` gives what the model writes the lowest trust, so it never overrides what the user said.

## MCP: Claude Desktop, Claude Code, Cursor and others

`agentmem-mcp` exposes memory as twelve MCP tools over stdio: `memory_search`, `memory_context`, `memory_remember`, `memory_remember_fact`, `memory_remember_later`, `memory_job`, `memory_correct`, `memory_retract`, `memory_publish`, `memory_changes`, `memory_forget` and `memory_history`. Each MCP session becomes a run and each tool call a step, so MCP reads show in the inspector.

It is packaged as `agentmem-store-mcp` but not uploaded to PyPI yet, so for now it runs from your clone. After `uv sync` in the clone, add this to your client's MCP config (`claude_desktop_config.json` for Claude Desktop, `.mcp.json` in a project for Claude Code, `.cursor/mcp.json` for Cursor; other clients use the same shape):

```json
{
  "mcpServers": {
    "agentmem": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/agentmem", "agentmem-mcp"],
      "env": {
        "AGENTMEM_URL": "http://localhost:8000",
        "AGENTMEM_API_KEY": "am_...",
        "AGENTMEM_USER": "your-name",
        "AGENTMEM_AGENT": "claude-desktop"
      }
    }
  }
}
```

Once `agentmem-store-mcp` is on PyPI, `"command": "uvx", "args": ["--from", "agentmem-store-mcp", "agentmem-mcp"]` replaces the clone.

`AGENTMEM_USER`, `AGENTMEM_AGENT` and `AGENTMEM_SESSION` set the scope. `AGENTMEM_AGENT` defaults to `mcp`, so every MCP client with the same user shares one agent scope unless you give each its own name; name them apart to keep their notes separate, and publish what they should share. `memory_remember` needs an extraction model on the server; `memory_remember_fact` does not.

## Several agents, one user

- Give each agent its own `agent` name, so its working notes stay its own.
- Share a fact with every agent of that user with `publish(fact_id, to="user")`, or with the whole project with `to="project"`. Publishing goes through the same conflict rules and logs where it came from.
- Link a sub-agent's run to its parent with `run.child()` (or the `X-Agentmem-Parent-Run` header) and list them with `mem.runs(parent_run_id=...)`.
- Two agents writing about the same user at the same moment is safe: one current value per single-valued fact is enforced by a Postgres constraint, not by Python.

## Keeping a cache in step: the change feed

Every `search` and `context` answer carries `memory_version`. To learn what changed since then:

```python
version = mem.memory_version()
mem.remember_fact("user-42", "timezone", value="Asia/Kolkata", cardinality="one")
page = mem.changes(since=version)  # page.changes, page.cursor, page.more
```

Keep calling with `since=page.cursor` while `page.more` is true. Delivery is at least once: a change can appear in two neighbouring pages, never zero.

## Async code

`AsyncMemory` has the same methods as `Memory`, awaited:

```python
import asyncio
import os

from agentmem import AsyncMemory


async def main() -> None:
    async with AsyncMemory(
        os.environ["AGENTMEM_URL"], api_key=os.environ["AGENTMEM_API_KEY"], user="user-42", agent="support-bot"
    ) as mem:
        hits = await mem.search("timezone")
        print([hit.fact.statement for hit in hits])
        async with mem.run("async-conversation") as run:
            await run.context("What timezone is the user in?", token_budget=400)


asyncio.run(main())
```

## Recipes for personal use

**A memory you can talk to from the shell.** [`examples/personal_memory.py`](../examples/personal_memory.py) writes to your user scope, so every MCP client and agent under the same user name sees it.

```bash
export AGENTMEM_URL=http://localhost:8000 AGENTMEM_API_KEY=am_... AGENTMEM_USER=me
alias mem="uv run python examples/personal_memory.py"

mem note Me lives_in Hyderabad --entity --one --since 2026-12-02
mem note Me allergic_to peanuts
mem note "Dr. Rao" phone "+91 40 5555 0101"
mem ask "what should I avoid eating?"            # the memory block an assistant would get
mem recall "where did I live" --as-of 2025-01-01  # as things stood on a date
mem tell "I started learning the guitar"          # needs an extraction model
mem forget "Dr. Rao"                              # shows what would go
mem forget "Dr. Rao" --yes                        # erases it, with a verified report
```

**One memory across your AI apps.** Point Claude Desktop, Claude Code and Cursor at the same server with the same `AGENTMEM_USER` (MCP config above). Facts saved in one are found in the others once published to the user scope, or straight away if you give them the same agent name.

**Run it only for yourself.** Docker Compose on your laptop is enough. Keep `AGENTMEM_EMBEDDING_PROVIDER=fastembed` so nothing leaves the machine except extraction calls, and leave extraction off if you would rather nothing leave at all; structured `note` writes still work.

**Import what you already have.** Turn a CSV or notes file into rows of subject, predicate and value and send them with `remember_facts([...])`; with `atomic=True` either all of them land or none do.

## Recipes for agent development

- **Fast, offline tests for your agent.** Start the server with `AGENTMEM_EMBEDDING_PROVIDER=hashing` and `AGENTMEM_RETRIEVAL_TOKEN_COUNTER=utf8-bytes`: no downloads, deterministic results. Create a project per test run with `agentmem-server create-project test-$RANDOM`, or erase with `forget(everything=True)` between tests.
- **Debug a bad answer.** Run each conversation inside `mem.run(...)`, then open the run in the inspector and move the step slider to the step before the answer: you see exactly which facts the agent read, and the fact detail page shows where each came from.
- **Replay what the agent knew.** `search(..., known_at=...)` and `mem.step(run_id, n)` answer with the store's beliefs at that moment, even after later corrections.
- **Check extraction quality on your own data.** `benchmark/extraction.py` scores an extractor against hand labels; add your own cases to a copy of `benchmark/scenarios/extraction-golden.json`.
- **Keep reads cheap.** Ask for `context` with a budget that fits your prompt (400 to 1,000 tokens is typical); it ranks and trims for you.
- **Watch it.** Set `AGENTMEM_TELEMETRY_EXPORTER=otlp` and the usual `OTEL_EXPORTER_OTLP_*` variables for traces of every request, search channel, write, job and SQL statement. Spans never carry query text or fact values.

## Security checklist

- **An API key can read and write every user in its project.** Separation between users inside a project comes from the `user` you pass, which the caller chooses. So keep the key on your server, never in a browser, mobile app or prompt, and decide the `user` on the server from your own sign-in, not from what a client sends.
- **Projects are the hard boundary.** Postgres row-level security keeps projects apart even if a query forgets its filter. Give each customer or tenant its own project if they must never share a key.
- Revoke keys with `agentmem-server revoke-key` (reads the key from standard input).
- The inspector holds one project's key on its server and has one shared passphrase; put it behind your VPN or SSO if more than you use it.
- Run the API behind HTTPS ([deploy.md](deploy.md)). Turn on the per-project rate limit for anything public.
- What you send to an embedding or extraction API leaves your machine. Use `fastembed` and no extraction (or a local model) if it must not.

## Limits to plan around

- Default embeddings in tests and published numbers are the `hashing` stand-in; with a real model, add its time per query.
- No real model's extraction has been scored yet, and there is no LoCoMo or LongMemEval score yet ([models.md](models.md#what-has-and-has-not-been-measured)).
- Changing the embedding model leaves earlier facts reachable only by text and names until you run `agentmem-server reembed` ([models.md](models.md#changing-the-embedding-model-later)).
- Sized for one Postgres with about 100,000 facts per project; searches take tens of milliseconds there with the hashing embedder and grow with the data.
- Two people with the same name are kept apart only when the extractor marks them as different; otherwise one name is one person until you split or keep them apart in the inspector.
- The README's [Honest limits](../README.md#honest-limits) section has the full list.
