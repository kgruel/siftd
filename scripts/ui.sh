#!/usr/bin/env bash
# DESC: Build the web page (ui/, an Exact app) into the package; --test runs its tests
source "$(dirname "$0")/lib/dev.sh"

usage() {
    cli_usage <<EOF
Usage: ./dev ui [--test]

Build the web page under ui/ and put it into the package, at
src/siftd/serve/page, where siftd serve finds it. git ignores it; a wheel or
an sdist that is made after that has it.

Options:
  --test    Run the UI's unit tests and its browser journeys instead of building.
            The journeys run against ui/server.ts, a stand-in for siftd serve.

The page is an Exact app (https://github.com/expo/exact). Exact has no packaged
release: it is used from a checkout, by default the sibling ../exact, or the
one EXACT names. ui/exact.rev is the revision it is built with; ./dev exact DIR
fetches that, with all it needs.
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
        echo "  ./dev exact DIR fetches one at the revision in ui/exact.rev, with what it needs (4 GB):" >&2
        echo "  put it beside this repository, or name it in EXACT." >&2
        exit 1
    fi
    local pinned built
    pinned="$(cat "$ui/exact.rev")"
    built="$(git -C "$exact" rev-parse HEAD 2>/dev/null || echo "no git checkout")"
    if [ "$built" != "$pinned" ]; then
        log_warn "Exact at $exact is $built, and ui/exact.rev says $pinned"
        if [ -n "${CI:-}" ]; then
            log_error "CI builds the page with the pinned revision or not at all"
            exit 1
        fi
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

    log_info "Building the page..."
    env -u SIFTD_API "$bun" exact.mjs web-build --out dist
    put_into_package "$ui/dist" "$exact"
    log_success "Built src/siftd/serve/page: siftd serve has it now"
}

# What a browser asks for, and nothing else of the build: siftd serves no name that begins with a dot, app.plan is for
# hosts that are no browser, and index.html is shell.html once more. A running server goes from one build to the next.
put_into_package() {
    local page="$DEV_ROOT/src/siftd/serve/page"
    rm -rf "$page.new" "$page.old"
    cp -R "$1" "$page.new"
    rm -rf "$page.new"/.[!.]* "$page.new/app.plan" "$page.new/index.html"
    cp "$2/LICENSE" "$page.new/Exact-LICENSE.txt"
    [ ! -d "$page" ] || mv "$page" "$page.old"
    mv "$page.new" "$page"
    rm -rf "$page.old"
}

main "$@"
