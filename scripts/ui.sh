#!/usr/bin/env bash
# DESC: Build the web UI (ui/, an Exact app) into ui/dist; --test runs its tests
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF
Usage: ./dev ui [--test]

Build the web UI under ui/ into ui/dist. Serve it with:

    siftd serve --ui ui/dist

Options:
  --test    Run the UI's unit tests and its browser journeys instead of building.
            The journeys run against ui/server.ts, a stand-in for siftd serve.

The UI is an Exact app (https://github.com/expo/exact). Exact has no packaged
release: it is used from a checkout, by default the sibling ../exact, or the
one EXACT names. ui/README.md records the revision the UI was built against.
EOF
}

main() {
    local run_tests=0
    for arg in "$@"; do
        case "$arg" in
            --help|-h) usage; exit 0 ;;
            --test) run_tests=1 ;;
            *) cli_unknown_flag "$arg"; exit 1 ;;
        esac
    done

    local ui="$DEV_ROOT/ui"
    local exact="${EXACT:-$ui/../../exact}"
    if [ ! -f "$exact/scripts/app-cli.mjs" ] && [ -z "${EXACT:-}" ]; then
        local common_dir
        common_dir="$(git -C "$DEV_ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
        if [ -n "$common_dir" ] && [ "$(basename "$common_dir")" = ".git" ]; then
            exact="$(dirname "$(dirname "$common_dir")")/exact"
        fi
    fi
    if [ ! -f "$exact/scripts/app-cli.mjs" ]; then
        log_error "No Exact checkout at $exact"
        echo "  Clone https://github.com/expo/exact beside this repository (or set EXACT)," >&2
        echo "  check out the revision in ui/README.md, and run its setup once." >&2
        exit 1
    fi

    local bun="${BUN:-}"
    if [ -z "$bun" ]; then
        if [ -x "$HOME/.bun-1.4.2/bin/bun" ]; then bun="$HOME/.bun-1.4.2/bin/bun"; else bun="bun"; fi
    fi
    require_command "$bun"

    # Exact can send authoring notes upstream. A build script never should
    # unless asked: an explicit EXACT_FEEDBACK in the environment still wins.
    export EXACT_FEEDBACK="${EXACT_FEEDBACK:-0}"
    cd "$ui"

    if [ $run_tests -eq 1 ]; then
        log_info "Running unit tests..."
        "$bun" test tests

        if [ -z "${CHROME:-}" ]; then
            CHROME="$(command -v chromium || command -v chromium-browser || command -v google-chrome || true)"
        fi
        log_info "Running browser journeys..."
        SIFTD_API="http://127.0.0.1:8793" CHROME="$CHROME" "$bun" exact.mjs test web
        log_success "UI tests passed"
        return
    fi

    log_info "Building ui/dist..."
    env -u SIFTD_API "$bun" exact.mjs web-build --out dist
    log_success "Built ui/dist — serve it with: siftd serve --ui ui/dist"
}

main "$@"
