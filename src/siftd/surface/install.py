"""How this siftd was installed, and the commands that change that: the one place that knows the ways there are.

Each way is known by what its installer leaves beside the packages. What such a record cannot say for sure (an install
with more in it than siftd, from another source, or into the environment of somebody's project) is not guessed: then
the command is for a person to read, and siftd does not run it.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shlex
import shutil
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.metadata import distribution
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

Command = tuple[str, ...]
EXTRA = "embed-local"
_WITH_EXTRA = f"siftd[{EXTRA}]"
_MORE = "it was installed with more than siftd in it, or from another place, and this would drop that: add it yourself"
_HELD = "it is held at the version it was installed with ({}), and this lets it go on from there"
_SPEC = re.compile(r"siftd(?:\[[\w.,-]*\])?([=<>~!].*)?")  # an ask for siftd itself, and the versions it is held at


@dataclass(frozen=True)
class Change:
    """The commands that make a change to an install, one after the other. ``unsure`` says why a person has to look at
    them first; siftd runs them where it is empty."""

    commands: tuple[Command, ...]
    unsure: str = ""

    def __str__(self) -> str:
        return " && ".join(map(shlex.join, self.commands))


@dataclass(frozen=True)
class Install:
    how: str  # "with pipx": as it goes on from "installed"
    upgrade: Change
    add_extra: Change


def extra_is_there() -> bool:
    """Whether this siftd can embed on its own machine."""
    return importlib.util.find_spec("fastembed") is not None


def _as_it_is() -> str:
    """What to ask an installer for, so that this siftd keeps what it has."""
    return _WITH_EXTRA if extra_is_there() else "siftd"


def _source() -> dict[str, Any]:
    """Where the package came from, when it was not from an index (PEP 610)."""
    return json.loads(distribution("siftd").read_text("direct_url.json") or "{}")


def this_install(prefix: Path | None = None, source: Mapping[str, Any] | None = None) -> Install:
    """How the siftd in the environment ``prefix`` was installed, from ``source``: by default the one that runs."""
    prefix = prefix or Path(sys.prefix)
    source = _source() if source is None else source
    receipt, metadata = prefix / "uv-receipt.toml", prefix / "pipx_metadata.json"
    if source.get("dir_info", {}).get("editable"):
        again = ("uv", "tool", "install") if receipt.is_file() else ("uv", "pip", "install", "--python", str(prefix))
        folder = unquote(urlsplit(source["url"]).path)
        return _checkout(folder, ("pipx", "install", "--force") if metadata.is_file() else again)
    if receipt.is_file():
        return _uv_tool(tomllib.loads(receipt.read_text(encoding="utf-8")).get("tool", {}))
    if metadata.is_file():
        return _pipx(prefix.name, json.loads(metadata.read_text(encoding="utf-8")))
    if "/Cellar/siftd/" in prefix.resolve().as_posix():
        return _homebrew()
    return _pip(prefix, source)


def _checkout(folder: str, again: Command) -> Install:
    why = "a checkout is kept up to date by whoever works in it"
    pull = ("git", "-C", folder, "pull")
    as_it_is = _as_it_is().replace("siftd", folder, 1)
    upgrade = Change((pull, (*again, "--editable", as_it_is)), why)
    return Install("from a checkout", upgrade, Change(((*again, "--editable", f"{folder}[{EXTRA}]"),), why))


def _uv_tool(tool: Mapping[str, Any]) -> Install:
    """uv notes down what it was asked for, and an upgrade keeps to that, extras and all; a new `uv tool install`
    replaces it."""
    asked = tool.get("requirements", [])
    more = len(asked) != 1 or set(asked[0]) - {"name", "extras"} or set(tool) - {"requirements", "entrypoints"}
    upgrade = Change((("uv", "tool", "upgrade", "siftd"),))
    if held := next((r["specifier"] for r in asked if r.get("name") == "siftd" and "specifier" in r), ""):
        upgrade = Change((("uv", "tool", "install", _as_it_is()), *upgrade.commands), _HELD.format(held))
    return Install("with uv tool", upgrade, Change((("uv", "tool", "install", _WITH_EXTRA),), _MORE if more else ""))


def _pipx(name: str, metadata: Mapping[str, Any]) -> Install:
    main = metadata.get("main_package", {})
    spec = str(main.get("package_or_url", ""))
    asked = _SPEC.fullmatch(spec)
    more = asked is None or asked[1] or metadata.get("injected_packages") or main.get("pip_args") or name != "siftd"
    # An upgrade by pipx leaves harnesslog as it is where siftd itself has nothing newer.
    newer = ("pipx", "runpip", name, "install", "--upgrade", "harnesslog")
    upgrade = Change((("pipx", "upgrade", name), newer))
    if asked and asked[1]:
        upgrade = Change((("pipx", "install", "--force", _as_it_is()),), _HELD.format(asked[1]))
    return Install("with pipx", upgrade, Change((("pipx", "install", "--force", _WITH_EXTRA),), _MORE if more else ""))


def _homebrew() -> Install:
    why = (
        "Homebrew makes the environment of siftd anew at each upgrade, and what was added to it is gone. "
        "Ollama and the providers need nothing added (`siftd config keys` names them, at embed.backend); or install "
        "siftd with uv and not with Homebrew"
    )
    return Install(
        "with Homebrew",
        Change((("brew", "update"), ("brew", "upgrade", "siftd"))),
        Change((("uv", "tool", "install", _WITH_EXTRA),), why),
    )


def _pip(prefix: Path, source: Mapping[str, Any]) -> Install:
    unsure = ""
    if prefix == Path(sys.base_prefix):
        unsure = "siftd is installed beside the packages of a Python that other programs use"
    elif source:
        unsure = f"siftd was installed from {source.get('url', 'another place than an index')}"
    elif (prefix.parent / "pyproject.toml").is_file():
        unsure = f"{prefix} belongs to the project in {prefix.parent}, whose own tool says what is in it"
    python = str(prefix / "bin" / "python")
    if importlib.util.find_spec("pip") is None and shutil.which("uv"):
        pip: Command = ("uv", "pip", "install", "--python", python)
    else:
        pip = (python, "-m", "pip", "install")
    return Install(
        "with pip",
        Change(((*pip, "--upgrade", _as_it_is(), "harnesslog"),), unsure),
        Change(((*pip, _WITH_EXTRA),), unsure),
    )


__all__ = ["EXTRA", "Change", "Install", "extra_is_there", "this_install"]
