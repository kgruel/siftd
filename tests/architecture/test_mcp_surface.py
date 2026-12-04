"""The MCP tool surface is intentionally small; each tool's inputs are enumerated.

Direct-exposure MCP clients pay schema tokens for every tool and parameter on
every turn. Keeping the MCP surface to the 80% retrieval case prevents CLI
flag creep from bloating tool schemas, and centralizing error translation in
``siftd.mcp.translate_mcp_errors`` prevents ``ToolError`` / ``UserInputError``
/ ``ValueError`` drift across tool modules.

The input allowlist is shrink-only.
"""

import ast
import asyncio
from pathlib import Path

from architecture.support import SRC, source_files
from mcp.server.fastmcp import FastMCP

from siftd.domain.search_types import MCP_RETRIEVAL_TOOLS
from siftd.mcp.read import register_reads
from siftd.mcp.search import register_search
from siftd.mcp.tags import register_tags
from siftd.storage.tags import is_derivative_tool_call

TOOL_INPUTS: dict[str, frozenset[str]] = {
    "search": frozenset({"q", "workspace", "since", "before", "tag", "n", "view"}),
    "list_conversations": frozenset({"n", "workspace", "model", "since", "before", "tag"}),
    "show": frozenset({"id", "at_turn", "around", "from_end", "turns", "chars", "tools", "thinking"}),
    "tag": frozenset({"tags", "exchange"}),
}

READ_ONLY_TOOLS = MCP_RETRIEVAL_TOOLS
WRITE_TOOLS = frozenset({"tag"})


def _registered_tools():
    server = FastMCP("siftd")
    dummy_db = Path("/nonexistent/siftd.db")
    register_search(server, dummy_db)
    register_reads(server, dummy_db)
    register_tags(server, dummy_db)
    return {tool.name: tool for tool in asyncio.run(server.list_tools())}


def test_mcp_tool_inputs_match_allowlist():
    tools = _registered_tools()
    assert set(tools) == set(TOOL_INPUTS)
    for name, allowed in TOOL_INPUTS.items():
        actual = set(tools[name].inputSchema.get("properties", {}))
        extra = sorted(actual - allowed)
        missing = sorted(allowed - actual)
        assert not extra, f"MCP tool {name!r} gained unapproved inputs: {extra}"
        assert not missing, f"drop {missing} from TOOL_INPUTS[{name!r}]: no longer in schema"


def test_mcp_retrieval_tools_have_readonly_annotations():
    tools = _registered_tools()
    for name in READ_ONLY_TOOLS:
        tool = tools[name]
        assert tool.title, f"MCP tool {name!r} must set a title"
        assert tool.annotations is not None, f"MCP tool {name!r} must set ToolAnnotations"
        assert tool.annotations.title == tool.title
        assert tool.annotations.readOnlyHint is True, f"MCP tool {name!r} must set readOnlyHint=True"
        assert tool.annotations.openWorldHint is False, f"MCP tool {name!r} must set openWorldHint=False"


def test_mcp_write_tools_have_non_readonly_annotations():
    tools = _registered_tools()
    assert READ_ONLY_TOOLS | WRITE_TOOLS == set(tools)
    for name in WRITE_TOOLS:
        tool = tools[name]
        assert tool.title, f"MCP tool {name!r} must set a title"
        assert tool.annotations is not None, f"MCP tool {name!r} must set ToolAnnotations"
        assert tool.annotations.title == tool.title
        assert tool.annotations.readOnlyHint is False, f"MCP tool {name!r} must set readOnlyHint=False"
        assert tool.annotations.openWorldHint is False, f"MCP tool {name!r} must set openWorldHint=False"


def test_mcp_tool_modules_translate_errors_centrally():
    """Only siftd.mcp.__init__ may import or raise ToolError."""
    offenders: list[str] = []
    for path in source_files(SRC / "mcp"):
        if path.name == "__init__.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and any(alias.name == "ToolError" for alias in node.names):
                offenders.append(f"{path.relative_to(SRC)}:{node.lineno}")
            elif isinstance(node, ast.Name) and node.id == "ToolError":
                offenders.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert not offenders, (
        f"ToolError referenced outside siftd/mcp/__init__.py: {offenders}. "
        "Raise UserInputError (or let SiftdError/ValueError propagate) through translate_mcp_errors()."
    )


def test_allowlist_only_shrinks():
    assert {name: set(inputs) for name, inputs in TOOL_INPUTS.items()} == {
        "search": {"q", "workspace", "since", "before", "tag", "n", "view"},
        "list_conversations": {"n", "workspace", "model", "since", "before", "tag"},
        "show": {"id", "at_turn", "around", "from_end", "turns", "chars", "tools", "thinking"},
        "tag": {"tags", "exchange"},
    }, "TOOL_INPUTS is shrink-only: new MCP tool inputs require explicit review."


def test_mcp_retrieval_tools_match_derivative_detector():
    """Every registered read-only MCP tool is detected as derivative; write tools are not."""
    tools = _registered_tools()
    registered_readonly = {
        name
        for name, tool in tools.items()
        if tool.annotations is not None and tool.annotations.readOnlyHint is True
    }
    assert registered_readonly == MCP_RETRIEVAL_TOOLS

    for name in registered_readonly:
        assert is_derivative_tool_call(f"mcp__siftd__{name}", {}), name
        assert is_derivative_tool_call(f"siftd_{name}", {}), name
        assert is_derivative_tool_call("codemode", {"code": f"await tools.mcp__siftd__{name}({{}})"}), name

    for name in WRITE_TOOLS:
        assert not is_derivative_tool_call(f"mcp__siftd__{name}", {}), name
        assert not is_derivative_tool_call(f"siftd_{name}", {}), name
        assert not is_derivative_tool_call("codemode", {"code": f"await tools.mcp__siftd__{name}({{}})"}), name
