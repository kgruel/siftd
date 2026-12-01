"""B5: an ordinary ``| head`` pipeline must exit quietly, not with a traceback.

These go through a real subprocess (not ``main(argv)`` in-process) because the
bug is an OS-level SIGPIPE/EPIPE on the real stdout file descriptor — capsys
replaces ``sys.stdout`` with an in-memory buffer that can never raise
``BrokenPipeError``, so only a subprocess exercises the backstop in
``cli/__init__.py main()``.
"""

import os
import subprocess
import sys
from pathlib import Path

from siftd.storage.sqlite import (
    create_database,
    get_or_create_harness,
    get_or_create_model,
    get_or_create_workspace,
    insert_conversation,
)

_RUN_MAIN = "from siftd.cli import main; import sys; sys.exit(main(sys.argv[1:]))"


def _make_big_db(db_path: Path, n: int = 3000) -> None:
    """A database with enough rows that `query` output exceeds the pipe buffer.

    A handful of rows (the standard ``test_db`` fixture) finishes writing
    before a downstream ``head -1`` has closed its end, so the race never
    triggers EPIPE. Thousands of rows guarantee the writer blocks on a full
    pipe buffer while the reader has already hung up.
    """
    conn = create_database(db_path)
    harness_id = get_or_create_harness(conn, "test_harness", source="test", log_format="jsonl")
    workspace_id = get_or_create_workspace(conn, "/test/project", "2024-01-01T10:00:00Z")
    get_or_create_model(conn, "claude-3-opus-20240229")
    for i in range(n):
        insert_conversation(
            conn,
            external_id=f"conv{i}",
            harness_id=harness_id,
            workspace_id=workspace_id,
            started_at="2024-01-15T10:00:00Z",
        )
    conn.commit()
    conn.close()


def _run_piped_through_head(db_path: Path) -> tuple[int, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path("src").resolve())
    writer = subprocess.Popen(
        [sys.executable, "-c", _RUN_MAIN, "--db", str(db_path), "query", "-n", "3000"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    reader = subprocess.Popen(["head", "-1"], stdin=writer.stdout, stdout=subprocess.DEVNULL)
    writer.stdout.close()
    reader.wait()
    rc = writer.wait(timeout=10)
    stderr = writer.stderr.read().decode()
    return rc, stderr


class TestBrokenPipeBackstop:
    def test_query_piped_to_head_exits_quietly(self, tmp_path):
        db_path = tmp_path / "test.db"
        _make_big_db(db_path)
        rc, stderr = _run_piped_through_head(db_path)
        assert rc == 141  # 128 + SIGPIPE, matching the 128+signal convention (130 = Ctrl+C)
        assert "BrokenPipeError" not in stderr
        assert "Exception ignored" not in stderr
        assert "Traceback" not in stderr
