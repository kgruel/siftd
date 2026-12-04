"""FastMCP server assembly and strict argument schema enforcement."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _forbid_extra_tool_arguments(tool: Any) -> None:
    """Reject unknown arguments on a registered FastMCP tool and name accepted ones."""
    from pydantic import ConfigDict, model_validator

    orig_model = tool.fn_metadata.arg_model
    accepted = tuple(info.alias or name for name, info in orig_model.model_fields.items())
    accepted_set = frozenset(accepted)
    accepted_text = ", ".join(accepted)
    tool_name = tool.name

    @model_validator(mode="before")
    @classmethod
    def _reject_unknown_arguments(cls: Any, data: Any) -> Any:
        if isinstance(data, dict):
            unknown = sorted(set(data) - accepted_set)
            if unknown:
                names = ", ".join(unknown)
                raise ValueError(
                    f"Unknown argument(s) for {tool_name}: {names}. "
                    f"Accepted arguments: {accepted_text}."
                )
        return data

    strict_model = type(
        orig_model.__name__,
        (orig_model,),
        {
            "__module__": orig_model.__module__,
            "model_config": ConfigDict(arbitrary_types_allowed=True, extra="forbid"),
            "_reject_unknown_arguments": _reject_unknown_arguments,
        },
    )
    tool.fn_metadata.arg_model = strict_model
    tool.parameters = strict_model.model_json_schema(by_alias=True)


def create_mcp_server(db: Path, *, instructions: str | None = None) -> Any:
    """Build the siftd FastMCP server against *db* with strict tool argument schemas."""
    from mcp.server.fastmcp import FastMCP

    from siftd.mcp.read import register_reads
    from siftd.mcp.search import register_search
    from siftd.mcp.tags import register_tags

    server = FastMCP("siftd", instructions=instructions)
    register_search(server, db)
    register_reads(server, db)
    register_tags(server, db)
    for tool in server._tool_manager.list_tools():
        _forbid_extra_tool_arguments(tool)
    return server
