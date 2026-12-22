from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import httpx
import pytest
from agentmem import AsyncMemory, Memory
from agentmem_server.config import Settings
from agentmem_server.domain.enums import TimePrecision
from fastapi.testclient import TestClient

from .helpers import ScriptedExtractor, claim

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"examples_{name}", EXAMPLES / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


quickstart = _load("quickstart")
agent_loop = _load("agent_loop")
personal = _load("personal_memory")

MOVED = "I moved from Pune to Hyderabad on 2 December."


def _script_move(extractor: ScriptedExtractor) -> None:
    extractor.script[MOVED] = [
        claim(
            "Hareesh",
            "lives_in",
            "Hyderabad",
            "Hareesh lives in Hyderabad.",
            "moved from Pune to Hyderabad",
            valid_from="2026-12-02",
            valid_from_precision=TimePrecision.DAY,
        )
    ]


class RecordingModel:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[dict[str, str]]]] = []

    def __call__(self, system: str, messages: list[dict[str, str]]) -> str:
        self.calls.append((system, messages))
        return f"reply {len(self.calls)}"


def test_quickstart_tour_shows_now_then_timeline_and_a_checked_erase(memory: Memory):
    lines = quickstart.tour(memory)
    assert "now: Asha lives in Hyderabad" in lines
    assert "on 2026-11-01: Asha lives in Pune" in lines
    assert any(line.startswith("write: supersede") for line in lines)
    assert "  Asha lives in Pune: 2025-01-01 to 2026-12-02" in lines
    assert "  Asha lives in Hyderabad: 2026-12-02 to now" in lines
    assert "  plus 1 earlier belief(s) kept for audit" in lines
    assert any(line.startswith("forget Pune: verified=True") for line in lines)
    assert lines[-1] == "writing it again is refused: erased_content"
    context_lines = lines[lines.index(next(line for line in lines if line.startswith("context"))) :]
    assert any("tea over coffee" in line for line in context_lines)


def test_quickstart_runs_twice_for_different_users(client: TestClient, api_key: str):
    for user in ("first-reader", "second-reader"):
        mem = Memory(api_key=api_key, user=user, agent="quickstart", http_client=client)
        assert quickstart.tour(mem)[1] == "now: Asha lives in Hyderabad"


def test_example_scripts_refuse_to_start_without_a_key(monkeypatch, capsys):
    monkeypatch.delenv("AGENTMEM_API_KEY", raising=False)
    assert quickstart.main([]) == 2
    assert agent_loop.main([]) == 2
    assert personal.main(["ask", "anything"]) == 2
    assert "AGENTMEM_API_KEY" in capsys.readouterr().err


def test_agent_reads_memory_before_answering_and_saves_each_message(memory: Memory, extractor: ScriptedExtractor):
    _script_move(extractor)
    model = RecordingModel()
    assert memory.project().extraction == extractor.version
    with memory.run("chat-test") as run:
        agent = agent_loop.MemoryAgent(run, model, extract=True)
        first = agent.turn(MOVED)
        second = agent.turn("Where do I live now?")
    assert first.reply == "reply 1"
    assert first.memory_facts == 0
    assert first.saved == "1 memory change(s)"
    assert second.memory_facts >= 1
    system, messages = model.calls[1]
    assert "Hareesh lives in Hyderabad" in system
    assert system.startswith(agent_loop.INSTRUCTIONS)
    assert [item["role"] for item in messages] == ["user", "assistant", "user"]
    assert run.step == 4
    steps = memory.runs()
    assert any(summary.run_id == "chat-test" for summary in steps)


def test_agent_says_when_memory_is_empty(memory: Memory):
    model = RecordingModel()
    with memory.run() as run:
        agent_loop.MemoryAgent(run, model, extract=True).turn("Hello there")
    assert "Nothing in memory matches this message yet." in model.calls[0][0]


def test_agent_keeps_messages_without_an_extraction_model(memory: Memory, extractor: ScriptedExtractor):
    _script_move(extractor)
    with memory.run() as run:
        turn = agent_loop.MemoryAgent(run, RecordingModel(), extract=False).turn(MOVED)
    assert turn.saved.startswith("kept the message")
    assert extractor.requests == []
    assert memory.search("where does Hareesh live") == []


def test_agent_can_save_in_the_background(memory: Memory, extractor: ScriptedExtractor):
    _script_move(extractor)
    with memory.run() as run:
        turn = agent_loop.MemoryAgent(run, RecordingModel(), extract=True, background=True).turn(MOVED)
    assert turn.job_id is not None
    job = memory.wait_for_job(turn.job_id, timeout=30)
    assert job.status == "succeeded"
    assert memory.search("where does Hareesh live")[0].fact.statement == "Hareesh lives in Hyderabad."


def test_show_prompt_prints_what_a_model_would_receive():
    shown = agent_loop.show_prompt(
        agent_loop.system_prompt("Ravi:\n- Ravi works at Acme"), [{"role": "user", "content": "hi"}]
    )
    assert "Ravi works at Acme" in shown
    assert shown.endswith("--- user ---\nhi")


def test_personal_memory_note_ask_recall_and_forget(memory: Memory):
    assert personal.run(memory, ["note", "Me", "lives_in", "Pune", "--entity", "--one", "--since", "2024-06-01"]) == [
        "add: no current value for this single-valued predicate"
    ]
    moved = personal.run(memory, ["note", "Me", "lives_in", "Hyderabad", "--entity", "--one", "--since", "2026-12-02"])
    assert moved[0].startswith("supersede")
    personal.run(memory, ["note", "Me", "allergic_to", "peanuts"])
    block = personal.run(memory, ["ask", "where do I live and what should I avoid eating?"])
    assert any("Me lives in Hyderabad" in line for line in block)
    assert any("peanuts" in line for line in block)
    past = personal.run(memory, ["recall", "where do I live", "--as-of", "2025-01-01"])
    assert past[0].startswith("Me lives in Pune (2024-06-01 to 2026-12-02")
    preview = personal.run(memory, ["forget", "Pune"])
    assert preview[-1] == "run again with --yes to erase them for good"
    assert personal.run(memory, ["recall", "where do I live", "--as-of", "2025-01-01"])[0].startswith(
        "Me lives in Pune"
    )
    erased = personal.run(memory, ["forget", "Pune", "--yes"])
    assert erased[0].endswith("verified: True")
    assert len(erased) > 1
    after = personal.run(memory, ["recall", "where do I live", "--as-of", "2025-01-01"])
    assert not any("Pune" in line for line in after)


def test_personal_memory_tell_uses_the_extraction_model(memory: Memory, extractor: ScriptedExtractor):
    _script_move(extractor)
    told = personal.run(memory, ["tell", MOVED, "--on", "2026-12-03"])
    assert told == ["add: Hareesh lives in Hyderabad."]
    assert personal.run(memory, ["tell", "Nothing to see here"]) == [
        "kept the text; the extraction model found no facts in it"
    ]


def test_personal_memory_on_an_empty_store(client: TestClient, api_key: str):
    mem = Memory(api_key=api_key, user="brand-new", http_client=client)
    assert personal.run(mem, ["ask", "where do I live?"]) == ["memory has nothing on that yet"]
    assert personal.run(mem, ["recall", "where do I live?"]) == ["no matches"]


def test_project_info_through_both_clients(client: TestClient, api_key: str):
    import anyio

    info = Memory(api_key=api_key, http_client=client).project()
    assert info.embedding_model.startswith("hashing")
    assert info.token_counter == "utf8-bytes"

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            assert (await AsyncMemory(api_key=api_key, http_client=http).project()) == info

    anyio.run(scenario)


def test_nested_settings_are_read_from_the_env_file(tmp_path: Path, monkeypatch):
    for name in ("AGENTMEM_EMBEDDING_PROVIDER", "AGENTMEM_EXTRACTION_PROVIDER", "AGENTMEM_JOBS_WORKERS"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(
        "AGENTMEM_EMBEDDING_PROVIDER=hashing\nAGENTMEM_EXTRACTION_PROVIDER=openai_compatible\nAGENTMEM_JOBS_WORKERS=0\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    settings = Settings()
    assert settings.embedding.provider == "hashing"
    assert settings.extraction.provider == "openai_compatible"
    assert settings.jobs.workers == 0
    monkeypatch.setenv("AGENTMEM_EMBEDDING_PROVIDER", "fastembed")
    assert Settings().embedding.provider == "fastembed"


@pytest.mark.parametrize("script", ["quickstart.py", "agent_loop.py", "personal_memory.py", "http_quickstart.sh"])
def test_every_example_is_listed_in_the_examples_readme(script: str):
    assert script in (EXAMPLES / "README.md").read_text(encoding="utf-8")


def test_anthropic_model_sends_the_memory_prompt_and_the_conversation(monkeypatch):
    import anthropic

    sent: dict[str, object] = {}

    class Block:
        def __init__(self, kind: str, text: str) -> None:
            self.type = kind
            self.text = text

    class Response:
        content = (Block("text", "You live in "), Block("thinking", "ignored"), Block("text", "Hyderabad."))

    class Messages:
        def create(self, **kwargs: object) -> Response:
            sent.update(kwargs)
            return Response()

    class FakeClient:
        messages = Messages()

    monkeypatch.setattr(anthropic, "Anthropic", FakeClient)
    call = agent_loop.anthropic_model("some-model", 321)
    history = [
        {"role": "user", "content": "I moved"},
        {"role": "assistant", "content": "Noted"},
        {"role": "user", "content": "Where do I live?"},
    ]
    assert call("system text", history) == "You live in Hyderabad."
    assert sent["model"] == "some-model"
    assert sent["max_tokens"] == 321
    assert sent["system"] == "system text"
    assert sent["messages"] == history
