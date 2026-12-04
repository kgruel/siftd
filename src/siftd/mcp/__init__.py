"""Local agent retrieval over Model Context Protocol stdio."""

import json
from collections.abc import Iterator
from contextlib import contextmanager

from siftd.api.conversations import AmbiguousPrefix
from siftd.errors import SiftdError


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
