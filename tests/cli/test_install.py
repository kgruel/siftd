"""Tests for 'siftd install plugin' and 'siftd install skill' commands."""

import importlib.util
import json
import os
import shlex
import stat
import subprocess
import sys
from argparse import Namespace
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import SimpleNamespace

import pytest

from siftd.cli import main
from siftd.cli.install import (
    _editable_source_url,
    _find_plugin_source,
    _install_plugin,
    _install_skill,
    _pip_install,
    cmd_install,
    detect_install_method,
)


def _make_args(dry_run=False, scope="user") -> Namespace:
    return Namespace(extra="plugin", dry_run=dry_run, scope=scope)


def _make_skill_args(dry_run=False, scope="user", harness=None) -> Namespace:
    return Namespace(extra="skill", dry_run=dry_run, scope=scope, harness=harness)


class TestPluginBundled:
    """Verify plugin files are discoverable."""

    def test_plugin_files_exist(self):
        """Plugin source can be located (wheel or editable)."""
        source = _find_plugin_source()
        assert source is not None
        assert source.is_dir()
        assert (source / ".claude-plugin" / "plugin.json").exists()


class TestInstallPluginUser:
    """Install plugin to user-scope target."""

    def test_copies_to_user_scope(self, tmp_path, monkeypatch):
        """Plugin files are copied to ~/.claude/plugins/siftd/."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        rc = _install_plugin(_make_args())

        assert rc == 0
        target = fake_home / ".claude" / "plugins" / "siftd"
        assert target.is_dir()
        assert (target / ".claude-plugin" / "plugin.json").exists()

    def test_idempotent_removes_stale(self, tmp_path, monkeypatch):
        """Re-installing removes old files before copying."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        target = fake_home / ".claude" / "plugins" / "siftd"
        target.mkdir(parents=True)
        stale = target / "leftover.txt"
        stale.write_text("stale")

        rc = _install_plugin(_make_args())

        assert rc == 0
        assert not stale.exists()
        assert (target / ".claude-plugin" / "plugin.json").exists()


    def test_replaces_symlink(self, tmp_path, monkeypatch):
        """Symlink at target (e.g. from dev-mode) is replaced with real dir."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        target = fake_home / ".claude" / "plugins" / "siftd"
        target.parent.mkdir(parents=True)
        target.symlink_to(tmp_path / "elsewhere")

        rc = _install_plugin(_make_args())

        assert rc == 0
        assert not target.is_symlink()
        assert target.is_dir()
        assert (target / ".claude-plugin" / "plugin.json").exists()


class TestInstallPluginProject:
    """Install plugin to project-scope target."""

    def test_copies_to_project_scope(self, tmp_path, monkeypatch):
        """--scope project installs to cwd/.claude/plugins/siftd/."""
        monkeypatch.chdir(tmp_path)

        rc = _install_plugin(_make_args(scope="project"))

        assert rc == 0
        target = tmp_path / ".claude" / "plugins" / "siftd"
        assert target.is_dir()
        assert (target / ".claude-plugin" / "plugin.json").exists()


class TestInstallPluginDryRun:
    """--dry-run prints plan without writing."""

    def test_dry_run_no_write(self, tmp_path, monkeypatch, capsys):
        """--dry-run shows source/target but creates nothing."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        rc = _install_plugin(_make_args(dry_run=True))

        assert rc == 0
        assert not (fake_home / ".claude" / "plugins" / "siftd").exists()
        captured = capsys.readouterr()
        assert "Source" in captured.out
        assert "Target" in captured.out
        assert "Scope" in captured.out


class TestInstallPluginPermissions:
    """Shell scripts preserve executable bits."""

    def test_shell_scripts_executable(self, tmp_path, monkeypatch):
        """Shell scripts in plugin/scripts/ retain +x after copy."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        _install_plugin(_make_args())

        target = fake_home / ".claude" / "plugins" / "siftd"
        scripts = list(target.glob("scripts/*.sh"))
        assert len(scripts) > 0, "Expected shell scripts in plugin/scripts/"
        for script in scripts:
            mode = os.stat(script).st_mode
            assert mode & stat.S_IXUSR, f"{script.name} missing owner execute bit"


class TestInstallPluginCLI:
    """Integration test via CLI main()."""

    def test_install_plugin_via_main(self, tmp_path, monkeypatch):
        """siftd install plugin works end-to-end through CLI dispatch."""
        from siftd.cli import main

        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        rc = main(["install", "plugin"])

        assert rc == 0
        assert (fake_home / ".claude" / "plugins" / "siftd" / ".claude-plugin" / "plugin.json").exists()


class TestInstallSkill:
    """Install skill-only (no hooks, no commands)."""

    def test_copies_skill_to_user_scope(self, tmp_path, monkeypatch):
        """Skill files are copied to ~/.claude/skills/siftd/."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        rc = _install_skill(_make_skill_args())

        assert rc == 0
        target = fake_home / ".claude" / "skills" / "siftd"
        assert target.is_dir()
        assert (target / "SKILL.md").exists()
        assert (target / "reference" / "search.md").exists()
        assert (target / "reference" / "query.md").exists()
        assert (target / "reference" / "tags.md").exists()

    def test_no_hooks_or_commands(self, tmp_path, monkeypatch):
        """Skill install does not include plugin artifacts."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        _install_skill(_make_skill_args())

        target = fake_home / ".claude" / "skills" / "siftd"
        assert not (target / "hooks").exists()
        assert not (target / "scripts").exists()
        assert not (target / "commands").exists()
        assert not (target / ".claude-plugin").exists()

    def test_copies_skill_to_project_scope(self, tmp_path, monkeypatch):
        """--scope project installs to cwd/.claude/skills/siftd/."""
        monkeypatch.chdir(tmp_path)

        rc = _install_skill(_make_skill_args(scope="project"))

        assert rc == 0
        target = tmp_path / ".claude" / "skills" / "siftd"
        assert (target / "SKILL.md").exists()

    def test_dry_run_no_write(self, tmp_path, monkeypatch, capsys):
        """--dry-run shows plan without writing."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        rc = _install_skill(_make_skill_args(dry_run=True))

        assert rc == 0
        assert not (fake_home / ".claude" / "skills" / "siftd").exists()
        captured = capsys.readouterr()
        assert "Source" in captured.out

    def test_plugin_install_removes_standalone_skill(self, tmp_path, monkeypatch):
        """Installing plugin removes standalone skill to avoid duplicates."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        # Install skill first
        _install_skill(_make_skill_args())
        skill_target = fake_home / ".claude" / "skills" / "siftd"
        assert skill_target.exists()

        # Install plugin — should clean up the standalone skill
        _install_plugin(_make_args())
        assert not skill_target.exists()
        assert (fake_home / ".claude" / "plugins" / "siftd" / ".claude-plugin" / "plugin.json").exists()

    def test_install_skill_via_main(self, tmp_path, monkeypatch):
        """siftd install skill works end-to-end through CLI dispatch."""
        from siftd.cli import main

        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        rc = main(["install", "skill"])

        assert rc == 0
        assert (fake_home / ".claude" / "skills" / "siftd" / "SKILL.md").exists()

    def test_install_codex_cli_renders_instructions(self, tmp_path, monkeypatch):
        """Codex CLI gets a rendered plain-markdown file, not SKILL.md."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        rc = _install_skill(_make_skill_args(harness="codex_cli"))

        assert rc == 0
        target = fake_home / ".codex" / "siftd.md"
        assert target.exists()
        content = target.read_text()
        # Should have quick reference, not Claude Code frontmatter
        assert "skill-interface-version" not in content
        assert "siftd search" in content
        assert "siftd query" in content
        assert "Tag conventions" in content

    def test_install_gemini_cli(self, tmp_path, monkeypatch):
        """Gemini CLI gets instructions in ~/.gemini/."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        rc = _install_skill(_make_skill_args(harness="gemini_cli"))

        assert rc == 0
        assert (fake_home / ".gemini" / "siftd.md").exists()

    def test_install_pi_agent_gets_skill(self, tmp_path, monkeypatch):
        """Pi Agent gets structured SKILL.md + reference/."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        rc = _install_skill(_make_skill_args(harness="pi_agent"))

        assert rc == 0
        target = fake_home / ".pi" / "agent" / "skills" / "siftd"
        assert (target / "SKILL.md").exists()
        assert (target / "reference" / "search.md").exists()

    def test_install_unknown_harness_fails(self, tmp_path, monkeypatch):
        """Unknown harness returns error."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        rc = _install_skill(_make_skill_args(harness="nonexistent"))

        assert rc == 1


class TestInstallHelpers:
    def test_editable_source_url_parsing(self, monkeypatch):
        class _Dist:
            def read_text(self, name):
                assert name == "direct_url.json"
                return '{"url":"file:///tmp/src","dir_info":{"editable":true}}'

        monkeypatch.setattr("siftd.cli.install.distribution", lambda name: _Dist())
        assert _editable_source_url() == "file:///tmp/src"

        class _BadDist:
            def read_text(self, name):
                return "{bad"

        monkeypatch.setattr("siftd.cli.install.distribution", lambda name: _BadDist())
        assert _editable_source_url() is None

    def test_detect_install_method_variants(self, monkeypatch):
        monkeypatch.setattr("siftd.cli.install._editable_source_url", lambda: None)
        monkeypatch.setattr("siftd.cli.install.sys.prefix", "/x/uv/tools/y")
        assert detect_install_method() == "uv_tool"

        monkeypatch.setattr("siftd.cli.install._editable_source_url", lambda: "file:///src")
        assert detect_install_method() == "uv_tool_editable"

        monkeypatch.setattr("siftd.cli.install.sys.prefix", "/x/pipx/venvs/y")
        monkeypatch.setattr("siftd.cli.install._editable_source_url", lambda: None)
        assert detect_install_method() == "pipx"

        monkeypatch.setattr("siftd.cli.install.sys.prefix", "/opt/homebrew/Cellar/siftd")
        assert detect_install_method() == "brew"

    @pytest.mark.parametrize("method", ["editable", "pip_venv", "pip_user"])
    @pytest.mark.parametrize("uv", [True, False])
    def test_pip_targets_running_interpreter(self, monkeypatch, method, uv):
        monkeypatch.setattr("shutil.which", lambda name: "/bin/uv" if uv else None)
        args = ["--upgrade", "siftd[serve]"]
        if method == "pip_user":
            prefix = [sys.executable, "-m", "pip", "install", "--user"]
        elif uv:
            prefix = ["uv", "pip", "install", "--python", sys.executable]
        else:
            prefix = [sys.executable, "-m", "pip", "install"]
        assert _pip_install(method, *args) == prefix + args

    def test_non_formula_homebrew_python(self, monkeypatch):
        monkeypatch.setattr(sys, "prefix", "/opt/homebrew/Cellar/python@3.13/3.13.5")
        monkeypatch.setattr(sys, "base_prefix", "/base")
        monkeypatch.setattr("siftd.cli.install._editable_source_url", lambda: None)
        assert detect_install_method() == "pip_venv"

    @pytest.mark.parametrize(("file", "method"), [
        ("uv-receipt.toml", "uv_tool"), ("pipx_metadata.json", "pipx"),
    ])
    def test_custom_tool_receipt_detection(self, monkeypatch, tmp_path, file, method):
        monkeypatch.setattr(sys, "prefix", str(tmp_path))
        monkeypatch.setattr("siftd.cli.install._editable_source_url", lambda: None)
        (tmp_path / file).touch()
        assert detect_install_method() == method

    @pytest.mark.parametrize("case", ["uv-editable", "pipx", "pipx-injected", "pipx-git", "pipx-options"])
    def test_managed_tool_receipts(self, tmp_path, monkeypatch, capsys, case):
        prefix = tmp_path / "custom" / "venvs" / "siftd"
        prefix.mkdir(parents=True)
        monkeypatch.setattr(sys, "prefix", str(prefix))
        monkeypatch.setattr("siftd.cli.install.embed_installed", lambda: False)
        monkeypatch.setattr("siftd.cli.install._installed_extras", set)
        exposed = tmp_path / "bin" / "siftd"
        exposed.parent.mkdir()
        if case == "uv-editable":
            source = tmp_path / "my project#1"
            monkeypatch.setattr("siftd.cli.install._editable_source_url", source.as_uri)
            (prefix / "uv-receipt.toml").write_text(
                '[tool]\n'
                f'requirements = [{{name="siftd", extras=["serve"], editable="{source}"}}]\n'
                f'entrypoints = [{{name="siftd", install-path="{exposed}"}}]'
            )
            expected = ["uv", "tool", "install", "-e", f"{source}[embed,serve]"]
        else:
            target = prefix / "bin" / "siftd"
            target.parent.mkdir()
            target.touch()
            exposed.symlink_to(target)
            monkeypatch.setattr("shutil.which", lambda name: str(exposed) if name == "siftd" else None)
            (prefix / "pipx_metadata.json").write_text(json.dumps({
                "pipx_metadata_version": "0.12", "backend": "uv", "venv_args": [],
                "source_interpreter": {"__type__": "Path", "__Path__": "/opt/python/bin/python"},
                "injected_packages": {"foo": {}} if case == "pipx-injected" else {},
                "main_package": {
                    "package": "siftd", "include_dependencies": False, "include_apps": True,
                    "package_or_url": "git+https://example.invalid/src" if case == "pipx-git" else "siftd[serve]==1.0",
                    "pip_args": ["--index-url", "elsewhere"] if case == "pipx-options" else [],
                },
            }))
            expected = ["pipx", "install", "siftd[embed,serve]==1.0", "--force"]
        commands = []

        def run(argv, *, env, **kwargs):
            commands.append(argv)
            if case == "pipx":
                assert env["PIPX_HOME"] == str(prefix.parent.parent)
                assert env["PIPX_BIN_DIR"] == str(exposed.parent)
                assert env["PIPX_DEFAULT_PYTHON"] == "/opt/python/bin/python"
                assert env["PIPX_DEFAULT_BACKEND"] == "uv"
            return subprocess.CompletedProcess(argv, 0)

        monkeypatch.setattr(subprocess, "run", run)
        if case in {"uv-editable", "pipx"}:
            assert main(["install", "embed", "--dry-run"]) == 0
            assert commands == [] and shlex.join(expected) in capsys.readouterr().out
            assert main(["install", "embed"]) == 0 and commands == [expected]
        else:
            assert main(["install", "embed"]) == 1 and commands == []
            err = capsys.readouterr().err
            reason = {"pipx-injected": "injected packages", "pipx-git": "registry requirement",
                      "pipx-options": "custom venv or pip arguments"}[case]
            assert reason in err and "pipx_metadata.json" in err

    @pytest.mark.parametrize(("case", "code"), [
        ("already", 0), ("unknown", 1), ("editable-no-root", 1),
        ("nonzero", 7), ("missing-uv", 1), ("pipx", 1),
        ("uv-with", 1), ("uv-source", 1), ("uv-options", 1), ("uv-no-receipt", 1),
        ("verified", 0), ("unverified", 0), ("dry-run", 0), ("editable", 0), ("preserve", 0),
    ])
    def test_install_extras(self, monkeypatch, capsys, tmp_path, case, code):
        real_find_spec = importlib.util.find_spec
        available = {"fastembed"} if case in {"already", "preserve"} else set()
        extra = "serve" if case == "preserve" else "embed"
        monkeypatch.setattr(
            importlib.util, "find_spec",
            lambda name, *a, **kw: (
                ModuleSpec(name, loader=None, is_package=True) if name in available else None
            ) if name in {"fastembed", "litestar", "mcp"} else real_find_spec(name, *a, **kw),
        )
        tool = "pipx/venvs/siftd" if case == "pipx" else "uv/tools/siftd"
        prefix = tmp_path if case in {"unknown", "editable-no-root", "dry-run", "editable"} else tmp_path / tool
        monkeypatch.setattr("sys.prefix", str(prefix))
        monkeypatch.setattr("sys.base_prefix", str(prefix))
        if tool == "uv/tools/siftd" and prefix != tmp_path and case != "uv-no-receipt":
            prefix.mkdir(parents=True)
            req = '{ name = "siftd", specifier = "==1.0", extras = ["mcp"] }'
            if case == "uv-with":
                req += ', { name = "another-tool" }'
            if case == "uv-source":
                req = '{ name = "siftd", git = "https://example.invalid/siftd" }'
            receipt = (
                f'[tool]\nrequirements = [{req}]\n'
                f'entrypoints = [{{ name = "siftd", install-path = "{tmp_path}/bin/siftd" }}]\n'
            )
            (prefix / "uv-receipt.toml").write_text(receipt + ("[tool.options]\n" if case == "uv-options" else ""))
        source = tmp_path / "my source#1"
        source.mkdir()
        metadata = tmp_path / "siftd-1.0.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text("Name: siftd\nVersion: 1.0\n")
        if case in {"editable-no-root", "dry-run", "editable"}:
            (metadata / "direct_url.json").write_text(json.dumps({
                "url": "https://example.invalid/siftd" if case == "editable-no-root" else source.as_uri(),
                "dir_info": {"editable": True},
            }))
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.setattr("shutil.which", lambda name: "/bin/uv" if name == "uv" else None)
        commands = []

        def run(argv, *, cwd=None, **kwargs):
            commands.append((argv, cwd))
            if argv[:2] == ["uv", "tool"]:
                assert kwargs["env"]["UV_TOOL_DIR"] == str(prefix.parent)
                assert kwargs["env"]["UV_TOOL_BIN_DIR"] == str(tmp_path / "bin")
            if case.startswith("missing-"):
                raise FileNotFoundError(argv[0])
            if case in {"editable", "verified"}:
                available.add("fastembed")
            if case == "preserve":
                available.add("litestar")
            return subprocess.CompletedProcess(argv, 7 if case == "nonzero" else 0)

        monkeypatch.setattr(subprocess, "run", run)
        assert main(["install", extra, *(["--dry-run"] if case == "dry-run" else [])]) == code
        out, err = capsys.readouterr()
        editable_cmd = ["uv", "pip", "install", "--python", sys.executable, "-e", ".[embed]"]
        if case.startswith("uv-"):
            assert commands == [] and "uv-receipt.toml" in err
        elif case in {"already", "unknown", "editable-no-root", "dry-run", "pipx"}:
            assert commands == []
        elif case == "editable":
            assert commands == [(editable_cmd, source)]
        else:
            spec = "siftd[embed,mcp,serve]==1.0" if case == "preserve" else "siftd[embed,mcp]==1.0"
            assert commands == [(["uv", "tool", "install", spec], None)]
        if code:
            assert err and "siftd search" not in out
        elif case == "dry-run":
            assert shlex.join(editable_cmd) in out and str(source) in out
            assert err == ""
        elif case == "unverified":
            assert "dependencies not detected" in err and "siftd search" not in out
        elif case == "preserve":
            assert "siftd serve" in out and err == ""
        else:
            assert "siftd embed" in out and "siftd search" in out
            assert ("already installed" if case == "already" else "installed successfully") in out
            assert err == ""

    @pytest.mark.parametrize(("requested", "installed", "options", "mode"), [
        ("embed", set(), [], "install"),
        ("serve", {"embed"}, ["--with-embed"], "install"),
        ("mcp", {"embed", "serve"}, ["--with-embed", "--with-serve"], "preview"),
        ("serve", {"serve"}, [], "install"),
        ("serve", {"serve"}, ["--with-serve"], "noop"),
        ("embed", set(), [], "manager-error"),
        ("embed", set(), [], "unrecorded"),
    ])
    def test_brew_extra(self, tmp_path, monkeypatch, capsys, requested, installed, options, mode):
        keg = tmp_path / "Cellar" / "siftd" / "1.0"
        (keg / "libexec").mkdir(parents=True)
        opt = tmp_path / "opt" / "siftd"
        opt.parent.mkdir()
        opt.symlink_to(keg)
        receipt = keg / "INSTALL_RECEIPT.json"
        receipt.write_text(json.dumps({"used_options": options}))
        monkeypatch.setattr("sys.prefix", str(opt / "libexec"))
        monkeypatch.setattr("siftd.cli.install._installed_extras", lambda: installed)
        wanted = sorted(f"--with-{name}" for name in installed | {requested})
        expected = [str(tmp_path / "bin" / "brew"), "reinstall", "siftd", *wanted]
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            if mode == "install":
                receipt.write_text(json.dumps({"used_options": wanted}))
            return subprocess.CompletedProcess(cmd, 7 if mode == "manager-error" else 0)

        monkeypatch.setattr(subprocess, "run", run)
        rc = main(["install", requested, *(["--dry-run"] if mode == "preview" else [])])
        assert calls == ([] if mode in {"preview", "noop"} else [expected])
        assert rc == {"manager-error": 7, "unrecorded": 1}.get(mode, 0)
        if mode == "preview":
            assert shlex.join(expected) in capsys.readouterr().out

    @pytest.mark.parametrize("argv", [["install", "embed"], ["upgrade"]])
    def test_brew_refuses_nested_environment(self, tmp_path, monkeypatch, capsys, argv):
        keg = tmp_path / "Cellar/siftd/1.0"
        prefix = keg / "nested-venv"
        prefix.mkdir(parents=True)
        (keg / "INSTALL_RECEIPT.json").write_text('{"used_options":[]}')
        monkeypatch.setattr(sys, "prefix", str(prefix))
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("would modify unrelated install"))
        assert main(argv) == 1
        assert "not a formula-owned libexec" in capsys.readouterr().err

    def test_cmd_install_help_and_unknown(self, capsys):
        rc = cmd_install(SimpleNamespace(extra=None))
        assert rc == 0
        assert "Available components" in capsys.readouterr().out

        rc = cmd_install(SimpleNamespace(extra="nope"))
        assert rc == 1

    def test_find_plugin_source_editable_fallback(self, monkeypatch, tmp_path):
        fake_repo = tmp_path / "my repo%20"
        (fake_repo / "plugin").mkdir(parents=True)

        class _Dist:
            def read_text(self, name):
                return json.dumps({"url": fake_repo.as_uri(), "dir_info": {"editable": True}})

        monkeypatch.setattr("siftd.cli.install.detect_install_method", lambda: "editable")
        monkeypatch.setattr("siftd.cli.install.distribution", lambda name: _Dist())
        monkeypatch.setattr("siftd.cli.install.importlib.resources.as_file", lambda ref: __import__("contextlib").nullcontext(tmp_path / "missing"))
        assert _find_plugin_source() == fake_repo / "plugin"


class TestInstallRemainingBranches:
    def test_detect_install_method_pip_paths(self, monkeypatch):
        monkeypatch.setattr("siftd.cli.install._editable_source_url", lambda: None)
        monkeypatch.setattr("siftd.cli.install.sys.prefix", "/venv")
        monkeypatch.setattr("siftd.cli.install.sys.base_prefix", "/base")
        assert detect_install_method() == "pip_venv"

        monkeypatch.setattr("siftd.cli.install.sys.base_prefix", "/venv")

        class _F:
            def locate(self):
                return "/users/me/.local/lib/python/site-packages/siftd/__init__.py"

        class _Dist:
            files = [_F()]

        monkeypatch.setattr("siftd.cli.install.distribution", lambda name: _Dist())
        import site

        monkeypatch.setattr(site, "getusersitepackages", lambda: "/users/me/.local/lib/python/site-packages")
        assert detect_install_method() == "pip_user"

    def test_embed_serve_import_checks(self, monkeypatch):
        """embed_installed/serve_installed return True when deps are findable."""
        import importlib.util
        _real = importlib.util.find_spec
        def _mock(name, *a, **kw):
            if name in ("fastembed", "litestar"):
                return True  # truthy = found
            return _real(name, *a, **kw)
        monkeypatch.setattr(importlib.util, "find_spec", _mock)
        from siftd.cli.install import _serve_installed, embed_installed

        assert embed_installed()
        assert _serve_installed()

    def test_install_skill_and_plugin_error_branches(self, tmp_path, monkeypatch):
        # _install_skill: missing bundled files
        monkeypatch.setattr("siftd.cli.install._find_plugin_source", lambda: None)
        assert _install_skill(_make_skill_args()) == 1

        bad = tmp_path / "plugin"
        bad.mkdir()
        monkeypatch.setattr("siftd.cli.install._find_plugin_source", lambda: bad)
        assert _install_skill(_make_skill_args()) == 1

        # _install_plugin: missing source
        monkeypatch.setattr("siftd.cli.install._find_plugin_source", lambda: None)
        assert _install_plugin(_make_args()) == 1

    def test_install_skill_scope_resolution_and_warns(self, tmp_path, monkeypatch):
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)
        monkeypatch.chdir(tmp_path)

        # build custom harness map to hit ~, /abs, relative and single-scope branches
        monkeypatch.setitem(
            __import__("sys").modules,
            "siftd.skill_gen",
            SimpleNamespace(
                HARNESS_INFO={
                    "one": {"display_name": "One", "scope_dirs": {"user": "~"}, "format": "instructions", "filename": "x.md"},
                    "abs": {"display_name": "Abs", "scope_dirs": {"user": str(tmp_path / "abs")}, "format": "instructions", "filename": "a.md"},
                    "rel": {"display_name": "Rel", "scope_dirs": {"user": "rel-dir"}, "format": "instructions", "filename": "r.md"},
                },
                render_instructions=lambda ref: "content",
            ),
        )

        source = tmp_path / "srcp"
        (source / "skills" / "siftd" / "reference").mkdir(parents=True)
        (source / "skills" / "siftd" / "SKILL.md").write_text("x")
        monkeypatch.setattr("siftd.cli.install._find_plugin_source", lambda: source)

        assert _install_skill(_make_skill_args(harness="one", scope="project")) == 0
        assert (fake_home / "x.md").exists()
        assert _install_skill(_make_skill_args(harness="abs")) == 0
        assert (tmp_path / "abs" / "a.md").exists()
        assert _install_skill(_make_skill_args(harness="rel")) == 0
        assert (tmp_path / "rel-dir" / "r.md").exists()

    def test_cmd_install_dispatch(self, monkeypatch):
        monkeypatch.setattr("siftd.cli.install._install_embed", lambda args: 11)
        monkeypatch.setattr("siftd.cli.install._install_serve", lambda args: 12)
        monkeypatch.setattr("siftd.cli.install._install_skill", lambda args: 13)
        monkeypatch.setattr("siftd.cli.install._install_plugin", lambda args: 14)
        assert cmd_install(SimpleNamespace(extra="embed")) == 11
        assert cmd_install(SimpleNamespace(extra="serve")) == 12
        assert cmd_install(SimpleNamespace(extra="skill")) == 13
        assert cmd_install(SimpleNamespace(extra="plugin")) == 14

    def test_remaining_error_and_edge_branches(self, tmp_path, monkeypatch, capsys):
        # detect_install_method unknown via distribution failure
        monkeypatch.setattr("siftd.cli.install._editable_source_url", lambda: None)
        monkeypatch.setattr("siftd.cli.install.sys.prefix", "/same")
        monkeypatch.setattr("siftd.cli.install.sys.base_prefix", "/same")
        monkeypatch.setattr("siftd.cli.install.distribution", lambda name: (_ for _ in ()).throw(RuntimeError("x")))
        assert detect_install_method() == "unknown"

        # find_spec paths — simulate missing deps
        import importlib.util
        _real_find_spec = importlib.util.find_spec
        _blocked = {"fastembed", "litestar"}
        def _mock_find_spec(name, *a, **kw):
            if name in _blocked:
                return None
            return _real_find_spec(name, *a, **kw)
        monkeypatch.setattr(importlib.util, "find_spec", _mock_find_spec)

        from siftd.cli.install import _serve_installed, embed_installed
        assert not embed_installed()
        assert not _serve_installed()

        # _find_plugin_source direct success + exception fallback
        plugin_dir = tmp_path / "pkg" / "plugin"
        plugin_dir.mkdir(parents=True)
        monkeypatch.setattr("siftd.cli.install.importlib.resources.as_file", lambda ref: __import__("contextlib").nullcontext(plugin_dir))
        assert _find_plugin_source() == plugin_dir

        monkeypatch.setattr("siftd.cli.install.importlib.resources.as_file", lambda ref: __import__("contextlib").nullcontext(tmp_path / "missing"))
        monkeypatch.setattr("siftd.cli.install.detect_install_method", lambda: "editable")
        monkeypatch.setattr("siftd.cli.install.distribution", lambda name: (_ for _ in ()).throw(RuntimeError("bad")))
        assert _find_plugin_source() is None

        # _install_skill invalid scope + symlink/exists cleanup + missing SKILL warning + dry-run instructions
        source = tmp_path / "src"
        (source / "skills" / "siftd" / "reference").mkdir(parents=True)
        (source / "skills" / "siftd" / "SKILL.md").write_text("ok")
        monkeypatch.setattr("siftd.cli.install._find_plugin_source", lambda: source)
        monkeypatch.setitem(
            __import__("sys").modules,
            "siftd.skill_gen",
            SimpleNamespace(
                HARNESS_INFO={
                    "skill": {"display_name": "Skill", "scope_dirs": {"user": str(tmp_path / "skill"), "project": str(tmp_path / "skillp")}, "format": "skill"},
                    "inst": {"display_name": "Inst", "scope_dirs": {"user": str(tmp_path / "inst")}, "format": "instructions", "filename": "i.md"},
                },
                render_instructions=lambda ref: "x",
            ),
        )
        assert _install_skill(_make_skill_args(harness="skill", scope="nope")) == 1

        skill_target = tmp_path / "skill"
        skill_target.parent.mkdir(parents=True, exist_ok=True)
        skill_target.symlink_to(tmp_path / "other")
        assert _install_skill(_make_skill_args(harness="skill")) == 0

        real_copytree = __import__("shutil").copytree
        monkeypatch.setattr("siftd.cli.install.shutil.copytree", lambda src, dst: Path(dst).mkdir(parents=True, exist_ok=True))
        assert _install_skill(_make_skill_args(harness="skill")) == 1
        monkeypatch.setattr("siftd.cli.install.shutil.copytree", real_copytree)

        assert _install_skill(_make_skill_args(harness="inst", dry_run=True)) == 0

        # _install_plugin manifest missing + stale skill symlink cleanup
        plugin_src = tmp_path / "plugin_src"
        plugin_src.mkdir()
        monkeypatch.setattr("siftd.cli.install._find_plugin_source", lambda: plugin_src)
        assert _install_plugin(_make_args(scope="project")) == 1

        (plugin_src / ".claude-plugin").mkdir(parents=True)
        (plugin_src / ".claude-plugin" / "plugin.json").write_text("{}")
        monkeypatch.chdir(tmp_path)
        stale = tmp_path / ".claude" / "skills" / "siftd"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.symlink_to(tmp_path / "z")
        assert _install_plugin(_make_args(scope="project")) == 0
        out = capsys.readouterr().out
        assert "Removed standalone skill symlink" in out
