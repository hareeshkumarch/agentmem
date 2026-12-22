# Examples

Each script talks to a running agentmem server. Start one first ([docs/getting-started.md](../docs/getting-started.md)), then:

```bash
export AGENTMEM_URL=http://localhost:8000
export AGENTMEM_API_KEY=am_...          # printed once by agentmem-server create-project
```

| Script | What it shows | Needs a model key |
|---|---|---|
| `quickstart.py` | Store facts, ask what is true now and what was true before a move, get a prompt-ready memory block, read a timeline, erase a place and see a re-write refused | No |
| `agent_loop.py` | A chat loop that reads memory before every answer and saves every message afterwards, as one logged run | Only for real replies (`--model`) and for facts pulled from chat |
| `personal_memory.py` | A personal memory from the shell: `note`, `tell`, `ask`, `recall --as-of`, `forget` | Only for `tell` |
| `http_quickstart.sh` | The same calls with `curl`, for any language | No |

Run them from the repository root with the workspace environment (`uv sync` once):

```bash
uv run python examples/quickstart.py
printf 'I moved to Hyderabad\nWhere do I live?\n\n' | uv run python examples/agent_loop.py
uv run python examples/personal_memory.py note Me lives_in Hyderabad --entity --one --since 2026-12-02
uv run python examples/personal_memory.py ask "where do I live?"
./examples/http_quickstart.sh
```

`tests/test_examples.py` runs the Python examples against a real Postgres on every CI run.
