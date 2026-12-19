from __future__ import annotations

import json

import anyio
import httpx
from agentmem_mcp.server import Settings, build_server
from fastapi.testclient import TestClient

from mcp import Client

from .test_api_sdk import ScriptedExtractor, api_key, claim, client, extractor  # noqa: F401


def _payload(result) -> dict:
    assert not result.is_error, result
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def test_mcp_tools_round_trip(client: TestClient, api_key: str, extractor: ScriptedExtractor):  # noqa: F811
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
                    "memory_remember",
                    "memory_correct",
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
