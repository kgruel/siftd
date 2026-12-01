#!/usr/bin/env bash
# perf-merge.sh
# DESC: Per-statement cost of a push (merge_database) by slice size (dev-only, never CI)
# Usage: ./dev perf-merge push --size 100 --cold | plans | yardstick
# Dependencies: uv
# Idempotent: Yes (slices cached under bench/runs/, gitignored)
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF2
Usage: ./dev perf-merge <command> [options]

Every statement a push issues, with its own cost and plan — what "the merge is
proportional to the slice" has to mean statement by statement.

Commands:
  slices      Build (and cache) slice fixtures: --sizes 1,100,1000 [--grow]
  push        Time one merge into a copy of the server anchor
              --size N --mode new|replace --runs N [--cold] [--json PATH]
  plans       EXPLAIN QUERY PLAN for every statement of one push
  yardstick   The same conversation through the ingest write path

Options:
  --size N            Conversations in the slice (default 1)
  --turns N           Turns per conversation (default 10)
  --mode new|replace  New conversations, or grown versions of existing ones
  --cold              Evict the target's pages before each run
  --json PATH         Write machine-readable results
  --help              Show this message

Examples:
  ./dev perf-merge slices --sizes 1,100,1000 --grow
  ./dev perf-merge push --size 100 --cold --runs 2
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
    uv run --no-sync python bench/merge_scope.py "$@"
}

main "$@"
