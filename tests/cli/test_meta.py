"""Tests for siftd.cli.meta command handlers."""

import json
from types import SimpleNamespace

from siftd.api.adapters import AdapterInfo
from siftd.cli.meta import (
    cmd_adapters,
    cmd_config,
    cmd_config_append,
    cmd_config_get,
    cmd_config_remove,
    cmd_config_set,
    cmd_config_tag_prefixes,
    cmd_path,
    cmd_status,
    cmd_workspaces,
)


def _args(**kwargs):
    base = {
        "db": None,
        "json": False,
        "limit": 10,
        "key": None,
        "value": None,
    }
    base.update(kwargs)
    return SimpleNamespace(**base)


def _stats_obj(tmp_path):
    return SimpleNamespace(
        db_path=tmp_path / "db.sqlite",
        db_size_bytes=2048,
        counts=SimpleNamespace(
            conversations=3,
            prompts=4,
            responses=5,
            tool_calls=1,
            harnesses=1,
            workspaces=1,
            tools=2,
            models=2,
            ingested_files=6,
        ),
        harnesses=[SimpleNamespace(name="claude", source="local", log_format="jsonl")],
        harness_counts=[SimpleNamespace(name="claude", conversation_count=3)],
        top_workspaces=[SimpleNamespace(path="/w", conversation_count=3, last_activity="2024-01-01")],
        models=["m1"],
        top_tools=[SimpleNamespace(name="bash", usage_count=2)],
        token_coverage=SimpleNamespace(
            responses=5,
            with_tokens=4,
            pct_with_tokens=80.0,
            by_harness=[SimpleNamespace(name="claude", responses=5, with_tokens=4, pct_with_tokens=80.0)],
        ),
        top_tags=[SimpleNamespace(name="research", count=2)],
        activity_window=("2024-01-01", "2024-01-02"),
        last_ingest_at="2024-01-03",
    )


def test_cmd_path(monkeypatch, capsys):
    monkeypatch.setattr("siftd.cli.meta.data_dir", lambda: "/d")
    monkeypatch.setattr("siftd.cli.meta.config_dir", lambda: "/c")
    monkeypatch.setattr("siftd.cli.meta.cache_dir", lambda: "/k")
    monkeypatch.setattr("siftd.cli.meta.db_path", lambda: "/db")
    assert cmd_path(_args()) == 0
    out = capsys.readouterr().out
    assert "Data directory" in out and "/db" in out


def test_cmd_config_path_get_set(monkeypatch, capsys):
    monkeypatch.setattr("siftd.cli.meta.config_file", lambda: "/tmp/config.yaml")
    from siftd.cli.meta import cmd_config_path

    assert cmd_config_path(_args()) == 0

    # Unset key with no schema default (e.g. an unknown key) still errors.
    monkeypatch.setattr("siftd.config.get_config", lambda key: None)
    monkeypatch.setattr("siftd.config.get_schema_default", lambda key: None)
    assert cmd_config_get(_args(key="x.y")) == 1

    monkeypatch.setattr("siftd.config.get_config", lambda key: "v")
    assert cmd_config_get(_args(key="x.y")) == 0

    monkeypatch.setattr("siftd.config.set_config", lambda k, v: None)
    monkeypatch.setattr("siftd.config.get_config", lambda key: "stored")
    assert cmd_config_set(_args(key="x.y", value="z")) == 0


def test_cmd_config_get_db_path_uses_the_xdg_default(tmp_path, monkeypatch, capsys):
    data = tmp_path / "custom-data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    assert cmd_config_get(_args(key="db.path")) == 0
    assert capsys.readouterr().out.strip() == str(data / "siftd" / "siftd.db")


def test_cmd_config_get_falls_back_to_schema_default(monkeypatch, capsys):
    """P4: an unset key with a schema default answers with that default rather
    than erroring — marked '(default)' on a TTY, plain when piped (scriptable)."""
    monkeypatch.setattr("siftd.config.get_config", lambda key: None)
    monkeypatch.setattr("siftd.config.get_schema_default", lambda key: "siftd")

    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    assert cmd_config_get(_args(key="ui.theme")) == 0
    assert capsys.readouterr().out == "siftd\n"

    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert cmd_config_get(_args(key="ui.theme")) == 0
    assert capsys.readouterr().out == "siftd (default)\n"


def test_config_get_missing_key_is_an_argparse_error(capsys):
    """Bullet 5 / I3: 'siftd config get' with no key is a standard argparse usage
    error (exit 2, 'usage: ...' on stderr), not a hand-printed 'Usage:' line."""
    import pytest

    from siftd.cli import main

    with pytest.raises(SystemExit) as exc_info:
        main(["config", "get"])
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "usage: siftd config get" in err
    assert "the following arguments are required: key" in err


def test_cmd_config_tag_prefixes_text(monkeypatch, capsys, tmp_path):
    """`siftd config tag-prefixes` prints a name → prefix table from defaults."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert cmd_config_tag_prefixes(_args()) == 0
    out = capsys.readouterr().out
    # All built-in defaults appear in the output
    for name in ("decision", "research", "useful", "rationale", "genesis"):
        assert name in out
    # And the value (suffixed with colon) for at least one
    assert "research:" in out


def test_cmd_config_tag_prefixes_json(monkeypatch, capsys, tmp_path):
    """`siftd config tag-prefixes --json` emits a parseable JSON object."""
    import json

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert cmd_config_tag_prefixes(_args(json=True)) == 0
    out = capsys.readouterr().out.strip()
    parsed = json.loads(out)
    assert parsed["research"] == "research:"
    assert parsed["decision"] == "decision:"


def test_cmd_config_tag_prefixes_user_override(monkeypatch, capsys, tmp_path):
    """User-defined entries from [tag_prefixes] surface in the dump."""
    import json

    cfg_dir = tmp_path / "siftd"
    cfg_dir.mkdir()
    (cfg_dir / "config.toml").write_text('[tag_prefixes]\nmyproj = "myproj:"\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert cmd_config_tag_prefixes(_args(json=True)) == 0
    parsed = json.loads(capsys.readouterr().out.strip())
    assert parsed["myproj"] == "myproj:"
    # Defaults retained alongside user entries
    assert parsed["research"] == "research:"


def test_cmd_config_append_remove_and_show(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("search:\n  formatter: verbose\n")

    monkeypatch.setattr("siftd.cli.meta.config_file", lambda: cfg)
    monkeypatch.setattr("siftd.config.append_config_list", lambda k, v: True)
    assert cmd_config_append(_args(key="a", value="b")) == 0

    monkeypatch.setattr("siftd.config.remove_config_list", lambda k, v: False)
    assert cmd_config_remove(_args(key="a", value="b")) == 1

    monkeypatch.setattr("siftd.config.load_config", lambda: {"search": {"formatter": "verbose"}})
    monkeypatch.setattr("siftd.config._validate_config", lambda doc: None)
    assert cmd_config(_args()) == 0
    assert "formatter" in capsys.readouterr().out


def test_cmd_adapters_json_and_table(monkeypatch, capsys):
    monkeypatch.setattr("siftd.api.list_adapters", lambda: [])
    assert cmd_adapters(_args(json=True)) == 0

    rows = [AdapterInfo(name="claude", origin="builtin", tier="core", locations=["~/.claude"], source_path="x", entrypoint="y")]
    monkeypatch.setattr("siftd.api.list_adapters", lambda: rows)
    assert cmd_adapters(_args(json=True)) == 0

    capsys.readouterr()
    assert cmd_adapters(_args(json=False)) == 0
    headers, _, first_row = capsys.readouterr().out.splitlines()
    assert first_row.split()[headers.split().index("tier")] == "core"


def test_cmd_adapters_reports_mirror_inventory(monkeypatch, capsys):
    """Text and JSON status distinguish mirror presence."""
    rows = [
        AdapterInfo(
            name="chatgpt_web", origin="builtin", tier="contrib", locations=[],
            source_path=None, entrypoint=None, mirror_present=True, mirror_files=2,
        ),
        AdapterInfo(
            name="claude_web", origin="builtin", tier="contrib", locations=[],
            source_path=None, entrypoint=None, mirror_present=False, mirror_files=0,
        ),
        AdapterInfo(
            name="claude_code", origin="builtin", tier="core", locations=[],
            source_path=None, entrypoint=None, mirror_present=None, mirror_files=None,
        ),
    ]
    monkeypatch.setattr("siftd.api.list_adapters", lambda: rows)

    assert cmd_adapters(_args(json=True)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["mirror"] == {"present": True, "files": 2}
    assert payload[1]["mirror"] == {"present": False, "files": 0}
    assert payload[2]["mirror"] is None

    assert cmd_adapters(_args()) == 0
    assert capsys.readouterr().out == (
        "name         origin   tier     locations  mirror\n"
        "-----------  -------  -------  ---------  -----------------\n"
        "chatgpt_web  builtin  contrib  -          2 files (present)\n"
        "claude_web   builtin  contrib  -          0 files (absent)\n"
        "claude_code  builtin  core     -          —\n"
    )


def test_cmd_adapters_json_includes_tier(monkeypatch, capsys):
    rows = [AdapterInfo(name="my_dropin", origin="dropin", tier="contrib", locations=[], source_path=None, entrypoint=None)]
    monkeypatch.setattr("siftd.api.list_adapters", lambda: rows)
    assert cmd_adapters(_args(json=True)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["tier"] == "contrib"


def test_adapters_argparse_parse_through(monkeypatch, capsys):
    """Exercise the full argparse path for `siftd adapters --json`."""
    rows = [AdapterInfo(name="claude", origin="builtin", tier="core", locations=[], source_path=None, entrypoint=None)]
    monkeypatch.setattr("siftd.api.list_adapters", lambda: rows)

    from siftd.cli import main

    assert main(["adapters", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["tier"] == "core"


def test_cmd_status_harness_descriptor_omits_none(monkeypatch, tmp_path, capsys):
    """I6: an adapter with no recorded log_format must not print 'None'.

    Also: the terminal labels say "Adapters" (the term the rest of the CLI
    uses), not "Harnesses" — the JSON wire shape (counts.harnesses /
    'harnesses' key) is unrelated and unchanged.
    """
    stats = _stats_obj(tmp_path)
    stats.harnesses = [
        SimpleNamespace(name="chatgpt_web", source="openai", log_format=None),
        SimpleNamespace(name="claude", source=None, log_format=None),
    ]
    monkeypatch.setattr("siftd.api.dispatch.execute", lambda op: stats)
    monkeypatch.setattr("siftd.serve.delegation.try_serve", lambda op: None)
    monkeypatch.setattr("siftd.embeddings.embeddings_available", lambda: False)

    assert cmd_status(_args(json=False, db=str(tmp_path / "db.sqlite"))) == 0
    out = capsys.readouterr().out
    assert "None" not in out
    assert "chatgpt_web" in out and "(openai)" in out
    assert "Adapters" in out
    assert "Harnesses" not in out


def test_cmd_workspaces_and_status(monkeypatch, tmp_path, capsys):
    stats = _stats_obj(tmp_path)

    monkeypatch.setattr("siftd.api.dispatch.execute", lambda op: stats)
    monkeypatch.setattr("siftd.serve.delegation.try_serve", lambda op: None)
    monkeypatch.setattr("siftd.embeddings.embeddings_available", lambda: False)

    assert cmd_status(_args(json=True, db=str(tmp_path / "db.sqlite"))) == 0
    assert '"features"' in capsys.readouterr().out

    assert cmd_status(_args(json=False, db=str(tmp_path / "db.sqlite"))) == 0
    out = capsys.readouterr().out
    assert "Database" in out and "Embeddings" in out

    monkeypatch.setattr("siftd.api.dispatch.execute", lambda op: [{"id": "01HWS", "path": "/w", "git_remote": None, "convs": 2, "last_activity": "2024-01-01"}])
    assert cmd_workspaces(_args(json=True, db=str(tmp_path / "db.sqlite"), limit=5)) == 0

    monkeypatch.setattr("siftd.api.dispatch.execute", lambda op: [])
    assert cmd_workspaces(_args(json=False, db=str(tmp_path / "db.sqlite"), limit=5)) == 0
    assert "No workspaces" in capsys.readouterr().err


def test_status_and_workspaces_remaining_branches(monkeypatch, tmp_path, capsys):
    # status: serve delegation result path + dict conversion
    stats = _stats_obj(tmp_path)
    stats.activity_window = ("2024-01-01", None)
    monkeypatch.setattr("siftd.serve.delegation.try_serve", lambda op: {"ok": 1})
    monkeypatch.setattr("siftd.api.stats.dict_to_stats", lambda d: stats)
    monkeypatch.setattr("siftd.embeddings.embeddings_available", lambda: True)
    assert cmd_status(_args(json=False, db=str(tmp_path / "db.sqlite"))) == 0
    out = capsys.readouterr().out
    assert "(unknown)" in out and "Embeddings  configured" in out

    # latest-only activity window branch (L176-177)
    stats.activity_window = (None, "2024-01-02")
    assert cmd_status(_args(json=False, db=str(tmp_path / "db.sqlite"))) == 0
    assert "(unknown) ->" in capsys.readouterr().out

    # status: execute FileNotFoundError branch
    monkeypatch.setattr("siftd.serve.delegation.try_serve", lambda op: None)
    monkeypatch.setattr("siftd.api.dispatch.execute", lambda op: (_ for _ in ()).throw(FileNotFoundError("missing")))
    assert cmd_status(_args(json=False, db=str(tmp_path / "db.sqlite"))) == 1

    # workspaces: serve delegation rows branch
    monkeypatch.setattr(
        "siftd.serve.delegation.try_serve",
        lambda op: {"workspaces": [{"path": "/w", "conversations": 2, "last_activity": None}]},
    )
    assert cmd_workspaces(_args(json=False, db=str(tmp_path / "db.sqlite"), limit=1)) == 0

    # workspaces: execute FileNotFoundError for json and non-json
    monkeypatch.setattr("siftd.serve.delegation.try_serve", lambda op: None)
    monkeypatch.setattr("siftd.api.dispatch.execute", lambda op: (_ for _ in ()).throw(FileNotFoundError("missing")))
    assert cmd_workspaces(_args(json=True, db=str(tmp_path / "db.sqlite"), limit=1)) == 0
    assert cmd_workspaces(_args(json=False, db=str(tmp_path / "db.sqlite"), limit=1)) == 1


def test_config_and_adapters_remaining_branches(monkeypatch, tmp_path, capsys):
    # config validation errors (missing key/value is now an argparse-level
    # concern — see test_config_get_missing_key_is_an_argparse_error)
    monkeypatch.setattr("siftd.config.set_config", lambda k, v: (_ for _ in ()).throw(ValueError("bad")))
    assert cmd_config_set(_args(key="a", value="b")) == 1

    monkeypatch.setattr("siftd.config.append_config_list", lambda k, v: (_ for _ in ()).throw(ValueError("bad")))
    assert cmd_config_append(_args(key="a", value="b")) == 1
    monkeypatch.setattr("siftd.config.append_config_list", lambda k, v: False)
    assert cmd_config_append(_args(key="a", value="b")) == 0

    monkeypatch.setattr("siftd.config.remove_config_list", lambda k, v: (_ for _ in ()).throw(ValueError("bad")))
    assert cmd_config_remove(_args(key="a", value="b")) == 1
    monkeypatch.setattr("siftd.config.remove_config_list", lambda k, v: True)
    assert cmd_config_remove(_args(key="a", value="b")) == 0

    # config show missing file
    missing = tmp_path / "missing.toml"
    monkeypatch.setattr("siftd.cli.meta.config_file", lambda: missing)
    assert cmd_config(_args()) == 0

    # adapters no rows (non-json)
    monkeypatch.setattr("siftd.api.list_adapters", lambda: [])
    assert cmd_adapters(_args(json=False)) == 0
    assert "No adapters found" in capsys.readouterr().err
