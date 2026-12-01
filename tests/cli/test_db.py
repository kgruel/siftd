"""Tests for siftd db namespace commands."""

import io
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from siftd.cli import main


def test_db_help():
    """siftd db prints help."""
    rc = main(["db"])
    assert rc == 0


def test_db_merge_no_longer_accepts_no_fts():
    """Removed in 0.13.0 (#74); unlike `db receive`, no client sends it."""
    from siftd.cli import _build_parser

    with pytest.raises(SystemExit) as exc:
        _build_parser().parse_args(["db", "merge", "x.db", "--no-fts"])
    assert exc.value.code == 2


def test_db_receive_hides_no_fts_but_accepts_it(capsys):
    """Sync clients send `db receive --no-fts`; it stays accepted, unadvertised (#74)."""
    with pytest.raises(SystemExit) as exc:
        main(["db", "receive", "--help"])
    assert exc.value.code == 0
    assert "--no-fts" not in capsys.readouterr().out

    from siftd.cli import _build_parser

    assert _build_parser().parse_args(["db", "receive", "--no-fts"]).no_fts is True


def test_db_slice_no_fts_help_remains_effective(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["db", "slice", "--help"])
    assert exc.value.code == 0
    output = " ".join(capsys.readouterr().out.split())
    assert "--no-fts" in output
    assert "Skip FTS5 index rebuild in output" in output
    assert "Compatibility no-op" not in output


def test_db_info(test_db, capsys):
    """siftd db info shows database metadata."""
    rc = main(["--db", str(test_db), "db", "info"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Path" in out
    assert "Size" in out
    assert "Schema version" in out
    assert "FTS5 index" in out


def test_db_stats(test_db, capsys):
    """siftd db stats delegates to status."""
    rc = main(["--db", str(test_db), "db", "stats"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Conversations" in out


def test_db_workspaces(test_db, capsys):
    """siftd db workspaces lists workspaces."""
    rc = main(["--db", str(test_db), "db", "workspaces"])
    assert rc == 0


def test_db_path(capsys):
    """siftd db path shows XDG paths."""
    rc = main(["db", "path"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Data directory" in out


def test_db_diagnostics_accept_partial_historical_schema(tmp_path, capsys):
    db = tmp_path / "historical.db"
    conn = sqlite3.connect(db)
    conn.executescript("PRAGMA user_version = 1; CREATE TABLE tags (id); INSERT INTO tags VALUES (1);")
    conn.close()
    original = db.read_bytes()

    assert main(["--db", str(db), "db", "info"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"Schema version\s+1", out) and re.search(r"FTS5 index\s+no", out)
    target = tmp_path / "absent.db"
    assert main(["--db", str(target), "db", "restore", str(db), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"tags\s+1\s+0", out)
    assert "content_blobs" not in out
    assert db.read_bytes() == original
    assert not target.exists()


def test_db_vacuum(test_db, capsys):
    """siftd db vacuum compacts without error."""
    rc = main(["--db", str(test_db), "db", "vacuum"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Before" in out
    assert "After" in out


def test_db_backup(test_db, tmp_path, capsys):
    """siftd db backup creates a valid SQLite copy."""
    target = tmp_path / "backup.db"
    rc = main(["--db", str(test_db), "db", "backup", str(target)])
    assert rc == 0
    assert target.exists()

    # Verify it's a valid SQLite DB
    conn = sqlite3.connect(str(target))
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()]
    conn.close()
    assert "conversations" in tables


def test_db_backup_refuses_overwrite(test_db, tmp_path, capsys):
    """siftd db backup refuses to overwrite without --force."""
    target = tmp_path / "backup.db"
    target.write_text("existing")
    rc = main(["--db", str(test_db), "db", "backup", str(target)])
    assert rc == 1
    assert "already exists" in capsys.readouterr().err


def test_db_backup_force_overwrite(test_db, tmp_path):
    """siftd db backup --force overwrites existing file."""
    target = tmp_path / "backup.db"
    target.write_text("existing")
    rc = main(["--db", str(test_db), "db", "backup", str(target), "--force"])
    assert rc == 0


def test_db_backup_includes_uncheckpointed_wal_commits(test_db, tmp_path):
    """Backup reads the live WAL state instead of only the main DB file."""
    writer = sqlite3.connect(str(test_db))
    try:
        writer.execute("PRAGMA journal_mode = WAL")
        writer.execute(
            "INSERT INTO tags VALUES ('tag-wal', 'wal-backup', NULL, '2024-01-01T00:00:00Z')"
        )
        writer.commit()
        assert Path(f"{test_db}-wal").exists()

        target = tmp_path / "backup.db"
        rc = main(["--db", str(test_db), "db", "backup", str(target)])
        assert rc == 0
    finally:
        writer.close()

    conn = sqlite3.connect(str(target))
    try:
        row = conn.execute(
            "SELECT 1 FROM tags WHERE name = 'wal-backup'"
        ).fetchone()
    finally:
        conn.close()

    assert row is not None


def test_db_restore_roundtrip(test_db, tmp_path, capsys):
    """Backup then restore produces working database."""
    backup_path = tmp_path / "backup.db"
    main(["--db", str(test_db), "db", "backup", str(backup_path)])

    # Restore to a new location
    new_db = tmp_path / "restored.db"
    rc = main(["--db", str(new_db), "db", "restore", str(backup_path)])
    assert rc == 0

    # Query the restored DB
    rc = main(["--db", str(new_db), "query"])
    assert rc == 0


def test_db_restore_validates_sqlite(test_db, tmp_path, capsys):
    """siftd db restore rejects non-SQLite files."""
    bad_file = tmp_path / "not-a-db.txt"
    bad_file.write_text("this is not sqlite")
    rc = main(["--db", str(tmp_path / "out.db"), "db", "restore", str(bad_file)])
    assert rc == 1
    assert "Not a valid SQLite" in capsys.readouterr().err


def test_db_restore_refuses_overwrite(test_db, tmp_path, capsys):
    """siftd db restore refuses to overwrite without --force."""
    backup_path = tmp_path / "backup.db"
    main(["--db", str(test_db), "db", "backup", str(backup_path)])

    # test_db already exists, restore should refuse
    rc = main(["--db", str(test_db), "db", "restore", str(backup_path)])
    assert rc == 1
    assert "already exists" in capsys.readouterr().err


@pytest.mark.parametrize("mode", ["WAL", "DELETE"])
def test_restore_refuses_incomplete_snapshot_before_touching_target(tmp_path, capsys, mode):
    source = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("CREATE TABLE pages(data BLOB)")
        conn.executemany("INSERT INTO pages VALUES (zeroblob(4096))", [()] * 512)
        conn.commit()
    with closing(sqlite3.connect(target)) as conn:
        conn.execute("CREATE TABLE original(id)")
    original = target.read_bytes()
    # Force actual page spills so the rollback journal needs recovery. In WAL
    # mode leave committed frames that a bare file copy would omit.
    script = """
import os, sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute("PRAGMA journal_mode = " + sys.argv[2])
conn.execute("PRAGMA wal_autocheckpoint = 0")
conn.execute("PRAGMA cache_size = 8")
conn.execute("UPDATE pages SET data = randomblob(4096)")
if sys.argv[2] == "WAL":
    conn.commit()
os._exit(23)
"""
    assert subprocess.run([sys.executable, "-c", script, str(source), mode], timeout=20).returncode == 23
    for option in ("--dry-run", "--force"):
        assert main(["--db", str(target), "db", "restore", str(source), option]) == 1
        assert "standalone backup" in capsys.readouterr().err
        assert target.read_bytes() == original


def test_force_restore_of_damaged_target_and_same_file_guard(tmp_path, capsys):
    source = tmp_path / "source.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("CREATE TABLE saved(id)")
    target = tmp_path / "target.db"
    target.write_bytes(b"damaged database")
    assert main(["--db", str(target), "db", "restore", str(source), "--force"]) == 0
    with closing(sqlite3.connect(target)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM saved").fetchone() == (0,)
    original = source.read_bytes()
    assert main(["--db", str(source), "db", "restore", str(source), "--force"]) == 1
    assert "same file" in capsys.readouterr().err
    assert source.read_bytes() == original


def test_db_restore_force_preserves_live_reader_and_retires_sidecars(test_db, tmp_path):
    """Forced restore updates the live WAL through SQLite and retires it on last close."""
    seed = sqlite3.connect(str(test_db))
    try:
        seed.execute(
            "INSERT INTO tags VALUES ('tag-backup', 'backup-tag', NULL, '2024-01-01T00:00:00Z')"
        )
        seed.commit()
    finally:
        seed.close()

    backup_path = tmp_path / "backup.db"
    assert main(["--db", str(test_db), "db", "backup", str(backup_path)]) == 0

    target = tmp_path / "restored.db"
    assert main(["--db", str(target), "db", "restore", str(backup_path)]) == 0

    writer = sqlite3.connect(str(target))
    reader = sqlite3.connect(str(target))
    try:
        writer.execute("PRAGMA journal_mode = WAL")
        reader.execute("PRAGMA journal_mode = WAL")
        reader.execute("SELECT COUNT(*) FROM tags").fetchone()
        writer.execute(
            "INSERT INTO tags VALUES ('tag-stale', 'stale-tag', NULL, '2024-01-02T00:00:00Z')"
        )
        writer.commit()
        writer.close()
        assert Path(f"{target}-wal").exists()
        assert Path(f"{target}-shm").exists()

        rc = main(["--db", str(target), "db", "restore", str(backup_path), "--force"])
        assert rc == 0
        assert reader.execute("SELECT 1 FROM tags WHERE name='stale-tag'").fetchone() is None
    finally:
        reader.close()
    assert not Path(f"{target}-wal").exists()
    assert not Path(f"{target}-shm").exists()

    conn = sqlite3.connect(str(target))
    try:
        backup_row = conn.execute(
            "SELECT 1 FROM tags WHERE name = 'backup-tag'"
        ).fetchone()
        stale_row = conn.execute(
            "SELECT 1 FROM tags WHERE name = 'stale-tag'"
        ).fetchone()
    finally:
        conn.close()

    assert backup_row is not None
    assert stale_row is None


def _remote_cfg(path="/remote.db", host=None, name="r"):
    return {
        "name": name,
        "host": host,
        "path": path,
        "last_push": None,
        "last_pull": None,
    }


class TestDbRemoteSubcommands:
    def test_remote_add_host_path(self, monkeypatch, capsys):
        called = []
        monkeypatch.setattr("siftd.config_sync.set_sync_remote", lambda n, h, p: called.append((n, h, p)))
        rc = main(["db", "remote", "add", "team", "host:/data/team.db"])
        assert rc == 0
        assert called == [("team", "host", "/data/team.db")]

    def test_remote_add_local_path(self, monkeypatch):
        called = []
        monkeypatch.setattr("siftd.config_sync.set_sync_remote", lambda n, h, p: called.append((n, h, p)))
        rc = main(["db", "remote", "add", "nas", "/mnt/team.db"])
        assert rc == 0
        assert called == [("nas", None, "/mnt/team.db")]

    def test_remote_add_http_url(self, monkeypatch, capsys):
        # B6: an http(s) target stores host=None with the whole URL in path
        # (the convention `_is_http_remote` reads back in api/sync.py), not
        # the host:path split that would otherwise mangle the scheme.
        called = []
        monkeypatch.setattr("siftd.config_sync.set_sync_remote", lambda n, h, p: called.append((n, h, p)))
        rc = main(["db", "remote", "add", "homelab", "https://siftd.gruel.network"])
        assert rc == 0
        assert called == [("homelab", None, "https://siftd.gruel.network")]
        out = capsys.readouterr().out
        assert "https://siftd.gruel.network" in out
        assert "(local)" not in out

    def test_remote_list_empty(self, monkeypatch, capsys):
        monkeypatch.setattr("siftd.config_sync.get_sync_remotes", lambda: [])
        rc = main(["db", "remote", "list"])
        assert rc == 0
        assert "No remotes configured" in capsys.readouterr().err

    def test_remote_list_with_entries(self, monkeypatch, capsys):
        monkeypatch.setattr(
            "siftd.config_sync.get_sync_remotes",
            lambda: [{
                "name": "team",
                "host": "box",
                "path": "/data/team.db",
                "last_push": "2024-01-01T00:00:00+00:00",
                "last_pull": "2024-01-02T00:00:00+00:00",
            }],
        )
        rc = main(["db", "remote", "list"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "team" in out and "last push" in out and "last pull" in out

    def test_remote_list_http_remote_not_labeled_local(self, monkeypatch, capsys):
        # B6 regression: a URL remote stores host=None with the URL in path;
        # the old `host is None` => "(local)" heuristic mislabeled it.
        monkeypatch.setattr(
            "siftd.config_sync.get_sync_remotes",
            lambda: [{
                "name": "homelab",
                "host": None,
                "path": "https://siftd.gruel.network",
                "last_push": None,
                "last_pull": None,
            }],
        )
        rc = main(["db", "remote", "list"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "https://siftd.gruel.network" in out
        assert "(local)" not in out

    def test_remote_remove(self, monkeypatch, capsys):
        monkeypatch.setattr("siftd.config_sync.remove_sync_remote", lambda n: True)
        assert main(["db", "remote", "remove", "team"]) == 0
        monkeypatch.setattr("siftd.config_sync.remove_sync_remote", lambda n: False)
        assert main(["db", "remote", "remove", "team"]) == 1


class TestDbPushPull:
    def test_push_remote_missing(self, test_db, monkeypatch, capsys):
        monkeypatch.setattr("siftd.config_sync.get_sync_remote", lambda n: None)
        rc = main(["--db", str(test_db), "db", "push", "missing"])
        assert rc == 1
        assert "not found" in capsys.readouterr().err

    def test_pull_remote_missing(self, test_db, monkeypatch, capsys):
        monkeypatch.setattr("siftd.config_sync.get_sync_remote", lambda n: None)
        rc = main(["--db", str(test_db), "db", "pull", "missing"])
        assert rc == 1
        assert "not found" in capsys.readouterr().err

    def test_push_db_missing(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("siftd.config_sync.get_sync_remote", lambda n: _remote_cfg())
        rc = main(["--db", str(tmp_path / "missing.db"), "db", "push", "r"])
        assert rc == 1
        assert "Database not found" in capsys.readouterr().err

    def test_push_sync_error(self, test_db, monkeypatch, capsys):
        from siftd.api.sync import SyncError

        monkeypatch.setattr("siftd.config_sync.get_sync_remote", lambda n: _remote_cfg())
        monkeypatch.setattr("siftd.api.sync.sync_push", lambda **kw: (_ for _ in ()).throw(SyncError("boom")))
        rc = main(["--db", str(test_db), "db", "push", "r"])
        assert rc == 1
        assert "Push failed" in capsys.readouterr().err

    def test_push_dry_run_and_success(self, test_db, monkeypatch, capsys):
        monkeypatch.setattr("siftd.config_sync.get_sync_remote", lambda n: _remote_cfg())
        monkeypatch.setattr(
            "siftd.api.sync.sync_push",
            lambda **kw: SimpleNamespace(conversations=2, size_bytes=2048, dry_run=True,
                                         remote_existed=True, windows=1, last_push_updated=False),
        )
        rc = main(["--db", str(test_db), "db", "push", "r", "--dry-run"])
        assert rc == 0
        assert "Would push 2 conversations" in capsys.readouterr().out

        monkeypatch.setattr(
            "siftd.api.sync.sync_push",
            lambda **kw: SimpleNamespace(conversations=2, size_bytes=2048, dry_run=False,
                                         remote_existed=False, windows=1,
                                         last_push_updated=True, owned=None),
        )
        rc = main(["--db", str(test_db), "db", "push", "r"])
        assert rc == 0
        assert "new remote database" in capsys.readouterr().out

    def test_push_success_uses_fmt_count_for_conversations(self, test_db, monkeypatch, capsys):
        """I6: the confirmation count is digit-grouped (fmt_count); the byte
        size next to it is untouched — a separate slice replaces that."""
        monkeypatch.setattr("siftd.config_sync.get_sync_remote", lambda n: _remote_cfg())
        monkeypatch.setattr(
            "siftd.api.sync.sync_push",
            lambda **kw: SimpleNamespace(conversations=12345, size_bytes=2048, dry_run=False,
                                         remote_existed=True, windows=1,
                                         last_push_updated=True, owned=6789),
        )
        rc = main(["--db", str(test_db), "db", "push", "r"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "12,345 conversations" in out
        assert "6,789 owned" in out

    def test_pull_sync_error_empty_dry_run_and_success(self, test_db, monkeypatch, capsys):
        from siftd.api.sync import SyncError

        monkeypatch.setattr("siftd.config_sync.get_sync_remote", lambda n: _remote_cfg())
        monkeypatch.setattr("siftd.api.sync.sync_pull", lambda **kw: (_ for _ in ()).throw(SyncError("boom")))
        rc = main(["--db", str(test_db), "db", "pull", "r"])
        assert rc == 1
        assert "Pull failed" in capsys.readouterr().err

        monkeypatch.setattr(
            "siftd.api.sync.sync_pull",
            lambda **kw: SimpleNamespace(conversations=0, size_bytes=0, dry_run=False),
        )
        rc = main(["--db", str(test_db), "db", "pull", "r"])
        assert rc == 0
        assert "Nothing new to pull" in capsys.readouterr().out

        monkeypatch.setattr(
            "siftd.api.sync.sync_pull",
            lambda **kw: SimpleNamespace(conversations=3, size_bytes=1024, dry_run=True),
        )
        rc = main(["--db", str(test_db), "db", "pull", "r", "--dry-run"])
        assert rc == 0
        assert "Would pull 3 conversations" in capsys.readouterr().out

        monkeypatch.setattr(
            "siftd.api.sync.sync_pull",
            lambda **kw: SimpleNamespace(conversations=3, size_bytes=1024, dry_run=False),
        )
        rc = main(["--db", str(test_db), "db", "pull", "r"])
        assert rc == 0
        assert "Pulled 3 conversations" in capsys.readouterr().out

    def test_push_file_not_found_and_zero(self, test_db, monkeypatch, capsys):
        monkeypatch.setattr("siftd.config_sync.get_sync_remote", lambda n: _remote_cfg())
        monkeypatch.setattr("siftd.api.sync.sync_push", lambda **kw: (_ for _ in ()).throw(FileNotFoundError("no db")))
        rc = main(["--db", str(test_db), "db", "push", "r"])
        assert rc == 1
        assert "no db" in capsys.readouterr().err

        monkeypatch.setattr(
            "siftd.api.sync.sync_push",
            lambda **kw: SimpleNamespace(conversations=0, size_bytes=0, dry_run=False,
                                         remote_existed=True, windows=1, last_push_updated=False),
        )
        rc = main(["--db", str(test_db), "db", "push", "r"])
        assert rc == 0
        assert "Nothing new to push" in capsys.readouterr().out


class _FakeStdin:
    def __init__(self, data=b"", *, is_tty=False):
        self.buffer = io.BytesIO(data)
        self._is_tty = is_tty

    def isatty(self):
        return self._is_tty


class _FakeStdout:
    def __init__(self, *, is_tty=False):
        self.buffer = io.BytesIO()
        self._is_tty = is_tty
        self.out = []

    def isatty(self):
        return self._is_tty

    def write(self, s):
        self.out.append(s)
        return len(s)

    def flush(self):
        pass


class TestDbSendReceive:
    def test_send_missing_db_and_tty_stdout(self, test_db, tmp_path, monkeypatch, capsys):
        rc = main(["--db", str(tmp_path / "missing.db"), "db", "send"])
        assert rc == 1
        assert "Database not found" in capsys.readouterr().err

        fake_out = _FakeStdout(is_tty=True)
        monkeypatch.setattr("sys.stdout", fake_out)
        rc = main(["--db", str(test_db), "db", "send"])
        assert rc == 1

    def test_send_zero_success_and_slice_error(self, test_db, monkeypatch, capsys):
        monkeypatch.setattr(
            "siftd.api.slice.slice_database",
            lambda **kw: {"conversations": 0, "size_bytes": 0},
        )
        rc = main(["--db", str(test_db), "db", "send"])
        assert rc == 0
        assert '"conversations": 0' in capsys.readouterr().err

        def _missing(**kw):
            raise FileNotFoundError("bad source")

        monkeypatch.setattr("siftd.api.slice.slice_database", _missing)
        rc = main(["--db", str(test_db), "db", "send"])
        assert rc == 1
        assert "bad source" in capsys.readouterr().err

    def test_send_streams_binary_when_nonzero(self, test_db, monkeypatch):
        fake_out = _FakeStdout(is_tty=False)
        monkeypatch.setattr("sys.stdout", fake_out)

        def _slice(**kw):
            Path(kw["target_path"]).write_bytes(b"sqlite")
            return {"conversations": 1, "size_bytes": 6}

        monkeypatch.setattr("siftd.api.slice.slice_database", _slice)
        monkeypatch.setattr("shutil.copyfileobj", lambda src, dst: dst.write(src.read()))
        assert main(["--db", str(test_db), "db", "send", "--since", "2024-01-01", "-w", "proj"]) == 0
        from siftd.domain.sync import SYNC_HEADER
        assert fake_out.buffer.getvalue() == SYNC_HEADER + b"sqlite"

    def test_receive_tty_empty_success_and_errors(self, test_db, monkeypatch, capsys):
        monkeypatch.setattr("sys.stdin", _FakeStdin(is_tty=True))
        rc = main(["--db", str(test_db), "db", "receive"])
        assert rc == 1
        assert "No data on stdin" in capsys.readouterr().err

        monkeypatch.setattr("sys.stdin", _FakeStdin(b""))
        rc = main(["--db", str(test_db), "db", "receive"])
        assert rc == 1
        assert "Empty input" in capsys.readouterr().err

        monkeypatch.setattr("sys.stdin", _FakeStdin(b"sqlite-bytes"))
        monkeypatch.setattr("siftd.api.receive.receive_database", lambda *a, **k: {"status": "merged", "conversations": 1})
        rc = main(["--db", str(test_db), "db", "receive", "--no-fts"])
        assert rc == 0
        assert '"status": "merged"' in capsys.readouterr().out

        monkeypatch.setattr("sys.stdin", _FakeStdin(b"sqlite-bytes"))
        monkeypatch.setattr("siftd.api.receive.receive_database", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad db")))
        rc = main(["--db", str(test_db), "db", "receive"])
        assert rc == 1
        assert "bad db" in capsys.readouterr().err

        monkeypatch.setattr("sys.stdin", _FakeStdin(b"sqlite-bytes"))
        monkeypatch.setattr("siftd.api.receive.receive_database", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("merge failed")))
        rc = main(["--db", str(test_db), "db", "receive"])
        assert rc == 1
        assert "merge failed" in capsys.readouterr().err

        monkeypatch.setattr("sys.stdin", _FakeStdin(b"sqlite-bytes"))
        monkeypatch.setattr("siftd.api.receive.receive_database", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
        rc = main(["--db", str(test_db), "db", "receive"])
        assert rc == 1
        assert '"error_type": "database_locked"' in capsys.readouterr().err


class TestDbProcess:
    def test_process_skipped_is_benign(self, test_db, monkeypatch, capsys):
        monkeypatch.setattr(
            "siftd.api.inbox.process_inbox",
            lambda db_path: [
                {"id": "p1", "status": "done", "conversations": 2},
                {"id": "p2", "status": "skipped"},
            ],
        )

        rc = main(["--db", str(test_db), "db", "process"])

        assert rc == 0
        captured = capsys.readouterr()
        assert "p1: merged (2 conversations)" in captured.out
        assert "p2: skipped (claimed by another processor)" in captured.out
        assert "Processed 2 payload(s), 0 error(s)." in captured.out
        assert captured.err == ""


class TestDbErrorPaths:
    def test_info_vacuum_backup_restore_missing_db(self, tmp_path, capsys):
        missing = tmp_path / "missing.db"
        assert main(["--db", str(missing), "db", "info"]) == 1
        assert main(["--db", str(missing), "db", "vacuum"]) == 1
        assert main(["--db", str(missing), "db", "backup", str(tmp_path / "b.db")]) == 1
        assert main(["--db", str(tmp_path / "out.db"), "db", "restore", str(tmp_path / "nope.db")]) == 1

    def test_slice_missing_and_force_overwrite(self, test_db, tmp_path, monkeypatch, capsys):
        # missing local DB path
        assert main(["--db", str(tmp_path / "missing.db"), "db", "slice", str(tmp_path / "x.db")]) == 1

        # force-overwrite path + FileNotFoundError from API
        out = tmp_path / "slice.db"
        out.write_text("existing")

        def _missing(**kw):
            raise FileNotFoundError("source gone")

        monkeypatch.setattr("siftd.api.slice.slice_database", _missing)
        rc = main(["--db", str(test_db), "db", "slice", str(out), "--force"])
        assert rc == 1
        assert "source gone" in capsys.readouterr().err

    def test_merge_missing_db_source_runtime_and_detail_lines(self, test_db, tmp_path, monkeypatch, capsys):
        # source file missing
        assert main(["--db", str(test_db), "db", "merge", str(tmp_path / "nope.db")]) == 1

        # valid source file but missing target db
        src = tmp_path / "src.db"
        src.write_bytes(b"SQLite format 3\x00demo")
        assert main(["--db", str(tmp_path / "missing.db"), "db", "merge", str(src)]) == 1

        # runtime failure from merge API
        monkeypatch.setattr("siftd.api.merge.merge_database", lambda **kw: (_ for _ in ()).throw(RuntimeError("merge bad")))
        rc = main(["--db", str(test_db), "db", "merge", str(src)])
        assert rc == 1
        assert "Merge failed" in capsys.readouterr().err

        # success branch prints replaced/tags/workspace details
        monkeypatch.setattr(
            "siftd.api.merge.merge_database",
            lambda **kw: {
                "conversations": 1,
                "replaced_conversations": 2,
                "skipped_conversations": 3,
                "prompts": 4,
                "responses": 5,
                "tool_calls": 6,
                "content_blobs": 7,
                "tags": 8,
                "workspaces_matched": 9,
            },
        )
        rc = main(["--db", str(test_db), "db", "merge", str(src)])
        assert rc == 0
        out = capsys.readouterr().out
        # Guard the values, not just the labels: conversation breakdown,
        # tag count, and the workspace match note all render.
        assert "replaced" in out
        assert re.search(r"Tags\s+8 new", out)
        assert "matched by git remote" in out

    def test_vacuum_saved_branch(self, monkeypatch, capsys):
        class _FakePath:
            def __init__(self):
                self._sizes = iter([2048, 1024])

            def exists(self):
                return True

            def stat(self):
                return SimpleNamespace(st_size=next(self._sizes))

        executed = []

        class _Conn:
            def execute(self, sql, *_a, **_kw):
                executed.append(sql)
                # `db vacuum` also refreshes planner statistics, which reads a
                # page count back off the connection.
                return SimpleNamespace(fetchone=lambda: (1,))

            def commit(self):
                return None

            def close(self):
                return None

        monkeypatch.setattr("siftd.cli.db.resolve_db", lambda args: _FakePath())
        monkeypatch.setattr("siftd.storage.sqlite.open_database", lambda db: _Conn())

        rc = main(["db", "vacuum"])
        assert rc == 0
        assert "Saved" in capsys.readouterr().out
        # The explicit command analyzes exhaustively, not bounded (#80).
        assert executed[0] == "VACUUM"
        assert "PRAGMA analysis_limit = 0" in executed and "ANALYZE" in executed


class TestDbSchemaVersion:
    def test_up_to_date(self, test_db, capsys):
        """Fresh DB at current version reports up to date with all migrations applied."""
        from siftd.storage.sqlite import SCHEMA_VERSION

        rc = main(["--db", str(test_db), "db", "schema-version"])
        assert rc == 0
        out = capsys.readouterr().out
        assert f"Current version  {SCHEMA_VERSION}" in out
        assert f"Target version   {SCHEMA_VERSION}" in out
        assert "up to date" in out
        assert "(applied)" in out
        assert "(pending)" not in out

    def test_pending(self, tmp_path, capsys):
        """DB rolled back one version reports pending migration."""
        from siftd.storage.sqlite import MIGRATIONS, SCHEMA_VERSION, open_database

        db = tmp_path / "behind.db"
        open_database(db).close()

        prev = SCHEMA_VERSION - 1
        conn = sqlite3.connect(str(db))
        conn.execute(f"PRAGMA user_version = {prev}")
        conn.commit()
        conn.close()

        rc = main(["--db", str(db), "db", "schema-version"])
        assert rc == 0
        out = capsys.readouterr().out
        assert f"Current version  {prev}" in out
        assert f"Target version   {SCHEMA_VERSION}" in out
        assert "migration pending" in out
        assert f"v{SCHEMA_VERSION} (pending)" in out
        assert "siftd ingest" in out

    def test_json(self, test_db, capsys):
        """--json outputs valid JSON with expected keys and values."""
        import json as _json

        from siftd.storage.sqlite import MIGRATIONS, SCHEMA_VERSION

        rc = main(["--db", str(test_db), "db", "schema-version", "--json"])
        assert rc == 0
        data = _json.loads(capsys.readouterr().out)
        assert data["current_version"] == SCHEMA_VERSION
        assert data["target_version"] == SCHEMA_VERSION
        assert data["pending"] == []
        assert sorted(data["applied"]) == sorted(MIGRATIONS.keys())
        assert sorted(data["all_migrations"]) == sorted(MIGRATIONS.keys())

    def test_future_version(self, tmp_path, capsys):
        """DB stamped newer than SCHEMA_VERSION returns 1 with error message."""
        from siftd.storage.sqlite import SCHEMA_VERSION, open_database

        db = tmp_path / "future.db"
        open_database(db).close()

        future = SCHEMA_VERSION + 1
        conn = sqlite3.connect(str(db))
        conn.execute(f"PRAGMA user_version = {future}")
        conn.commit()
        conn.close()

        rc = main(["--db", str(db), "db", "schema-version"])
        assert rc == 1
        out = capsys.readouterr().out
        assert f"Current version  {future}" in out
        assert "ERROR" in out

    def test_missing_db(self, tmp_path, capsys):
        """Non-existent DB returns 1 with a helpful message."""
        rc = main(["--db", str(tmp_path / "missing.db"), "db", "schema-version"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "Database not found" in err


class TestPullMergeErrorCli:
    """H27: merge exceptions are wrapped and reach CLI as Pull failed, not raw tracebacks."""

    def test_merge_failure_shows_pull_failed_no_raw_exception(self, test_db, tmp_path, monkeypatch, capsys):
        from siftd.storage.sqlite import open_database

        remote_db = tmp_path / "remote.db"
        open_database(remote_db).close()

        monkeypatch.setattr("siftd.config_sync.get_sync_remote", lambda n: _remote_cfg(path=str(remote_db)))
        monkeypatch.setattr(
            "siftd.api.slice.slice_database",
            lambda **kw: {"conversations": 1, "size_bytes": 10},
        )
        monkeypatch.setattr(
            "siftd.api.receive.receive_database",
            lambda s, d, **kw: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")),
        )

        rc = main(["--db", str(test_db), "db", "pull", "r"])
        out = capsys.readouterr()
        assert rc == 1
        assert "Pull failed:" in out.err
        assert "sqlite3" not in out.err
        assert "sqlite3" not in out.out


class TestDbRestoreDryRun:
    def test_dry_run_no_target_exits_0_and_prints_summary(self, test_db, tmp_path, capsys):
        backup = tmp_path / "backup.db"
        assert main(["--db", str(test_db), "db", "backup", str(backup)]) == 0

        new_db = tmp_path / "new.db"
        rc = main(["--db", str(new_db), "db", "restore", str(backup), "--dry-run"])
        assert rc == 0
        assert not new_db.exists()

        out = capsys.readouterr().out
        assert str(backup) in out
        assert str(new_db) in out
        assert "Schema version" in out
        assert "target does not exist" in out
        assert "conversations" in out

    def test_dry_run_existing_target_byte_identical(self, test_db, tmp_path, capsys):
        import hashlib

        backup = tmp_path / "backup.db"
        assert main(["--db", str(test_db), "db", "backup", str(backup)]) == 0

        before = hashlib.sha256(test_db.read_bytes()).hexdigest()
        rc = main(["--db", str(test_db), "db", "restore", str(backup), "--dry-run"])
        assert rc == 0
        assert hashlib.sha256(test_db.read_bytes()).hexdigest() == before

        out = capsys.readouterr().out
        assert str(test_db) in out
        assert "Schema version" in out
        assert "(no change)" in out
        assert "conversations" in out

    def test_dry_run_no_force_needed_when_target_exists(self, test_db, tmp_path, capsys):
        """--dry-run bypasses the --force guard since it never mutates."""
        backup = tmp_path / "backup.db"
        assert main(["--db", str(test_db), "db", "backup", str(backup)]) == 0

        rc = main(["--db", str(test_db), "db", "restore", str(backup), "--dry-run"])
        assert rc == 0

    def test_dry_run_shows_downgrade_label(self, test_db, tmp_path, capsys):
        import sqlite3 as _sqlite3

        backup = tmp_path / "old.db"
        assert main(["--db", str(test_db), "db", "backup", str(backup)]) == 0

        # Stamp the backup with a lower version to simulate restoring an old backup
        # onto a DB that has been migrated forward — that's a DOWNGRADE.
        conn = _sqlite3.connect(str(backup))
        conn.execute("PRAGMA user_version = 0")
        conn.commit()
        conn.close()

        rc = main(["--db", str(test_db), "db", "restore", str(backup), "--dry-run"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "DOWNGRADE" in out
        # The warning glyph sits flush before the schema (one space) — pins the
        # debt-3 segmented-value spacing/order so only colour, not text, changed.
        assert "! v" in out  # ascii warning glyph + space + version


class TestDbReceiveDryRun:
    def _make_slice_db(self, path: Path) -> None:
        """Create a minimal valid SQLite slice (empty schema)."""
        from siftd.storage.sqlite import open_database
        conn = open_database(path)
        conn.close()

    def test_dry_run_exits_0_no_receive_called(self, test_db, tmp_path, monkeypatch, capsys):
        slice_db = tmp_path / "slice.db"
        self._make_slice_db(slice_db)
        payload = slice_db.read_bytes()

        receive_called = []
        monkeypatch.setattr(
            "siftd.api.receive.receive_database",
            lambda *a, **k: receive_called.append(1),
        )
        monkeypatch.setattr("siftd.api.database.run_preflight", lambda p, **kw: None)
        monkeypatch.setattr("sys.stdin", _FakeStdin(payload))

        rc = main(["--db", str(test_db), "db", "receive", "--dry-run"])
        assert rc == 0
        assert receive_called == []

        out = capsys.readouterr().out
        assert "dry run" in out.lower()
        assert "Preflight" in out
        assert "+ ok" in out  # all-clear glyph + space + "ok" (debt-3 spacing pin)
        assert "conversations" in out
        assert "incoming" in out and "target" in out

    def test_dry_run_target_unchanged(self, test_db, tmp_path, monkeypatch, capsys):
        import hashlib

        slice_db = tmp_path / "slice.db"
        self._make_slice_db(slice_db)
        payload = slice_db.read_bytes()

        monkeypatch.setattr("siftd.api.database.run_preflight", lambda p, **kw: None)
        monkeypatch.setattr("sys.stdin", _FakeStdin(payload))

        before = hashlib.sha256(test_db.read_bytes()).hexdigest()
        rc = main(["--db", str(test_db), "db", "receive", "--dry-run"])
        assert rc == 0
        assert hashlib.sha256(test_db.read_bytes()).hexdigest() == before

    def test_dry_run_shows_incoming_vs_target_counts(self, test_db, tmp_path, monkeypatch, capsys):
        """Dry-run summary shows source and target counts per table."""
        slice_db = tmp_path / "slice.db"
        self._make_slice_db(slice_db)  # empty source slice -> conversations=0
        payload = slice_db.read_bytes()

        monkeypatch.setattr("siftd.api.database.run_preflight", lambda p, **kw: None)
        monkeypatch.setattr("sys.stdin", _FakeStdin(payload))

        rc = main(["--db", str(test_db), "db", "receive", "--dry-run"])
        assert rc == 0

        out = capsys.readouterr().out
        # test_db fixture has 2 conversations; empty slice has 0.
        # Table columns: table | incoming | target  ->  "conversations  0  2".
        assert re.search(r"conversations\s+0\s+2", out)

    def test_dry_run_preflight_failure_exits_1_json_stderr(self, test_db, tmp_path, monkeypatch, capsys):
        from siftd.api.database import PreflightError

        slice_db = tmp_path / "slice.db"
        self._make_slice_db(slice_db)
        payload = slice_db.read_bytes()

        monkeypatch.setattr(
            "siftd.api.database.run_preflight",
            lambda p, **kw: (_ for _ in ()).throw(PreflightError("integrity check failed")),
        )
        monkeypatch.setattr("sys.stdin", _FakeStdin(payload))

        rc = main(["--db", str(test_db), "db", "receive", "--dry-run"])
        assert rc == 1
        err = capsys.readouterr().err
        assert '"error"' in err
        assert "integrity check failed" in err

    def test_dry_run_would_create_vs_merge_label(self, tmp_path, monkeypatch, capsys):
        """Reports 'would create' for missing target, 'would merge' for existing."""
        slice_db = tmp_path / "slice.db"
        self._make_slice_db(slice_db)
        payload = slice_db.read_bytes()

        monkeypatch.setattr("siftd.api.database.run_preflight", lambda p, **kw: None)

        new_db = tmp_path / "nonexistent.db"
        monkeypatch.setattr("sys.stdin", _FakeStdin(payload))
        rc = main(["--db", str(new_db), "db", "receive", "--dry-run"])
        assert rc == 0
        assert "would create" in capsys.readouterr().out.lower()

        existing_db = tmp_path / "existing.db"
        from siftd.storage.sqlite import open_database
        open_database(existing_db).close()
        monkeypatch.setattr("sys.stdin", _FakeStdin(payload))
        rc = main(["--db", str(existing_db), "db", "receive", "--dry-run"])
        assert rc == 0
        assert "would merge" in capsys.readouterr().out.lower()


