"""What 0.18.0 removes says so where it is used, and what stays says nothing.

The tables are in ``siftd.api.compat``; ``siftd.cli._deprecations`` decides which of
them one invocation used. ``test_compat_ledger.py`` holds the removal version.
"""

from __future__ import annotations

import argparse
import json

import pytest

from siftd.api import compat
from siftd.api.ingest import IngestRunResult
from siftd.cli import _build_parser, main
from siftd.cli._deprecations import deprecated_help, notices
from siftd.ingestion import IngestStats

COMMANDS = {
    "report": ["report", "cost"],
    "adapters": ["adapters"],
    "copy": ["copy", "adapter", "aider"],
    "backfill": ["backfill"],
    "id": ["id", "01HX4G7K9"],
    "register": ["register", "-s", "x", "-a", "claude_code"],
    "session-id": ["session-id"],
}
TUNING = [
    ["--recall", "200"],
    ["--threshold", "0.5"],
    ["--no-diversity"],
    ["--lambda", "0.7"],  # the default value: still an option that will not parse in 0.18.0
    ["--recency"],
    ["--recency-half-life", "7"],
    ["--recency-max-boost=1.3"],
    ["--select=first"],
]


def _surfaces(*argv: str) -> list[str]:
    return [notice.surface for notice in notices(_build_parser().parse_args(argv))]


def _choices_help() -> dict[str, str | None]:
    root = next(a for a in _build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    return {name: parser.description for name, parser in root.choices.items()}


def test_every_deprecated_command_has_a_case():
    assert set(COMMANDS) == set(compat.DEPRECATED_COMMANDS)


@pytest.mark.parametrize("name", sorted(compat.DEPRECATED_COMMANDS))
def test_a_deprecated_command_says_so_when_run_and_in_help(name):
    assert _surfaces(*COMMANDS[name]) == [compat.DEPRECATED_COMMANDS[name].surface]
    assert (_choices_help()[name] or "").endswith(deprecated_help(""))


@pytest.mark.parametrize("extra", ["skill", "plugin"])
def test_only_the_agent_files_leave_install(extra):
    assert _surfaces("install", extra) == [compat.DEPRECATED_INSTALLS[extra].surface]


def _set_terminal(monkeypatch, value: bool) -> None:
    monkeypatch.setattr("sys.stderr.isatty", lambda: value, raising=False)


@pytest.mark.parametrize("name", sorted(compat.DEPRECATED_DB_COMMANDS))
def test_merge_and_slice_always_say_so(name, monkeypatch):
    _set_terminal(monkeypatch, False)
    assert _surfaces("db", name, "x.db") == [compat.DEPRECATED_DB_COMMANDS[name].surface]


@pytest.mark.parametrize("name", sorted(compat.SSH_FAR_END))
def test_the_far_end_of_ssh_sync_says_so_only_in_a_terminal(name, monkeypatch):
    _set_terminal(monkeypatch, True)
    assert _surfaces("db", name) == [compat.SSH_FAR_END[name].surface]
    _set_terminal(monkeypatch, False)
    assert _surfaces("db", name) == []


@pytest.mark.parametrize(
    ("target", "noticed"),
    [("me@box:/data/siftd.db", ["ssh"]), ("/mnt/nas/siftd.db", ["local"]), ("https://siftd.example.com", [])],
)
def test_every_remote_but_http_is_noticed(target, noticed, tmp_path, capsys, monkeypatch):
    from siftd.api.sync import SyncError

    def refuse(**kwargs):
        raise SyncError("stopped before the transfer")

    monkeypatch.setattr("siftd.api.sync.sync_push", refuse)
    monkeypatch.setattr("siftd.api.sync.sync_pull", refuse)
    db = tmp_path / "siftd.db"
    db.touch()
    for argv, code in ((["remote", "add", "box", target], 0), (["push", "box"], 1), (["pull", "box"], 1)):
        assert main(["--db", str(db), "db", *argv]) == code
        err = capsys.readouterr().err
        assert [k for k, n in compat.DEPRECATED_REMOTES.items() if n.message() in err] == noticed, argv


@pytest.mark.parametrize("option", TUNING, ids=lambda o: o[0].partition("=")[0])
def test_a_tuning_option_is_noticed_when_given(option):
    assert _surfaces("search", "q", *option) == [f"'siftd search {option[0].partition('=')[0]}'"]


def test_several_tuning_options_make_one_notice():
    assert _surfaces("search", "q", "--recency", "--recall", "9", "--recency") == [
        "'siftd search --recency --recall'"
    ]


@pytest.mark.parametrize(
    "argv",
    [
        ["search", "q", "--mode", "fts", "--sort", "time", "--format", "markdown"],
        ["install"],
        ["install", "serve"],
        ["install", "mcp"],
        ["upgrade"],
        ["doctor"],
        ["embed"],
        ["db", "push", "homelab"],
        ["db", "pull", "homelab"],
        ["db", "backup", "out.db"],
        ["db", "restore", "out.db"],
        ["auth", "status"],
        ["ingest", "--import", "export.zip"],
        ["tag", "abc", "keep"],
        ["tag", "--current", "keep"],
    ],
    ids=" ".join,
)
def test_what_stays_is_silent(argv, monkeypatch):
    _set_terminal(monkeypatch, True)
    assert _surfaces(*argv) == []


def test_formats_that_leave():
    from siftd.output import format_registry
    from siftd.paths import formatters_dir

    assert _surfaces("search", "q", "--format", "html") == [compat.HTML_FORMAT.surface]
    formatters_dir().mkdir(parents=True, exist_ok=True)
    (formatters_dir() / "mine.py").write_text(
        "from siftd.output.markdown_fmt import *\n"
        "from siftd.output.markdown_fmt import render_detail, render_list, render_search\n"
        "name = 'mine'\nmedia_type = 'text/plain'\n"
    )
    assert "mine" in {p.name for p in format_registry.load_all_formats()}
    assert _surfaces("search", "q", "--format", "mine") == [compat.custom_formatter("mine").surface]


def test_a_notice_goes_to_stderr_and_leaves_json_whole(capsys):
    assert main(["adapters", "--json"]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out)
    assert f"'siftd adapters' will be removed in {compat.REBUILD_REMOVAL}" in err


@pytest.mark.parametrize("custom", [[], ["my_tool"]])
def test_ingest_names_the_custom_adapters_it_loaded(custom, tmp_path, capsys, monkeypatch):
    result = IngestRunResult(
        db_path=tmp_path / "siftd.db", db_created=False, mode="ingest", adapters=["aider", *custom],
        scan_paths=[], stats=IngestStats(), elapsed_ms=0, custom_adapters=custom,
    )
    monkeypatch.setattr("siftd.api.run_ingest", lambda **kw: result)
    argv = ["--db", str(tmp_path / "siftd.db"), "ingest"]
    assert main(argv) == 0
    assert ("custom adapters (my_tool)" in capsys.readouterr().err) == bool(custom)
    assert main([*argv, "--json"]) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    kinds = [e for e in events if e.get("kind") == "custom_adapters_deprecated"]
    assert [e["adapters"] for e in kinds] == ([custom] if custom else [])


def test_run_ingest_reports_a_drop_in_adapter_as_custom(tmp_path):
    from siftd.api import run_ingest
    from siftd.paths import adapters_dir

    adapters_dir().mkdir(parents=True, exist_ok=True)
    assert main(["copy", "adapter", "template"]) == 0
    result = run_ingest(db_path=tmp_path / "siftd.db", scan_paths=[str(tmp_path / "none")], no_embed=True)
    assert len(result.custom_adapters) == 1
    assert result.custom_adapters[0] in result.adapters
