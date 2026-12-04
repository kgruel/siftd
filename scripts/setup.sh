#!/usr/bin/env bash
# setup.sh
# DESC: Setup worktree (venv, deps, optional extras)
# Usage: ./dev setup [--embed] [--serve]
# Dependencies: uv, python3
# Idempotent: Yes
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF
Usage: ./dev setup [--embed] [--serve]

Setup the development environment.

Options:
  --embed    Also install embeddings dependencies and warm cache
  --serve    Also install serve dependencies
  --help     Show this message
EOF
}

main() {
    local with_embed=0
    local with_serve=0

    for arg in "$@"; do
        case "$arg" in
            --embed) with_embed=1 ;;
            --serve) with_serve=1 ;;
            --help|-h) usage; exit 0 ;;
            *) cli_unknown_flag "$arg"; exit 1 ;;
        esac
    done

    cd "$DEV_ROOT"

    # Wire the tracked git hooks (idempotent). Relative path: each worktree
    # resolves .githooks against its own top level, so worktrees share the
    # tracked hooks without absolute paths.
    log_info "Wiring tracked git hooks (.githooks)..."
    git config core.hooksPath .githooks

    # Create venv if missing
    if [ ! -d ".venv" ]; then
        log_info "Creating venv..."
        uv venv .venv
    fi

    # Sync dev dependencies
    log_info "Syncing dependencies..."
    uv sync --extra dev --quiet

    # Optional: embeddings setup
    if [ $with_embed -eq 1 ]; then
        log_info "Installing embeddings dependencies..."
        uv sync --extra dev --extra embed-local --quiet

        log_info "Warming fastembed cache (downloading model)..."
        uv run python -c "from siftd.embeddings.fastembed_backend import warm_fastembed_model; from siftd.paths import fastembed_cache_dir; warm_fastembed_model(cache_dir=fastembed_cache_dir())" 2>/dev/null || {
            log_warn "Could not warm fastembed cache"
        }

        log_info "Running initial ingest..."
        uv run siftd ingest --no-embed || {
            log_warn "Ingest had issues (may be first run)"
        }
    fi

    if [ $with_serve -eq 1 ]; then
        log_info "Installing serve dependencies..."
        uv sync --extra dev --extra serve --quiet
    fi

    log_success "Worktree ready. Run ./dev check to verify."
}

main "$@"
