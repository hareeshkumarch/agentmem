from __future__ import annotations

import json

import anyio
import httpx
from agentmem_mcp.server import Settings, build_server
from fastapi.testclient import TestClient

from mcp import Client

from .helpers import ScriptedExtractor, claim


def _payload(result) -> dict:
    assert not result.is_error, result
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def test_mcp_tools_round_trip(client: TestClient, api_key: str, extractor: ScriptedExtractor):
    text = "My favourite editor is Neovim."
    extractor.script[text] = [
        claim("Hareesh", "favourite_editor", "Neovim", "Hareesh's favourite editor is Neovim.", text)
    ]

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            settings = Settings(url="http://test", api_key=api_key, user="hareesh", agent="claude", session=None)
            server = build_server(settings, http_client=http)
            async with Client(server) as mcp_client:
                tools = {tool.name for tool in (await mcp_client.list_tools()).tools}
                assert tools == {
                    "memory_search",
                    "memory_context",
                    "memory_remember",
                    "memory_remember_fact",
                    "memory_remember_later",
                    "memory_job",
                    "memory_correct",
                    "memory_retract",
                    "memory_publish",
                    "memory_changes",
                    "memory_forget",
                    "memory_history",
                }
                saved = _payload(await mcp_client.call_tool("memory_remember", {"text": text, "author": "Hareesh"}))
                assert saved["changes"][0].startswith("add")
                found = _payload(await mcp_client.call_tool("memory_search", {"query": "favourite editor"}))
                fact_id = found["facts"][0]["id"]
                assert found["facts"][0]["value"] == "Neovim"
                fixed = _payload(
                    await mcp_client.call_tool("memory_correct", {"fact_id": fact_id, "correct_value": "Helix"})
                )
                assert fixed["changes"][0].startswith("correct")
                found = _payload(await mcp_client.call_tool("memory_search", {"query": "favourite editor"}))
                new_id = found["facts"][0]["id"]
                history = _payload(await mcp_client.call_tool("memory_history", {"fact_id": new_id}))
                assert history["versions"][0]["value"] == "Helix"
                gone = _payload(await mcp_client.call_tool("memory_forget", {"fact_id": new_id, "reason": "asked"}))
                assert gone["verified"] is True
                bad = await mcp_client.call_tool("memory_forget", {})
                assert bad.is_error
            runs = await http.get("/v1/runs", headers={"Authorization": f"Bearer {api_key}"})
            [run] = runs.json()
            assert run["run_id"].startswith("mcp-") and run["max_step"] >= 6

    anyio.run(scenario)


def test_mcp_structured_and_background_tools(client: TestClient, api_key: str, extractor: ScriptedExtractor):
    later = "I switched to the night shift."
    extractor.script[later] = [claim("Hareesh", "works_shift", "night", "Hareesh works the night shift.", later)]

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            settings = Settings(url="http://test", api_key=api_key, user="hareesh", agent="claude", session=None)
            async with Client(build_server(settings, http_client=http)) as mcp_client:
                start = _payload(await mcp_client.call_tool("memory_changes", {}))
                saved = _payload(
                    await mcp_client.call_tool(
                        "memory_remember_fact",
                        {"subject": "Hareesh", "predicate": "lives_in", "entity": "Pune", "cardinality": "one"},
                    )
                )
                [pune] = saved["facts"]
                assert pune["value"] == "Pune"
                both = await mcp_client.call_tool(
                    "memory_remember_fact", {"subject": "Hareesh", "predicate": "lives_in", "entity": "X", "value": "Y"}
                )
                assert both.is_error
                context = _payload(await mcp_client.call_tool("memory_context", {"query": "where does Hareesh live"}))
                assert "Pune" in context["text"] and context["tokens"] > 0
                shared = _payload(await mcp_client.call_tool("memory_publish", {"fact_id": pune["id"], "to": "user"}))
                assert [fact["value"] for fact in shared["facts"]] == ["Pune"] and shared["changes"]
                after = _payload(await mcp_client.call_tool("memory_changes", {"since": start["cursor"]}))
                while "publish" not in {change["kind"] for change in after["changes"]}:
                    await anyio.sleep(0.05)
                    after = _payload(await mcp_client.call_tool("memory_changes", {"since": start["cursor"]}))
                retracted = _payload(
                    await mcp_client.call_tool("memory_retract", {"fact_id": pune["id"], "reason": "moved away"})
                )
                assert retracted["changes"][0].startswith("retract")
                job = _payload(await mcp_client.call_tool("memory_remember_later", {"text": later}))
                with anyio.fail_after(30):
                    while job["status"] not in {"succeeded", "failed", "dead"}:
                        await anyio.sleep(0.1)
                        job = _payload(await mcp_client.call_tool("memory_job", {"job_id": job["id"]}))
                assert job["status"] == "succeeded", job
                assert job["result"]["facts"][0]["value"] == "night"

    anyio.run(scenario)
