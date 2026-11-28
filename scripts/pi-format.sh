#!/usr/bin/env bash
# DESC: Check Pi's released session format against the last reviewed upstream revision
set -euo pipefail

if [[ ${1:-} == --help ]]; then
    echo "Usage: ./dev pi-format [release-tag]"
    echo "Defaults to Pi's latest stable GitHub release. Changed contract files require review."
    exit 0
fi
if (( $# > 1 )); then
    echo "Usage: ./dev pi-format [release-tag]" >&2
    exit 2
fi

upstream=https://github.com/earendil-works/pi
reviewed=fb0fe823539f6d04850f6e34748c01f01f212e1f  # v1.7.0
candidate=${1:-}
if [[ -z $candidate ]]; then
    candidate=$(curl -fsSL --retry 2 --max-time 30 https://api.github.com/repos/earendil-works/pi/releases/latest | jq -er '.tag_name')
fi
git check-ref-format "refs/tags/$candidate"

# Fetch trees only. Nothing from the upstream repository runs in this check.
repository=$(mktemp -d)
trap 'rm -rf -- "$repository"' EXIT
git init --quiet --bare "$repository"
git -C "$repository" fetch --quiet --no-tags --depth=1 --filter=blob:none "$upstream.git" \
    "$reviewed:refs/review/baseline" "refs/tags/$candidate:refs/review/candidate"

paths=(
    packages/coding-agent/docs/session-format.md
    packages/coding-agent/docs/message-types.md
    packages/coding-agent/src/core/session-manager.ts
    packages/coding-agent/src/core/messages.ts
    packages/coding-agent/src/core/tools/
    packages/agent/src/types.ts
    packages/ai/src/types.ts
)
echo "Checking Pi $candidate against reviewed revision $reviewed"
echo "$upstream/compare/$reviewed...$candidate"
changed=$(git -C "$repository" diff --no-renames --name-status refs/review/baseline refs/review/candidate -- "${paths[@]}")
if [[ -n $changed ]]; then
    printf '%s\n' "$changed"
    echo "Review these upstream changes and rerun the Pi fixture tests before advancing the baseline." >&2
    exit 1
fi
echo "The watched session, message, and tool files are unchanged."
