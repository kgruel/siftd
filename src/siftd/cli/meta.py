"""CLI handlers for meta commands (config, adapters) and db-delegated functions."""

import argparse
import json
from pathlib import Path

from siftd.api import list_workspaces
from siftd.cli._common import resolve_db
from siftd.output import fmt_bytes, fmt_count, fmt_path, status
from siftd.paths import cache_dir, config_dir, config_file, data_dir, db_path


def _harness_descriptor(h) -> str:
    """``(source, log_format)`` for a stats adapter entry, dropping absent fields.

    Both ``source`` and ``log_format`` are optional on ``HarnessInfo`` (an
    adapter can be registered without declaring either), so this omits
    whichever is unset rather than rendering Python's ``None`` as text
    (``chatgpt_web (openai, None)``).
    """
    parts = [p for p in (h.source, h.log_format) if p]
    return f"({', '.join(parts)})" if parts else ""


def cmd_status(args) -> int:
    """Show database status and statistics."""
    from siftd.api.dispatch import Operation, execute
    from siftd.api.stats import dict_to_stats, get_stats
    from siftd.output import fmt_timestamp
    from siftd.serve.client import ServeRequest4xx
    from siftd.serve.delegation import print_serve_4xx, try_serve

    db = Path(args.db) if args.db else None
    effective_db = db or db_path()

    # Fidelity not needed for stats rendering (no depth/visibility controls)
    # but Operation requires it — use a minimal default.
    from painted import Fidelity

    op = Operation(
        path="/api/v1/stats",
        method="GET",
        fn=get_stats,
        params={"db_path": effective_db},
        render_method="stats",
        fidelity=Fidelity(),
        db=effective_db,
    )

    stats = None

    # Tier 1: delegate to running server (in-memory cache already warm)
    try:
        result = try_serve(op)
    except ServeRequest4xx as e:
        print_serve_4xx(e)
        return 1
    if result is not None:
        stats = dict_to_stats(result)

    # Tier 2: compute directly from the local database
    if stats is None:
        try:
            stats = execute(op)
        except FileNotFoundError as e:
            status.error(str(e), hint="Run 'siftd ingest' to create it.")
            return 1

    # JSON output
    if args.json:
        from siftd.api import embeddings_available

        out = {
            "db_path": str(stats.db_path),
            "db_size_bytes": stats.db_size_bytes,
            "counts": {
                "conversations": stats.counts.conversations,
                "prompts": stats.counts.prompts,
                "responses": stats.counts.responses,
                "tool_calls": stats.counts.tool_calls,
                "harnesses": stats.counts.harnesses,
                "workspaces": stats.counts.workspaces,
                "tools": stats.counts.tools,
                "models": stats.counts.models,
                "ingested_files": stats.counts.ingested_files,
            },
            "harnesses": [
                {"name": h.name, "source": h.source, "log_format": h.log_format}
                for h in stats.harnesses
            ],
            "harness_counts": [
                {"name": hc.name, "conversations": hc.conversation_count}
                for hc in stats.harness_counts
            ],
            "top_workspaces": [
                {
                    "path": w.path,
                    "conversation_count": w.conversation_count,
                    "last_activity": w.last_activity,
                }
                for w in stats.top_workspaces
            ],
            "models": stats.models,
            "top_tools": [
                {"name": t.name, "usage_count": t.usage_count}
                for t in stats.top_tools
            ],
            "token_coverage": {
                "responses": stats.token_coverage.responses,
                "with_tokens": stats.token_coverage.with_tokens,
                "pct_with_tokens": stats.token_coverage.pct_with_tokens,
                "by_harness": [
                    {
                        "name": h.name,
                        "responses": h.responses,
                        "with_tokens": h.with_tokens,
                        "pct_with_tokens": h.pct_with_tokens,
                    }
                    for h in stats.token_coverage.by_harness
                ],
            },
            "top_tags": [
                {"name": t.name, "count": t.count} for t in stats.top_tags
            ],
            "activity_window": {
                "earliest": stats.activity_window[0],
                "latest": stats.activity_window[1],
            },
            "last_ingest_at": stats.last_ingest_at,
            "features": {
                "embeddings": embeddings_available(),
            },
        }
        print(json.dumps(out, indent=2))
        return 0

    from siftd.output.listing import StatusReport
    from siftd.output.theme import domain_styles

    ds = domain_styles()
    report = StatusReport()
    report.preamble(
        {
            "Database": str(stats.db_path),
            "Size": fmt_bytes(stats.db_size_bytes),
        }
    )
    # Counts join the metric thread (consistent with the query/peek lists
    # and the ingest summary table). Conversations — the primary entity every
    # other count is a child or dimension of — takes the bright grand-total tier.
    report.section(
        "Counts",
        {
            "Conversations": [(fmt_count(stats.counts.conversations), ds.metric_strong)],
            "Prompts": [(fmt_count(stats.counts.prompts), ds.metric)],
            "Responses": [(fmt_count(stats.counts.responses), ds.metric)],
            "Tool calls": [(fmt_count(stats.counts.tool_calls), ds.metric)],
            "Adapters": [(fmt_count(stats.counts.harnesses), ds.metric)],
            "Workspaces": [(fmt_count(stats.counts.workspaces), ds.metric)],
            "Tools": [(fmt_count(stats.counts.tools), ds.metric)],
            "Models": [(fmt_count(stats.counts.models), ds.metric)],
            "Ingested files": [(fmt_count(stats.counts.ingested_files), ds.metric)],
        },
    )
    report.section(
        "Adapters",
        [(h.name, _harness_descriptor(h)) for h in stats.harnesses],
    )
    # A table, not a listing: the counts were ragged (each one started wherever
    # its path ended) and a deep workspace path ran ~140 columns off the right
    # of the terminal. The table atom right-aligns the counts and ellipsizes the
    # path from the left, keeping the leaf — the part that identifies it.
    report.table_section(
        "Workspaces (top 10)",
        ["workspace", "conversations", "last activity"],
        [
            [fmt_path(w.path), fmt_count(w.conversation_count),
             fmt_timestamp(w.last_activity) or ""]
            for w in stats.top_workspaces
        ],
        keep_tail=["workspace"],  # a truncated path keeps its leaf
    )
    report.lines_section("Models", list(stats.models))
    report.section(
        "Tools (top 10 by usage)",
        [(t.name, [(fmt_count(t.usage_count), ds.metric)]) for t in stats.top_tools],
    )
    coverage = [
        (
            "Responses with tokens",
            f"{stats.token_coverage.with_tokens}/{stats.token_coverage.responses} "
            f"({stats.token_coverage.pct_with_tokens:.2f}%)",
        ),
    ]
    coverage.extend(
        (h.name, f"{h.with_tokens}/{h.responses} ({h.pct_with_tokens:.2f}%)")
        for h in stats.token_coverage.by_harness
    )
    report.section("Token coverage", coverage)

    earliest, latest = stats.activity_window
    if earliest or latest:
        earliest_fmt = fmt_timestamp(earliest)
        latest_fmt = fmt_timestamp(latest)
        window = None
        if earliest_fmt and latest_fmt:
            window = f"{earliest_fmt} -> {latest_fmt}"
        elif earliest_fmt:
            window = f"{earliest_fmt} -> (unknown)"
        elif latest_fmt:
            window = f"(unknown) -> {latest_fmt}"
        if window is not None:
            report.section("Activity window", {"Conversations": window})

    if stats.harness_counts:
        report.section(
            "Harness activity",
            [(hc.name, [(fmt_count(hc.conversation_count), ds.metric)]) for hc in stats.harness_counts],
        )

    if stats.top_tags:
        report.section(
            "Tags (top 5)",
            [(tag.name, [(fmt_count(tag.count), ds.metric)]) for tag in stats.top_tags],
        )

    if stats.last_ingest_at:
        report.section("Ingest", {"Last ingest": fmt_timestamp(stats.last_ingest_at)})

    from siftd.api import embeddings_available

    report.section(
        "Features",
        {
            "Embeddings": "configured (see: siftd embed --status)"
            if embeddings_available()
            else "not configured (run: siftd install embed, or set embed.backend for a remote provider)"
        },
    )
    report.render()
    return 0


def cmd_workspaces(args) -> int:
    """List workspaces with conversation counts."""
    from painted import Fidelity

    from siftd.api.dispatch import Operation, execute
    from siftd.output import fmt_timestamp, fmt_workspace
    from siftd.serve.client import ServeRequest4xx
    from siftd.serve.delegation import print_serve_4xx, try_serve

    db = resolve_db(args)
    limit = args.limit if args.limit > 0 else 10000

    op = Operation(
        path="/api/v1/workspaces",
        method="GET",
        fn=list_workspaces,
        params={"db_path": db, "n": limit},
        render_method="raw",
        fidelity=Fidelity(),
        db=db,
    )

    rows = None

    # Try serve delegation
    try:
        result = try_serve(op)
    except ServeRequest4xx as e:
        print_serve_4xx(e)
        return 1
    if result is not None and isinstance(result, dict) and "workspaces" in result:
        rows = [
            {
                "id": w.get("id"),
                "path": w["path"],
                "git_remote": w.get("git_remote"),
                "convs": w["conversations"],
                "last_activity": w.get("last_activity"),
            }
            for w in result["workspaces"]
        ]

    if rows is None:
        try:
            rows = execute(op)
        except FileNotFoundError as e:
            if args.json:
                print("[]")
                return 0
            status.error(str(e), hint="Run 'siftd ingest' to create it.")
            return 1

    if args.json:
        out = [
            {
                "id": row["id"],
                "path": row["path"],
                "git_remote": row["git_remote"],
                "conversations": row["convs"],
                "last_activity": row["last_activity"],
            }
            for row in rows
        ]
        print(json.dumps(out, indent=2))
        return 0

    if not rows:
        status.info("No workspaces found.")
        return 0

    from siftd.output.listing import print_definitions
    from siftd.output.theme import domain_styles

    # Aligned workspace -> count listing; the conversation count joins the
    # metric thread (consistent with query/peek and the status Workspaces section).
    ds = domain_styles()
    pairs = []
    for row in rows:
        name = fmt_workspace(row["path"])
        last_activity = fmt_timestamp(row["last_activity"])
        last_str = f" (last {last_activity})" if last_activity else ""
        pairs.append(
            (
                name,
                [
                    (fmt_count(row["convs"]), ds.metric),
                    (f" conversations{last_str}", None),
                ],
            )
        )
    print_definitions(pairs)

    return 0


def cmd_path(args) -> int:
    """Show XDG paths."""
    from siftd.output.listing import print_definitions

    # Aligned key:value listing — the atom pads the labels by display width
    # (the hand-spaced colons were doing this by hand).
    print_definitions(
        {
            "Data directory": str(data_dir()),
            "Config directory": str(config_dir()),
            "Cache directory": str(cache_dir()),
            "Database": str(db_path()),
        }
    )
    return 0


def cmd_config_path(args) -> int:
    """Show the config file path."""
    print(config_file())
    return 0


def cmd_config_tag_prefixes(args) -> int:
    """Show the resolved tag-prefix convention table."""
    from siftd.config import get_tag_prefixes

    prefixes = get_tag_prefixes()
    if args.json:
        print(json.dumps(prefixes, indent=2, sort_keys=True))
        return 0
    if not prefixes:
        status.info("No tag prefixes defined.")
        return 0
    from siftd.output.listing import print_definitions

    # Sorted name → prefix mapping, one aligned pair per line.
    print_definitions([(name, prefixes[name]) for name in sorted(prefixes)])
    return 0


def cmd_config_get(args) -> int:
    """Get a config value; falls back to the schema default when unset.

    The default prints with a visible ``(default)`` marker on a TTY (so an
    interactive user knows it's not something they set) and plain on a pipe
    (so a script substituting the value doesn't have to strip it).
    """
    import sys

    from siftd.config import get_config, get_schema_default

    value = get_config(args.key)
    if value is not None:
        print(value)
        return 0
    default = str(db_path()) if args.key == "db.path" else get_schema_default(args.key)
    if default is None:
        status.error(
            f"Key not set: {args.key}",
            hint="siftd config set <key> <value> — or see docs/reference/config.md for the schema.",
        )
        return 1
    if sys.stdout.isatty():
        print(f"{default} (default)")
    else:
        print(default)
    return 0


def cmd_config_set(args) -> int:
    """Set a config value."""
    from siftd.config import get_config, set_config

    try:
        set_config(args.key, args.value)
    except ValueError as exc:
        status.error(str(exc))
        return 1
    # Re-read to show stored value (confirms type coercion)
    stored = get_config(args.key)
    status.confirm(f"Set {args.key} = {stored}")
    return 0


def cmd_config_append(args) -> int:
    """Append a value to a list-valued config key."""
    from siftd.config import append_config_list

    try:
        changed = append_config_list(args.key, args.value)
    except ValueError as exc:
        status.error(str(exc))
        return 1
    if changed:
        status.confirm(f"Appended {args.value} to {args.key}")
    else:
        status.info(f"Value already present for {args.key}")
    return 0


def cmd_config_remove(args) -> int:
    """Remove a value from a list-valued config key."""
    from siftd.config import remove_config_list

    try:
        changed = remove_config_list(args.key, args.value)
    except ValueError as exc:
        status.error(str(exc))
        return 1
    if not changed:
        status.error(f"Value not found for {args.key}: {args.value}")
        return 1
    status.confirm(f"Removed {args.value} from {args.key}")
    return 0


def cmd_config(args) -> int:
    """Show the full config file (``siftd config`` with no subcommand)."""
    from siftd.config import _validate_config, load_config

    path = config_file()
    if not path.exists():
        status.info("No config file found.", hint=f"Create one at: {path}")
        return 0

    doc = load_config()
    _validate_config(doc)
    print(path.read_text().strip())
    return 0


def cmd_adapters(args) -> int:
    """List discovered adapters."""
    from siftd.api import list_adapters

    adapters = list_adapters()

    if not adapters:
        if args.json:
            print("[]")
        else:
            status.info("No adapters found.")
        return 0

    from siftd.api.compat import adapter_deprecation

    # JSON output
    if args.json:
        out = [
            {
                "name": a.name,
                "origin": a.origin,
                "tier": a.tier,
                "locations": a.locations,
                "mirror": (
                    {"present": a.mirror_present, "files": a.mirror_files}
                    if a.mirror_present is not None
                    else None
                ),
                "source_path": a.source_path,
                "entrypoint": a.entrypoint,
                "deprecated": (
                    {"removed_in": d.removed_in, "successor": d.successor}
                    if (d := adapter_deprecation(a.name))
                    else None
                ),
            }
            for a in adapters
        ]
        print(json.dumps(out, indent=2))
        return 0

    from siftd.output.table import print_table

    str_rows = [
        [
            a.name,
            a.origin,
            a.tier,
            ", ".join(fmt_path(loc) for loc in a.locations) if a.locations else "-",
            (
                f"{a.mirror_files if a.mirror_files is not None else '?'} files "
                f"({'present' if a.mirror_present else 'absent'})"
                if a.mirror_present is not None
                else "—"
            ),
        ]
        for a in adapters
    ]
    # Five columns don't fit a narrow terminal; the mirror inventory and the
    # provenance pair are what adapters can live without, in that order. The
    # name and its locations are the listing.
    print_table(
        ["name", "origin", "tier", "locations", "mirror"],
        str_rows,
        keep_tail=["locations"],
        drop_order=["mirror", "origin", "tier"],
    )

    # Deprecations are named under the listing, where the adapter is shown.
    for a in adapters:
        if deprecation := adapter_deprecation(a.name):
            status.warning(deprecation.message(a.name), hint=deprecation.hint())

    return 0


def build_meta_parser(subparsers) -> None:
    """Add 'config' and 'adapters' subparsers.

    'config' is itself a branch: each action (get/set/path/append/remove/
    tag-prefixes) is a proper subparser rather than a hand-validated positional,
    so a missing required 'key'/'value' is an ordinary argparse usage error
    (exit 2, the standard 'usage: siftd config get ...' line) instead of a
    hand-printed 'Usage:' string — one help grammar, not a second one for
    config. Bare 'siftd config' (no sub-action) falls through to cmd_config,
    which dumps the whole file; that default lives on the branch parser itself
    (set_defaults on p_config), since an unset sub-action leaves the branch's
    own defaults in effect.
    """
    # config
    p_config = subparsers.add_parser(
        "config",
        help="View or modify config settings",
        description="View or modify config settings. With no sub-command, show the whole file.",
    )
    p_config.set_defaults(func=cmd_config)
    config_sub = p_config.add_subparsers(dest="config_command")

    p_get = config_sub.add_parser(
        "get",
        help="Get a config value (the schema default if unset)",
        epilog="example:\n  siftd config get serve.host",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_get.add_argument("key", help="Config key (dotted path, e.g., serve.host)")
    p_get.set_defaults(func=cmd_config_get)

    p_set = config_sub.add_parser(
        "set",
        help="Set a config value",
        epilog="example:\n  siftd config set serve.port 9090",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_set.add_argument("key", help="Config key (dotted path, e.g., serve.host)")
    p_set.add_argument("value", help="Value to set")
    p_set.set_defaults(func=cmd_config_set)

    p_append = config_sub.add_parser(
        "append",
        help="Append a value to a list-valued config key",
        epilog="example:\n  siftd config append adapters.claude_code.locations ~/logs",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_append.add_argument("key", help="Config key (dotted path)")
    p_append.add_argument("value", help="Value to append")
    p_append.set_defaults(func=cmd_config_append)

    p_remove = config_sub.add_parser(
        "remove",
        help="Remove a value from a list-valued config key",
        epilog="example:\n  siftd config remove adapters.claude_code.locations ~/logs",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_remove.add_argument("key", help="Config key (dotted path)")
    p_remove.add_argument("value", help="Value to remove")
    p_remove.set_defaults(func=cmd_config_remove)

    p_path = config_sub.add_parser("path", help="Show the config file path")
    p_path.set_defaults(func=cmd_config_path)

    p_tagpref = config_sub.add_parser(
        "tag-prefixes",
        help="Show the resolved tag-prefix convention table",
        epilog="example:\n  siftd config tag-prefixes --json",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_tagpref.add_argument("--json", action="store_true", help="JSON output")
    p_tagpref.set_defaults(func=cmd_config_tag_prefixes)

    # adapters
    p_adapters = subparsers.add_parser("adapters", help="List discovered adapters")
    p_adapters.add_argument("--json", action="store_true", help="Output as JSON")
    p_adapters.set_defaults(func=cmd_adapters)
