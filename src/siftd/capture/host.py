"""What this machine knows of a conversation that its log does not say, asked when the log is captured: what git says of
the folder it ran in, and the zone that a log's local times are in.

Later nobody can tell: folders go, worktrees first of all, and another machine that has the log has no such folder.
Nor can what is so today stand for what was so when a log was written that is old by then. Git knows since when a branch
is checked out, so of that it is asked for then. The address of the repository, and where it is, are of today: that a
folder has been the checkout of another one meanwhile, nobody notes.
"""

from __future__ import annotations

import json
import math
import os
import re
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
# These logs name no branch. The one that was checked out when they were last written to stands in for that.
_ASK_BRANCH = frozenset({"aider", "antigravity_cli", "vscode"})
# What git notes of its HEAD, each with when; and how it says that it left a branch, or a commit that was on none.
_NOTED = re.compile(r"HEAD@\{(\d+)\}\t(.*)")
_LEFT = re.compile(r"checkout: moving from (?:[0-9a-f]{40}|[0-9a-f]{64}|(\S+)) to \S+")
# Pi Roam's tools may run on another machine, whose folders are not here. It calls its own by this name at first.
_THIS_MACHINE = "This device"
# So long git may take for a folder, and so long no folder is asked about that is where one gave no answer.
ANSWERS_IN_S, SILENT_S = 2.0, 60.0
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


class NoAnswer(Exception):
    """Git had to be given up. It is ``asked`` still when the folder is on a network drive that is gone: what waits for
    such a one cannot be ended."""

    def __init__(self, asked: subprocess.Popen[str]) -> None:
        super().__init__(asked.args)
        self.asked = asked


def _git(folder: Path, *args: str) -> tuple[str | None, str]:
    """What git answers, None when it fails; and what it complains of. Raises ``NoAnswer`` when it says neither."""
    env = {name: value for name, value in os.environ.items() if name not in _OF_THE_CALLER}
    try:
        asked = subprocess.Popen(
            ["git", "-C", str(folder), *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env | {"LC_ALL": "C"},
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, ""
    try:
        said, complaint = asked.communicate(timeout=ANSWERS_IN_S)
    except subprocess.TimeoutExpired:
        asked.kill()  # and not waited for, as ``subprocess.run`` would
        raise NoAnswer(asked) from None
    except ValueError:  # no UTF-8
        return None, ""
    return (said.strip() if asked.returncode == 0 else None), complaint


def _repository_of(folder: Path) -> str | None:
    """The folder that the repository of ``folder`` is at, no text when it is in none, None when git cannot say."""
    kept, complaint = _git(folder, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not kept:
        return "" if "not a git repository" in complaint else None
    at = PurePath(kept)
    if ".git" in at.parts and at.name != ".git":  # A submodule, kept by the repository that it is a part of.
        return _git(folder, "rev-parse", "--path-format=absolute", "--show-toplevel")[0]
    return str(at.parent if at.name.startswith(".") else at)  # A bare one is a folder itself.


def _asked(folder: Path, *, tz: tzinfo | None) -> HostFacts:
    if not (at := _repository_of(folder)):
        return HostFacts(tz=tz, repository=at)
    remote, _ = _git(folder, "remote", "get-url", "origin")
    return HostFacts(clean_remote(remote) if remote else None, None, tz, at)


def _checked_out(folder: Path) -> list[tuple[float, str | None]]:
    """The branches that were checked out in ``folder``, each with since when, the last one first; None for a commit
    that is on none. It goes back as far as git's own notes do, which is some months."""
    branch = _git(folder, "symbolic-ref", "--short", "HEAD")[0] or None
    how = ("--no-show-signature", "--date=unix", "--format=%gd%x09%gs")
    noted = _NOTED.findall(_git(folder, "reflog", "show", *how, "HEAD", "--")[0] or "")
    branches: list[tuple[float, str | None]] = []
    for when, what in noted:
        if left := _LEFT.fullmatch(what):
            branches.append((float(when), branch))
            branch = left[1]
    return [*branches, (float(noted[-1][0]), branch)] if noted else []


def collect_host_facts(folder: Path | None = None, *, tz: tzinfo | None = None) -> HostFacts:
    """What git says of ``folder`` now, which is nothing of one that gives no answer. An address loses its credentials,
    and one that may still have some is not kept."""
    try:
        return HostFacts(tz=tz) if folder is None else _asked(folder, tz=tz)
    except NoAnswer:
        return HostFacts(tz=tz)


def _silent_from(folder: Path, asked: subprocess.Popen[str]) -> tuple[Path, subprocess.Popen[str]]:
    """The highest folder above ``folder`` that gives no answer, where the drive begins, and the git that asked."""
    for above in reversed(folder.parents):
        try:
            _git(above, "version")
        except NoAnswer as hangs:
            return above, hangs.asked
    return folder, asked


class Git:
    """Asks git once about each folder, however many logs name it, and again once the answer is ``keep_s`` old.

    Nothing here touches a folder itself: one on a network drive that is gone would keep siftd waiting for good, and
    whoever wants to capture after it.
    """

    def __init__(self, keep_s: float = math.inf) -> None:
        self._said: dict[Path, tuple[float, HostFacts]] = {}
        self._branches: dict[Path, list[tuple[float, str | None]]] = {}
        self._silent: dict[Path, tuple[float, subprocess.Popen[str]]] = {}
        self._keep_s = keep_s

    def of(self, folder: Path | None) -> HostFacts:
        if folder is None:
            return HostFacts()
        now, said = time.monotonic(), self._said.get(folder)
        if said is not None and now - said[0] < self._keep_s:
            return said[1]
        known = said[1] if said is not None else HostFacts()
        if any(folder.is_relative_to(top) and self._hangs(top, now) for top in tuple(self._silent)):
            return known
        try:
            facts = _asked(folder, tz=None)
        except NoAnswer as hangs:
            top, asked = _silent_from(folder, hangs.asked)
            self._silent[top] = (time.monotonic(), asked)
            return known
        self._said[folder] = (now, facts)
        return facts

    def _hangs(self, top: Path, now: float) -> bool:
        since, asked = self._silent[top]
        return asked.poll() is None or now - since < SILENT_S

    def of_log(
        self, harness: Harness, path: Path, lines: Iterable[VaultLine], extracted: dict[str, object]
    ) -> HostFacts:
        """What git says of the folder that a log at ``path`` ran in, by its first ``lines`` and by what harnesslog
        ``extracted`` beside it; and which branch was checked out there when the file was last written to, if the log
        names none."""
        folder = _folder_of(harness, path, lines, extracted)
        facts = self.of(folder)
        if folder is None or not facts.repository or harness.name not in _ASK_BRANCH:
            return facts
        return replace(facts, branch=self._branch_at(folder, path))

    def _branch_at(self, folder: Path, log: Path) -> str | None:
        try:
            if folder not in self._branches:
                self._branches[folder] = _checked_out(folder)
            written = log.stat().st_mtime
        except (NoAnswer, OSError):
            return None
        return next((branch for since, branch in self._branches[folder] if since <= written), None)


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
