#!/usr/bin/env bash
# DESC: Check a core adapter against its latest upstream release
set -euo pipefail

usage="Usage: ./dev upstream-format {pi_agent|codex_cli|claude_code|antigravity_cli} [release]"
if [[ ${1:-} == --help ]]; then
    echo "$usage"
    echo "Defaults to the vendor's current release. An explicit release reproduces a comparison."
    exit 0
fi
if (( $# < 1 || $# > 2 )); then
    echo "$usage" >&2
    exit 2
fi

adapter=$1
candidate=${2:-}
paths=()
tag_prefix=
case "$adapter" in
    pi_agent)
        upstream=https://github.com/earendil-works/pi
        release_url=https://api.github.com/repos/earendil-works/pi/releases/latest
        release_field=.tag_name
        reviewed=fb0fe823539f6d04850f6e34748c01f01f212e1f  # v1.7.0
        paths=(
            packages/coding-agent/docs/session-format.md
            packages/coding-agent/docs/message-types.md
            packages/coding-agent/src/core/session-manager.ts
            packages/coding-agent/src/core/messages.ts
            packages/coding-agent/src/core/tools/
            packages/agent/src/types.ts
            packages/ai/src/types.ts
        )
        ;;
    codex_cli)
        upstream=https://github.com/openai/codex
        # The npm latest channel identifies the CLI among this monorepo's releases.
        release_url=https://registry.npmjs.org/@openai/codex/latest
        release_field=.version
        tag_prefix=rust-v
        reviewed=3d86e43b075adeba2193ec5c22ac92f55afd82e6  # rust-v0.172.0
        paths=(
            codex-rs/protocol/src/
            codex-rs/rollout/src/
            codex-rs/core/src/tools/
            codex-rs/tools/src/
            codex-rs/codex-api/src/sse/responses.rs
            codex-rs/core/src/session/turn.rs
            codex-rs/core/src/state/session.rs
            codex-rs/core/src/state/turn_token_usage.rs
            codex-rs/core/tests/suite/token_usage_rollout.rs
        )
        ;;
    claude_code)
        release_url=https://api.github.com/repos/anthropics/claude-code/releases/latest
        release_field=.tag_name
        reviewed=v2.1.332
        notes=https://github.com/anthropics/claude-code/releases
        ;;
    antigravity_cli)
        # Linux stable manifest used by Google's https://antigravity.google/cli/install.sh
        release_url=https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json
        release_field=.version
        reviewed=1.5.18
        notes='https://antigravity.google/changelog?tab=cli'
        ;;
    *)
        echo "$usage" >&2
        exit 2
        ;;
esac

if [[ -z $candidate ]]; then
    version=$(curl -fsSL --retry 2 --max-time 30 "$release_url" | jq -er "$release_field | strings | select(length > 0)")
    candidate="$tag_prefix$version"
fi
echo "Checking $adapter $candidate against $reviewed"

if (( ${#paths[@]} == 0 )); then
    echo "Release-review signal: $notes"
    if [[ $candidate != "$reviewed" ]]; then
        echo "Unreviewed release. Inspect a session transcript and run the adapter fixtures before updating the baseline." >&2
        exit 1
    fi
    echo "The published version matches the reviewed release."
    exit 0
fi

git check-ref-format "refs/tags/$candidate"
# Fetch trees only. Nothing from the upstream repository runs in this check.
repository=$(mktemp -d)
trap 'rm -rf -- "$repository"' EXIT
git init --quiet --bare "$repository"
git -C "$repository" fetch --quiet --no-tags --depth=1 --filter=blob:none "$upstream.git" \
    "$reviewed:refs/review/baseline" "refs/tags/$candidate:refs/review/candidate"
echo "$upstream/compare/$reviewed..$candidate"
changed=$(git -C "$repository" diff --no-renames --name-status refs/review/baseline refs/review/candidate -- "${paths[@]}")
if [[ -n $changed ]]; then
    printf '%s\n' "$changed"
    echo "Review these upstream changes and run the adapter fixtures before advancing the baseline." >&2
    exit 1
fi
echo "The watched session, message, and tool files are unchanged."
