"""Local agent retrieval over Model Context Protocol stdio."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from siftd.api.conversations import AmbiguousPrefix
from siftd.errors import SiftdError
from siftd.serialization.mcp import (
    MAX_RESULT_BYTES as _MAX_RESULT_BYTES,
)
from siftd.serialization.mcp import (
    bounded_result as _bounded_result,
)
from siftd.serialization.mcp import (
    fits_result_budget as _fits_result_budget,
)


@contextmanager
def translate_mcp_errors() -> Iterator[None]:
    """Translate user-facing application and validation errors into MCP ToolError."""
    from mcp.server.fastmcp.exceptions import ToolError

    try:
        yield
    except AmbiguousPrefix as exc:
        raise ToolError(json.dumps(exc.to_dict())) from exc
    except SiftdError as exc:
        raise ToolError(exc.wire_message) from exc
    except (ValueError, FileNotFoundError) as exc:
        raise ToolError(str(exc)) from exc


def fits_result_budget(payload: dict[str, Any]) -> bool:
    """Measure the structured result before FastMCP renders it for the client."""
    return _fits_result_budget(payload, max_bytes=_MAX_RESULT_BYTES)


def bounded_result(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep successful tool responses within the structured payload budget."""
    return _bounded_result(payload, max_bytes=_MAX_RESULT_BYTES)
