#!/usr/bin/env bash
# spec.sh
# DESC: Run Spock formal protocol specs in specs/
# Usage: ./dev spec [spock args...]
# Dependencies: spock
# Idempotent: Yes
source "$(dirname "$0")/lib/dev.sh"

main() {
    cd "$DEV_ROOT"
    if ! command -v spock >/dev/null 2>&1; then
        log_error "spock not installed (expected /home/kaygee/.cargo/bin/spock)"
        exit 1
    fi
    spock test specs/ "$@"
}

main "$@"
