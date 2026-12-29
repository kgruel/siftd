#!/usr/bin/env bash
# lib/dev.sh - Project-specific dev script utilities
# Usage: source "$(dirname "$0")/lib/dev.sh"
# Dependencies: none
#
# Sources all generic libs and adds siftd-specific helpers.
# This is the single entry point for dev scripts.

set -euo pipefail

# Source generic libs
_LIB_DIR="$(dirname "${BASH_SOURCE[0]}")"
source "$_LIB_DIR/log.sh"
source "$_LIB_DIR/cli.sh"

# Project root (two levels up from scripts/lib/)
DEV_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# Ensure venv exists, auto-setup if missing
# Usage: ensure_venv [--embed]
ensure_venv() {
    if [ ! -d "$DEV_ROOT/.venv" ]; then
        log_info "Venv missing, running setup..."
        "$DEV_ROOT/dev" setup "$@"
    fi
}

# Check that a command exists, with install hint
# Usage: require_command <name> <install_hint>
require_command() {
    local name="$1"
    local hint="${2:-}"
    if ! command -v "$name" &>/dev/null; then
        log_error "$name not found${hint:+. Install with: $hint}"
        exit 1
    fi
}

# Local SQLite tests spend most of their time waiting for the disk. Use a
# private tmpfs directory per run, not a shared pytest root. The base lane
# takes <400 MiB; leave headroom, and skip noexec mounts (tests run scripts).
# A caller's TMPDIR, CI and hosts without suitable shared memory use disk as usual.
run_pytest() (
    local free options scratch
    if [[ -z ${TMPDIR:-} && -z ${CI:-} && -d /dev/shm ]] &&
        read -r free options < <(findmnt -bn -M /dev/shm -t tmpfs -o AVAIL,OPTIONS 2>/dev/null) &&
        [[ $free =~ ^[0-9]+$ && $free -ge 1073741824 && ,$options, != *,noexec,* ]] &&
        scratch=$(mktemp -d /dev/shm/siftd-XXXXXXXX 2>/dev/null); then
        trap 'rm -rf -- "$scratch"' EXIT
        export TMPDIR="$scratch"
        set -- --maxprocesses=4 -o tmp_path_retention_policy=none "$@"
    fi
    uv run pytest "$@"
)

# Run a pytest lane with optional dependency extras.
# Usage: pytest_lane <extras> <marker-expression> <verbose> <label> [pytest args...]
# extras is a space-separated list and may be empty; marker-expression may be empty.
pytest_lane() {
    local extras="$1"
    local marker="$2"
    local verbose="$3"
    local label="$4"
    shift 4
    local -a sync_args=()
    local -a pytest_args=(tests/)

    ensure_venv
    cd "$DEV_ROOT"

    if [ -n "$extras" ]; then
        local extra
        for extra in $extras; do
            sync_args+=(--extra "$extra")
        done
        log_info "Installing $label dependencies..."
        uv sync "${sync_args[@]}" --quiet
    fi

    if [ -n "$marker" ]; then
        pytest_args+=(-m "$marker")
    fi
    pytest_args+=("$@")

    if [ "$verbose" -eq 1 ]; then
        run_pytest "${pytest_args[@]}" -v --tb=short
        return
    fi

    log_info "Running $label tests..."
    local output status
    if output=$(run_pytest "${pytest_args[@]}" -q --tb=short 2>&1); then
        printf '%s\n' "$output" | tail -1
    else
        status=$?
        printf '%s\n' "$output" >&2
        return "$status"
    fi
}
