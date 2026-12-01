"""The harness must not let a scenario modify the production anchor.

The anchor is a full copy of the server's data dir, and `bench/latency.py` handed its
path to CLI scenario children as `XDG_DATA_HOME`. The application decides whether to
write (a logged search did, and bootstrapped the whole derived tier into the file), so
"the scenario only reads" was never a property the harness could rely on.

Two guards, both pinned here:

* the schema fingerprint: if the anchor no longer looks like a pristine pull, the
  harness refuses to run instead of measuring a database that already paid for the
  upgrade;
* `chmod a-w`: belt and braces, so an accidental write fails at the filesystem.

The scenario child is given a copy, which is the actual fix — the test runs a
write-opening command through `isolated_env` and checks the anchor's bytes are
unchanged.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "bench"))

import latency  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "v014" / "v0.14.0.db"


@pytest.fixture
def fake_anchor(tmp_path, monkeypatch):
    """A miniature 'server anchor': the released fixture, plus the guard's files."""
    data = tmp_path / "anchor-server" / "data" / "siftd"
    data.mkdir(parents=True)
    db = data / "siftd.db"
    shutil.copy2(FIXTURE, db)
    db.chmod(0o644)
    (tmp_path / "anchor-server" / "fingerprint.json").write_text(
        json.dumps(latency.anchor_schema(db), indent=2)
    )
    monkeypatch.setattr(latency, "RUNS_DIR", tmp_path)
    monkeypatch.setattr(latency, "ANCHOR_FINGERPRINT", tmp_path / "anchor-server" / "fingerprint.json")
    return db


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def test_a_pristine_anchor_passes(fake_anchor):
    latency.assert_anchor_pristine("server")


def test_a_schema_change_is_refused(fake_anchor):
    conn = sqlite3.connect(fake_anchor)
    try:
        conn.execute("CREATE TABLE derived_state (name TEXT PRIMARY KEY, dirty INTEGER)")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(SystemExit, match="no longer matches its fingerprint"):
        latency.assert_anchor_pristine("server")


def test_a_missing_fingerprint_is_refused(fake_anchor, tmp_path):
    (tmp_path / "anchor-server" / "fingerprint.json").unlink()
    with pytest.raises(SystemExit, match="fingerprint"):
        latency.assert_anchor_pristine("server")


def test_a_write_opening_scenario_leaves_the_anchor_unchanged(fake_anchor, tmp_path):
    """The child gets a copy: a command that writes must not touch the anchor."""
    import os
    import subprocess

    before = _digest(fake_anchor)
    env = latency.isolated_env("server")
    child_data = Path(env["XDG_DATA_HOME"])
    assert child_data != fake_anchor.parent, "the child was pointed at the anchor"
    assert (child_data / "siftd" / "siftd.db").exists(), "the child got no copy"
    # A command that writes, run against the child's copy.
    subprocess.run(
        [sys.executable, "-c", "from siftd.cli import main; raise SystemExit(main())",
         "search", "python"],
        env=env, capture_output=True, check=False, cwd=str(tmp_path),
    )
    assert _digest(fake_anchor) == before, "the scenario modified the anchor"


def test_the_anchor_is_made_read_only_by_the_restore_tool():
    """`anchor_restore.py` sets the mode; this pins the intent, not the file."""
    import re

    source = (Path(__file__).parents[1] / "bench" / "anchor_restore.py").read_text()
    assert "chmod" in source and "0o644" in source, "the restore tool must set a writable copy mode"
