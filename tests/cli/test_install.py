"""Tests for 'siftd install plugin' and 'siftd install skill' commands."""

import importlib.util
import json
import os
import stat
import subprocess
from argparse import Namespace
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import SimpleNamespace

import pytest

from siftd.cli import main
from siftd.cli.install import (
    _editable_source_url,
    _find_plugin_source,
    _install_commands,
    _install_plugin,
    _install_skill,
    cmd_install,
    detect_install_method,
    install_hint,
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

    def test_install_hint_and_commands(self, monkeypatch):
        monkeypatch.setattr("siftd.cli.install.detect_install_method", lambda: "editable")
        monkeypatch.setattr("siftd.cli.install._pip_cmd", lambda: "pip")
        assert "pip install -e" in install_hint("embed-local")

        monkeypatch.setattr("siftd.cli.install.detect_install_method", lambda: "uv_tool_editable")
        monkeypatch.setattr("siftd.cli.install._editable_source_url", lambda: "file:///tmp/src")
        assert "uv tool install -e '/tmp/src[embed-local]'" in install_hint("embed-local")

        cmds = _install_commands("serve", source_path="/tmp/src")
        assert "uv_tool_editable" in cmds
        assert cmds["pip_user"][0] in {"uv", "pip"}

    @pytest.mark.parametrize(("case", "code"), [
        ("already", 0), ("unknown", 1), ("editable-no-root", 1),
        ("nonzero", 7), ("missing-uv", 1), ("missing-pipx", 1),
        ("verified", 0), ("unverified", 0), ("dry-run", 0), ("editable", 0), ("preserve", 0),
    ])
    def test_install_extras(self, monkeypatch, capsys, tmp_path, case, code):
        real_find_spec = importlib.util.find_spec
        available = {"fastembed"} if case in {"already", "preserve"} else set()
        extra = "serve" if case == "preserve" else "embed-local"
        monkeypatch.setattr(
            importlib.util, "find_spec",
            lambda name, *a, **kw: (
                ModuleSpec(name, loader=None, is_package=True) if name in available else None
            ) if name in {"fastembed", "litestar", "mcp"} else real_find_spec(name, *a, **kw),
        )
        monkeypatch.setattr("siftd.cli.install._warm_local_model", lambda: None)
        tool = "pipx/venvs/siftd" if case == "missing-pipx" else "uv/tools/siftd"
        prefix = tmp_path if case in {"unknown", "editable-no-root", "dry-run", "editable"} else tmp_path / tool
        monkeypatch.setattr("sys.prefix", str(prefix))
        monkeypatch.setattr("sys.base_prefix", str(prefix))
        metadata = tmp_path / "siftd-1.0.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text("Name: siftd\nVersion: 1.0\n")
        if case in {"editable-no-root", "dry-run", "editable"}:
            (metadata / "direct_url.json").write_text(json.dumps({
                "url": "https://example.invalid/siftd" if case == "editable-no-root" else tmp_path.as_uri(),
                "dir_info": {"editable": True},
            }))
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.setattr("shutil.which", lambda name: "/bin/uv" if name == "uv" else None)
        commands = []

        def run(argv, *, cwd=None, **kwargs):
            commands.append((argv, cwd))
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
        if case in {"already", "unknown", "editable-no-root", "dry-run"}:
            assert commands == []
        elif case == "missing-pipx":
            assert commands == [(["pipx", "install", "siftd[embed-local]", "--force"], None)]
        elif case == "editable":
            assert commands == [(["uv", "pip", "install", "-e", ".[embed-local]"], str(tmp_path))]
            assert str(tmp_path) in out
        else:
            spec = "siftd[embed-local,serve]" if case == "preserve" else "siftd[embed-local]"
            assert commands == [(["uv", "tool", "install", spec, "--force"], None)]
        if code:
            assert err and "siftd search" not in out
        elif case == "dry-run":
            assert "uv pip install -e '.[embed-local]'" in out and str(tmp_path) in out
            assert err == ""
        elif case == "unverified":
            assert "dependencies not detected" in err and "siftd search" not in out
        elif case == "preserve":
            assert "siftd serve" in out and err == ""
        else:
            assert "siftd config set embed.backend fastembed" in out and "siftd embed" in out and "siftd search" in out
            assert ("already installed" if case == "already" else "installed successfully") in out
            assert err == ""

    def test_cmd_install_help_and_unknown(self, capsys):
        rc = cmd_install(SimpleNamespace(extra=None))
        assert rc == 0
        assert "Available components" in capsys.readouterr().out

        rc = cmd_install(SimpleNamespace(extra="nope"))
        assert rc == 1

    def test_find_plugin_source_editable_fallback(self, monkeypatch, tmp_path):
        fake_repo = tmp_path / "repo"
        (fake_repo / "plugin").mkdir(parents=True)

        class _Dist:
            def read_text(self, name):
                return '{"url":"file://' + str(fake_repo) + '"}'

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

    def test_cmd_install_dispatch(self, monkeypatch, capsys):
        monkeypatch.setattr("siftd.cli.install._install_embed", lambda args: 11)
        monkeypatch.setattr("siftd.cli.install._install_serve", lambda args: 12)
        monkeypatch.setattr("siftd.cli.install._install_skill", lambda args: 13)
        monkeypatch.setattr("siftd.cli.install._install_plugin", lambda args: 14)
        assert cmd_install(SimpleNamespace(extra="embed-local")) == 11
        assert cmd_install(SimpleNamespace(extra="embed")) == 11
        err = capsys.readouterr().err
        assert "deprecated" in err.lower() or "removed in 1.0.0" in err
        assert cmd_install(SimpleNamespace(extra="serve")) == 12
        assert cmd_install(SimpleNamespace(extra="skill")) == 13
        assert cmd_install(SimpleNamespace(extra="plugin")) == 14

    def test_install_embed_deprecated_alias_installs_embed_local(self, monkeypatch, capsys, tmp_path):
        real_find_spec = importlib.util.find_spec
        available = set()
        monkeypatch.setattr(
            importlib.util, "find_spec",
            lambda name, *a, **kw: (
                ModuleSpec(name, loader=None, is_package=True) if name in available else None
            ) if name in {"fastembed", "litestar", "mcp"} else real_find_spec(name, *a, **kw),
        )
        monkeypatch.setattr("siftd.cli.install._warm_local_model", lambda: None)
        tool = "uv/tools/siftd"
        prefix = tmp_path / tool
        monkeypatch.setattr("sys.prefix", str(prefix))
        monkeypatch.setattr("sys.base_prefix", str(prefix))
        metadata = tmp_path / "siftd-1.0.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text("Name: siftd\nVersion: 1.0\n")
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.setattr("shutil.which", lambda name: "/bin/uv" if name == "uv" else None)
        commands = []

        def run(argv, *, cwd=None, **kwargs):
            commands.append((argv, cwd))
            available.add("fastembed")
            return subprocess.CompletedProcess(argv, 0)

        monkeypatch.setattr(subprocess, "run", run)
        assert main(["install", "embed"]) == 0
        assert commands == [(["uv", "tool", "install", "siftd[embed-local]", "--force"], None)]
        err = capsys.readouterr().err
        assert "Extra 'embed' is deprecated and will be removed in 1.0.0." in err
        assert "siftd install embed-local" in err

    @pytest.mark.parametrize("case", ["already", "verified", "dry-run-not-installed", "dry-run-already-installed", "nonzero", "unverified"])
    def test_install_embed_local_warms_model_unless_dry_run_or_failed(self, monkeypatch, tmp_path, case):
        real_find_spec = importlib.util.find_spec
        already_installed = case in {"already", "dry-run-already-installed"}
        available = {"fastembed"} if already_installed else set()
        monkeypatch.setattr(
            importlib.util, "find_spec",
            lambda name, *a, **kw: (
                ModuleSpec(name, loader=None, is_package=True) if name in available else None
            ) if name == "fastembed" else real_find_spec(name, *a, **kw),
        )
        tool = "uv/tools/siftd"
        prefix = tmp_path / tool
        monkeypatch.setattr("sys.prefix", str(prefix))
        monkeypatch.setattr("sys.base_prefix", str(prefix))
        metadata = tmp_path / "siftd-1.0.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text("Name: siftd\nVersion: 1.0\n")
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.setattr("shutil.which", lambda name: "/bin/uv" if name == "uv" else None)

        def run(argv, *, cwd=None, **kwargs):
            if case == "verified":
                available.add("fastembed")
            rc = 7 if case == "nonzero" else 0
            return subprocess.CompletedProcess(argv, rc)

        monkeypatch.setattr(subprocess, "run", run)

        warm_calls = []
        monkeypatch.setattr("siftd.cli.install._warm_local_model", lambda: warm_calls.append(1))

        dry_run = case.startswith("dry-run")
        main(["install", "embed-local", *(["--dry-run"] if dry_run else [])])

        if case in {"already", "verified"}:
            assert len(warm_calls) == 1
        else:
            assert len(warm_calls) == 0

    def test_warm_local_model_failure_warns_gracefully(self, monkeypatch, capsys, tmp_path):
        from siftd.cli.install import _warm_local_model
        monkeypatch.delenv("SIFTD_SKIP_MODEL_WARM", raising=False)
        monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "fastembed"))
        monkeypatch.setitem(
            __import__("sys").modules,
            "fastembed",
            SimpleNamespace(TextEmbedding=lambda **kw: (_ for _ in ()).throw(OSError("HF blocked")))
        )
        _warm_local_model()
        err = capsys.readouterr().err
        assert "Could not pre-download local embedding model" in err
        assert "HF_ENDPOINT" in err
        assert "embed.model_path" in err

        monkeypatch.setenv("SIFTD_SKIP_MODEL_WARM", "1")
        monkeypatch.delitem(__import__("sys").modules, "fastembed", raising=False)
        _warm_local_model()
        assert "fastembed" not in __import__("sys").modules
        assert capsys.readouterr().err == ""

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
