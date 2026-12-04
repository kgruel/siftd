"""CLI handler for 'siftd embed' — build and inspect the semantic-search index.

Not an Operation: `siftd embed` mutates/reads machine-local derived state (the
embeddings DB) with the local key — there is nothing to delegate and no wire path,
unlike search's shared-data query surface. Imports flow only through ``siftd.api``.
"""

import argparse
from pathlib import Path
from time import perf_counter

from siftd.cli._common import embedding_awaiting_message, embedding_egress_notice, resolve_db
from siftd.output import fmt_bytes, fmt_count, fmt_duration, fmt_timestamp, status
from siftd.output.live import chrome_line
from siftd.paths import resolve_embed_db


def cmd_embed(args) -> int:
    """Build or inspect the embeddings index for semantic search."""
    from siftd.api import embeddings_available

    db = resolve_db(args)
    embed_db = resolve_embed_db(
        db, Path(args.embed_db).expanduser() if args.embed_db else None
    )
    if embed_db is None:
        status.error(
            "Alternate --db has no paired embeddings database.",
            hint="Pass --embed-db PATH alongside --db, or set db.path and embed.db_path in config.",
        )
        return 1

    if getattr(args, "clear", False):
        from siftd.api import clear_index

        res = clear_index(embed_db_path=embed_db, db_path=db)
        if args.json:
            import json

            print(json.dumps(res, indent=2))
        elif res["cleared"]:
            status.confirm(
                f"Cleared embeddings index at {embed_db} ({fmt_bytes(res['bytes_freed'])} freed)."
            )
        else:
            status.info(f"No embeddings index at {embed_db}.")
        return 0

    if args.status:
        return _embed_status(args, db, embed_db)

    if not db.exists():
        status.db_missing(db)
        return 1

    # Cheap availability gate (no DB read, no model load). The precise reason is
    # available via `siftd embed --status`.
    if not embeddings_available():
        from siftd.api import embedding_status

        st = embedding_status()
        status.error(
            st.reason if not st.usable else "No embedding backend is configured.",
            hint=(
                "Configure a provider (e.g. 'siftd config set embed.backend voyage' + embed.api_key, "
                "or 'ollama'), or install the local runtime with 'siftd install embed-local' and "
                "set 'embed.backend = fastembed'."
            ),
        )
        return 1

    from siftd.api import build_index
    from siftd.output.progress_view import ProgressConsumer

    started = perf_counter()
    consumer = ProgressConsumer(shape="bars", plain=chrome_line)
    try:
        with consumer, embedding_egress_notice(embed_db, rebuild=args.rebuild):
            result = build_index(
                db_path=db,
                embed_db_path=embed_db,
                rebuild=args.rebuild,
                verbose=True,
                on_progress=consumer.feed,
                allow_download=True,
            )
    except FileNotFoundError as e:
        status.error(str(e), hint="Run 'siftd ingest' to create it.")
        return 1
    except (RuntimeError, ValueError) as e:
        # Builtin raises from the build (backend/network wrappers). Taxonomy
        # errors (IncrementalCompatError, EmbeddingConfigError) escape to the
        # main() backstop, which renders them identically.
        status.error(str(e))
        return 1

    elapsed = fmt_duration(perf_counter() - started)
    added = result["chunks_added"]
    removed = result["chunks_removed"]
    pruned = result["conversations_pruned"]
    total = result["total_chunks"]

    if added == 0 and removed == 0:
        status.confirm(f"Index is up to date. ({fmt_count(total)} chunks)")
        return 0

    parts: list[str] = []
    if added:
        parts.append(f"{fmt_count(added)} chunk(s) added")
    if removed:
        parts.append(f"{fmt_count(removed)} chunk(s) removed")
    if pruned:
        parts.append(f"{pruned} conversation(s) pruned")
    status.confirm(
        f"{', '.join(parts)}. Index has {fmt_count(total)} chunks in {elapsed}."
    )
    return 0


def _embed_status(args, db: Path, embed_db: Path) -> int:
    """Render the ``--status`` overview: configured backend + built-index stats."""
    from siftd.api import embed_status

    report = embed_status(db_path=db, embed_db_path=embed_db)

    if args.json:
        import json
        from dataclasses import asdict

        print(json.dumps(asdict(report), indent=2))
        return 0

    from painted import Style

    from siftd.output.listing import print_definitions, print_heading
    from siftd.output.theme import domain_styles

    ds = domain_styles()

    def cell(value: object, style: Style | None = None) -> list[tuple[str, Style | None]]:
        return [(str(value), style)]

    print_heading("Embedding backend")
    backend_label = report.configured_backend or "none"
    if not report.configured_usable:
        backend_label = f"{backend_label} (not usable)"
    print_definitions([
        ("Configured", cell(backend_label)),
        ("Status", cell(report.configured_reason)),
    ])

    print()
    print_heading("Index")
    if report.total_chunks == 0:
        # Unbuilt, or built but empty (no chunks) — an incremental embed suffices; this is
        # never a rebuild situation, so don't surface schema/needs_rebuild here.
        print_definitions([
            ("Location", cell(embed_db)),
            ("State", cell("not built")),
            ("Conversations", cell(report.conversations_total, ds.metric)),
        ])
        status.info("Run 'siftd embed' to build the index.")
        return 0

    for issue in report.compat:
        emit = status.info if issue.remedy.severity == "info" else status.warning
        emit(issue.message, hint=issue.hint)

    stored = report.stored_backend or "unknown"
    if report.stored_model:
        stored = f"{stored} ({report.stored_model})"
    dim = report.stored_dimension if report.stored_dimension is not None else "?"

    chunk_breakdown = ", ".join(
        f"{ctype} {fmt_count(cnt)}"
        for ctype, cnt in sorted(report.chunk_counts.items())
    )
    coverage = (
        f"{fmt_count(report.conversations_indexed)}/"
        f"{fmt_count(report.conversations_total)}"
    )

    rows: list[tuple[str, list[tuple[str, Style | None]]]] = [
        ("Location", cell(embed_db)),
        ("Backend", cell(stored)),
        ("Dimension", cell(dim, ds.metric)),
        ("Schema", cell(f"v{report.schema_version or 1}", ds.metric)),
        ("Chunks", cell(fmt_count(report.total_chunks), ds.metric)),
    ]
    if chunk_breakdown:
        rows.append(("By type", cell(chunk_breakdown)))
    rows.append(("Coverage", [(coverage, ds.metric), (" conversations", None)]))
    rows.append(("Stale", cell(report.conversations_stale, ds.metric)))
    rows.append(("Size", cell(fmt_bytes(report.db_size_bytes))))
    if report.built_at:
        rows.append(("Built", cell(fmt_timestamp(report.built_at))))
    print_definitions(rows)

    if report.conversations_stale and not report.needs_rebuild:
        subject, hint = embedding_awaiting_message(report.conversations_stale)
        status.info(subject, hint=hint)
    return 0


def build_embed_parser(subparsers) -> None:
    """Add the 'embed' subparser to the CLI."""
    p_embed = subparsers.add_parser(
        "embed",
        help="Build and inspect the semantic-search index",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Builds the embeddings index that powers semantic search. Configure
embed.backend first (e.g. voyage, openai, ollama), or install the local CPU
runtime with 'siftd install embed-local' and set embed.backend = fastembed.

examples:
  siftd embed                 # incremental: index new + changed, prune removed
  siftd embed --rebuild       # rebuild the whole index from scratch
  siftd embed --status        # backend, coverage, staleness, size
  siftd embed --clear         # delete the embeddings index and vector sidecars""",
    )
    mode_group = p_embed.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--rebuild",
        action="store_true",
        help="Rebuild the entire index from scratch (instead of incremental)",
    )
    mode_group.add_argument(
        "--status",
        action="store_true",
        help="Show index stats: backend, model, coverage, staleness, size",
    )
    mode_group.add_argument(
        "--clear",
        action="store_true",
        help="Delete the embeddings index and vector sidecar files",
    )
    p_embed.add_argument(
        "--embed-db",
        metavar="PATH",
        help="Alternate embeddings database path",
    )
    p_embed.add_argument("--json", action="store_true", help="Output --status as JSON")
    p_embed.set_defaults(func=cmd_embed)
