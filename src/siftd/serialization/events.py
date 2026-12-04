"""JSON serialization for event detail.

The shape is owned by EventDetail.to_dict() in siftd.api.events; this
module is a thin pass-through so serve and CLI consumers go through the
expected serialization layer for indirection.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from siftd.api.events import EventDetail


def serialize_event_detail(
    detail: EventDetail,
    *,
    chars: int | None = None,
) -> dict[str, Any]:
    """Serialize an EventDetail to a JSON-safe dict.

    Delegates to EventDetail.to_dict() so the shape stays in one place.
    When *chars* is provided, text fields are previewed to *chars* and
    ``truncated`` is set if any changed.
    """
    payload = detail.to_dict()
    if chars is not None and chars > 0:
        from siftd.serialization.narrative import preview_fields

        records: list[dict[str, Any]] = [
            *payload.get("content", []),
            *payload.get("tool_calls", []),
        ]
        if isinstance(payload.get("tool_call"), dict):
            records.append(payload["tool_call"])
        preview_fields(payload, records, chars)
    return payload
