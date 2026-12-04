"""MCP tools for listing conversations and following conversation or event IDs."""

from contextlib import closing
from pathlib import Path
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from painted import Fidelity
from pydantic import Field

from siftd.api import get_conversation, open_database
from siftd.api import list_conversations as _list_conversations
from siftd.api.caveats import Finding
from siftd.api.dispatch import Operation, execute_for_render
from siftd.api.events import get_event, resolve_show_id
from siftd.api.search import parse_turns_range
from siftd.dateparse import DATE_VOCABULARY, parse_date
from siftd.domain.search_types import MCP_TOOL_LIST_CONVERSATIONS, MCP_TOOL_SHOW
from siftd.errors import UserInputError
from siftd.mcp import bounded_result, translate_mcp_errors
from siftd.serialization.conversations import serialize_conversation_detail
from siftd.serialization.events import serialize_event_detail
from siftd.serialization.serve_fmt import render_list, serialize_caveats


def _with_caveats(payload: dict[str, Any], findings: list[Finding]) -> dict[str, Any]:
    caveats = serialize_caveats([finding for finding in findings if finding.channel != "text"])
    if caveats:
        payload["caveats"] = caveats
    return payload


def register_reads(server: FastMCP, db: Path) -> None:
    """Register the conversation discovery and follow-up tools."""

    @server.tool(
        name=MCP_TOOL_LIST_CONVERSATIONS,
        title="List conversations",
        annotations=ToolAnnotations(
            title="List conversations",
            readOnlyHint=True,
            openWorldHint=False,
        ),
    )
    def list_conversations(
        n: Annotated[
            int,
            Field(ge=1, le=100, description="Maximum number of conversations to return (1-100)."),
        ] = 10,
        workspace: Annotated[str | None, Field(description="Workspace path or name filter.")] = None,
        model: Annotated[str | None, Field(description="Model name filter.")] = None,
        since: Annotated[str | None, Field(description=f"Inclusive start bound. {DATE_VOCABULARY}.")] = None,
        before: Annotated[str | None, Field(description=f"Exclusive end bound. {DATE_VOCABULARY}.")] = None,
        tag: Annotated[list[str] | None, Field(description="Match any of these tags.")] = None,
    ) -> dict[str, Any]:
        """List up to n conversations newest first, with full IDs for show. Use search for content."""
        with translate_mcp_errors():
            if not 1 <= n <= 100:
                raise UserInputError("n must be between 1 and 100.")
            fidelity = Fidelity(depth=3)
            op = Operation(
                path="/api/v1/conversations",
                method="GET",
                fn=_list_conversations,
                params={
                    "db_path": db,
                    "fidelity": fidelity,
                    "n": n,
                    "workspace": workspace,
                    "model": model,
                    "since": parse_date(since),
                    "before": parse_date(before),
                    "tag": tag,
                },
                render_method="list",
                fidelity=fidelity,
                db=db,
            )
            rows, findings = execute_for_render(op)
            return bounded_result(_with_caveats(render_list(rows, fidelity), findings))

    @server.tool(
        name=MCP_TOOL_SHOW,
        title="Show conversation or event",
        annotations=ToolAnnotations(
            title="Show conversation or event",
            readOnlyHint=True,
            openWorldHint=False,
        ),
    )
    def show(
        id: Annotated[str, Field(description="Full or unambiguous prefix of a conversation or event ULID.")],
        at_turn: Annotated[int | None, Field(ge=0, description="Zero-based turn index to anchor the window on.")] = None,
        around: Annotated[str | None, Field(description="Anchor the window on the first turn matching this phrase.")] = None,
        from_end: Annotated[bool, Field(description="Anchor the window at the end of the conversation.")] = False,
        turns: Annotated[
            str | None,
            Field(description="Inclusive turn offsets relative to the anchor, such as -1:+1 (defaults to -1:+1, max 20 turns)."),
        ] = None,
        chars: Annotated[
            int,
            Field(ge=1, le=10000, description="Maximum characters per text field before truncation (1-10000)."),
        ] = 2000,
        tools: Annotated[bool, Field(description="Include tool call inputs and results in the narrative.")] = False,
        thinking: Annotated[bool, Field(description="Include model thinking blocks in the narrative.")] = False,
    ) -> dict[str, Any]:
        """Read a conversation turn window or an individual event by full ID or unambiguous prefix."""
        with translate_mcp_errors():
            if not id.strip():
                raise UserInputError("id must be a conversation or event ID or prefix.")
            if not 1 <= chars <= 10000:
                raise UserInputError("chars must be between 1 and 10000.")

            with closing(open_database(db, read_only=True)) as conn:
                target = resolve_show_id(conn, id)
                if target is None:
                    raise UserInputError(f"No conversation or event matches {id!r}.")
                kind, full_id = target
                if kind == "event":
                    if at_turn is not None or from_end or around is not None or turns is not None:
                        raise UserInputError("Turn windows require a conversation ID.")
                    event = get_event(
                        full_id, conn=conn, include_content=True, include_neighbors=True,
                    )
                    if event is None:
                        raise UserInputError(f"Event not found: {full_id}")
                    return bounded_result(serialize_event_detail(event, chars=chars))

            if sum((at_turn is not None, from_end, around is not None)) > 1:
                raise UserInputError("Choose at most one of at_turn, from_end, and around.")
            start, end = parse_turns_range("-1:+1" if turns is None else turns)
            if end - start + 1 > 20:
                raise UserInputError("turns may span at most 20 turns.")
            anchor, anchor_value = "from_start", None
            if at_turn is not None:
                anchor, anchor_value = "at_turn", at_turn
            elif around is not None:
                anchor, anchor_value = "around", around
            elif from_end:
                anchor = "from_end"

            visible = {"text"}
            if tools:
                visible.add("tools")
            if thinking:
                visible.add("thinking")
            fidelity = Fidelity(depth=3, visible=frozenset(visible))
            op = Operation(
                path=f"/api/v1/conversations/{full_id}",
                method="GET",
                fn=get_conversation,
                params={
                    "id": full_id,
                    "db_path": db,
                    "fidelity": fidelity,
                    "anchor": anchor,
                    "anchor_value": anchor_value,
                    "window_start": start,
                    "window_end": end,
                },
                render_method="detail",
                fidelity=fidelity,
                db=db,
            )
            detail, findings = execute_for_render(op)
            if detail is None:
                raise UserInputError(f"Conversation not found: {full_id}")
            payload = serialize_conversation_detail(detail, fidelity=fidelity, chars=chars)
            return bounded_result(_with_caveats(payload, findings))
