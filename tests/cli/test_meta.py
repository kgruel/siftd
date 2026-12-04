"""Tests for siftd.cli.meta command handlers."""

import json
import tomllib
from types import SimpleNamespace

import pytest

from siftd.api.adapters import AdapterInfo
from siftd.cli import main
from siftd.cli.meta import (
    cmd_adapters,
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


def test_config_path_get_set(tmp_path, capsys):
    path = tmp_path / "_xdg_config" / "siftd" / "config.toml"
    assert main(["config", "path"]) == 0
    assert capsys.readouterr() == (f"{path}\n", "")

    assert main(["config", "get", "unregistered.key"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err

    assert main(["config", "set", "query.limit", "37"]) == 0
    capsys.readouterr()
    assert main(["config", "get", "query.limit"]) == 0
    assert capsys.readouterr() == ("37\n", "")
    assert tomllib.loads(path.read_text())["query"]["limit"] == "37"


def test_cmd_config_get_db_path_uses_the_xdg_default(tmp_path, monkeypatch, capsys):
    data = tmp_path / "custom-data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    assert main(["config", "get", "db.path"]) == 0
    assert capsys.readouterr().out.strip() == str(data / "siftd" / "siftd.db")


def test_config_get_marks_defaults_only_on_tty(terminal_streams, capsys):
    for tty, expected in [(False, "auto\n"), (True, "auto (default)\n")]:
        terminal_streams(stdout=tty)
        assert main(["config", "get", "ui.theme"]) == 0
        assert capsys.readouterr() == (expected, "")


def test_config_get_missing_key_is_an_argparse_error(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["config", "get"])
    assert exc_info.value.code == 2
    out, err = capsys.readouterr()
    assert out == "" and err


@pytest.mark.parametrize("json_mode", [False, True])
def test_config_tag_prefixes_show_builtin_conventions(capsys, json_mode):
    argv = ["config", "tag-prefixes"]
    assert main([*argv, "--json"] if json_mode else argv) == 0
    out, err = capsys.readouterr()
    assert err == ""
    prefixes = json.loads(out) if json_mode else dict(line.split() for line in out.splitlines())
    assert prefixes == {
        "decision": "decision:", "genesis": "genesis:", "rationale": "rationale:",
        "research": "research:", "useful": "useful:",
    }


def test_cmd_config_tag_prefixes_user_override(monkeypatch, capsys, tmp_path):
    """User-defined entries from [tag_prefixes] surface in the dump."""
    cfg_dir = tmp_path / "siftd"
    cfg_dir.mkdir()
    (cfg_dir / "config.toml").write_text(
        '[tag_prefixes]\nmyproj = "myproj:"\nresearch = "work:"\n'
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert main(["config", "tag-prefixes", "--json"]) == 0
    parsed = json.loads(capsys.readouterr().out.strip())
    assert parsed["myproj"] == "myproj:"
    assert parsed["research"] == "work:"
    assert parsed["decision"] == "decision:"


def test_config_append_remove_and_show(capsys):
    key = "adapters.claude_code.locations"

    def locations():
        assert main(["config"]) == 0
        out, err = capsys.readouterr()
        assert err == ""
        return tomllib.loads(out)["adapters"]["claude_code"]["locations"]

    for value in ("/sessions/one", "/sessions/two", "/sessions/two"):
        assert main(["config", "append", key, value]) == 0
        capsys.readouterr()
    assert locations() == ["/sessions/one", "/sessions/two"]

    assert main(["config", "remove", key, "/sessions/three"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err
    assert locations() == ["/sessions/one", "/sessions/two"]

    assert main(["config", "remove", key, "/sessions/one"]) == 0
    capsys.readouterr()
    assert locations() == ["/sessions/two"]


def test_adapters_empty_json_is_an_array(monkeypatch, capsys):
    monkeypatch.setattr("siftd.api.list_adapters", lambda: [])
    assert main(["adapters", "--json"]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out) == [] and err == ""


def test_adapters_reports_mirror_inventory(monkeypatch, capsys):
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
    monkeypatch.setenv("COLUMNS", "100")

    assert main(["adapters", "--json"]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    payload = json.loads(out)
    assert {row["name"]: row["mirror"] for row in payload} == {
        "chatgpt_web": {"present": True, "files": 2},
        "claude_web": {"present": False, "files": 0},
        "claude_code": None,
    }
    assert {row["name"]: row["tier"] for row in payload} == {
        "chatgpt_web": "contrib", "claude_web": "contrib", "claude_code": "core",
    }

    assert main(["adapters"]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    lines = [line.split() for line in out.splitlines()]
    assert any(line[-1] == "mirror" and "tier" in line for line in lines if line)
    rendered = {line[0]: line[1:] for line in lines if line}
    assert rendered["chatgpt_web"][-3:] == ["2", "files", "(present)"]
    assert rendered["claude_web"][-3:] == ["0", "files", "(absent)"]
    assert rendered["claude_code"][1] == "core"
    assert rendered["claude_code"][-1] in {"—", "-"}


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


def test_db_stats_harness_descriptor_omits_missing_fields(test_db, capsys):
    from contextlib import closing

    from siftd.storage.sqlite import get_or_create_harness, open_database

    with closing(open_database(test_db)) as conn:
        get_or_create_harness(conn, "chatgpt_web", source="openai")
        get_or_create_harness(conn, "no_metadata")
        conn.commit()

    assert main(["--db", str(test_db), "db", "stats"]) == 0
    out, err = capsys.readouterr()
    lines = [line.split() for line in out.splitlines()]
    assert ["chatgpt_web", "(openai)"] in lines
    assert ["no_metadata"] in lines
    assert ["Adapters"] in lines and ["Harnesses"] not in lines
    assert err == ""


def test_cmd_workspaces_and_status(monkeypatch, tmp_path, capsys):
    stats = _stats_obj(tmp_path)

    monkeypatch.setattr("siftd.api.dispatch.execute", lambda op: stats)
    monkeypatch.setattr("siftd.serve.delegation.try_serve", lambda op: None)
    monkeypatch.setattr("siftd.embeddings.embeddings_available", lambda: False)
    monkeypatch.setattr("siftd.embeddings.embedding_status", lambda: SimpleNamespace(usable=False, disabled=False))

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
    monkeypatch.setattr("siftd.embeddings.embedding_status", lambda: SimpleNamespace(usable=True, disabled=False))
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


def test_status_embeddings_disabled_off(monkeypatch, tmp_path, capsys):
    from siftd.config import set_config
    set_config("embed.backend", "off")
    monkeypatch.setattr("siftd.api.dispatch.execute", lambda op: _stats_obj(tmp_path))
    monkeypatch.setattr("siftd.serve.delegation.try_serve", lambda op: None)
    assert cmd_status(_args(json=False, db=str(tmp_path / "db.sqlite"))) == 0
    assert 'disabled (embed.backend = "off")' in capsys.readouterr().out

    # workspaces: execute FileNotFoundError for json and non-json
    monkeypatch.setattr("siftd.serve.delegation.try_serve", lambda op: None)
    monkeypatch.setattr("siftd.api.dispatch.execute", lambda op: (_ for _ in ()).throw(FileNotFoundError("missing")))
    assert cmd_workspaces(_args(json=True, db=str(tmp_path / "db.sqlite"), limit=1)) == 0
    assert cmd_workspaces(_args(json=False, db=str(tmp_path / "db.sqlite"), limit=1)) == 1


def test_config_rejects_invalid_mutations(tmp_path, capsys):
    path = tmp_path / "_xdg_config" / "siftd" / "config.toml"
    assert main(["config", "set", "query.nonexistent", "many"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err
    assert not path.exists()

    assert main(["config", "set", "query.limit", "37"]) == 0
    capsys.readouterr()
    for verb in ("append", "remove"):
        assert main(["config", verb, "query.limit", "7"]) == 1
        out, err = capsys.readouterr()
        assert out == "" and err
    assert tomllib.loads(path.read_text())["query"] == {"limit": "37"}


def test_missing_config_and_empty_adapters_report_on_stderr(monkeypatch, capsys):
    monkeypatch.setattr("siftd.api.list_adapters", lambda: [])
    for argv, message in [(["config"], "No config file"), (["adapters"], "No adapters found")]:
        assert main(argv) == 0
        out, err = capsys.readouterr()
        assert out == "" and message in err
