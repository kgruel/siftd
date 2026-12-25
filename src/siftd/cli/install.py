"""``siftd skill``, ``siftd install`` and ``siftd upgrade``: what siftd puts on a machine besides its own files."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

import httpx

from siftd import __version__
from siftd.surface.install import EXTRA, Change, extra_is_there, this_install
from siftd.surface.skill import put_skill, skill_file, skill_folders, skill_state, skill_text

COMMANDS = ("skill", "install", "upgrade")
_NEWEST = "https://pypi.org/pypi/siftd/json"
_SEMANTIC_NEXT = (
    "Next: `siftd config set embed.backend fastembed`, then `siftd rebuild`, which fetches the model and makes "
    "every conversation ready for search by meaning."
)


def add_parsers(subparsers: argparse._SubParsersAction) -> None:
    subparsers.add_parser("skill", help="Print how an agent finds, reads and tags with siftd, in a page")
    install = subparsers.add_parser("install", help="Put the skill where agents find it, or add local embedding")
    what = install.add_subparsers(dest="what", metavar="WHAT", required=True)
    skill = what.add_parser(
        "skill", help="Write what `siftd skill` prints where Claude Code, Codex, Pi and other harnesses look for skills"
    )
    skill.add_argument("--to", metavar="DIR", help="Only in this folder of skills")
    what.add_parser(EXTRA, help="Install what search by meaning needs to run on this machine without Ollama")
    what.add_parser("embed")  # what siftd 0.17 took for it too; not in the help
    upgrade = subparsers.add_parser("upgrade", help="Upgrade siftd, by the tool it was installed with")
    upgrade.add_argument("--check", action="store_true", help="Only say which version is on PyPI, and what would run")


def run(ns: argparse.Namespace, *, stdout: TextIO, stderr: TextIO) -> int:
    def tell(line: str) -> None:
        print(line, file=stdout, flush=True)

    if ns.command == "skill":
        stdout.write(skill_text())
        return 0
    if ns.command == "install" and ns.what == "skill":
        return _install_skill(Path(ns.to).expanduser() if ns.to else None, tell)
    try:
        install = this_install()
        if ns.command == "install":
            if extra_is_there():
                tell(f"{EXTRA} is installed already. {_SEMANTIC_NEXT}")
                return 0
            if (failed := _make(install.add_extra, install.how, tell)) == 0:
                tell(_SEMANTIC_NEXT)
            return failed
        if ns.check:
            return _check(install.upgrade, install.how, tell)
        if (failed := _make(install.upgrade, install.how, tell)) == 0:
            _refresh_skill(install.how)
        return failed
    except BrokenPipeError:  # nobody reads what is told
        raise
    except (OSError, ValueError, httpx.HTTPError) as exc:
        stderr.write(f"error: {exc}\n")
        return 1


def _install_skill(folder: Path | None, tell: Callable[[str], None]) -> int:
    changed = 0
    for at in (folder,) if folder else skill_folders():
        path = skill_file(at)
        before = put_skill(at)
        changed += before == "changed"
        tell(
            {
                "missing": f"Wrote {path}.",
                "older": f"Brought {path} up to date.",
                "current": f"{path} is up to date.",
                "changed": f"Left {path} as it is, for somebody changed it. `siftd skill` prints this siftd's text; "
                "delete the file to have that.",
            }[before]
        )
    return 1 if changed else 0


def _make(change: Change, how: str, tell: Callable[[str], None]) -> int:
    """Run the commands, or say what they are where a person has to decide."""
    if change.unsure:
        tell(f"siftd was installed {how}, and does not run this itself: {change.unsure}.\n  {change}")
        return 1
    for command in change.commands:
        tell(f"Running {' '.join(command)}")
        try:
            code = subprocess.run(command, check=False).returncode
        except FileNotFoundError:
            tell(f"{command[0]} is not on the PATH here. siftd was installed with it: run that where it is.")
            return 1
        if code:
            tell(f"That failed ({code}), and nothing more was done.")
            return 1
    return 0


def _check(change: Change, how: str, tell: Callable[[str], None]) -> int:
    answer = httpx.get(_NEWEST, timeout=15, follow_redirects=True)
    answer.raise_for_status()
    newest = answer.json()["info"]["version"]
    if newest == __version__:
        tell(f"siftd {__version__}, installed {how}, is the newest on PyPI.")
        return 0
    tell(f"siftd {__version__}, installed {how}. PyPI has {newest}.")
    tell(f"siftd does not upgrade this itself: {change.unsure}." if change.unsure else "`siftd upgrade` runs:")
    tell(f"  {change}")
    return 0


def _refresh_skill(how: str) -> None:
    """Have the siftd that is installed now bring up to date the skill that an earlier one wrote. This process still
    has the old one's text."""
    siftd = shutil.which("siftd") if how == "with Homebrew" else str(Path(sys.prefix) / "bin" / "siftd")
    for folder in skill_folders():
        if siftd and skill_state(folder) in ("current", "older"):
            subprocess.run([siftd, "install", "skill", "--to", str(folder)], check=False)
