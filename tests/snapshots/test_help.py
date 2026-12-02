"""Snapshot tests for CLI help output stability.

Run with: pytest tests/snapshots/ -v
Update with: pytest tests/snapshots/ --snapshot-update -n 0

SNAPSHOT POLICY
---------------
Snapshots are stored in per-Python-version subdirectories:
  tests/snapshots/__snapshots__/py312/test_help.ambr
  tests/snapshots/__snapshots__/py313/test_help.ambr
  tests/snapshots/__snapshots__/py314/test_help.ambr

Each version writes only to its own directory, so --snapshot-update on one
version never affects another version's snapshots.

When making intentional help text changes, update all supported versions. The
snapshot must be produced by the interpreter that runs the test, and `run_siftd`
uses `sys.executable` for exactly that reason — so point `UV_PROJECT_ENVIRONMENT`
at a venv for that version rather than letting `uv run --python X.Y` replace the
working one:
  uv run pytest tests/snapshots/ --snapshot-update -n 0
  UV_PROJECT_ENVIRONMENT=/tmp/venv313 uv run --python 3.13 pytest tests/snapshots/ --snapshot-update -n 0
  UV_PROJECT_ENVIRONMENT=/tmp/venv314 uv run --python 3.14 pytest tests/snapshots/ --snapshot-update -n 0

When adding a new Python version to the CI matrix:
  1. Add the version to the matrix in .github/workflows/ci.yml.
  2. uv run --python X.Y pytest tests/snapshots/ --snapshot-update -n 0
  3. Commit both changes together.

The per-version directory routing is implemented in tests/conftest.py via a
pytest_configure hook that sets syrupy's snapshot_dirname before session start.

See also: docs/dev/snapshot-policy.md
"""

import os
import subprocess
import sys

import pytest

def run_siftd(cwd, *args: str) -> str:
    """Run siftd and return stdout.

    Through **this interpreter**, not `uv run`: argparse's rendering varies by
    Python version (3.14 moved a mutually exclusive group containing a positional
    to the end of the usage line), which is why the snapshots are per-version. A
    subprocess that resolved its own environment would render with whatever
    `.venv` happened to point at — so running these tests under, say, a 3.13
    interpreter while `uv` used a 3.14 project environment compared 3.14's output
    against the 3.13 snapshot and blamed the snapshot.

    `python -c` rather than the console script, so an editable install without its
    generated wrapper still works: the CLI sets `prog="siftd"` itself, so the
    rendered usage does not depend on argv[0].
    """
    # Set fixed terminal width for consistent argparse formatting
    env = {**os.environ, "HOME": ".snapshot123", "COLUMNS": "80"}
    # Use a display-only HOME so the default path wraps identically on all hosts.
    # If a lookup ever occurs, its relative path stays in the sandbox cwd.
    env.pop("XDG_DATA_HOME", None)
    env.pop("XDG_CONFIG_HOME", None)
    result = subprocess.run(
        [sys.executable, "-c", "from siftd.cli import main; raise SystemExit(main())", *args],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        cwd=cwd,
    )
    # Guard against an argparse error (exit 2, message on stderr, empty stdout)
    # masquerading as a passing empty snapshot — every --help here must succeed.
    assert result.returncode == 0, (
        f"`siftd {' '.join(args)}` exited {result.returncode}: {result.stderr.strip()}"
    )
    # The brand masthead bakes the running version into root --help; normalize it
    # so a version bump doesn't churn the snapshot (this pins help STRUCTURE, not
    # the version number — the same reason HOME is normalized to ~).
    from importlib.metadata import version

    assert result.stderr == ""
    return result.stdout.replace(f"siftd {version('siftd')}", "siftd X.Y.Z").replace(".snapshot123/", "~/")


# All top-level subcommands to test. (path/status/workspaces are NOT here — they
# are db/auth sub-verbs; running them at top level is an argparse error, which the
# run_siftd returncode guard now rejects. Branch sub-verbs are covered below.)
SUBCOMMANDS = [
    "mcp",
    "ingest",
    "search",
    "embed",
    "install",
    "register",
    "session-id",
    "tag",
    "id",
    "query",
    "show",
    "report",
    "backfill",
    "config",
    "adapters",
    "copy",
    "doctor",
    "peek",
    "export",
    "db",
]

# A sampling of branch sub-verbs — exercises the help grammar one level down
# (breadcrumb path, the leaf's own groups) the way the formerly-dead top-level
# path/status/workspaces entries never did.
BRANCH_SUBCOMMANDS = [
    ("db", "path"),
    ("db", "stats"),
    ("db", "workspaces"),
    ("auth", "status"),
]


class TestHelpSnapshots:
    """Snapshot test all --help outputs to catch unintended drift."""

    def test_root_help(self, snapshot, tmp_path):
        """Test root siftd --help output."""
        stdout = run_siftd(tmp_path, "--help")
        assert stdout == snapshot

    @pytest.mark.parametrize("subcommand", SUBCOMMANDS)
    def test_subcommand_help(self, subcommand, snapshot, tmp_path):
        """Test each subcommand's --help output."""
        stdout = run_siftd(tmp_path, subcommand, "--help")
        assert stdout == snapshot

    @pytest.mark.parametrize("parent,sub", BRANCH_SUBCOMMANDS)
    def test_branch_subcommand_help(self, parent, sub, snapshot, tmp_path):
        """Branch sub-verb --help renders through the same grammar one level down."""
        stdout = run_siftd(tmp_path, parent, sub, "--help")
        assert stdout == snapshot

    def test_db_restore_help(self, snapshot, tmp_path):
        """siftd db restore --help includes --dry-run."""
        stdout = run_siftd(tmp_path, "db", "restore", "--help")
        assert stdout == snapshot

    def test_db_receive_help(self, snapshot, tmp_path):
        """siftd db receive --help includes --dry-run."""
        stdout = run_siftd(tmp_path, "db", "receive", "--help")
        assert stdout == snapshot
