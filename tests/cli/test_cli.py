"""CLI smoke tests — verify commands parse and run without import errors."""

import subprocess
import sys

import pytest
from conftest import FIXTURES_DIR

from siftd.cli import _relax_output_encoding, main


@pytest.mark.parametrize("argv", [[], ["--help"]], ids=["bare-command", "help-flag"])
def test_help_goes_to_stdout_and_exits_zero(argv, capsys):
    if argv:
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert exc.value.code == 0
    else:
        assert main(argv) == 0
    out, err = capsys.readouterr()
    assert "usage: siftd" in out.lower()
    assert err == ""


def test_db_stats_with_db(test_db):
    """siftd --db <path> db stats runs successfully."""
    rc = main(["--db", str(test_db), "db", "stats"])
    assert rc == 0


def test_query_with_db(test_db):
    """siftd --db <path> query lists conversations."""
    rc = main(["--db", str(test_db), "query"])
    assert rc == 0


@pytest.mark.parametrize(("tty", "config", "env", "ascii_mode"), [
    (False, None, None, True),
    (True, None, None, False),
    (True, True, None, True),
    (True, False, "1", True),
    (False, True, "0", False),
])
def test_version_glyphs_follow_ascii_precedence(
    terminal_streams, tmp_path, capsys, monkeypatch, tty, config, env, ascii_mode,
):
    terminal_streams(stdout=tty)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("SIFTD_ASCII", raising=False)
    if env is not None:
        monkeypatch.setenv("SIFTD_ASCII", env)
    if config is not None:
        path = tmp_path / "_xdg_config" / "siftd" / "config.toml"
        path.parent.mkdir(parents=True)
        path.write_text(f"[ui]\nascii = {str(config).lower()}\n")

    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    out, err = capsys.readouterr()
    assert err == ""
    capability = next(line for line in out.splitlines() if "python " in line)
    assert capability.count(" - " if ascii_mode else " · ") == 2
    assert (" — " in out) is not ascii_mode
    assert ("·" in out) is not ascii_mode


@pytest.mark.parametrize(("ascii_env", "rank"), [("1", "*"), ("0", "◆")])
def test_terminal_search_uses_requested_relevance_glyph(
    test_db, capsys, terminal_streams, monkeypatch, ascii_env, rank,
):
    from siftd.api import run_rebuild_fts

    run_rebuild_fts(db_path=test_db)
    terminal_streams(stdout=True)
    monkeypatch.setenv("SIFTD_ASCII", ascii_env)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "100")

    assert main(["--db", str(test_db), "search", "--mode", "fts", "Python"]) == 0
    out, _ = capsys.readouterr()
    assert any(line.lstrip().startswith(f"{rank} ") for line in out.splitlines()), out
    assert "What is Python?" in out


def test_unknown_subcommand():
    """Unknown subcommand prints help and exits non-zero."""
    with pytest.raises(SystemExit) as exc_info:
        main(["nonexistent-command"])
    assert exc_info.value.code != 0


def test_tag_bulk_apply(test_db, capsys):
    """siftd tag <id> tag1 tag2 tag3 applies all tags in one call."""
    from siftd.storage.sqlite import open_database

    conn = open_database(test_db)
    conv_id = conn.execute("SELECT id FROM conversations LIMIT 1").fetchone()["id"]
    conn.close()

    rc = main(["--db", str(test_db), "tag", conv_id, "alpha", "beta", "gamma"])
    assert rc == 0

    captured = capsys.readouterr()
    assert "Applied tag 'alpha'" in captured.out
    assert "Applied tag 'beta'" in captured.out
    assert "Applied tag 'gamma'" in captured.out

    # Verify all three tags are persisted
    conn = open_database(test_db)
    tags = conn.execute(
        """SELECT t.name FROM tag_assignments ta
           JOIN tags t ON t.id = ta.tag_id
           WHERE ta.target_kind = 'conversation' AND ta.target_id = ?
           ORDER BY t.name""",
        (conv_id,),
    ).fetchall()
    conn.close()
    assert [r["name"] for r in tags] == ["alpha", "beta", "gamma"]


def test_tag_bulk_remove(test_db, capsys):
    """siftd tag --remove <id> tag1 tag2 removes multiple tags."""
    from siftd.storage.sqlite import open_database

    conn = open_database(test_db)
    conv_id = conn.execute("SELECT id FROM conversations LIMIT 1").fetchone()["id"]
    conn.close()

    # Apply first
    main(["--db", str(test_db), "tag", conv_id, "alpha", "beta", "gamma"])
    # Remove two
    rc = main(["--db", str(test_db), "tag", "--remove", conv_id, "alpha", "gamma"])
    assert rc == 0

    captured = capsys.readouterr()
    assert "Removed tag 'alpha'" in captured.out
    assert "Removed tag 'gamma'" in captured.out

    # Only beta should remain
    conn = open_database(test_db)
    tags = conn.execute(
        """SELECT t.name FROM tag_assignments ta
           JOIN tags t ON t.id = ta.tag_id
           WHERE ta.target_kind = 'conversation' AND ta.target_id = ?""",
        (conv_id,),
    ).fetchall()
    conn.close()
    assert [r["name"] for r in tags] == ["beta"]


def test_tag_colon_path_prompt(test_db, capsys):
    """siftd tag <conv>:prompt:1 <tag> tags the first prompt event."""
    from siftd.storage.sqlite import open_database

    conn = open_database(test_db)
    conv_id = conn.execute("SELECT id FROM conversations ORDER BY started_at LIMIT 1").fetchone()["id"]
    conn.close()

    rc = main(["--db", str(test_db), "tag", f"{conv_id}:prompt:1", "colon:prompt-tag"])
    assert rc == 0

    captured = capsys.readouterr()
    assert "Applied tag 'colon:prompt-tag'" in captured.out

    conn = open_database(test_db)
    row = conn.execute(
        "SELECT ta.target_kind FROM tag_assignments ta "
        "JOIN tags t ON t.id=ta.tag_id WHERE t.name='colon:prompt-tag'"
    ).fetchone()
    conn.close()
    assert row is not None and row["target_kind"] == "prompt"


def test_tag_colon_path_exchange(test_db, capsys):
    """siftd tag <conv>:exchange:1 <tag> tags with target_kind='exchange'."""
    from siftd.storage.sqlite import open_database

    conn = open_database(test_db)
    conv_id = conn.execute("SELECT id FROM conversations ORDER BY started_at LIMIT 1").fetchone()["id"]
    conn.close()

    rc = main(["--db", str(test_db), "tag", f"{conv_id}:exchange:1", "colon:exchange-tag"])
    assert rc == 0

    conn = open_database(test_db)
    row = conn.execute(
        "SELECT ta.target_kind FROM tag_assignments ta "
        "JOIN tags t ON t.id=ta.tag_id WHERE t.name='colon:exchange-tag'"
    ).fetchone()
    conn.close()
    assert row is not None and row["target_kind"] == "exchange"


def test_tag_colon_path_invalid_kind(test_db, capsys):
    """siftd tag <conv>:badkind:1 <tag> prints error and exits 1."""
    from siftd.storage.sqlite import open_database

    conn = open_database(test_db)
    conv_id = conn.execute("SELECT id FROM conversations LIMIT 1").fetchone()["id"]
    conn.close()

    rc = main(["--db", str(test_db), "tag", f"{conv_id}:badkind:1", "some-tag"])
    assert rc == 1
    captured = capsys.readouterr()
    assert "Invalid target kind" in captured.out or "Invalid target kind" in captured.err


def test_tag_colon_path_out_of_range(test_db, capsys):
    """siftd tag <conv>:prompt:999 <tag> prints error (out of range) and exits 1."""
    from siftd.storage.sqlite import open_database

    conn = open_database(test_db)
    conv_id = conn.execute("SELECT id FROM conversations LIMIT 1").fetchone()["id"]
    conn.close()

    rc = main(["--db", str(test_db), "tag", f"{conv_id}:prompt:999", "some-tag"])
    assert rc == 1


class TestIngestCommand:
    """Smoke tests for siftd ingest command."""

    def test_ingest_creates_db(self, tmp_path, capsys, monkeypatch):
        """siftd ingest creates database if it doesn't exist."""
        monkeypatch.setattr("sys.stderr.isatty", lambda: True)
        db_path = tmp_path / "new.db"
        fixture = FIXTURES_DIR / "claude_code_minimal.jsonl"
        dest = tmp_path / "projects" / "test-session" / "conversation.jsonl"
        dest.parent.mkdir(parents=True)
        dest.write_text(fixture.read_text())

        rc = main([
            "--db", str(db_path),
            "ingest",
            "--adapter", "claude_code",
            "--path", str(tmp_path / "projects"),
        ])

        assert rc == 0
        assert db_path.exists()
        out, err = capsys.readouterr()
        assert "Creating database" not in out
        assert f"Creating database: {db_path}" in err
        assert "1 conversation" in out

    def test_ingest_with_existing_db(self, test_db, capsys, monkeypatch):
        """siftd ingest works with existing database."""
        monkeypatch.setattr("sys.stderr.isatty", lambda: True)
        rc = main([
            "--db", str(test_db),
            "ingest",
            "--adapter", "claude_code",
            "--path", "/nonexistent/path",  # No files, but should still run
        ])

        assert rc == 0
        out, err = capsys.readouterr()
        assert out == ""
        assert f"Using database: {test_db}" in err

    def test_ingest_verbose_flag(self, tmp_path, capsys):
        """siftd ingest --verbose shows skipped files."""
        db_path = tmp_path / "test.db"

        # First ingest
        fixture = FIXTURES_DIR / "claude_code_minimal.jsonl"
        dest = tmp_path / "projects" / "test-session" / "conversation.jsonl"
        dest.parent.mkdir(parents=True)
        dest.write_text(fixture.read_text())

        main([
            "--db", str(db_path),
            "ingest",
            "--adapter", "claude_code",
            "--path", str(tmp_path / "projects"),
        ])

        # Second ingest with verbose - should show skipped
        rc = main([
            "--db", str(db_path),
            "ingest",
            "--verbose",
            "--adapter", "claude_code",
            "--path", str(tmp_path / "projects"),
        ])

        assert rc == 0
        captured = capsys.readouterr()
        # An all-skipped run is an empty-state: the verbose skip-reason breakdown
        # rides the status.info "all up to date" detail (ℹ, stderr).
        assert "unchanged" in captured.err

    def test_ingest_unknown_adapter(self, tmp_path, capsys):
        """siftd ingest with unknown adapter returns error."""
        db_path = tmp_path / "test.db"

        rc = main([
            "--db", str(db_path),
            "ingest",
            "--adapter", "nonexistent_adapter",
        ])

        assert rc == 1
        captured = capsys.readouterr()
        assert "No adapters matched" in captured.err


class TestBackfillCommand:
    """Smoke tests for siftd backfill command."""

    def test_backfill_derivative_tags_is_idempotent(self, test_db, capsys):
        import json
        from contextlib import closing

        from siftd.storage.sqlite import get_or_create_tool, insert_tool_call, open_database

        with closing(open_database(test_db)) as conn:
            rows = conn.execute(
                "SELECT id, parent_id, conversation_id FROM events WHERE kind = 'response' ORDER BY timestamp"
            ).fetchall()
            tool = get_or_create_tool(conn, "shell.execute")
            for row, command in zip(rows, ["siftd query", "pytest"], strict=True):
                insert_tool_call(
                    conn, row["id"], row["conversation_id"], tool, f"tool-{row['id']}",
                    json.dumps({"command": command}), "{}", "success", "2024-01-16T10:00:01Z",
                )
            conn.commit()

        prefix = ["--db", str(test_db)]
        assert main([*prefix, "backfill", "--derivative-tags"]) == 0
        out, err = capsys.readouterr()
        assert "Updated 1 derivative exchange(s)" in out
        assert "Updated" not in err

        with closing(open_database(test_db, read_only=True)) as conn:
            tagged = conn.execute("""
                SELECT ta.target_id FROM tag_assignments ta
                JOIN tags t ON t.id = ta.tag_id
                WHERE t.name = 'siftd:derivative' AND ta.target_kind = 'exchange'
            """).fetchall()
        assert [row["target_id"] for row in tagged] == [rows[0]["parent_id"]]

        assert main([*prefix, "backfill", "--derivative-tags"]) == 0
        out, err = capsys.readouterr()
        assert "No untagged derivative exchanges or convertible legacy tags found" in err and "Updated" not in out

    def test_backfill_shell_tags(self, test_db_with_tool_tags, capsys):
        """siftd backfill --shell-tags runs on database with tool calls."""
        rc = main(["--db", str(test_db_with_tool_tags), "backfill", "--shell-tags"])

        assert rc == 0
        # Should complete without error

    def test_backfill_missing_db(self, tmp_path, capsys):
        """siftd backfill with missing database returns error."""
        rc = main(["--db", str(tmp_path / "missing.db"), "backfill", "--derivative-tags"])

        assert rc == 1
        captured = capsys.readouterr()
        assert "not found" in captured.err.lower() or "Database" in captured.err


class TestQuerySqlRemoved:
    """`query sql` was removed outright (C3, docs/dev/cli-verb-coherence-2026-07-07.md).

    It now exits 2 with a hint to `siftd report`, same treatment as the
    `query <id>` detail-view removal. `report`'s own behavior (list/run/vars)
    is covered by tests/cli/test_report.py.
    """

    def test_query_sql_exits_2_with_report_hint(self, test_db, capsys):
        with pytest.raises(SystemExit) as exc:
            main(["--db", str(test_db), "query", "sql"])

        assert exc.value.code == 2
        captured = capsys.readouterr()
        assert "unrecognized arguments" in captured.err
        assert "siftd report" in captured.err

    def test_query_sql_with_name_exits_2_with_report_hint(self, test_db, capsys):
        with pytest.raises(SystemExit) as exc:
            main(["--db", str(test_db), "query", "sql", "count"])

        assert exc.value.code == 2
        captured = capsys.readouterr()
        assert "siftd report" in captured.err


class TestAdaptersCommand:
    """Tests for siftd adapters command."""

    def test_adapters_json(self, capsys):
        """siftd adapters --json outputs JSON array of adapter info."""
        import json

        rc = main(["adapters", "--json"])

        assert rc == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert isinstance(data, list)
        # Should have at least built-in adapters
        assert len(data) > 0
        # Each entry should have name, origin, locations
        for item in data:
            assert "name" in item
            assert "origin" in item
            assert "locations" in item

    def test_adapters_json_includes_builtin(self, capsys):
        """siftd adapters --json includes built-in adapters."""
        import json

        rc = main(["adapters", "--json"])

        assert rc == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        builtins = {a["name"]: a["tier"] for a in data if a["origin"] == "builtin"}
        assert builtins["claude_code"] == builtins["pi_agent"] == "core"


class TestFTS5ErrorHandling:
    """Tests for FTS5 query syntax error handling."""

    def test_query_no_fts_table_gives_helpful_error(self, test_db, capsys):
        """siftd export -s on DB without FTS table gives 'run ingest' hint."""
        # Drop the FTS table from the existing test database
        import sqlite3
        conn = sqlite3.connect(test_db)
        conn.execute("DROP TABLE IF EXISTS content_fts")
        conn.commit()
        conn.close()

        rc = main(["--db", str(test_db), "export", "-s", "test"])

        assert rc == 1
        captured = capsys.readouterr()
        assert "FTS index not found" in captured.err
        assert "ingest" in captured.err.lower()

    def test_export_no_fts_table_gives_helpful_error(self, test_db, capsys):
        """siftd export -s on DB without FTS table gives 'run ingest' hint."""
        # Drop the FTS table from the existing test database
        import sqlite3
        conn = sqlite3.connect(test_db)
        conn.execute("DROP TABLE IF EXISTS content_fts")
        conn.commit()
        conn.close()

        rc = main(["--db", str(test_db), "export", "-s", "test"])

        assert rc == 1
        captured = capsys.readouterr()
        assert "FTS index not found" in captured.err
        assert "ingest" in captured.err.lower()

    def test_export_malformed_fts5_incomplete_or(self, test_db, capsys):
        """siftd export -s 'foo OR' returns friendly error, exits 1."""
        rc = main(["--db", str(test_db), "export", "-s", "foo OR"])

        assert rc == 1
        captured = capsys.readouterr()
        assert "Invalid search query" in captured.err

    def test_export_malformed_fts5_incomplete_and(self, test_db, capsys):
        """siftd export -s 'incomplete AND' returns friendly error, exits 1."""
        rc = main(["--db", str(test_db), "export", "-s", "incomplete AND"])

        assert rc == 1
        captured = capsys.readouterr()
        assert "Invalid search query" in captured.err

    def test_export_valid_fts5_still_works(self, test_db):
        """siftd export -s with valid FTS5 query still works."""
        # Uses valid query; may find 0 results but shouldn't error
        rc = main(["--db", str(test_db), "export", "-s", "hello"])
        # rc could be 0 (found) or 1 (not found), but not a crash
        assert rc in (0, 1)


class TestRelaxOutputEncoding:
    """The entry-point hardening that keeps non-ASCII conversation content from
    crashing a strict-ASCII stream (LANG=C / PYTHONIOENCODING=ascii)."""

    @staticmethod
    def _ascii_stream():
        import io

        return io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")

    def test_degrades_non_ascii_content_instead_of_crashing(self, monkeypatch):
        """Pins the mechanism: a strict-ASCII stream raises on a conversation
        em-dash (the production crash); after relaxing, the same content becomes a
        visible, reversible escape and the write survives."""
        # Baseline — strict ASCII is exactly the crash the fix targets.
        before = self._ascii_stream()
        with pytest.raises(UnicodeEncodeError):
            before.write("em-dash —")
            before.flush()

        out, err = self._ascii_stream(), self._ascii_stream()
        monkeypatch.setattr(sys, "stdout", out)
        monkeypatch.setattr(sys, "stderr", err)
        _relax_output_encoding()

        # Both streams now degrade rather than raise; encoding stays ASCII.
        assert out.errors == "backslashreplace"
        assert err.errors == "backslashreplace"
        assert out.encoding == "ascii"

        out.write("em-dash —\n")
        out.flush()
        assert out.buffer.getvalue().decode("ascii") == "em-dash \\u2014\n"

    def test_tolerates_streams_that_lack_or_reject_reconfigure(self, monkeypatch):
        """Best-effort: pytest capture / odd redirects either have no reconfigure
        or reject it — the hardening step must never become its own crash."""
        import io

        class NoReconfigure(io.StringIO):
            pass  # StringIO has no reconfigure → getattr returns None, skipped

        class RejectsReconfigure(io.StringIO):
            def reconfigure(self, **kwargs):
                raise ValueError("I/O operation on closed file")

        monkeypatch.setattr(sys, "stdout", NoReconfigure())
        monkeypatch.setattr(sys, "stderr", RejectsReconfigure())
        _relax_output_encoding()  # must return cleanly, no exception


def test_cli_logging_follows_the_current_stderr():
    # Redirect only in a child process, not in pytest's capture machinery.
    result = subprocess.run(
        [sys.executable, "-c", """
from contextlib import redirect_stderr
from io import StringIO
from siftd.cli import main
from siftd.paths import config_file

path = config_file()
path.parent.mkdir(parents=True)
for key in ("first_unknown", "second_unknown"):
    path.write_text(f'{key} = "value"\\n')
    with StringIO() as stream, redirect_stderr(stream):
        assert main(["config"]) == 0
        print(stream.getvalue(), end="")
"""],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr
    diagnostics = [line for line in result.stdout.splitlines() if "Unknown config key" in line]
    assert len(diagnostics) == 2
    assert "first_unknown" in diagnostics[0]
    assert "second_unknown" in diagnostics[1]
    assert result.stderr == ""
