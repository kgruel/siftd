"""What this machine knows of a conversation that its log does not say, asked when the log is captured: what git says of
the folder it ran in, and the zone that a log's local times are in.

Later nobody can tell: folders go, worktrees first of all, and another machine that has the log has no such folder.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, tzinfo
from itertools import chain, islice
from pathlib import Path, PurePath

from harnesslog import Bundle, Harness, Line, records
from rawcask import Line as VaultLine

from siftd.ids import clean_remote

# As much of a log is read to find where it ran as any of them needs to say so.
_HEAD_LINES, _HEAD_BYTES = 256, 1 << 20
# These logs name no branch. What is checked out when one is captured stands in for that.
_ASK_BRANCH = frozenset({"aider", "antigravity_cli", "vscode"})
# Pi Roam's tools may run on another machine, whose folders are not here. It calls its own by this name at first.
_THIS_MACHINE = "This device"
# What a git that calls siftd, as a hook does, says of its own repository, which is not the one asked about.
_OF_THE_CALLER = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX")


@dataclass(frozen=True)
class HostFacts:
    """Capture-time host environment facts (outside ``harnesslog.Bundle.facts``)."""

    git_remote: str | None = None
    branch: str | None = None
    tz: tzinfo | None = None
    repository: str | None = None  # the folder it is at, that of a worktree being its main one; no text for none

    def and_before(self, known: HostFacts) -> HostFacts:
        """These, and of what they do not say what was ``known`` before: a folder that is gone says nothing."""
        return replace(
            self,
            git_remote=self.git_remote or known.git_remote,
            branch=self.branch or known.branch,
            repository=self.repository or known.repository or (known if self.repository is None else self).repository,
        )


def _git(folder: Path, *args: str) -> tuple[str | None, str]:
    """What git answers, None when it fails; and what it complains of."""
    env = {name: value for name, value in os.environ.items() if name not in _OF_THE_CALLER}
    try:
        res = subprocess.run(
            ["git", "-C", str(folder), *args],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
            env=env | {"LC_ALL": "C"},
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, ""
    return (res.stdout.strip() if res.returncode == 0 else None), res.stderr


def _repository_of(folder: Path) -> str | None:
    """The folder that the repository of ``folder`` is at, no text when it is in none, None when git cannot say."""
    kept, complaint = _git(folder, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not kept:
        return "" if "not a git repository" in complaint else None
    at = PurePath(kept)
    if ".git" in at.parts and at.name != ".git":  # A submodule, kept by the repository that it is a part of.
        return _git(folder, "rev-parse", "--path-format=absolute", "--show-toplevel")[0]
    return str(at.parent if at.name.startswith(".") else at)  # A bare one is a folder itself.


def collect_host_facts(folder: Path | None = None, *, tz: tzinfo | None = None, branch: bool = True) -> HostFacts:
    """What git says of ``folder`` now. An address loses its credentials, and one that may still have some is not
    kept."""
    if folder is None or not folder.is_dir():
        return HostFacts(tz=tz)
    if not (at := _repository_of(folder)):
        return HostFacts(tz=tz, repository=at)
    remote, _ = _git(folder, "remote", "get-url", "origin")
    checked_out = _git(folder, "symbolic-ref", "--short", "HEAD")[0] if branch else None
    return HostFacts(clean_remote(remote) if remote else None, checked_out or None, tz, at)


class Git:
    """Asks git once about each folder, however many logs name it, and again once the answer is ``keep_s`` old."""

    def __init__(self, keep_s: float = math.inf) -> None:
        self._said: dict[tuple[Path, bool], tuple[float, HostFacts]] = {}
        self._keep_s = keep_s

    def of(self, folder: Path | None, *, branch: bool = False) -> HostFacts:
        if folder is None:
            return HostFacts()
        now, key = time.monotonic(), (folder, branch)
        if (said := self._said.get(key)) is None or now - said[0] >= self._keep_s:
            said = self._said[key] = (now, collect_host_facts(folder, branch=branch))
        return said[1]

    def of_log(
        self, harness: Harness, path: Path, lines: Iterable[VaultLine], extracted: dict[str, object]
    ) -> HostFacts:
        """What git says of the folder that a log at ``path`` ran in, by its first ``lines`` and by what harnesslog
        ``extracted`` beside it."""
        return self.of(_folder_of(harness, path, lines, extracted), branch=harness.name in _ASK_BRANCH)


def _folder_of(harness: Harness, path: Path, lines: Iterable[VaultLine], extracted: dict[str, object]) -> Path | None:
    try:
        said = _said_in_log(harness, path, lines, extracted) if harness.lines else _said_beside(harness, path)
    except Exception:
        return None  # A log that cannot be decoded is captured all the same, and says so where it is read.
    return Path(said) if said else None


def _said_beside(harness: Harness, path: Path) -> str | None:
    """OpenCode has the conversations of all folders in one file, so nobody can say this of that one."""
    if harness.name != "vscode":
        return None
    said = json.loads((path.parent.parent / "workspace.json").read_text(encoding="utf-8"))["folder"]
    return said.removeprefix("file://")


def _said_in_log(harness: Harness, path: Path, lines: Iterable[VaultLine], extracted: dict[str, object]) -> str | None:
    head: list[Line] = []
    size = 0
    for line in islice(lines, _HEAD_LINES):
        head.append(Line(line.address.line or 0, line.offset, line.data))
        size += len(line.data or b"")
        if size > _HEAD_BYTES:
            break
    zone = UTC if harness.local_time else None
    bundle = Bundle(harness, path, tuple(head), facts=extracted, tz=zone, identity_path=str(path) if zone else None)
    told: Iterator[object] = (record for _, record, _ in records(bundle))
    if harness.default_session is not None:  # what is so of the log as a whole
        told = chain(told, (harness.default_session(bundle),))
    for said in told:
        if folder := getattr(said, "workspace_path", None):
            machine = (getattr(said, "attributes", None) or {}).get("machine", _THIS_MACHINE)
            return folder if machine in (_THIS_MACHINE, os.uname().nodename) else None
    return None


__all__ = ["Git", "HostFacts", "collect_host_facts"]
