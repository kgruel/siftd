#!/usr/bin/env bash
# perf.sh
# DESC: Scaling-shape budgets (growth exponents, never wall time) on a seeded synthetic corpus; not part of check
# Usage: ./dev perf [--full] [--json] [--selftest] [--keep] [scenario ...]
#        ./dev perf --selftest   # the budget evaluator against synthetic flat/linear/quadratic shapes (fast)
#        ./dev perf --full       # N = 2000 and 20000 instead of 500 and 2000
# Dependencies: uv
# Idempotent: Yes (corpora are written to a temp dir and removed afterwards unless --keep)
source "$(dirname "$0")/lib/dev.sh"

main() {
    ensure_venv
    cd "$DEV_ROOT"
    uv run python scripts/perf.py "$@"
}

main "$@"
