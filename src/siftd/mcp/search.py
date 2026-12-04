"""Expose the shared search operation as an MCP retrieval tool."""

from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from mcp.types import ToolAnnotations
from painted import Fidelity
from pydantic import Field

from siftd.api import embeddings_available
from siftd.api.dispatch import Operation, execute_for_render
from siftd.api.search import resolve_search_mode, search_view
from siftd.dateparse import DATE_VOCABULARY, parse_date
from siftd.domain.search_types import MCP_TOOL_SEARCH
from siftd.errors import UserInputError
from siftd.mcp import bounded_result, fits_result_budget, translate_mcp_errors
from siftd.paths import db_path, embeddings_db_path
from siftd.serialization.serve_fmt import render_search, serialize_caveats

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP


def register_search(server: "FastMCP", db: Path) -> None:
    """Register search against the server's selected database."""

    # The configured vector index belongs to the configured conversation database.
    embed_db = embeddings_db_path() if db.resolve() == db_path().resolve() else None

    @server.tool(
        name=MCP_TOOL_SEARCH,
        title="Search conversations",
        annotations=ToolAnnotations(
            title="Search conversations",
            readOnlyHint=True,
            openWorldHint=False,
        ),
    )
    def search(
        q: Annotated[str, Field(description="Search query.")],
        workspace: Annotated[str | None, Field(description="Workspace path or name filter.")] = None,
        since: Annotated[str | None, Field(description=f"Inclusive start bound. {DATE_VOCABULARY}.")] = None,
        before: Annotated[str | None, Field(description=f"Exclusive end bound. {DATE_VOCABULARY}.")] = None,
        tag: Annotated[list[str] | None, Field(description="Match any of these tags.")] = None,
        n: Annotated[
            int,
            Field(
                ge=1,
                le=50,
                description="Maximum number of returned matches (or minimum candidate pool in thread view).",
            ),
        ] = 10,
        view: Annotated[
            Literal["chunks", "thread", "conversations"],
            Field(description="Return matching chunks, threads grouped by relevance, or conversation summaries."),
        ] = "chunks",
    ) -> dict[str, Any]:
        """Search ingested conversations and follow a match with its conversation ID and turn index."""
        with translate_mcp_errors():
            if not q.strip():
                raise UserInputError("Provide a non-empty search query.")

            has_embeddings = embed_db is not None and embed_db.exists() and embeddings_available()
            resolved_mode = resolve_search_mode("auto", has_embeddings=has_embeddings)

            op = Operation(
                path="/api/v1/search",
                method="GET",
                fn=search_view,
                params={
                    "q": q,
                    "db_path": db,
                    "embed_db": embed_db,
                    "n": n,
                    "mode": resolved_mode,
                    "requested_mode": "auto",
                    "workspace": workspace,
                    "since": parse_date(since),
                    "before": parse_date(before),
                    "tag": tag,
                    "view": view,
                    "issuer": "agent",
                },
                render_method="search",
                fidelity=Fidelity(),
                db=db,
            )
            result, findings = execute_for_render(op)
            caveats = serialize_caveats([finding for finding in findings if finding.channel != "text"])
            output = render_search(result, op.fidelity, mode=resolved_mode)
            output["caveats"] = caveats
            if fits_result_budget(output):
                return output

            compact_output = render_search(result, op.fidelity, mode=resolved_mode, compact=True)
            compact_output["caveats"] = caveats
            return bounded_result(compact_output)
