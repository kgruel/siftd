"""Shared retrieval tool vocabulary for MCP registration and derivative detection."""

MCP_TOOL_SEARCH: str = "search"
MCP_TOOL_LIST_CONVERSATIONS: str = "list_conversations"
MCP_TOOL_SHOW: str = "show"
MCP_RETRIEVAL_TOOLS: frozenset[str] = frozenset({
    MCP_TOOL_SEARCH,
    MCP_TOOL_LIST_CONVERSATIONS,
    MCP_TOOL_SHOW,
})
