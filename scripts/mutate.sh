#!/usr/bin/env bash
# mutate.sh
# DESC: Slow, on-demand mutation testing (mutmut) of the PURE modules; --survivors lists what the tests missed
# Usage: ./dev mutate [--survivors] [mutmut run args...]
#        ./dev mutate "siftd.pricing*"   # one module (mutant-name glob); a full run takes about 70 minutes
# Dependencies: uv, mutmut
# Idempotent: Yes (mutmut resumes; delete mutants/ for a clean run)
source "$(dirname "$0")/lib/dev.sh"

survivors() {
    # mutant names look like siftd.index.folds.x_fold_conversation__mutmut_12; group by module
    uv run mutmut results | grep -E ': survived' | sed -E 's/: survived.*//' | sort |
        awk '{ i = index($0, ".x"); mod = substr($0, 1, i - 1)
               if (mod != last) { print "\n" mod; last = mod }
               print "  " substr($0, i + 1) }'
}

main() {
    ensure_venv
    cd "$DEV_ROOT"

    if [ "${1:-}" = "--survivors" ]; then
        survivors
        return
    fi

    uv run mutmut run "$@"
    uv run mutmut results | grep -Ec ': survived' | xargs -I{} echo "survivors: {} (./dev mutate --survivors)"
}

main "$@"
