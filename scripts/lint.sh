#!/usr/bin/env bash
# lint.sh
# DESC: Run ty type checker + ruff linter (with autofix) + ruff format --check
# Usage: ./dev lint
# Dependencies: uv, ty, ruff
# Idempotent: Yes
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF
Usage: ./dev lint

Run type checking (ty), linting (ruff, with autofix), and a format check (ruff format --check).
EOF
}

main() {
    for arg in "$@"; do
        case "$arg" in
            --help|-h) usage; exit 0 ;;
            *) cli_unknown_flag "$arg"; exit 1 ;;
        esac
    done

    ensure_venv
    cd "$DEV_ROOT"

    local errors=0

    # Type check - show only errors/warnings
    log_info "Running ty..."
    set +e
    ty_out=$(uv run --extra dev ty check src/ 2>&1)
    ty_status=$?
    set -e

    if [ $ty_status -ne 0 ]; then
        echo "$ty_out" | grep -E "^(error|warning)\[" | head -20
        errors=1
    fi

    # Lint with autofix
    log_info "Running ruff..."
    set +e
    ruff_out=$(uv run --extra dev ruff check src/ tests/ scripts/ --fix 2>&1)
    ruff_status=$?
    set -e

    if [ $ruff_status -ne 0 ]; then
        echo "$ruff_out" | grep -v "^\[" | head -20
        errors=1
    fi

    # Layout is the formatter's, at 120 columns: check only, never rewrite here
    log_info "Running ruff format --check..."
    set +e
    fmt_out=$(uv run --extra dev ruff format --check src/ tests/ scripts/ 2>&1)
    fmt_status=$?
    set -e

    if [ $fmt_status -ne 0 ]; then
        echo "$fmt_out" | head -20
        echo "Run: uv run --extra dev ruff format src/ tests/ scripts/"
        errors=1
    fi

    if [ $errors -eq 0 ]; then
        log_success "Lint passed"
    else
        log_error "Lint failed"
        exit 1
    fi
}

main "$@"
