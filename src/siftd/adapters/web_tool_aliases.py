"""Canonical aliases shared by the web-chat decoders."""

COMMON_WEB_TOOL_ALIASES = {
    "python": "code.execute",
    "canmore.create_textdoc": "document.write",
    "canmore.update_textdoc": "document.write",
    "canmore.comment_textdoc": "document.write",
    "canmore.delete_textdoc": "document.write",
}

CHATGPT_WEB_TOOL_ALIASES = {
    **COMMON_WEB_TOOL_ALIASES,
    "web.run": "search.web",
    "browser": "search.web",
}

CLAUDE_WEB_TOOL_ALIASES = {
    **COMMON_WEB_TOOL_ALIASES,
    "ToolSearch": "tool.search",
}
