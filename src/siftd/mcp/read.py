"""MCP tools for listing conversations and following conversation or event IDs."""

import json
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from painted import Fidelity

from siftd.api import get_conversation, open_database
from siftd.api import list_conversations as _list_conversations
from siftd.api.caveats import Finding
from siftd.api.conversations import AmbiguousPrefix
from siftd.api.dispatch import Operation, execute_for_render
from siftd.api.events import get_event, resolve_show_id
from siftd.api.search import parse_turns_range
from siftd.dateparse import parse_date
from siftd.mcp import bounded_result
from siftd.serialization.conversations import serialize_conversation_detail
from siftd.serialization.serve_fmt import render_list, serialize_caveats


def _with_caveats(payload: dict[str, Any], findings: list[Finding]) -> dict[str, Any]:
    caveats = serialize_caveats([finding for finding in findings if finding.channel != "text"])
    if caveats:
        payload["caveats"] = caveats
    return payload


def _preview_content(
    payload: dict[str, Any], records: Iterable[dict[str, Any]], chars: int,
) -> dict[str, Any]:
    """Limit content strings while preserving the IDs needed for follow-up."""
    for record in records:
        for key in ("prompt", "content", "input", "result"):
            value = record.get(key)
            if isinstance(value, str) and len(value) > chars:
                record[key] = value[:chars - 1] + "…"
                payload["truncated"] = True
    return payload


def register_reads(server: FastMCP, db: Path) -> None:
    """Register the conversation discovery and follow-up tools."""

    @server.tool()
    def list_conversations(
        n: int = 10,
        workspace: str | None = None,
        workspace_id: str | None = None,
        model: str | None = None,
        since: str | None = None,
        before: str | None = None,
        tag: str | list[str] | None = None,
        all_tags: list[str] | None = None,
        no_tag: list[str] | None = None,
        tag_kind: list[str] | None = None,
        tool: str | None = None,
        tool_tag: str | None = None,
        oldest: bool = False,
    ) -> dict[str, Any]:
        """List up to n conversations (1–100), with full IDs for show.

        Filter by workspace or model substring, workspace ID, start date, tags, or tool.
        Dates accept ISO dates, timestamps, and relative periods such as 7d.
        tag matches any supplied tag, all_tags requires all, and no_tag excludes
        any supplied tag. tag_kind scopes tag matching to the supplied target
        kinds. Sorts newest first by default. Use search for content.
        """
        if not 1 <= n <= 100:
            raise ToolError("n must be between 1 and 100.")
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
                "workspace_id": workspace_id,
                "model": model,
                "since": parse_date(since),
                "before": parse_date(before),
                "tag": tag,
                "all_tags": all_tags,
                "no_tag": no_tag,
                "tag_kind": tag_kind,
                "tool": tool,
                "tool_tag": tool_tag,
                "oldest": oldest,
            },
            render_method="list",
            fidelity=fidelity,
            db=db,
        )
        rows, findings = execute_for_render(op)
        return bounded_result(_with_caveats(render_list(rows, fidelity), findings))

    @server.tool()
    def show(
        id: str,
        at_turn: int | None = None,
        turns: str = "-1:+1",
        from_end: bool = False,
        around: str | None = None,
        chars: int = 2000,
        tools: bool = False,
        tool_filter: str | None = None,
        thinking: bool = False,
        neighbors: bool = True,
        include_content: bool = True,
    ) -> dict[str, Any]:
        """Read a conversation or event by full ID or unambiguous prefix.

        For conversations choose one anchor: zero-based at_turn, from_end, or
        around (first phrase match). The default anchor is the first turn.
        turns sets inclusive offsets from the anchor and can span up to 20
        turns. The window gives zero-based first/last returned indices and the
        total turn count. Prefill at_turn with a search hit's turn_index.
        tools and thinking expand conversation detail. tool_filter selects
        failed calls ('errors') or a tool-name prefix. For events, neighbors
        and include_content control adjacent IDs and content blocks. Text
        fields are previewed to chars (1–10000) with truncation marked.
        """
        if not id.strip():
            raise ToolError("id must be a conversation or event ID or prefix.")
        if not 1 <= chars <= 10000:
            raise ToolError("chars must be between 1 and 10000.")
        try:
            with closing(open_database(db, read_only=True)) as conn:
                target = resolve_show_id(conn, id)
                if target is None:
                    raise ToolError(f"No conversation or event matches {id!r}.")
                kind, full_id = target
                if kind == "event":
                    if at_turn is not None or from_end or around is not None or turns != "-1:+1":
                        raise ToolError("Turn windows require a conversation ID.")
                    event = get_event(
                        full_id, conn=conn, include_content=include_content, include_neighbors=neighbors,
                    )
                    if event is None:
                        raise ToolError(f"Event not found: {full_id}")
                    payload = event.to_dict()
                    records = [*payload.get("content", []), payload.get("tool_call", {})]
                    return bounded_result(_preview_content(payload, records, chars))
        except AmbiguousPrefix as exc:
            raise ToolError(json.dumps(exc.to_dict())) from exc

        if sum((at_turn is not None, from_end, around is not None)) > 1:
            raise ToolError("Choose at most one of at_turn, from_end, and around.")
        start, end = parse_turns_range(turns)
        if end - start + 1 > 20:
            raise ToolError("turns may span at most 20 turns.")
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
                "tool_filter": tool_filter,
            },
            render_method="detail",
            fidelity=fidelity,
            db=db,
        )
        detail, findings = execute_for_render(op)
        if detail is None:
            raise ToolError(f"Conversation not found: {full_id}")
        payload = serialize_conversation_detail(detail, fidelity=fidelity)
        assert detail.turn_window is not None
        window_start, total_turns = detail.turn_window
        payload["window"] = {
            "start": window_start if detail.turns else None,
            "end": window_start + len(detail.turns) - 1 if detail.turns else None,
            "total_turns": total_turns,
        }
        records = (record for turn in payload["turns"] for record in (turn, *turn["narrative"]))
        _preview_content(payload, records, chars)
        return bounded_result(_with_caveats(payload, findings))
