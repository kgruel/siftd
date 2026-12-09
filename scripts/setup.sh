#!/usr/bin/env bash
# setup.sh
# DESC: Setup worktree (venv, dev+serve+mcp deps, optional --embed)
# Usage: ./dev setup [--embed]
# Dependencies: uv, python3
# Idempotent: Yes
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF
Usage: ./dev setup [--embed]

Setup the development environment (installs dev, serve, and mcp extras).

Options:
  --embed    Also install local embeddings dependencies (fastembed/onnxruntime)
  --help     Show this message
EOF
}

main() {
    local with_embed=0

    for arg in "$@"; do
        case "$arg" in
            --embed) with_embed=1 ;;
            --help|-h) usage; exit 0 ;;
            *) cli_unknown_flag "$arg"; exit 1 ;;
        esac
    done

    cd "$DEV_ROOT"

    log_info "Wiring tracked git hooks (.githooks)..."
    git config core.hooksPath .githooks

    if [ ! -d ".venv" ]; then
        log_info "Creating venv..."
        uv venv .venv
    fi

    if [ $with_embed -eq 1 ]; then
        log_info "Syncing dependencies (dev, serve, mcp, embed-local)..."
        uv sync --extra dev --extra serve --extra mcp --extra embed-local --quiet
    else
        log_info "Syncing dependencies (dev, serve, mcp)..."
        uv sync --extra dev --extra serve --extra mcp --quiet
    fi

    log_success "Worktree ready. Run ./dev check to verify."
}

main "$@"
