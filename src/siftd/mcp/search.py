"""Expose the shared search operation as an MCP retrieval tool."""

from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from painted import Fidelity
from pydantic import Field

from siftd.api import embeddings_available
from siftd.api.dispatch import Operation, execute_for_render
from siftd.api.search import EmbeddingsRequiredError, resolve_search_mode, search_view
from siftd.dateparse import DATE_VOCABULARY, parse_date
from siftd.errors import UserInputError
from siftd.mcp import bounded_result, fits_result_budget
from siftd.paths import db_path, embeddings_db_path
from siftd.serialization.serve_fmt import render_search, serialize_caveats

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP


def register_search(server: "FastMCP", db: Path) -> None:
    """Register search against the server's selected database."""

    # The configured vector index belongs to the configured conversation database.
    embed_db = embeddings_db_path() if db.resolve() == db_path().resolve() else None

    @server.tool()
    def search(
        q: Annotated[str, Field(description="Search query. Leave empty to enumerate tagged elements by workspace, date, and tag kind.")] = "",
        workspace: Annotated[str | None, Field(description="Workspace path or name filter.")] = None,
        n: Annotated[int, Field(ge=1, le=50, description="Maximum number of returned matches.")] = 10,
        view: Annotated[
            Literal["chunks", "thread", "conversations"],
            Field(description="Return matching chunks, threads grouped by relevance, or conversation summaries."),
        ] = "chunks",
        mode: Annotated[
            Literal["auto", "fts", "semantic", "hybrid"],
            Field(description="Auto uses hybrid when embeddings are available and keyword search otherwise."),
        ] = "auto",
        model: Annotated[str | None, Field(description="Model name filter.")] = None,
        since: Annotated[str | None, Field(description=f"Inclusive start bound. {DATE_VOCABULARY}.")] = None,
        before: Annotated[str | None, Field(description=f"Exclusive end bound. {DATE_VOCABULARY}.")] = None,
        tag: Annotated[list[str] | None, Field(description="Match any of these tags.")] = None,
        all_tags: Annotated[list[str] | None, Field(description="Require all of these tags.")] = None,
        no_tag: Annotated[list[str] | None, Field(description="Exclude results with any of these tags.")] = None,
        tag_kind: Annotated[list[str] | None, Field(description="Filter by tag target kind.")] = None,
        tool: Annotated[str | None, Field(description="Require this tool in the conversation.")] = None,
        tool_tag: Annotated[str | None, Field(description="Require a tool call with this tag.")] = None,
        exclude_active: Annotated[bool, Field(description="Exclude active sessions from ranked searches.")] = True,
        include_derivative: Annotated[bool, Field(description="Include derivative conversations in ranked searches.")] = False,
        around: Annotated[str | None, Field(description="Anchor a chunks-view context window on this phrase.")] = None,
        turns: Annotated[str | None, Field(description="Inclusive offsets relative to around, such as -1:+1.")] = None,
        full: Annotated[bool, Field(description="Include full matching exchanges in chunks view.")] = False,
        sort: Annotated[
            Literal["score", "time"], Field(description="Sort by score, or by time in chunks view.")
        ] = "score",
        select: Annotated[
            Literal["all", "first"], Field(description="Return all matches or the earliest relevant match.")
        ] = "all",
        threshold: Annotated[float | None, Field(description="Minimum score for returned matches.")] = None,
        recall: Annotated[int | None, Field(gt=0, description="Maximum FTS candidates for hybrid ranking.")] = None,
        rerank: Annotated[
            Literal["mmr", "relevance"], Field(description="Diversify semantic results or rank by relevance.")
        ] = "mmr",
        lambda_: Annotated[
            float, Field(ge=0, le=1, description="MMR weight. 0 favors diversity and 1 favors relevance.")
        ] = 0.7,
        recency: Annotated[
            bool, Field(description="Boost recently started conversations in semantic ranking.")
        ] = False,
        recency_half_life: Annotated[
            float, Field(gt=0, description="Days for the recency boost to decay by half.")
        ] = 30.0,
        recency_max_boost: Annotated[
            float, Field(ge=1, description="Maximum multiplier when recency boosting is enabled.")
        ] = 1.15,
        raw_fts: Annotated[bool, Field(description="Interpret the query as FTS5 syntax for keyword matching.")] = False,
    ) -> dict[str, Any]:
        """Search ingested conversations and follow a match with its conversation ID and turn index."""
        facet_only = not q.strip()
        if facet_only and not (tag or all_tags):
            raise UserInputError("Provide a search query or a tag filter (tag or all_tags).")
        if facet_only and (
            model or no_tag or tool or tool_tag or not exclude_active or include_derivative
            or view == "thread" or mode != "auto" or full or sort != "score" or select != "all"
            or threshold is not None or recall is not None or rerank != "mmr" or lambda_ != 0.7
            or recency or recency_half_life != 30.0 or recency_max_boost != 1.15 or raw_fts
        ):
            raise UserInputError(
                "Tag enumeration accepts tag, all_tags, tag_kind, workspace, since, before, n, "
                "and chunks or conversations view. Supply q to use ranked search options."
            )
        if (around is not None or turns is not None) and (view != "chunks" or facet_only):
            raise UserInputError("Phrase context requires a search query and the chunks view.")
        if around is not None and turns is None:
            turns = "-1:+1"

        resolved_mode = "tags"
        if not facet_only:
            if embed_db is None and mode in {"hybrid", "semantic"}:
                raise UserInputError(
                    "This database has no configured embedding index. Use auto or fts, "
                    "or configure db.path and embed.db_path for this corpus."
                )
            has_embeddings = mode != "fts" and embed_db is not None and embed_db.exists() and embeddings_available()
            try:
                resolved_mode = resolve_search_mode(mode, has_embeddings=has_embeddings)
            except EmbeddingsRequiredError as exc:
                raise UserInputError(
                    f"{exc}. Choose auto or fts, or configure an embedding backend and run 'siftd embed'."
                ) from exc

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
                "requested_mode": mode,
                "workspace": workspace,
                "model": model,
                "since": parse_date(since),
                "before": parse_date(before),
                "tag": tag,
                "all_tags": all_tags,
                "no_tag": no_tag,
                "tag_kind": tag_kind,
                "tool": tool,
                "tool_tag": tool_tag,
                "exclude_active": exclude_active,
                "include_derivative": include_derivative,
                "view": view,
                "around": around,
                "turns": turns,
                "full": full,
                "sort": sort,
                "select": select,
                "threshold": threshold,
                "recall": recall,
                "rerank": rerank,
                "lambda_": lambda_,
                "recency": recency,
                "recency_half_life": recency_half_life,
                "recency_max_boost": recency_max_boost,
                "raw_fts": raw_fts,
                "issuer": "agent",
            },
            render_method="search",
            fidelity=Fidelity(),
            db=db,
        )
        result, findings = execute_for_render(op)
        output = render_search(result, op.fidelity, mode=resolved_mode)
        if output["view"] == "thread":
            # Preserve the search recipe's ordering while enforcing the MCP row limit.
            output["tier1"] = output["tier1"][:n]
            output["tier2"] = output["tier2"][: n - len(output["tier1"])]
            output["result_count"] = len(output["tier1"]) + len(output["tier2"])
        output["caveats"] = serialize_caveats([finding for finding in findings if finding.channel != "text"])
        if fits_result_budget(output):
            return output

        # Keep every hit addressable when its exchanges or references exceed the budget.
        output["truncated"] = True
        for group in ("results", "tier1", "tier2"):
            for row in output.get(group, []):
                compact = {
                    key: row[key] for key in ("conversation_id", "event_id", "turn_index", "score", "max_score")
                    if key in row
                }
                excerpt_key = "best_excerpt" if "best_excerpt" in row else "text"
                compact[excerpt_key] = row[excerpt_key][:200]
                row.clear()
                row.update(compact)
        return bounded_result(output)
