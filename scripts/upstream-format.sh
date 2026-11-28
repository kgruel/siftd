#!/usr/bin/env bash
# DESC: Check a core adapter against its latest upstream release
set -euo pipefail

usage="Usage: ./dev upstream-format {antigravity_cli|claude_code|codex_cli|copilot_cli|opencode|pi_agent|vscode} [release]"
if [[ ${1:-} == --help ]]; then
    echo "$usage"
    echo "Defaults to the vendor's current release. An explicit release reproduces a comparison."
    exit 0
fi
if (( $# < 1 || $# > 2 )); then
    echo "$usage" >&2
    exit 2
fi

release_version() {
    local url=$1 field=$2
    local -a curl_args=(-fsSL --retry 2 --max-time 30)
    if [[ $url == https://api.github.com/* && -n ${GITHUB_TOKEN:-} ]]; then
        curl_args+=(-H "Authorization: Bearer $GITHUB_TOKEN")
    fi
    if ! curl "${curl_args[@]}" "$url" | jq -er "$field | strings | select(length > 0)"; then
        echo "Could not read release metadata from $url." >&2
        return 2
    fi
}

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
    opencode)
        upstream=https://github.com/anomalyco/opencode
        if [[ -z $candidate ]]; then
            # The two maintained CLI majors have separate stable npm packages and databases.
            # GitHub's single releases/latest endpoint currently follows the 1.x line.
            status=0
            for package in opencode-ai @opencode/cli; do
                version=$(release_version "https://registry.npmjs.org/$package/latest" .version)
                "$0" "$adapter" "v$version" || {
                    rc=$?
                    if (( rc > status )); then status=$rc; fi
                }
            done
            exit "$status"
        fi
        paths=(
            packages/core/src/database/
            packages/core/src/session/sql.ts
            packages/core/src/session/projector.ts
        )
        case "$candidate" in
            v1.*)
                reviewed=f4e363c8295fa90a03dddc451882fffe8fbce357  # v1.19.6
                paths+=(
                    packages/schema/src/v1/session.ts
                    packages/opencode/src/session/session.ts
                    packages/opencode/src/session/processor.ts
                    packages/opencode/src/session/message-v2.ts
                    packages/opencode/src/tool/
                )
                ;;
            v2.*)
                reviewed=fc31a485317970bcf6be7b431a9830aaef875731  # v2.4.2
                paths+=(
                    packages/schema/src/session-message.ts
                    packages/schema/src/session-event.ts
                    packages/schema/src/session-legacy.ts
                    packages/cli/src/database-path.ts
                    packages/schema/src/token-usage.ts
                    packages/core/src/session/history.ts
                    packages/core/src/session/message.ts
                    packages/core/src/session/usage.ts
                    packages/core/src/session/store.ts
                    packages/core/src/session/runner/publish-llm-event.ts
                    packages/core/src/tool/
                )
                ;;
            *)
                echo "Unreviewed OpenCode release line: $candidate" >&2
                exit 1
                ;;
        esac
        ;;
    vscode)
        upstream=https://github.com/microsoft/vscode
        release_url=https://update.code.visualstudio.com/api/releases/stable
        release_field='.[0]'
        reviewed=661626d0e72f97806550790a98fb87116c9db825  # 1.148.0
        chat=src/vs/workbench/contrib/chat
        paths=(
            "$chat/common/model/"
            "$chat/common/chatService/chatService.ts"
            "$chat/common/chatUsage.ts"
            "$chat/common/tools/terminalToolIds.ts"
            "$chat/common/tools/builtinTools/"
            "$chat/browser/agentSessions/agentHost/stateToProgressAdapter.ts"
            src/vs/platform/agentHost/node/claude/claudeMapSessionEvents.ts
            src/vs/platform/agentHost/node/codex/codexMapAppServerEvents.ts
            src/vs/platform/agentHost/node/copilot/copilotAgentSession.ts
            extensions/copilot/package.json
            extensions/copilot/src/extension/intents/node/toolCallingLoop.ts
            extensions/copilot/src/extension/intents/test/node/toolCallingLoopUsage.spec.ts
            extensions/copilot/src/extension/prompt/node/chatMLFetcher.ts
            extensions/copilot/src/extension/tools/common/toolNames.ts
        )
        ;;
    copilot_cli)
        # The released binary writes private session.usage_record receipts absent
        # from the public Copilot SDK protocol. Track every stable CLI release.
        release_url=https://api.github.com/repos/github/copilot-cli/releases/latest
        release_field=.tag_name
        reviewed=v1.0.117
        notes=https://github.com/github/copilot-cli/releases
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
    version=$(release_version "$release_url" "$release_field")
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
