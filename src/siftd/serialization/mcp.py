"""Budget-aware JSON projections and caveat envelopes for MCP tools."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal

from siftd.serialization.conversations import serialize_conversation_detail
from siftd.serialization.events import serialize_event_detail
from siftd.serialization.serve_fmt import render_list, render_search, serialize_caveats

if TYPE_CHECKING:
    from painted import Fidelity

MAX_RESULT_BYTES = 64 * 1024


def fits_result_budget(payload: dict[str, Any], *, max_bytes: int = MAX_RESULT_BYTES) -> bool:
    """Measure the structured result before FastMCP renders it for the client."""
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) <= max_bytes


def bounded_result(payload: dict[str, Any], *, max_bytes: int = MAX_RESULT_BYTES) -> dict[str, Any]:
    """Keep successful tool responses within the structured payload budget."""
    if not fits_result_budget(payload, max_bytes=max_bytes):
        raise ValueError(
            "Result exceeds 64 KiB. Request fewer hits or a smaller turn window, "
            "or omit expanded content."
        )
    return payload


def _attach_caveats(payload: dict[str, Any], caveats: list[dict[str, Any]]) -> dict[str, Any]:
    if caveats:
        payload["caveats"] = caveats
    return payload


def serialize_mcp_result(
    kind: Literal["search", "list", "conversation", "event"],
    data: Any,
    *,
    findings: Sequence[Any] = (),
    fidelity: Fidelity | None = None,
    chars: int | None = None,
    mode: str | None = None,
    max_bytes: int = MAX_RESULT_BYTES,
) -> dict[str, Any]:
    """Project an API result into a budget-checked MCP envelope with non-text caveats."""
    caveats = serialize_caveats([f for f in findings if getattr(f, "channel", None) != "text"])
    if kind == "search":
        if fidelity is None:
            raise ValueError("fidelity is required when serializing search results")
        payload = _attach_caveats(render_search(data, fidelity, mode=mode), caveats)
        if fits_result_budget(payload, max_bytes=max_bytes):
            return payload
        compact = _attach_caveats(render_search(data, fidelity, mode=mode, compact=True), caveats)
        return bounded_result(compact, max_bytes=max_bytes)
    if kind == "list":
        if fidelity is None:
            raise ValueError("fidelity is required when serializing list results")
        return bounded_result(_attach_caveats(render_list(data, fidelity), caveats), max_bytes=max_bytes)
    if kind == "conversation":
        return bounded_result(
            _attach_caveats(serialize_conversation_detail(data, fidelity=fidelity, chars=chars), caveats),
            max_bytes=max_bytes,
        )
    if kind == "event":
        return bounded_result(
            _attach_caveats(serialize_event_detail(data, chars=chars), caveats),
            max_bytes=max_bytes,
        )
    raise ValueError(f"Unknown MCP serialization kind: {kind!r}")
