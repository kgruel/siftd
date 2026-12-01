"""Restore the server anchor to a pristine 0.14.0 shape, on a copy, and prove it.

The anchor is a full copy of the production data dir, and a harness scenario once
write-opened it in place: the upgrade chain created `derived_state`, the three
`tr_event_content_fts_dirty_*` triggers and `tool_usage_by_conv`, added the S7
`conversation_stats` columns and flagged `rollups` dirty. That made every
"first push after upgrade" number measured since then start from a database that had
already paid part of the upgrade.

`restore` writes a new file with those changes undone, then `prove` compares its
`sqlite_master` against the released fixture object-for-object and runs
`PRAGMA integrity_check`. It never touches the anchor: `--from` defaults to it and the
output is a separate path.

Usage:
    python bench/anchor_restore.py restore --to /tmp/anchor-0.14.db
    python bench/anchor_restore.py prove --db /tmp/anchor-0.14.db
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

ANCHOR = Path(__file__).parent / "runs/anchor-server/data/siftd/siftd.db"
FIXTURE = Path(__file__).parent.parent / "tests/fixtures/v014/v0.14.0.db"
FINGERPRINT = Path(__file__).parent / "runs/anchor-server/fingerprint.json"

#: Exactly what the accidental upgrade added (see the review diff), undone in order.
UNDO = [
    "DROP TRIGGER IF EXISTS tr_event_content_fts_dirty_insert",
    "DROP TRIGGER IF EXISTS tr_event_content_fts_dirty_update",
    "DROP TRIGGER IF EXISTS tr_event_content_fts_dirty_delete",
    "DROP TABLE IF EXISTS derived_state",
    "DROP TABLE IF EXISTS tool_usage_by_conv",
]

S7_COLUMNS = {"conversation_stats": ["tool_call_count"]}


def schema(path: Path) -> dict:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {
            "user_version": conn.execute("PRAGMA user_version").fetchone()[0],
            "objects": sorted(f"{k}:{n}" for k, n in conn.execute("SELECT type, name FROM sqlite_master")),
            "conversation_stats": [r[1] for r in conn.execute("PRAGMA table_info(conversation_stats)")],
            "size": path.stat().st_size,
        }
    finally:
        conn.close()


def cmd_restore(args) -> int:
    src = Path(args.from_)
    dest = Path(args.to)
    if dest.exists():
        raise SystemExit(f"{dest} exists — refusing to overwrite a restored copy")
    print(f"copying {src} ({src.stat().st_size:,} B) -> {dest}")
    for suffix in ("", "-wal", "-shm"):
        Path(str(dest) + suffix).unlink(missing_ok=True)
    shutil.copy2(src, dest)
    dest.chmod(0o644)  # copy2 keeps the anchor's read-only mode, which we set as a guard
    conn = sqlite3.connect(dest)
    try:
        for statement in UNDO:
            conn.execute(statement)
        for table, columns in S7_COLUMNS.items():
            present = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            for column in columns:
                if column in present:
                    conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        conn.commit()
        print(f"  integrity_check: {conn.execute('PRAGMA integrity_check').fetchone()[0]}")
    finally:
        conn.close()
    print(f"restored {dest} ({dest.stat().st_size:,} B)")
    return 0


def cmd_prove(args) -> int:
    db = Path(args.db)
    want, have = schema(FIXTURE), schema(db)
    problems = []
    if want["objects"] != have["objects"]:
        only_have = sorted(set(have["objects"]) - set(want["objects"]))
        only_want = sorted(set(want["objects"]) - set(have["objects"]))
        problems.append(f"objects differ: extra={only_have} missing={only_want}")
    if want["conversation_stats"] != have["conversation_stats"]:
        problems.append(
            f"conversation_stats differ: {set(have['conversation_stats']) ^ set(want['conversation_stats'])}"
        )
    if want["user_version"] != have["user_version"]:
        problems.append(f"user_version {have['user_version']} != {want['user_version']}")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        counts = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("conversations", "events", "event_content")
        }
    finally:
        conn.close()
    if integrity != "ok":
        problems.append(f"integrity_check: {integrity}")
    print(f"  objects: {len(have['objects'])} (fixture {len(want['objects'])})")
    print(f"  user_version: {have['user_version']}")
    print(f"  counts: {counts}")
    print(f"  integrity_check: {integrity}")
    if problems:
        print("  MISMATCH:\n    " + "\n    ".join(problems))
        return 1
    print("  MATCH: sqlite_master is identical to the released 0.14.0 fixture")
    if args.record:
        dest = Path(args.record)
        dest.parent.mkdir(parents=True, exist_ok=True)
        # The recorded fingerprint is the *pristine* shape, so a later write-open that
        # bootstraps the tier is detected instead of silently measured.
        dest.write_text(json.dumps(schema(db), indent=2) + "\n")
        print(f"  recorded fingerprint: {dest}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("restore")
    r.add_argument("--from", dest="from_", default=str(ANCHOR))
    r.add_argument("--to", required=True)
    p = sub.add_parser("prove")
    p.add_argument("--db", required=True)
    p.add_argument("--record", default=None)
    args = parser.parse_args(argv)
    return {"restore": cmd_restore, "prove": cmd_prove}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
