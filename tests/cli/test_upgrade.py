"""Tests for siftd upgrade command and version check."""

import io
import json
import shlex
import sys
from urllib.error import URLError

import pytest
from fakes.package_manager import expect_manager, installed_distribution, optional_modules

from siftd.cli import main
from siftd.cli.upgrade import (
    _background_check,
    _cache_is_fresh,
    _fetch_latest_version,
    _is_newer,
    _read_cache,
    _write_cache,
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


@pytest.fixture
def no_pypi(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("upgrade delegated to its package manager must not look up PyPI")

    monkeypatch.setattr("urllib.request.urlopen", unexpected)
    return unexpected


def _uv_receipt(prefix, bin_dir, source_requirement):
    prefix.mkdir(parents=True, exist_ok=True)
    receipt = prefix / "uv-receipt.toml"
    receipt.write_text(
        f'[tool]\nrequirements = [{{name = "siftd", extras = ["serve"], {source_requirement}}}]\n'
        f'entrypoints = [{{name = "siftd", install-path = "{bin_dir}/siftd"}}]\n'
    )
    return receipt, {"UV_TOOL_DIR": str(prefix.parent), "UV_TOOL_BIN_DIR": str(bin_dir)}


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

    @pytest.mark.parametrize(("method", "modules", "uv", "expected"), [
        ("user", (), False, [sys.executable, "-m", "pip", "install", "--user", "--upgrade", "siftd"]),
        ("user", ("fastembed", "litestar", "mcp"), True,
         [sys.executable, "-m", "pip", "install", "--user", "--upgrade", "siftd[embed,mcp,serve]"]),
        ("venv", (), False, [sys.executable, "-m", "pip", "install", "--upgrade", "siftd"]),
        ("venv", ("fastembed", "litestar", "mcp"), False,
         [sys.executable, "-m", "pip", "install", "--upgrade", "siftd[embed,mcp,serve]"]),
        ("venv", ("litestar",), True, ["uv", "pip", "install", "--python", sys.executable, "--upgrade", "siftd[serve]"]),
    ])
    def test_pip_upgrade_preserves_extras(self, monkeypatch, tmp_path, capsys, no_pypi, method, modules, uv, expected):
        installed_distribution(monkeypatch, tmp_path / "site-packages", tmp_path / "python", user_site=method == "user")
        if method == "venv":
            monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "base"))
        monkeypatch.setattr("shutil.which", lambda name: "/bin/uv" if uv and name == "uv" else None)
        optional_modules(monkeypatch, *modules)
        calls = expect_manager(monkeypatch, expected)

        assert main(["upgrade"]) == 0
        assert calls == [expected]
        out, err = capsys.readouterr()
        assert not out
        assert shlex.join(expected) in err
        assert "Upgraded to" not in err

    @pytest.mark.parametrize(("latest", "code", "message"), [
        (None, 1, "Could not reach PyPI"), ("0.5.0", 0, "Already up to date"),
        ("0.6.0", 0, "0.5.0 → 0.6.0"),
    ])
    def test_check_only(self, monkeypatch, tmp_path, capsys, latest, code, message):
        monkeypatch.setattr("siftd.cli.upgrade._get_version", lambda: "0.5.0")
        prefix = tmp_path / "Cellar" / "siftd" / "0.5.0" / "libexec"
        prefix.mkdir(parents=True)
        receipt = prefix.parent / "INSTALL_RECEIPT.json"
        receipt.write_text('{"used_options":["--with-serve"]}')
        before = receipt.read_bytes()
        monkeypatch.setattr(sys, "prefix", str(prefix))
        optional_modules(monkeypatch, "fastembed", "litestar")
        expect_manager(monkeypatch)
        urls = []

        def fetch(url, *, timeout):
            if url != "https://pypi.org/pypi/siftd/json" or urls:
                pytest.fail(f"unexpected PyPI fetch: {url}")
            urls.append(url)
            if latest is None:
                raise URLError("offline")
            return io.BytesIO(json.dumps({"info": {"version": latest}}).encode())

        monkeypatch.setattr("urllib.request.urlopen", fetch)
        assert main(["upgrade", "--check"]) == code
        assert len(urls) == 1
        out, err = capsys.readouterr()
        assert not out
        assert message in err
        assert receipt.read_bytes() == before
        cache = tmp_path / "_xdg_state" / "siftd" / "update-check.json"
        if latest is None:
            assert not cache.exists()
        else:
            assert json.loads(cache.read_text())["latest"] == latest

    @pytest.mark.usefixtures("enable_update_check")
    @pytest.mark.parametrize(("method", "code"), [("uv_tool", 0), ("pipx", 7), ("editable", 0), ("uv_tool_editable", 0), ("unknown", 1)])
    def test_upgrade_delegates_without_pypi(self, monkeypatch, tmp_path, capsys, no_pypi, method, code):
        monkeypatch.setattr("threading.Thread", no_pypi)
        prefix = tmp_path / "custom" / "venvs" / "siftd"
        source = tmp_path / "my project#1"
        source.mkdir()
        installed_distribution(monkeypatch, tmp_path / "site-packages", prefix,
                               source_url=source.as_uri() if "editable" in method else None)
        optional_modules(monkeypatch, "litestar")
        expected, target_env, receipt = None, {}, None
        if method.startswith("uv_tool"):
            source_requirement = f'editable = "{source}"' if method == "uv_tool_editable" else 'specifier = "==1.0"'
            receipt, target_env = _uv_receipt(prefix, tmp_path / "my bin", source_requirement)
            if method == "uv_tool":
                expected = ["uv", "tool", "upgrade", "siftd"]
        elif method == "pipx":
            entrypoint = prefix / "bin" / "siftd"
            entrypoint.parent.mkdir(parents=True)
            entrypoint.touch()
            bin_dir = tmp_path / "my bin"
            bin_dir.mkdir()
            exposed = bin_dir / "siftd"
            exposed.symlink_to(entrypoint)
            monkeypatch.setattr("shutil.which", lambda name: str(exposed) if name == "siftd" else None)
            receipt = prefix / "pipx_metadata.json"
            receipt.write_text('{"main_package":{"package_or_url":"siftd[serve]==1.0"}}')
            expected = ["pipx", "upgrade", "siftd"]
            target_env = {"PIPX_HOME": str(prefix.parent.parent), "PIPX_BIN_DIR": str(bin_dir)}
        for key in target_env:
            monkeypatch.setenv(key, "wrong-target")
        before = receipt.read_bytes() if receipt else None
        calls = expect_manager(monkeypatch, expected, target=target_env, result=code)

        assert main(["upgrade"]) == code
        assert calls == ([expected] if expected else [])
        out, err = capsys.readouterr()
        assert not out
        assert "Upgraded to" not in err  # the package manager, not PyPI, settles the version
        if expected:
            assert shlex.join(expected) in err
        elif "editable" in method:
            assert "source checkout" in err
        else:
            assert "package manager" in err
        if receipt:
            assert receipt.read_bytes() == before  # CLI must not rewrite stored requirements to remove a pin

    @pytest.mark.parametrize(("options", "command"), [
        (["--with-embed", "--with-serve"], ["upgrade", "siftd"]),
        (["--with-embed"], ["reinstall", "siftd", "--with-embed", "--with-serve"]),
        (None, None),
    ])
    def test_homebrew_upgrade(self, tmp_path, monkeypatch, capsys, no_pypi, options, command):
        keg = tmp_path / "Cellar" / "siftd" / "1.0"
        (keg / "libexec").mkdir(parents=True)
        opt = tmp_path / "opt" / "siftd"
        opt.parent.mkdir()
        opt.symlink_to(keg)
        monkeypatch.setattr(sys, "prefix", str(opt / "libexec"))
        if options is not None:
            (keg / "INSTALL_RECEIPT.json").write_text(json.dumps({"used_options": options}))
        optional_modules(monkeypatch, "fastembed", "litestar")
        expected = [str(tmp_path / "bin" / "brew"), *command] if command else None
        calls = expect_manager(monkeypatch, expected)
        assert main(["upgrade"]) == (0 if expected else 1)
        assert calls == ([expected] if expected else [])
        out, err = capsys.readouterr()
        assert not out
        assert (shlex.join(expected) if expected else "INSTALL_RECEIPT.json") in err

    @pytest.mark.parametrize("extra_installed", [False, True])
    def test_uv_upgrade_targets_receipt_and_refuses_unrecorded_extras(self, tmp_path, monkeypatch, capsys, no_pypi, extra_installed):
        prefix = tmp_path / "custom" / "siftd"
        installed_distribution(monkeypatch, tmp_path / "site-packages", prefix)
        _receipt, env = _uv_receipt(prefix, tmp_path / "my bin", 'specifier = "==1.0"')
        optional_modules(monkeypatch, "litestar", *(["fastembed"] if extra_installed else []))
        expected = None if extra_installed else ["uv", "tool", "upgrade", "siftd"]
        calls = expect_manager(monkeypatch, expected, target=env)
        assert main(["upgrade"]) == (1 if extra_installed else 0)
        assert calls == ([] if extra_installed else [expected])
        out, err = capsys.readouterr()
        assert not out
        assert ("embed" if extra_installed else "uv tool upgrade siftd") in err

    def test_manager_missing(self, monkeypatch, tmp_path, capsys, no_pypi):
        prefix = tmp_path / "custom" / "siftd"
        installed_distribution(monkeypatch, tmp_path / "site-packages", prefix)
        _receipt, env = _uv_receipt(prefix, tmp_path / "my bin", 'specifier = "==1.0"')
        optional_modules(monkeypatch, "litestar")
        expected = ["uv", "tool", "upgrade", "siftd"]
        calls = expect_manager(monkeypatch, expected, target=env, result=FileNotFoundError)

        assert main(["upgrade"]) == 1
        assert calls == [expected]
        out, err = capsys.readouterr()
        assert not out
        assert "PATH" in err
