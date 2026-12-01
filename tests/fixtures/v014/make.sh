#!/usr/bin/env bash
# Regenerate v0.14.0.db — the released-schema fixture the upgrade tests read.
#
# The point of a *real* old database is the shapes it lacks: no `derived_state`
# table at all (S2a), no `planner_stats` (S6a), a `conversation_stats` without
# `tool_call_count` (S7), no `tool_usage_by_conv`, and the fts-dirty triggers of
# the 0.14 line. Fixtures built by the current code cannot have those absences,
# and the campaign's whole upgrade story is "create-if-missing at the first
# write" — so a read that arrives before that write is exactly what this file is
# for.
#
# 0.14.0 is fetched from PyPI, so this needs network and is not part of CI.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

XDG_DATA_HOME="$work/data" XDG_CONFIG_HOME="$work/cfg" \
  uvx --from siftd==0.14.0 siftd ingest \
    --adapter claude_code --path "$here/corpus" -q

# VACUUM so the committed file is the ~460 kB the schema needs, not a WAL-grown
# 470 kB; also proves the fixture is a clean single-file database.
python3 - "$work/data/siftd/siftd.db" <<'PY'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute("VACUUM")
conn.commit()
print("conversations", conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0])
print("user_version", conn.execute("PRAGMA user_version").fetchone()[0])
print("stats columns", [r[1] for r in conn.execute("PRAGMA table_info(conversation_stats)")])
PY

cp "$work/data/siftd/siftd.db" "$here/v0.14.0.db"
echo "wrote $here/v0.14.0.db"
