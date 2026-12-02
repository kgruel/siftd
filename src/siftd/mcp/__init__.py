"""Local agent retrieval over Model Context Protocol stdio."""

import json
from typing import Any

# FastMCP also emits a text rendering for clients without structured results.
_MAX_RESULT_BYTES = 64 * 1024


def fits_result_budget(payload: dict[str, Any]) -> bool:
    """Measure the structured result before FastMCP renders it for the client."""
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) <= _MAX_RESULT_BYTES


def bounded_result(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep successful tool responses within the structured payload budget."""
    if not fits_result_budget(payload):
        raise ValueError(
            "Result exceeds 64 KiB. Request fewer hits or a smaller turn window, "
            "or omit expanded content."
        )
    return payload
