"""``siftd.log``: what siftd did, for whoever asks the next morning.

Each run that changes something, or tries to, is a line: when, by which siftd, what, how it ended, how long it took and
what came of it. Under it stands each thing it warned of, once in a file: what is so for weeks is counted after that.

Nothing of a conversation gets in, and no secret. Of what a run answers only numbers are taken, under names of siftd's
own; of what it raises the kind and the place, and words only where they are siftd's own; and what it warns of names
addresses and kinds. A tag's name, a search and an account's mail address are never written.

Runs that find nothing new are counted on one line, with when the last one was. A server takes in the logs every five
minutes, and a reader wants to see that it went on, and where it did not.

Only a process of siftd's own writes the file (:func:`kept`). Whoever calls siftd from Python has it write nothing.
"""

from __future__ import annotations

import contextlib
import fcntl
import logging
import os
import re
import time
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import datetime, timedelta
from functools import partial
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from faceplate import Remainder

import siftd
from siftd.capture.exchange import ExchangeError
from siftd.ids import account_folder
from siftd.index import IndexBusyError, IndexUnavailableError, NotAnIndexError, StoresGoneError
from siftd.index.fingerprints import UnreadableAccount
from siftd.paths import data_dir, local_tz, log_file
from siftd.surface.render import counted, sized

__all__ = ["Run", "kept", "last_runs", "not_begun", "run", "whose", "why"]

_log = logging.getLogger("siftd.did")
_log.propagate = False  # it is this file's, and no terminal's or server's
_log.setLevel(logging.INFO)

_MAX_BYTES, _MAX_FILES = 1_000_000, 3
_MOST_CHARS = 400  # of anything that is said in words
_UNDER = "    "  # begins a line that belongs to the run above it

#: What a run did, by the name of the number in its answer: what one is called, and several where that is not an s more.
_DID: dict[str, tuple[str, ...]] = {
    "new": ("log captured", "logs captured"),
    "logs_read": ("log read", "logs read"),
    "vectors_embedded": ("text embedded", "texts embedded"),
    "vectors_taken_over": ("text's vector taken over", "texts' vectors taken over"),
    "sessions": ("conversation",),
    "conversations": ("conversation",),
    "fuller": ("conversation completed", "conversations completed"),
    "names": ("conversation given its old id", "conversations given their old ids"),
    "tags": ("tag",),
    "count": ("tag changed", "tags changed"),
    "said_of": ("word on a project", "words on a project"),
    "moved": ("conversation in another project", "conversations in another project"),
    "erased": ("conversation erased", "conversations erased"),
    "erasures": ("erasure",),
    "removed_chunks": ("chunk erased", "chunks erased"),
    "files_written": ("file written", "files written"),
    "mended": ("file mended", "files mended"),
    "swept": ("chunk let go", "chunks let go"),
}
_SIZES = ("bytes_written", "size")
_STANDS = "sessions_indexed"

# Whose messages are siftd's own words about places, kinds and names, and quote nothing that anybody wrote.
_IN_WORDS = (
    ExchangeError,
    IndexBusyError,
    IndexUnavailableError,
    NotAnIndexError,
    StoresGoneError,
    UnreadableAccount,
)
_MAIL = re.compile(r"(?<=[\w%])@[\w-]+(?:\.[\w-]+)+")
_SIGNED_IN = re.compile(r"(?<=://)[^/\s@]+@")


def _plain(text: str) -> str:
    """``text`` on one line, with single spaces in it, and without what tells a mail address or signs in to a server."""
    shown = "".join(char if char.isprintable() else " " for char in _MAIL.sub("@", _SIGNED_IN.sub("", text)))
    said = " ".join(shown.split())
    return said if len(said) <= _MOST_CHARS else f"{said[:_MOST_CHARS]}…"


def whose(account: str | None) -> str:
    """An account as its folder is called: `` of ada``. Nothing where nobody signs in."""
    return f" of {account_folder(account)}" if account else ""


@dataclass(frozen=True)
class Ran:
    """A line of the file: a run, or several that found nothing new one after the other."""

    at: datetime  # when it ended
    version: str
    what: str  # and to where, or from whom
    ended: str  # "ok", "partly", "failed" or "stopped"
    took: str
    said: str
    on: str = ""  # the index, where it is not in siftd's own folder
    times: int = 1
    last: datetime | None = None  # of several

    def __str__(self) -> str:
        said = f"{self.said}  on {self.on}" if self.on else self.said
        at = self.at.isoformat(timespec="seconds")
        return f"{at}  {self.version}  {self.what:<16}  {self.ended:<6}  {self.took:>9}  {said}"

    @property
    def again(self) -> str:
        """The end of the line of runs that found nothing: as long for one as for ten thousand."""
        if self.last is None:
            return " " * _AGAIN
        return f"  {self.times:,} times, the last {self.last.isoformat(timespec='seconds')}".ljust(_AGAIN)

    @classmethod
    def read(cls, line: str) -> Ran | None:
        """The run of a line; None for one that belongs to a run, or is none of siftd's."""
        with contextlib.suppress(ValueError):
            at, version, what, ended, took, said, *more = re.split(" {2,}", line.rstrip())
            ran = cls(datetime.fromisoformat(at), version, what, ended, took, said)
            for rest in more:
                if found := _TIMES.fullmatch(rest):
                    times = int(found[1].replace(",", ""))
                    ran = replace(ran, times=times, last=datetime.fromisoformat(found[2]))
                else:
                    ran = replace(ran, on=rest.removeprefix("on "))
            return ran
        return None


_TIMES = re.compile(r"([\d,]+) times, the last (\S+)")
_AGAIN = len("  1,000,000 times, the last 2026-12-24T22:10:00+01:00")
_GOES_ON = timedelta(hours=1, minutes=15)  # with a longer gap than that, runs are not one after the other


class _Shared(RotatingFileHandler):
    """Python's rotating file, for many processes: each locks its folder for a line, opens it and closes it again. What
    cannot be written is let go, for no command fails or says anything because of it."""

    def __init__(self, path: Path) -> None:
        super().__init__(
            path, maxBytes=_MAX_BYTES, backupCount=_MAX_FILES - 1, encoding="utf-8", delay=True, errors="replace"
        )

    def _open(self) -> Any:
        own = partial(os.open, mode=0o600)
        return open(self.baseFilename, self.mode, encoding=self.encoding, errors=self.errors, opener=own)

    def emit(self, record: logging.LogRecord) -> None:
        with contextlib.suppress(OSError), _locked(Path(self.baseFilename).parent):
            if self._wants_a_line(record):
                super().emit(record)
            self.close()  # and the next line opens it anew

    def handleError(self, record: logging.LogRecord) -> None:
        """Nobody is told."""

    def _wants_a_line(self, record: Any) -> bool:
        """Leave out what the run warned of and the file says already; and all of it, for a run that found nothing new
        right after others: it is counted on their line."""
        there = b""
        with contextlib.suppress(FileNotFoundError):
            there = Path(self.baseFilename).read_bytes()
        record.msg = "".join(
            f"\n{_UNDER}{note}" for note in record.notes if f"\n{_UNDER}{note}\n".encode() not in there
        )
        if record.idle:
            if not record.msg and self._counted(record.ran, there):
                return False
            record.msg = f"{record.ran.again}{record.msg}"
        cut_off = there and not there.endswith(b"\n")  # by a full disk, say
        record.msg = f"{'\n' if cut_off else ''}{record.ran}{record.msg}"
        return True

    def _counted(self, ran: Ran, there: bytes) -> bool:
        at = len(there)
        for line in reversed(there.splitlines(keepends=True)):
            at -= len(line)
            if line.startswith(_UNDER.encode()):
                continue
            before = Ran.read(line.decode("utf-8", "replace"))
            if before is None or not line.endswith(f"{before.again}\n".encode()):
                return False  # that one did something
            if (before.what, before.on) != (ran.what, ran.on):
                continue  # a server captures and ingests by turns
            goes_on = timedelta(0) <= ran.at - (before.last or before.at) <= _GOES_ON
            if not goes_on or replace(before, at=ran.at, took=ran.took, times=1, last=None) != ran:
                return False
            again = replace(before, times=before.times + 1, last=ran.at).again.encode()
            with open(self.baseFilename, "r+b") as file:
                file.seek(at + len(line) - len(again) - 1)
                file.write(again)
            return True
        return False


@contextlib.contextmanager
def _locked(folder: Path) -> Iterator[None]:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    held = os.open(folder, os.O_RDONLY)
    try:
        for _ in range(100):  # a second: who holds it writes a line
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.01)
            except OSError:
                break  # a file system without locks
        yield
    finally:
        os.close(held)


@contextlib.contextmanager
def kept() -> Iterator[None]:
    """Write the file from now on, and until this ends: for a process of siftd's own."""
    handler = _Shared(log_file())
    _log.addHandler(handler)
    try:
        yield
    finally:
        _log.removeHandler(handler)


class NotBegun(Exception):
    """Why a run did not begin, in siftd's own words."""

    @property
    def said(self) -> str:
        return str(self)


class Run:
    """What there is to say of a run, while it goes on."""

    def __init__(self, what: str, index_path: Path | None = None) -> None:
        self._what, self._index_path, self._began = what, index_path, time.monotonic()
        self._over = datetime.now(local_tz()), 0.0  # when, and after how many seconds
        self._said: str | None = None
        self._ended, self._idle, self._notes = "ok", False, list[str]()

    def did(self, answer: object, notes: Iterable[Remainder] = (), *, whole: bool = True) -> None:
        """It went well, or all but what the ``notes`` say if it is not ``whole``. ``answer`` is what it answers, with
        anything else in it."""
        numbers = _numbers(answer)
        done = [counted(numbers[name], *called) for name, called in _DID.items() if numbers[name]]
        done += [sized(numbers[name]) for name in _SIZES if numbers[name]]
        idle = whole and not done and bool(numbers)
        said = [", ".join(done) or ("nothing new" if idle else "done")]
        if there := numbers[_STANDS]:
            said.append(f"{counted(there, 'conversation')} in the index")
        warned = Counter[str]()
        for note in notes:
            warned[note.kind] += note.count or 1
            self._notes += [f"{note.kind}: {one}" for one in note.ids or (note.note,)]
        said += [", ".join(f"{kind} {count:,}" for kind, count in warned.items())] if warned else []
        self._said, self._idle, self._ended = "; ".join(said), idle, "ok" if whole else "partly"
        self._over = datetime.now(local_tz()), time.monotonic() - self._began

    def failed(self, exc: BaseException) -> None:
        self._idle = False
        self._ended, self._said = ("failed", why(exc)) if isinstance(exc, Exception) else ("stopped", "it was told to")
        self._over = datetime.now(local_tz()), time.monotonic() - self._began

    def write(self) -> None:
        if self._said is None or not _log.handlers:
            return
        with contextlib.suppress(Exception):  # whatever is wrong with the log, the run went as it did
            at, seconds = self._over
            what, said, on = map(_plain, (self._what, self._said, _where(self._index_path)))
            took = f"{seconds:,.1f} s"
            ran = Ran(at.replace(microsecond=0), siftd.__version__, what, self._ended, took, said, on)
            notes = list(dict.fromkeys(map(_plain, self._notes)))
            _log.info("", extra={"ran": ran, "notes": notes, "idle": self._idle})


@contextlib.contextmanager
def run(what: str, index_path: Path | None = None) -> Iterator[Run]:
    """A run of ``what``. It is written down when it ends, if it said what it :meth:`~Run.did`, or raised."""
    this = Run(what, index_path)
    try:
        yield this
    except BaseException as exc:
        this.failed(exc)
        raise
    finally:
        this.write()


def _where(index_path: Path | None) -> str:
    """The index, unless it is where siftd has it when nobody says anything. What whoever runs siftd has in their config
    is not asked: ``--config`` may name another, and then nothing goes by theirs."""
    at = str(index_path.absolute()) if index_path is not None else ""
    return "" if at == str((data_dir() / "index.db").absolute()) else at


_BY_THEMSELVES = ("backup", "capture", "ingest", "pull", "push", "rebuild", "receive")  # by a timer or a server
_OF_ITS_OWN = ("backup", "pull", "push")  # each of these for one folder or server


def last_runs(index_path: Path) -> list[dict[str, Any]]:
    """How each kind of run that nobody may be looking at went the last time on this index, and when one last went well:
    the latest first."""
    last: dict[str, Ran] = {}
    went_well: dict[str, datetime] = {}
    on = _plain(_where(index_path))
    for number in reversed(range(_MAX_FILES)):
        file = Path(f"{log_file()}{f'.{number}' if number else ''}")
        try:
            lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for ran in filter(None, map(Ran.read, lines)):
            kind = ran.what.split(" ")[0]
            if ran.on != on or kind not in _BY_THEMSELVES:
                continue
            key = ran.what if kind in _OF_ITS_OWN else kind
            last[key] = ran
            if ran.ended == "ok":
                went_well[key] = ran.last or ran.at
    return [
        {
            "what": ran.what,
            "at": (ran.last or ran.at).isoformat(),
            "ended": ran.ended,
            "said": ran.said,
            "went_well_at": went_well[key].isoformat() if key in went_well else None,
        }
        for key, ran in sorted(last.items(), key=lambda entry: entry[1].last or entry[1].at, reverse=True)
    ]


def not_begun(what: str, why: str, index_path: Path | None = None) -> None:
    """A run that can say nothing itself: it did not begin, or was killed."""
    this = Run(what, index_path)
    this.failed(NotBegun(why))
    this.write()


def _numbers(answer: object) -> Counter[str]:
    """Every number in ``answer`` by its name, and how long each list is; nothing in it that is written in words."""
    found = Counter[str]()
    if is_dataclass(answer) and not isinstance(answer, type):
        answer = {field.name: getattr(answer, field.name) for field in fields(answer)}
    for key, value in answer.items() if isinstance(answer, Mapping) else ():
        name = str(key)
        if isinstance(value, int) and not isinstance(value, bool):
            found[name] += value
        elif isinstance(value, Mapping):
            found.update(_numbers(value))
        elif isinstance(value, (list, tuple)):
            found[name] += len(value)
            for one in value:
                found.update(_numbers(one))
    return found


def why(exc: BaseException) -> str:
    """What went wrong, without what a message may quote: sqlite and json show what they stumbled over."""
    if said := getattr(exc, "said", None):
        return str(said)
    if isinstance(exc, _IN_WORDS):
        return str(exc)
    kind = type(exc).__name__
    if isinstance(exc, OSError) and exc.strerror:
        return f"{kind}: {exc.strerror}{f': {exc.filename}' if exc.filename else ''}"
    if isinstance(code := getattr(exc, "code", None), str):  # as rawcask has it
        kind = f"{kind} {code}"
    return f"{kind}{_place(exc)}"


def _place(exc: BaseException) -> str:
    ours, at = Path(siftd.__file__).parent, ""
    trace = exc.__traceback__
    while trace is not None:
        file = Path(trace.tb_frame.f_code.co_filename)
        if file.is_relative_to(ours) and file != Path(__file__):
            at = f" at {file.relative_to(ours)}:{trace.tb_lineno}"
        trace = trace.tb_next
    return at
