#!/usr/bin/env bash
# hygiene.sh
# DESC: Advisory structural readability scan via codehygiene (non-blocking unless --check)
# Usage: ./dev hygiene [path...] [--json] [--check]
# Dependencies: uv, codehygiene
# Idempotent: Yes
source "$(dirname "$0")/lib/dev.sh"

main() {
    ensure_venv
    cd "$DEV_ROOT"

    if [ $# -eq 0 ]; then
        uv run codehygiene src/siftd/
    else
        uv run codehygiene "$@"
    fi
}

main "$@"
