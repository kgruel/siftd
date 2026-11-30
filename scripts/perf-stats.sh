#!/usr/bin/env bash
# perf-stats.sh
# DESC: Per-statement cost of the /api/v1/stats sweep and its candidate rewrites (dev-only)
# Usage: ./dev perf-stats trace | top-tools | kind-counts | index
# Dependencies: uv
# Idempotent: Yes (copies the anchor under bench/runs/, gitignored)
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF2
Usage: ./dev perf-stats <command>

The statistics sweep, statement by statement, and the rewrites it could use —
measured on the same cold page cache so the comparison is honest.

Commands:
  trace         Every statement of get_stats, cold then warm
  top-tools     The top-tools query: join vs. no join
  kind-counts   Three COUNT(*) vs. one GROUP BY
  index         Build the candidate indexes cold; report time and disk

Options:
  --keep        Keep the scratch copy (8 GB)
  --help        Show this message

Cold is the primary unit: the server's 7.8 GB database never stays cached.
EOF2
}

main() {
    cd "$DEV_ROOT"
    ensure_venv
    for arg in "$@"; do
        case "$arg" in
            --help|-h) usage; exit 0 ;;
        esac
    done
    uv run --no-sync python bench/stats_cost.py "$@"
}

main "$@"
