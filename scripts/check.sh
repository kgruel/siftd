#!/usr/bin/env bash
# check.sh
# DESC: Run lint + architecture pins + tests + Spock specs + optional lanes
# Usage: ./dev check [-v] [--serve] [--embed] [--slow] [--all]
# Dependencies: uv, ty, ruff, pytest, spock
# Idempotent: Yes
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF
Usage: ./dev check [-v] [--serve] [--embed] [--slow] [--all]

Run lint, architecture pins, tests, formal specs, and optional test lanes.

Options:
  -v, --verbose  Show verbose output
  --serve        Also run serve-marked tests with serve dependencies
  --embed        Also run embeddings-marked tests with embedding dependencies
  --slow         Also run slow-marked tests
  --all          Also run serve, embeddings, and slow test lanes
  --help         Show this message
EOF
}

# Quiet checks show the output of the failing invocation. Never rerun a
# failed lane: apart from the cost, a flaky failure might not repeat.
step() {
    local label=$1 output status
    shift
    if [[ $verbose == 1 ]]; then
        printf '%s=== %s ===%s\n' "$BOLD" "$label" "$NC"
        "$@"
    else
        printf '%s... ' "$label"
        if output=$("$@" 2>&1); then
            printf '%sok%s\n' "$GREEN" "$NC"
        else
            status=$?
            printf '%sfailed%s\n%s\n' "$RED" "$NC" "$output" >&2
            return "$status"
        fi
    fi
}

main() {
    local verbose=0
    local run_serve=0
    local run_embed=0
    local run_slow=0

    for arg in "$@"; do
        case "$arg" in
            -v|--verbose) verbose=1 ;;
            --serve) run_serve=1 ;;
            --embed) run_embed=1 ;;
            --slow) run_slow=1 ;;
            --all) run_serve=1; run_embed=1; run_slow=1 ;;
            --help|-h) usage; exit 0 ;;
            *) cli_unknown_flag "$arg"; exit 1 ;;
        esac
    done

    cd "$DEV_ROOT"

    local detail=-q flag=""
    if [[ $verbose == 1 ]]; then
        detail=-v
        flag=-v
    fi
    step Lint ./dev lint
    step Arch run_pytest tests/architecture/ "$detail" --tb=short
    step Test run_pytest tests/ "$detail" --tb=short -m "not embeddings and not serve and not slow" --ignore=tests/architecture/
    if [[ -d specs ]] && command -v spock >/dev/null 2>&1; then
        step Specs spock test specs/
    fi
    if [[ $run_serve == 1 ]]; then
        step "Serve tests" ./dev test-serve ${flag:+"$flag"}
    fi
    if [[ $run_embed == 1 ]]; then
        step "Embedding tests" ./dev test-embed ${flag:+"$flag"}
    fi
    if [[ $run_slow == 1 ]]; then
        step "Slow tests" ./dev test-slow ${flag:+"$flag"}
    fi

    log_success "All checks passed"
}

main "$@"
