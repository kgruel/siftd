# siftd.mcp

The client launches one stdio server per connection. All three tools use the
database selected at startup. Register tool handlers here and use the API for
retrieval and the shared serializers for result fields. Keep SDK imports behind
the CLI command so users can run other commands with the base install.

Successful tools return structured content and a text representation through
FastMCP. Stdout belongs to the protocol until the client closes stdin.

<!-- gen:begin modules -->
<sub>generated from module docstrings — run <code>./dev docs</code></sub>

| Module | Summary |
|--------|---------|
| [read.py](read.py) | MCP tools for listing conversations and following conversation or event IDs. |
| [search.py](search.py) | Expose the shared search operation as an MCP retrieval tool. |
<!-- gen:end -->
