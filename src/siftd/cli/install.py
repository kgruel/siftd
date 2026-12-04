"""CLI handler for 'siftd install' — install optional extras and bundled components."""

import argparse
import importlib.resources
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

from siftd.output import status


def _editable_source_url() -> str | None:
    """Return the file:// URL from direct_url.json if this is an editable install."""
    try:
        dist = distribution("siftd")
        direct_url_text = dist.read_text("direct_url.json")
        if direct_url_text:
            data = json.loads(direct_url_text)
            if data.get("dir_info", {}).get("editable"):
                return data.get("url", "")
    except (FileNotFoundError, PackageNotFoundError, TypeError, json.JSONDecodeError):
        pass
    return None


def _editable_source_path() -> Path | None:
    from urllib.request import url2pathname

    url = urlsplit(_editable_source_url() or "")
    if url.scheme != "file" or url.netloc.lower() not in {"", "localhost"}:
        return None
    path = Path(url2pathname(url.path))
    return path if path.is_absolute() else None


def detect_install_method() -> str:
    """Detect how siftd was installed.

    Returns one of: 'uv_tool', 'uv_tool_editable', 'pipx', 'pip_venv',
    'pip_user', 'editable', 'brew', 'unknown'
    """
    # Check tool-managed venvs first — these need their own install flow
    # even when the install is editable (e.g. `uv tool install -e .`)
    venv_path = sys.prefix
    prefix = Path(venv_path)
    if (prefix / "uv-receipt.toml").is_file():
        return "uv_tool_editable" if _editable_source_url() else "uv_tool"
    if (prefix / "pipx_metadata.json").is_file():
        return "pipx"
    if "/uv/tools/" in venv_path or "\\uv\\tools\\" in venv_path:
        if _editable_source_url():
            return "uv_tool_editable"
        return "uv_tool"
    if "/pipx/venvs/" in venv_path or "\\pipx\\venvs\\" in venv_path:
        return "pipx"
    if "/Cellar/siftd/" in f"{prefix.resolve()}/":
        return "brew"

    # Check editable via PEP 610 direct_url.json
    if _editable_source_url():
        return "editable"

    # Regular venv vs user install
    if sys.prefix != sys.base_prefix:
        return "pip_venv"

    # Check if in user site-packages
    import site

    try:
        dist = distribution("siftd")
        files = dist.files
        if files:
            location = str(Path(files[0].locate()).parent)
            user_site = site.getusersitepackages()
            if user_site and location.startswith(user_site):
                return "pip_user"
    except Exception:
        pass

    return "unknown"


def embed_installed() -> bool:
    """Check if embed dependencies are already installed."""
    from importlib.util import find_spec

    return find_spec("fastembed") is not None


def _pip_install(method: str, *args: str) -> list[str]:
    if method == "pip_user":
        return [sys.executable, "-m", "pip", "install", "--user", *args]
    if shutil.which("uv"):
        return ["uv", "pip", "install", "--python", sys.executable, *args]
    return [sys.executable, "-m", "pip", "install", *args]


# Human-readable labels
METHOD_LABELS: dict[str, str] = {
    "uv_tool": "uv tool",
    "uv_tool_editable": "uv tool (editable)",
    "pipx": "pipx",
    "brew": "Homebrew",
    "pip_venv": "pip (venv)",
    "pip_user": "pip (user)",
    "editable": "editable install",
}


def _uv_tool_env(prefix: Path, tool: dict) -> dict[str, str]:
    if prefix.name != "siftd":
        raise ValueError("unexpected uv tool directory name")
    (entry,) = tool["entrypoints"]
    bin_path = Path(entry["install-path"])
    if not bin_path.is_absolute() or bin_path.name not in {"siftd", "siftd.exe"}:
        raise ValueError("custom entry point")
    return {"UV_TOOL_DIR": str(prefix.parent), "UV_TOOL_BIN_DIR": str(bin_path.parent)}


def _pipx_tool_env(prefix: Path) -> dict[str, str]:
    if prefix.name != "siftd" or prefix.parent.name != "venvs":
        raise ValueError("unexpected pipx environment path")
    # Unlike uv, pipx records executables inside the venv, not their exposed paths.
    exposed = Path(shutil.which("siftd") or "")
    if not exposed.is_absolute() or exposed.is_relative_to(prefix) or not exposed.resolve().is_relative_to(prefix):
        raise ValueError("cannot identify the exposed pipx executable")
    return {"PIPX_HOME": str(prefix.parent.parent), "PIPX_BIN_DIR": str(exposed.parent)}


def _uv_extra_install(prefix: Path, extras: set[str], *, editable: bool) -> tuple[list[str], dict[str, str]]:
    with (prefix / "uv-receipt.toml").open("rb") as f:
        tool = tomllib.load(f)["tool"]
    if set(tool) - {"requirements", "entrypoints"}:
        raise ValueError("custom tool configuration")
    requirements = tool["requirements"]
    if len(requirements) != 1:
        raise ValueError("expected a single tool requirement; cannot replay additional requirements")
    req = requirements[0]
    source_key = "editable" if editable else "specifier"
    if req["name"] != "siftd" or set(req) - {"name", "extras", source_key}:
        raise ValueError("not a simple registry requirement")
    requested = req.get("extras", [])
    specifier = req.get("specifier", "")
    if not isinstance(requested, list) or not isinstance(specifier, str):
        raise ValueError("invalid requirement")
    extra_spec = ",".join(sorted(extras.union(requested)))
    if editable:
        source = Path(req["editable"])
        if not source.is_absolute() or source != _editable_source_path():
            raise ValueError("editable source does not match the receipt")
        args = ["-e", f"{source}[{extra_spec}]"]
    else:
        args = [f"siftd[{extra_spec}]{specifier}"]
    return ["uv", "tool", "install", *args], _uv_tool_env(prefix, tool)


def _pipx_replay_settings(prefix: Path) -> tuple[set[str], str, dict[str, str]]:
    data = json.loads((prefix / "pipx_metadata.json").read_text())
    main = data["main_package"]
    if data["pipx_metadata_version"] not in {f"0.{v}" for v in range(4, 13)}:
        raise ValueError("unsupported pipx receipt version")
    if data["injected_packages"]:
        raise ValueError("reinstall would discard injected packages")
    if data.get("pinned") or main.get("pinned") or main.get("lock_file") or main.get("cooldown_days") is not None:
        raise ValueError("cannot replay pipx pin, lock, or cooldown settings")
    if data["venv_args"] or main["pip_args"] not in ([], ["--force-reinstall"]):
        raise ValueError("cannot replay custom venv or pip arguments")
    if (main["package"] != "siftd" or main.get("suffix") or data.get("environment") not in {None, "siftd"}
            or data.get("backend", "pip") not in {"pip", "uv"}):
        raise ValueError("unsupported pipx environment or backend")
    if (not data.get("exposure_enabled", True) or not main["include_apps"] or main["include_dependencies"]
            or main.get("expected_apps") or main.get("include_resources_from") or main.get("include_apps_from")):
        raise ValueError("cannot replay custom app or resource exposure")
    match = re.fullmatch(
        r"siftd(?:\[([\w.-]+(?:,[\w.-]+)*)\])?(==[\w.+!-]+)?", main["package_or_url"],
    )
    if match is None:
        raise ValueError("not a simple registry requirement")
    requested, pin = match.groups()
    env = _pipx_tool_env(prefix)
    if "backend" in data:
        env["PIPX_DEFAULT_BACKEND"] = data["backend"]
    interpreter = data["source_interpreter"]
    if isinstance(interpreter, dict):
        interpreter = interpreter["__Path__"]
    if not Path(interpreter).is_absolute():
        raise ValueError("cannot identify original interpreter")
    env["PIPX_DEFAULT_PYTHON"] = interpreter
    return set(requested.split(",")) if requested else set(), pin or "", env


def _pipx_extra_install(prefix: Path, extras: set[str]) -> tuple[list[str], dict[str, str]]:
    recorded, pin, env = _pipx_replay_settings(prefix)
    pkg = f"siftd[{','.join(sorted(recorded | extras))}]{pin}"
    return ["pipx", "install", pkg, "--force"], env


def _brew_used_options(keg: Path) -> set[str]:
    receipt = json.loads((keg / "INSTALL_RECEIPT.json").read_text())
    options = receipt["used_options"]
    if not isinstance(options, list) or not all(isinstance(option, str) for option in options):
        raise ValueError("invalid used_options in Homebrew receipt")
    return set(options)


def _brew_command(installed: set[str], extra: str | None = None) -> list[str] | None:
    prefix = Path(sys.prefix).resolve()
    if not prefix.match("Cellar/siftd/*/libexec"):
        raise ValueError(f"not a formula-owned libexec: {prefix}")
    keg = prefix.parent
    options = _brew_used_options(keg)
    wanted = installed | ({extra} if extra else set())
    flags = sorted(f"--with-{name}" for name in wanted)
    brew = str(keg.parents[2] / "bin" / "brew")
    if set(flags) - options or (extra and extra not in installed):
        # Brew carries other recorded options itself.
        return [brew, "reinstall", "siftd", *flags]
    return None if extra else [brew, "upgrade", "siftd"]


class InstallOutcome(NamedTuple):
    subject: str
    lead: str
    steps: list[str]


def _outcome(outcome: InstallOutcome) -> None:
    from siftd.output.listing import print_lines

    status.confirm(outcome.subject)
    print()
    print(outcome.lead)
    print_lines(outcome.steps)


def _run_extra_install(
    args,
    extra: str,
    *,
    is_installed,
    already: InstallOutcome,
    success: InstallOutcome,
) -> int:
    method = detect_install_method()
    if method != "brew" and is_installed():
        _outcome(already)
        return 0

    method_label = METHOD_LABELS.get(method, method)

    if method == "unknown":
        status.error(
            "Could not detect installation method.",
            hint="Add the extra with the package manager you originally used.",
        )
        return 1

    cwd = None
    env = {}
    installed = _installed_extras()
    extras = installed | {extra}
    extra_spec = ",".join(sorted(extras))
    if method == "brew":
        try:
            cmd = _brew_command(installed, extra)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            status.error(f"Cannot safely modify the Homebrew installation: {exc}")
            return 1
        if cmd is None:
            _outcome(already)
            return 0
    elif method in {"uv_tool", "uv_tool_editable", "pipx"}:
        prefix = Path(sys.prefix)
        receipt = prefix / ("pipx_metadata.json" if method == "pipx" else "uv-receipt.toml")
        try:
            if method == "pipx":
                cmd, env = _pipx_extra_install(prefix, extras)
            else:
                cmd, env = _uv_extra_install(prefix, extras, editable=method == "uv_tool_editable")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            status.error(
                f"Cannot safely extend the {method_label} installation from its receipt: {exc}",
                hint=f"Review {receipt} and rerun the original install command with {extra} added, "
                     "keeping the source, pins, options and additional packages.",
            )
            return 1
    elif method == "editable":
        cwd = _editable_source_path()
        if cwd is None:
            status.error("Detected editable install but could not find project root.")
            return 1
        cmd = _pip_install(method, "-e", f".[{extra_spec}]")
    else:
        cmd = _pip_install(method, f"siftd[{extra_spec}]")
    cmd_str = " ".join([
        *(f"{k}={shlex.quote(v)}" for k, v in env.items()),
        shlex.join(cmd),
    ])

    from siftd.output.listing import print_definitions, print_heading

    if args.dry_run:
        print_heading("[Dry run] Install plan")
        rows = [("Detected", method_label), ("Would run", cmd_str)]
        if cwd:
            rows.append(("In directory", str(cwd)))
        print_definitions(rows)
        return 0

    rows = [("Detected", method_label), ("Running", cmd_str)]
    if cwd:
        rows.append(("In directory", str(cwd)))
    print_definitions(rows)
    print()

    try:
        result = subprocess.run(cmd, cwd=cwd, env=os.environ | env, check=False)
        if result.returncode != 0:
            status.error(
                f"Command failed with exit code {result.returncode}",
                hint=f"Run it manually: {cmd_str}",
            )
            return result.returncode
    except FileNotFoundError:
        pkg_manager = cmd[0]
        install_docs = {
            "uv": "https://docs.astral.sh/uv/getting-started/installation/",
            "pipx": "https://pipx.pypa.io/stable/installation/",
        }
        status.error(
            f"'{pkg_manager}' not found in PATH",
            hint=install_docs.get(pkg_manager),
        )
        return 1

    # Verify
    print()
    # Brew may have replaced the running keg. Check the linked receipt, not our sys.path.
    if method == "brew":
        linked = Path(cmd[0]).parents[1] / "opt" / "siftd"
        try:
            options = _brew_used_options(linked)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            status.error(f"Cannot verify Homebrew installation: {exc}")
            return 1
        if not all(f"--with-{name}" in options for name in extras):
            status.error("Homebrew did not record the requested feature options.")
            return 1
    if method == "brew" or is_installed():
        _outcome(success)
    else:
        status.warning(
            f"Installation completed but [{extra}] dependencies not detected.",
            hint="You may need to restart your shell or check for errors above.",
        )

    return 0


def _installed_extras() -> set[str]:
    """Return the set of optional extras currently installed."""
    extras: set[str] = set()
    if embed_installed():
        extras.add("embed")
    if _serve_installed():
        extras.add("serve")
    if mcp_installed():
        extras.add("mcp")
    return extras


def _install_embed(args) -> int:
    """Install embed optional dependencies."""
    return _run_extra_install(
        args,
        "embed",
        is_installed=embed_installed,
        already=InstallOutcome(
            "Embed dependencies already installed.",
            "Semantic search is ready:",
            ["siftd embed             # build embeddings index",
             'siftd search "query"    # search'],
        ),
        success=InstallOutcome(
            "Embed dependencies installed successfully.",
            "Next steps:",
            ["siftd embed             # build embeddings index",
             'siftd search "query"    # search'],
        ),
    )


def mcp_installed() -> bool:
    """Check whether the optional MCP SDK is installed."""
    from importlib.util import find_spec

    return find_spec("mcp") is not None


def _serve_installed() -> bool:
    """Check if serve dependencies are already installed."""
    from importlib.util import find_spec

    return find_spec("litestar") is not None


def _install_serve(args) -> int:
    """Install serve optional dependencies."""
    return _run_extra_install(
        args,
        "serve",
        is_installed=_serve_installed,
        already=InstallOutcome(
            "Serve dependencies already installed.",
            "Start the server:",
            ["siftd serve"],
        ),
        success=InstallOutcome(
            "Serve dependencies installed successfully.",
            "Start the server:",
            ["siftd serve"],
        ),
    )


def _find_plugin_source() -> Path | None:
    """Locate the bundled plugin directory.

    Checks importlib.resources first (wheel installs), then falls back
    to repo root for editable installs.
    """
    ref = importlib.resources.files("siftd").joinpath("plugin")
    # as_file works for both wheel (returns extracted path) and editable (returns fs path)
    with importlib.resources.as_file(ref) as path:
        if path.is_dir():
            return path

    # Editable install fallback: plugin/ lives at repo root, not src/siftd/plugin/
    repo_root = _editable_source_path()
    if repo_root is not None:
        candidate = repo_root / "plugin"
        if candidate.is_dir():
            return candidate

    return None


def _install_skill(args) -> int:
    """Install the /siftd skill for the specified harness.

    Supports multiple harnesses. Claude Code and Pi get the structured
    skill (SKILL.md + reference/). Other harnesses get a rendered
    plain-markdown instructions file.
    """
    from siftd.skill_gen import HARNESS_INFO, render_instructions

    source_path = _find_plugin_source()
    if source_path is None:
        status.error("Bundled plugin files not found in this installation.")
        return 1

    skill_source = source_path / "skills" / "siftd"
    if not skill_source.is_dir():
        status.error("Skill directory not found in bundled plugin.")
        return 1

    harness = getattr(args, "harness", None) or "claude_code"
    scope = getattr(args, "scope", "user")

    if harness not in HARNESS_INFO:
        status.error(f"Unknown harness: {harness}", hint=f"Available: {', '.join(HARNESS_INFO)}")
        return 1

    info = HARNESS_INFO[harness]
    scope_dirs = info.get("scope_dirs", {})

    # If harness has exactly one scope, use it regardless of what --scope says
    if len(scope_dirs) == 1:
        scope = next(iter(scope_dirs))

    if scope not in scope_dirs:
        available = ", ".join(scope_dirs)
        status.error(f"{info['display_name']} only supports scope: {available}")
        return 1

    raw_target = scope_dirs[scope]
    if raw_target.startswith("~/"):
        # Use Path.home() so monkeypatching works in tests
        base = Path.home() / raw_target[2:]
    elif raw_target == "~":
        base = Path.home()
    elif raw_target.startswith("/"):
        base = Path(raw_target)
    else:
        # Relative path — resolve against cwd
        base = Path.cwd() / raw_target

    fmt = info.get("format", "instructions")

    if fmt == "skill":
        # Structured: copy SKILL.md + reference/ directory
        target = base

        if args.dry_run:
            from siftd.output.listing import print_definitions, print_heading

            print_heading("[Dry run] Skill install plan")
            print_definitions([
                ("Harness", info["display_name"]),
                ("Source", str(skill_source)),
                ("Target", str(target)),
                ("Scope", scope),
            ])
            return 0

        if target.is_symlink():
            target.unlink()
        elif target.exists():
            shutil.rmtree(target)

        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(skill_source, target)

        if not (target / "SKILL.md").exists():
            status.warning("Skill copied but SKILL.md not found.")
            return 1

        # Check for Claude Code plugin overlap
        if harness == "claude_code":
            plugin_user = Path.home() / ".claude" / "plugins" / "siftd"
            plugin_project = Path.cwd() / ".claude" / "plugins" / "siftd"
            if plugin_user.exists() or plugin_project.exists():
                status.info(
                    "the plugin is also installed and already includes this skill.",
                    hint="You may want to remove one to avoid duplicate /siftd skill entries.",
                )

        status.confirm(f"Installed skill to {target}")
        from siftd.output.listing import print_definitions

        print_definitions([("Harness", info["display_name"])])

    else:
        # Instructions: render plain markdown to a single file
        filename = info.get("filename", "siftd.md")
        target = base / filename

        reference_dir = skill_source / "reference"

        if args.dry_run:
            from siftd.output.listing import print_definitions, print_heading

            print_heading("[Dry run] Instructions install plan")
            print_definitions([
                ("Harness", info["display_name"]),
                ("Target", str(target)),
                ("Scope", scope),
            ])
            return 0

        content = render_instructions(reference_dir)

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

        status.confirm(f"Installed instructions to {target}")
        from siftd.output.listing import print_definitions

        print_definitions([("Harness", info["display_name"])])

    return 0


def _install_plugin(args) -> int:
    """Install the bundled Claude Code plugin (hooks + commands + skill)."""
    source_path = _find_plugin_source()
    if source_path is None:
        status.error("Bundled plugin files not found in this installation.")
        return 1

    # Determine target directory
    scope = getattr(args, "scope", "user")
    if scope == "project":
        target = Path.cwd() / ".claude" / "plugins" / "siftd"
    else:
        target = Path.home() / ".claude" / "plugins" / "siftd"

    if args.dry_run:
        from siftd.output.listing import print_definitions, print_heading

        print_heading("[Dry run] Plugin install plan")
        print_definitions([
            ("Source", str(source_path)),
            ("Target", str(target)),
            ("Scope", scope),
        ])
        return 0

    # Clean replace — remove stale files (symlinks from dev-mode --plugin-dir)
    if target.is_symlink():
        target.unlink()
    elif target.exists():
        shutil.rmtree(target)

    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source_path, target)

    # Verify manifest exists
    manifest = target / ".claude-plugin" / "plugin.json"
    if not manifest.exists():
        status.warning("Plugin copied but plugin.json not found at expected location.")
        return 1

    # Check if standalone skill is also installed and clean it up
    skill_user = Path.home() / ".claude" / "skills" / "siftd"
    skill_project = Path.cwd() / ".claude" / "skills" / "siftd"
    for stale_skill in (skill_user, skill_project):
        if stale_skill.is_symlink():
            stale_skill.unlink()
            status.confirm(f"Removed standalone skill symlink at {stale_skill} (plugin includes it)")
        elif stale_skill.exists():
            shutil.rmtree(stale_skill)
            status.confirm(f"Removed standalone skill at {stale_skill} (plugin includes it)")

    status.confirm(f"Installed plugin to {target}")
    from siftd.output.listing import print_definitions

    print_definitions([("Scope", scope)])
    return 0


def cmd_install(args) -> int:
    """Install optional dependencies or bundled components."""
    if not args.extra:
        from siftd.output.listing import print_definitions, print_heading
        from siftd.skill_gen import HARNESS_INFO

        print_heading("Available components")
        print_definitions([
            ("skill", "Teach your agent to use siftd (supports multiple harnesses)"),
            ("plugin", "Full Claude Code plugin: skill + hooks + commands"),
            ("embed", "Semantic search dependencies"),
            ("mcp", "Local agent search tools over stdio"),
            ("serve", "HTTP server dependencies"),
        ])
        print()
        print_heading("Supported harnesses")
        print_definitions([(key, info["display_name"]) for key, info in HARNESS_INFO.items()])
        print()
        print_heading("Usage")
        print_definitions([
            ("siftd install skill", "Claude Code (default)"),
            ("siftd install skill --harness codex_cli", "Codex CLI"),
            ("siftd install skill --harness gemini_cli", "Gemini CLI"),
            ("siftd install plugin", "Full Claude Code plugin"),
        ])
        return 0

    if args.extra == "embed":
        return _install_embed(args)
    elif args.extra == "serve":
        return _install_serve(args)
    elif args.extra == "mcp":
        outcome = InstallOutcome("MCP dependencies available.", "Configure your MCP client to run", ["siftd mcp"])
        return _run_extra_install(args, "mcp", is_installed=mcp_installed, already=outcome, success=outcome)
    elif args.extra == "skill":
        return _install_skill(args)
    elif args.extra == "plugin":
        return _install_plugin(args)

    # argparse choices should prevent reaching here
    status.error(f"Unknown extra: {args.extra}")
    return 1


def build_install_parser(subparsers) -> None:
    """Add the 'install' subparser to the CLI."""
    p_install = subparsers.add_parser(
        "install",
        help="Install optional dependencies or bundled components",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""examples:
  siftd install skill                         # Claude Code skill (default)
  siftd install skill --harness codex_cli     # Codex CLI instructions
  siftd install skill --harness gemini_cli    # Gemini CLI instructions
  siftd install skill --harness pi_agent      # Pi Agent skill
  siftd install plugin                        # full Claude Code plugin
  siftd install plugin --scope project        # plugin for current project only
  siftd install embed                         # semantic search dependencies
  siftd install serve                         # HTTP server dependencies""",
    )
    p_install.add_argument(
        "extra",
        nargs="?",
        default=None,
        choices=["embed", "serve", "mcp", "skill", "plugin"],
        help="Component to install (skill: search workflow, plugin: skill + hooks + commands, embed: semantic search, serve: HTTP server, mcp: agent search tools)",
    )
    p_install.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be run without executing",
    )
    p_install.add_argument(
        "--scope",
        choices=["user", "project"],
        default="user",
        help="Install scope: user (home dir) or project (current dir)",
    )
    p_install.add_argument(
        "--harness",
        default=None,
        metavar="NAME",
        help="Target harness for skill install (claude_code, codex_cli, gemini_cli, pi_agent, copilot_cli, aider)",
    )
    p_install.set_defaults(func=cmd_install)
