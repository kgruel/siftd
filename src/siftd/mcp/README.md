# siftd.mcp

The client launches one stdio server per connection. All tools use the database
selected at startup. Register tool handlers here, use the API for retrieval and
the shared serializers for result fields, and keep tool inputs minimal (pinned
by `tests/architecture/test_mcp_surface.py`).

Keep SDK imports behind the CLI command (and lazy inside `create_mcp_server`
and `translate_mcp_errors`) so users can run other commands with the base
install. `create_mcp_server()` registers all tools centrally and forbids unknown
arguments on every tool's Pydantic argument model. Tool handlers raise
`UserInputError` or let `SiftdError` / `ValueError` propagate through
`translate_mcp_errors()` rather than raising `ToolError` directly at call sites.
`list_conversations` and `show` set `readOnlyHint=True` and `openWorldHint=False`;
`search` sets `readOnlyHint=True` and omits `openWorldHint` (MCP's open-world
default) so its advertised policy cannot go stale if config or the index changes
under a live server; retrieval tools disable opt-in search-log capture so
`readOnlyHint=True` stays truthful. State-mutating tools such as `tag` set
`readOnlyHint=False` and `openWorldHint=False`.

Successful tools return structured content and a text representation through
FastMCP. Stdout belongs to the protocol until the client closes stdin.

<!-- gen:begin modules -->
<sub>generated from module docstrings — run <code>./dev docs</code></sub>

| Module | Summary |
|--------|---------|
| [read.py](read.py) | MCP tools for listing conversations and following conversation or event IDs. |
| [search.py](search.py) | Expose the shared search operation as an MCP retrieval tool. |
| [server.py](server.py) | FastMCP server assembly and strict argument schema enforcement. |
| [tags.py](tags.py) | MCP tool for tagging the active session. |
<!-- gen:end -->
