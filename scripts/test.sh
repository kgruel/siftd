#!/usr/bin/env bash
# test.sh
# DESC: Run base tests or a focused pytest selection
# Usage: ./dev test [-v] | ./dev test -- <pytest args...>
# Dependencies: uv, pytest
# Idempotent: Yes
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF
Usage: ./dev test [-v] | ./dev test -- <pytest args...>

Run base pytest tests, excluding optional-extra and slow lanes.
With --, pass the selection to pytest directly, without starting workers:
  ./dev test -- tests/test_index_concurrency.py::test_pre_swap_replay_preserves_mid_rebuild_tag

Options:
  -v, --verbose  Show verbose test output
  --help         Show this message
EOF
}

main() {
    local verbose=0

    if [[ ${1:-} == -- ]]; then
        shift
        if [[ $# == 0 ]]; then
            cli_error "expected a pytest selection after --"
            exit 2
        fi
        ensure_venv
        run_pytest -n 0 -q --tb=short "$@"
        return
    fi

    for arg in "$@"; do
        case "$arg" in
            -v|--verbose) verbose=1 ;;
            --help|-h) usage; exit 0 ;;
            *) cli_unknown_flag "$arg"; exit 1 ;;
        esac
    done

    local extras=""
    local marker="not embeddings and not serve and not slow"
    pytest_lane "$extras" "$marker" "$verbose" "base"
}

main "$@"
