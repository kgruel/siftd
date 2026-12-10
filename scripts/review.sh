#!/usr/bin/env bash
# review.sh
# DESC: What awaits the owner: gate-path changes since <base> and pending owner edits (the review lane)
# Usage: ./dev review [<base>]    (default base: rebuild, the branch the swarm forks from)
# Dependencies: git, uv, pytest
# Idempotent: Yes
source "$(dirname "$0")/lib/dev.sh"

# The gate: what only the owner edits. Paths are git glob pathspecs (`*` stays in one directory, `**` crosses them).
GATE_PATHS=(
    'tests/architecture/**'
    dev
    scripts/check.sh
    scripts/lint.sh
    scripts/test.sh
    'scripts/test-*.sh'
    scripts/review.sh
    scripts/mutate.sh
    scripts/perf.sh
    scripts/perf.py
    scripts/perf_budgets.toml
    'scripts/lib/**'
    AGENTS.md
    CLAUDE.md
    '**/conftest.py'
)
# pyproject.toml's [tool.<name>] tables (with their subtables), compared parsed: an edit elsewhere is not the gate's.
GATE_TABLES=(pytest ruff ty mutmut hypothesis)

usage() {
    cli_usage <<EOF
Usage: ./dev review [<base>]

List what awaits the owner, for pasting into review. Exits non-zero when anything does.
  1. Gate paths changed between <base>'s merge-base and the working tree (committed, staged, or untracked).
  2. Pending owner edits: tests/architecture/ run in the review lane (SIFTD_GATE_REVIEW=1).

Arguments:
  <base>   Branch or commit the work forked from (default: rebuild)

Options:
  --help   Show this message
EOF
}

gate_changes() {
    local fork="$1"
    {
        git --glob-pathspecs diff --name-only "$fork" -- "${GATE_PATHS[@]}"
        git --glob-pathspecs ls-files --others --exclude-standard -- "${GATE_PATHS[@]}"
    } | sort -u
    { git show "$fork:pyproject.toml" 2>/dev/null || true; } | "$DEV_ROOT/.venv/bin/python" -c '
import sys, tomllib
old = tomllib.loads(sys.stdin.read()).get("tool", {})
with open("pyproject.toml", "rb") as f:
    new = tomllib.load(f).get("tool", {})
for name in sys.argv[1:]:
    if old.get(name) != new.get(name):
        print(f"pyproject.toml [tool.{name}]")
' "${GATE_TABLES[@]}"
}

# Prints "P <item>" per pending owner edit and "F <test - message>" per failure that is not one. A wide COLUMNS
# keeps each FAILED summary line's message, which is what tells a pending item from a failure.
review_lane() {
    local output
    output=$(SIFTD_GATE_REVIEW=1 COLUMNS=10000 uv run pytest tests/architecture/ -q -n 0 --tb=short -rfE 2>&1) \
        && return 0
    local parsed
    parsed=$(
        echo "$output" | sed -nE 's/^E +(AssertionError: )?PENDING OWNER EDIT: /P /p' | awk '!seen[$0]++'
        echo "$output" | sed -nE '/PENDING OWNER EDIT: /!s/^(FAILED|ERROR) /F /p'
    )
    echo "${parsed:-F tests/architecture/ did not run: $(echo "$output" | tail -1)}"
}

section() {
    local heading="$1" lines="$2"
    echo -e "${BOLD}${heading}${NC}"
    if [ -n "$lines" ]; then
        echo "$lines" | sed 's/^/  /'
    else
        echo "  none"
    fi
}

count() {
    [ -n "$1" ] && echo "$1" | wc -l | tr -d ' ' || echo 0
}

main() {
    local base=""
    for arg in "$@"; do
        case "$arg" in
            --help|-h) usage; exit 0 ;;
            -*) cli_unknown_flag "$arg"; exit 1 ;;
            *) [ -z "$base" ] || { cli_error "one <base> at most"; exit 1; }; base="$arg" ;;
        esac
    done
    base="${base:-rebuild}"

    ensure_venv
    cd "$DEV_ROOT"

    git rev-parse --verify --quiet "$base^{commit}" >/dev/null || { cli_error "not a branch or commit: $base"; exit 1; }
    local fork
    fork=$(git merge-base "$base" HEAD)

    local changed lane pending failing
    changed=$(gate_changes "$fork")
    lane=$(review_lane)
    pending=$(echo "$lane" | sed -n 's/^P //p')
    failing=$(echo "$lane" | sed -n 's/^F //p')

    section "Gate paths changed since $base (${fork:0:8}): owner edits, review each" "$changed"
    section "Pending owner edits (tests/architecture/ in the review lane)" "$pending"
    if [ -n "$failing" ]; then
        section "Gate failures (not owner edits: the work fixes these, see ./dev check)" "$failing"
    fi

    local n_changed n_pending n_failing
    n_changed=$(count "$changed")
    n_pending=$(count "$pending")
    n_failing=$(count "$failing")
    if [ "$n_changed" -eq 0 ] && [ "$n_pending" -eq 0 ] && [ "$n_failing" -eq 0 ]; then
        echo -e "${GREEN}review: clean${NC}"
        return 0
    fi
    local summary="review: $n_changed gate-path changes, $n_pending pending owner edits"
    [ "$n_failing" -eq 0 ] || summary+=", $n_failing gate failures"
    echo -e "${RED}${summary}${NC}"
    exit 1
}

main "$@"
