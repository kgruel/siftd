"""MCP tool for tagging the active session."""

from contextlib import closing
from pathlib import Path
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from siftd.api import create_database
from siftd.api.sessions import detect_current_session, queue_tag
from siftd.api.tags import validate_tag_name
from siftd.errors import UserInputError
from siftd.mcp import translate_mcp_errors


def register_tags(server: FastMCP, db: Path) -> None:
    """Register the session tagging tool."""

    @server.tool(
        title="Tag current session",
        annotations=ToolAnnotations(
            title="Tag current session",
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def tag(
        tags: Annotated[
            list[str],
            Field(min_length=1, description="Tag name(s) to apply (e.g. ['decision:auth'])."),
        ],
        exchange: Annotated[
            int | None,
            Field(
                ge=1,
                description="Optional 1-based exchange index to tag instead of the whole conversation.",
            ),
        ] = None,
    ) -> dict[str, Any]:
        """Queue tags on the current registered session to be applied at ingest."""
        with translate_mcp_errors():
            if not tags:
                raise UserInputError("Provide at least one tag name.")
            cleaned = [validate_tag_name(t) for t in tags]

            session_id = detect_current_session(db=db)
            if session_id is None:
                raise UserInputError(
                    "No active session is registered for this workspace. "
                    "Session tagging requires the session-start hook "
                    "(run `siftd install plugin` or `siftd register`)."
                )

            entity_type = "exchange" if exchange is not None else "conversation"
            queued: list[str] = []
            already_queued: list[str] = []
            with closing(create_database(db)) as conn:
                for tag_name in cleaned:
                    row_id = queue_tag(
                        conn,
                        session_id,
                        tag_name,
                        entity_type=entity_type,
                        exchange_index=exchange,
                        commit=False,
                    )
                    if row_id is not None:
                        queued.append(tag_name)
                    else:
                        already_queued.append(tag_name)
                conn.commit()

            payload: dict[str, Any] = {
                "session_id": session_id,
                "entity_type": entity_type,
                "queued": queued,
                "already_queued": already_queued,
            }
            if exchange is not None:
                payload["exchange"] = exchange
            return payload
