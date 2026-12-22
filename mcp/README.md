# agentmem-store-mcp

An MCP server that gives any MCP client (Claude Desktop, Claude Code, Cursor and others) memory tools backed by an [agentmem](https://github.com/hareeshkumarch/agentmem) server: search, a token-budgeted context block, remember, correct, retract, publish, a change feed, erase and history. Each MCP session becomes a run and each tool call a step, so what the agent read shows in the agentmem inspector.

## Install and configure

```bash
pip install agentmem-store-mcp
```

```json
{
  "mcpServers": {
    "agentmem": {
      "command": "agentmem-mcp",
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

With `uv`, `"command": "uvx", "args": ["--from", "agentmem-store-mcp", "agentmem-mcp"]` runs it without a separate install. It needs a running agentmem server; see the [getting started guide](https://github.com/hareeshkumarch/agentmem/blob/main/docs/getting-started.md).
