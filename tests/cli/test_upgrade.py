"""Tests for siftd upgrade command and version check."""

import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from siftd.cli.upgrade import (
    _background_check,
    _cache_is_fresh,
    _fetch_latest_version,
    _is_newer,
    _read_cache,
    _upgrade_command,
    _upgrade_env,
    _write_cache,
    cmd_upgrade,
    maybe_print_notice,
    maybe_start_check,
)


class TestIsNewer:
    def test_newer(self):
        assert _is_newer("0.5.1", "0.5.0")

    def test_equal(self):
        assert not _is_newer("0.5.0", "0.5.0")

    def test_older(self):
        assert not _is_newer("0.4.9", "0.5.0")

    def test_major_bump(self):
        assert _is_newer("1.0.0", "0.9.9")

    def test_malformed_graceful(self):
        assert not _is_newer("bad", "0.5.0")

    def test_fallback_tuple_compare_when_packaging_unavailable(self, monkeypatch):
        monkeypatch.setitem(__import__("sys").modules, "packaging.version", type("M", (), {})())
        assert _is_newer("1.2.0", "1.1.9")


class TestCache:
    def test_write_and_read(self, tmp_path, monkeypatch):
        monkeypatch.setattr("siftd.cli.upgrade.state_dir", lambda: tmp_path)
        _write_cache("0.6.0")
        cache = _read_cache()
        assert cache is not None
        assert cache["latest"] == "0.6.0"
        assert "checked_at" in cache

    def test_read_missing(self, tmp_path, monkeypatch):
        monkeypatch.setattr("siftd.cli.upgrade.state_dir", lambda: tmp_path)
        assert _read_cache() is None

    def test_read_corrupt(self, tmp_path, monkeypatch):
        monkeypatch.setattr("siftd.cli.upgrade.state_dir", lambda: tmp_path)
        (tmp_path / "update-check.json").write_text("not json")
        assert _read_cache() is None

    def test_fresh_within_interval(self, tmp_path, monkeypatch):
        monkeypatch.setattr("siftd.cli.upgrade.state_dir", lambda: tmp_path)
        _write_cache("0.6.0")
        assert _cache_is_fresh()

    def test_stale_after_interval(self, tmp_path, monkeypatch):
        monkeypatch.setattr("siftd.cli.upgrade.state_dir", lambda: tmp_path)
        path = tmp_path / "update-check.json"
        path.write_text(json.dumps({
            "latest": "0.6.0",
            "checked_at": "2020-01-01T00:00:00+00:00",
        }))
        assert not _cache_is_fresh()

    def test_cache_is_fresh_none_and_invalid(self, monkeypatch):
        monkeypatch.setattr("siftd.cli.upgrade._read_cache", lambda: None)
        assert not _cache_is_fresh()

        monkeypatch.setattr("siftd.cli.upgrade._read_cache", lambda: {"latest": "x", "checked_at": "bad"})
        assert not _cache_is_fresh()


@pytest.mark.usefixtures("enable_update_check")
class TestNotice:
    def test_no_notice_when_current(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("siftd.cli.upgrade.state_dir", lambda: tmp_path)
        monkeypatch.setattr("siftd.cli.upgrade._get_version", lambda: "0.5.0")
        monkeypatch.setattr("siftd.cli.upgrade.sys.stderr.isatty", lambda: True)
        _write_cache("0.5.0")
        maybe_print_notice()
        assert capsys.readouterr().err == ""

    def test_notice_when_newer(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("siftd.cli.upgrade.state_dir", lambda: tmp_path)
        monkeypatch.setattr("siftd.cli.upgrade._get_version", lambda: "0.5.0")
        monkeypatch.setattr("siftd.cli.upgrade.sys.stderr.isatty", lambda: True)
        _write_cache("0.6.0")
        maybe_print_notice()
        err = capsys.readouterr().err
        assert "0.6.0 available" in err
        assert "siftd upgrade" in err

    def test_no_notice_when_not_tty(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("siftd.cli.upgrade.state_dir", lambda: tmp_path)
        monkeypatch.setattr("siftd.cli.upgrade._get_version", lambda: "0.5.0")
        monkeypatch.setattr("siftd.cli.upgrade.sys.stderr.isatty", lambda: False)
        _write_cache("0.6.0")
        maybe_print_notice()
        assert capsys.readouterr().err == ""

    def test_no_notice_when_env_disabled(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("siftd.cli.upgrade.state_dir", lambda: tmp_path)
        monkeypatch.setattr("siftd.cli.upgrade._get_version", lambda: "0.5.0")
        monkeypatch.setenv("SIFTD_NO_UPDATE_CHECK", "1")
        monkeypatch.setattr("siftd.cli.upgrade.sys.stderr.isatty", lambda: True)
        _write_cache("0.6.0")
        maybe_print_notice()
        assert capsys.readouterr().err == ""

    def test_no_notice_when_config_false_or_no_cache(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("siftd.cli.upgrade.state_dir", lambda: tmp_path)
        monkeypatch.setattr("siftd.cli.upgrade.sys.stderr.isatty", lambda: True)
        monkeypatch.setattr("siftd.cli.upgrade._get_version", lambda: "0.5.0")
        _write_cache("0.6.0")
        monkeypatch.setattr("siftd.config.get_config", lambda key: "false")
        maybe_print_notice()
        assert capsys.readouterr().err == ""

        (tmp_path / "update-check.json").unlink()
        monkeypatch.setattr("siftd.config.get_config", lambda key: "true")
        maybe_print_notice()
        assert capsys.readouterr().err == ""


class TestUpgradeCommandAndChecks:
    def test_fetch_latest_version_and_background(self, monkeypatch):
        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def read(self):
                return b'{"info":{"version":"9.9.9"}}'

        monkeypatch.setitem(__import__("sys").modules, "urllib.request", type("M", (), {"urlopen": lambda *a, **k: _Resp()})())
        assert _fetch_latest_version() == "9.9.9"

        monkeypatch.setitem(__import__("sys").modules, "urllib.request", type("M", (), {"urlopen": lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))})())
        assert _fetch_latest_version() is None

        called = []
        monkeypatch.setattr("siftd.cli.upgrade._fetch_latest_version", lambda: "1.2.3")
        monkeypatch.setattr("siftd.cli.upgrade._write_cache", lambda latest: called.append(latest))
        _background_check()
        assert called == ["1.2.3"]

    @pytest.mark.usefixtures("enable_update_check")
    def test_maybe_start_check_branches(self, monkeypatch):
        started = []

        class _T:
            def __init__(self, target, daemon):
                started.append((target, daemon))

            def start(self):
                started.append("started")

        # Install the fake before *every* branch: a broken disable condition
        # must fail an assertion, never launch a real daemon.
        monkeypatch.setattr("siftd.cli.upgrade.threading.Thread", _T)
        monkeypatch.setattr("siftd.cli.upgrade._cache_is_fresh", lambda: False)
        monkeypatch.setattr("siftd.config.get_config", lambda key: "true")
        monkeypatch.setenv("SIFTD_NO_UPDATE_CHECK", "1")
        maybe_start_check()
        assert started == []
        monkeypatch.delenv("SIFTD_NO_UPDATE_CHECK")

        monkeypatch.setattr("siftd.config.get_config", lambda key: "false")
        maybe_start_check()
        assert started == []

        monkeypatch.setattr("siftd.config.get_config", lambda key: "true")
        monkeypatch.setattr("siftd.cli.upgrade._cache_is_fresh", lambda: True)
        maybe_start_check()
        assert started == []

        monkeypatch.setattr("siftd.cli.upgrade._cache_is_fresh", lambda: False)
        maybe_start_check()
        assert started == [(_background_check, True), "started"]

    @pytest.mark.parametrize("extras", [set(), {"embed", "serve", "mcp"}])
    @pytest.mark.parametrize("method", ["pip_user", "pip_venv"])
    def test_pip_upgrade_preserves_extras(self, monkeypatch, extras, method):
        monkeypatch.setattr("siftd.cli.upgrade._installed_extras", lambda: extras)
        monkeypatch.setattr("shutil.which", lambda _: None)
        cmd = _upgrade_command(method)
        assert cmd[:4] == [sys.executable, "-m", "pip", "install"]
        assert ("--user" in cmd) == (method == "pip_user")
        assert "--upgrade" in cmd
        assert cmd[-1] == ("siftd[embed,mcp,serve]" if extras else "siftd")

    @pytest.mark.parametrize("latest,code,message", [
        (None, 1, "Could not reach PyPI"), ("0.5.0", 0, "Already up to date"),
        ("0.6.0", 0, "Update available on PyPI"),
    ])
    def test_check_only(self, monkeypatch, tmp_path, capsys, latest, code, message):
        monkeypatch.setattr("siftd.cli.upgrade._get_version", lambda: "0.5.0")
        monkeypatch.setattr("siftd.cli.upgrade.state_dir", lambda: tmp_path)
        monkeypatch.setattr("siftd.cli.upgrade._fetch_latest_version", lambda: latest)
        monkeypatch.setattr(subprocess, "run", lambda *a: pytest.fail("unexpected install"))
        assert cmd_upgrade(SimpleNamespace(check=True)) == code
        assert message in capsys.readouterr().err

    @pytest.mark.parametrize("method, extras, expected_cmd, code", [
        ("uv_tool", {"embed"}, ["uv", "tool", "upgrade", "siftd"], 0),
        ("pipx", {"serve"}, ["pipx", "upgrade", "siftd"], 7),
        ("editable", set(), None, 0),
        ("uv_tool_editable", set(), None, 0),
        ("unknown", set(), None, 1),
    ])
    def test_upgrade_delegates_without_pypi(self, monkeypatch, capsys, method, extras, expected_cmd, code):
        monkeypatch.setattr("siftd.cli.upgrade.detect_install_method", lambda: method)
        monkeypatch.setattr("siftd.cli.upgrade._installed_extras", lambda: extras)
        monkeypatch.setattr("siftd.cli.upgrade._fetch_latest_version", lambda: pytest.fail("unexpected PyPI fetch"))
        calls = []

        monkeypatch.setattr("siftd.cli.upgrade._upgrade_env", lambda method: {})

        def run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, code)

        monkeypatch.setattr(subprocess, "run", run)
        assert cmd_upgrade(SimpleNamespace(check=False)) == code
        assert calls == ([expected_cmd] if expected_cmd else [])
        assert "Upgraded to" not in capsys.readouterr().err

    @pytest.mark.parametrize(("options", "command"), [
        (["--with-embed", "--with-serve"], ["upgrade", "siftd"]),
        (["--with-embed"], ["reinstall", "siftd", "--with-embed", "--with-serve"]),
        (None, None),
    ])
    def test_homebrew_upgrade(self, tmp_path, monkeypatch, options, command):
        keg = tmp_path / "Cellar" / "siftd" / "1.0"
        (keg / "libexec").mkdir(parents=True)
        monkeypatch.setattr(sys, "prefix", str(keg / "libexec"))
        if options is not None:
            (keg / "INSTALL_RECEIPT.json").write_text(json.dumps({"used_options": options}))
        monkeypatch.setattr("siftd.cli.upgrade._installed_extras", lambda: {"embed", "serve"})
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0)

        monkeypatch.setattr(subprocess, "run", run)
        assert cmd_upgrade(SimpleNamespace(check=False)) == (0 if command else 1)
        assert calls == ([[str(tmp_path / "bin" / "brew"), *command]] if command else [])

    def test_uv_upgrade_targets_receipt_and_refuses_unrecorded_extras(self, tmp_path, monkeypatch):
        prefix = tmp_path / "tools" / "siftd"
        prefix.mkdir(parents=True)
        monkeypatch.setattr(sys, "prefix", str(prefix))
        bin_dir = tmp_path / "bin"
        (prefix / "uv-receipt.toml").write_text(
            '[tool]\nrequirements = [{ name = "siftd", extras = ["embed"] }]\n'
            f'entrypoints = [{{ name = "siftd", install-path = "{(bin_dir / "siftd").as_posix()}" }}]\n'
        )
        monkeypatch.setattr("siftd.cli.upgrade._installed_extras", lambda: {"embed"})
        assert _upgrade_env("uv_tool") == {"UV_TOOL_DIR": str(prefix.parent), "UV_TOOL_BIN_DIR": str(bin_dir)}
        monkeypatch.setattr("siftd.cli.upgrade._installed_extras", lambda: {"embed", "serve"})
        monkeypatch.setattr("siftd.cli.upgrade.detect_install_method", lambda: "uv_tool")
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("would drop serve"))
        assert cmd_upgrade(SimpleNamespace(check=False)) == 1

    def test_manager_missing(self, monkeypatch):
        monkeypatch.setattr("siftd.cli.upgrade.detect_install_method", lambda: "pipx")

        monkeypatch.setattr("siftd.cli.upgrade._upgrade_env", lambda method: {})

        def missing(cmd, **kwargs):
            raise FileNotFoundError(cmd[0])

        monkeypatch.setattr(subprocess, "run", missing)
        assert cmd_upgrade(SimpleNamespace(check=False)) == 1
