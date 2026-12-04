"""CLI handler for 'siftd upgrade' — check for and install updates."""

import json
import os
import shlex
import subprocess
import sys
import threading
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from siftd.cli._common import _get_version
from siftd.cli.install import (
    METHOD_LABELS,
    _installed_extras,
    _pip_install,
    _pipx_tool_env,
    _uv_tool_env,
    detect_install_method,
)
from siftd.dateparse import to_utc
from siftd.output import status
from siftd.paths import state_dir

_CHECK_INTERVAL_S = 86400  # 24 hours
_CACHE_FILE = "update-check.json"
_PYPI_URL = "https://pypi.org/pypi/siftd/json"


# ---------------------------------------------------------------------------
# Version check cache
# ---------------------------------------------------------------------------


def _cache_path() -> Path:
    return state_dir() / _CACHE_FILE


def _read_cache() -> dict | None:
    path = _cache_path()
    try:
        data = json.loads(path.read_text())
        if isinstance(data, dict) and "latest" in data and "checked_at" in data:
            return data
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return None


def _write_cache(latest: str) -> None:
    path = _cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "latest": latest,
        "checked_at": datetime.now(UTC).isoformat(),
    }))


def _cache_is_fresh() -> bool:
    cache = _read_cache()
    if cache is None:
        return False
    try:
        age = (datetime.now(UTC) - to_utc(cache["checked_at"])).total_seconds()
        return age < _CHECK_INTERVAL_S
    except (ValueError, KeyError):
        return False


# ---------------------------------------------------------------------------
# PyPI version fetch
# ---------------------------------------------------------------------------


def _fetch_latest_version() -> str | None:
    """Fetch the latest version from PyPI. Returns None on failure."""
    try:
        from urllib.request import urlopen

        with urlopen(_PYPI_URL, timeout=5) as resp:
            data = json.loads(resp.read())
            return data.get("info", {}).get("version")
    except Exception:
        return None


def _is_newer(latest: str, current: str) -> bool:
    """Compare version strings. Returns True if latest > current."""
    try:
        from packaging.version import Version

        return Version(latest) > Version(current)
    except Exception:
        pass
    # Fallback: tuple comparison on dot-separated integers
    try:
        lat = tuple(int(x) for x in latest.split("."))
        cur = tuple(int(x) for x in current.split("."))
        return lat > cur
    except (ValueError, AttributeError):
        return False


# ---------------------------------------------------------------------------
# Background check (non-blocking, fire-and-forget)
# ---------------------------------------------------------------------------


def _background_check() -> None:
    """Fetch latest version and update the cache. Runs in a daemon thread."""
    latest = _fetch_latest_version()
    if latest:
        _write_cache(latest)


def maybe_start_check() -> None:
    """Start a background version check if the cache is stale.

    Called from cli.py after command dispatch. Non-blocking — the thread
    is daemonic so it won't prevent process exit.
    """
    if os.environ.get("SIFTD_NO_UPDATE_CHECK"):
        return
    # Lazy import to avoid circular; config reads paths
    from siftd.config import get_config

    if get_config("update.check") == "false":
        return
    if _cache_is_fresh():
        return
    t = threading.Thread(target=_background_check, daemon=True)
    t.start()


def maybe_print_notice() -> None:
    """Print an update notice to stderr if a newer version is cached.

    Only prints if stderr is a TTY and the user hasn't disabled checks.
    """
    if not sys.stderr.isatty():
        return
    if os.environ.get("SIFTD_NO_UPDATE_CHECK"):
        return
    from siftd.config import get_config

    if get_config("update.check") == "false":
        return

    cache = _read_cache()
    if cache is None:
        return
    current = _get_version()
    latest = cache.get("latest", "")
    if latest and _is_newer(latest, current):
        status.info(
            f"siftd {latest} available (current: {current})",
            hint="Run `siftd upgrade` to update.",
        )


# ---------------------------------------------------------------------------
# Upgrade command
# ---------------------------------------------------------------------------


def _upgrade_command(method: str) -> list[str] | None:
    """Use the owner's recorded requirements, or reconstruct the extras for pip."""
    if method in {"pip_venv", "pip_user"}:
        extras = ",".join(sorted(_installed_extras()))
        pkg = f"siftd[{extras}]" if extras else "siftd"
        return _pip_install(method, "--upgrade", pkg)
    if method == "uv_tool":
        return ["uv", "tool", "upgrade", "siftd"]
    if method in {"brew", "pipx"}:
        return [method, "upgrade", "siftd"]
    return None


def _upgrade_env(method: str) -> dict[str, str]:
    """Target this tool, even if PATH or the manager's default tool directory changed."""
    prefix = Path(sys.prefix)
    if method == "uv_tool":
        with (prefix / "uv-receipt.toml").open("rb") as f:
            tool = tomllib.load(f)["tool"]
        declared = {
            extra for req in tool["requirements"] if req["name"] == "siftd"
            for extra in req.get("extras", [])
        }
        missing = _installed_extras() - declared
        if missing:
            raise ValueError(f"extras not recorded for siftd: {', '.join(sorted(missing))}")
        return _uv_tool_env(prefix, tool)
    if method == "pipx":
        return _pipx_tool_env(prefix)
    return {}


def cmd_upgrade(args) -> int:
    """Check PyPI on request; let the owning package manager resolve upgrades."""
    current = _get_version()
    method = detect_install_method()
    method_label = METHOD_LABELS.get(method, method)
    status.info(f"siftd {current} (installed via {method_label})")

    if args.check:
        latest = _fetch_latest_version()
        if latest is None:
            status.error("Could not reach PyPI")
            return 1
        _write_cache(latest)
        if _is_newer(latest, current):
            status.info(f"Update available on PyPI: {current} → {latest}")
        else:
            status.info("Already up to date.")
        return 0

    if method in {"editable", "uv_tool_editable"}:
        status.info("Editable install — update the source checkout and sync its dependencies.")
        return 0

    if method == "brew" and (extras := _installed_extras()):
        status.error(
            "Homebrew cannot carry optional dependencies into a new keg.",
            hint=f"To keep them, switch to uv tool install 'siftd[{','.join(sorted(extras))}]'.",
        )
        return 1

    cmd = _upgrade_command(method)
    if cmd is None:
        status.error("Could not identify the package manager. Upgrade using the original installer.")
        return 1

    try:
        env = _upgrade_env(method)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        status.error(f"Cannot safely upgrade this {method_label} installation: {exc}",
                     hint="Review the original installation requirements and extras before upgrading manually.")
        return 1

    status.info(f"Running: {shlex.join(cmd)}")
    try:
        result = subprocess.run(cmd, env=os.environ | env)
    except FileNotFoundError:
        status.error(f"'{cmd[0]}' not found on PATH")
        return 1

    if result.returncode:
        status.error("Upgrade command failed.")
    return result.returncode


def build_upgrade_parser(subparsers) -> None:
    p = subparsers.add_parser(
        "upgrade",
        help="Check for and install updates",
    )
    p.add_argument(
        "--check",
        action="store_true",
        help="Check for updates without installing",
    )
    p.set_defaults(func=cmd_upgrade)
