#!/usr/bin/env bash
# perf.sh
# DESC: Latency/memory/SQL-statement harness for the heavy paths (dev-only, never CI)
# Usage: ./dev perf [--list] [--only PATTERN] [--scale small|power] [--rebuild] [--json PATH]
# Dependencies: uv
# Idempotent: Yes (anchors cached under bench/runs/, gitignored)
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF
Usage: ./dev perf [options]

Run the cost harness (bench/latency.py) against two anchors: a copy of the real
database (if present) and synthetic ones under bench/runs/ (gitignored).

Options:
  --list              List scenario names and exit
  --only PATTERN      Substring/fnmatch scenario filter (repeatable)
  --scale small|power Corpus/vector anchor size (default: small)
  --lines N           Records per small corpus file (default: 20)
  --chunks N          Vector rows (default: 20k small / 200k power)
  --dim N             Vector dimension (default: 384 small / 1536 power)
  --runs N            Repetitions, minimum reported (default: 1)
  --no-statements     Skip the SQL statement counter
  --rebuild           Discard cached anchors and rebuild them
  --json PATH         Write machine-readable results
  --help              Show this message

Examples:
  ./dev perf                                  # real DB + small synthetic anchors
  ./dev perf --only 'search.*'                # just the search scenarios
  ./dev perf --scale power --rebuild          # 2k-file corpus, 200k x 1536 vectors
  ./dev perf --json bench/runs/perf-before.json
EOF
}

main() {
    cd "$DEV_ROOT"
    ensure_venv
    for arg in "$@"; do
        case "$arg" in
            --help|-h) usage; exit 0 ;;
        esac
    done
    uv run --no-sync python bench/latency.py "$@"
}

main "$@"
