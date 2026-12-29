"""Reading the logs of a store in a process of its own, so that a log nobody can read costs only itself.

A log is what a harness wrote that day, or what somebody pushed. It may make no sense to harnesslog, need more memory
than the machine has, or keep its reader busy for ever. So it is read by another process, one log after the other, and
whatever becomes of that, a refusal, no more memory, a time that ran out, a crash, is said of this one log: it is left
out of the index with a name for what happened (:class:`siftd.index.fingerprints.Unread`), and the run goes on with the
next. The reader answers when it has the whole of a log, so nothing is ever taken from half of one.

What is of the machine is no log's fault and stops the run: a full disk, no more files to open, a reader that does not
start. A run that is killed itself says nothing of any log, and the next one begins as it did.
"""

from __future__ import annotations

import atexit
import contextlib
import errno
import math
import os
import pickle
import resource
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from multiprocessing import Pipe
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from rawcask import Address, Reader, Span, VaultError

from siftd.capture.vault import RAN_OUT, find_erased_copies
from siftd.index.fingerprints import (
    DecodedVaultSource,
    Log,
    Unread,
    decode_vault_source,
    erased_source,
    reading,
    require_vault,
    unread_because,
    unread_source,
)
from siftd.index.folds import FoldedSession
from siftd.index.schema import insert_folded_session, insert_workspace, open_staging_index
from siftd.pricing import PricingTable
from siftd.progress import Step, each, nobody

#: The seconds a log may take, besides those for its size, which are a good twice what the slowest kinds take on a
#: machine of 2024: a database or a file of short records only. Each log that the reader did not come back from halves
#: them for the others of the same store, down to one.
PATIENCE = 60.0
_BYTES_A_SECOND, _LINES_A_SECOND = 1 << 19, 1 << 12
#: The seconds that all logs of an account may take together in a run, so that nobody waits for long behind another's;
#: the rest of them wait for another day. A log can say much more than its owner had to send, so there is a second more
#: for so many bytes that are stored of them, which is several times what they take to read.
ACCOUNT_SECONDS = 300.0
_STORED_A_SECOND = 1 << 17
#: The share of the machine's memory, or of what it was given of it, that the reader may take. The run that asked holds
#: what one conversation comes to, a part of what its log took to read.
MEMORY_SHARE = 0.5
_LEAN = 1 << 29  # bytes: a reader that has grown to more, or to half of what it may take, gives way to a new one
_IDLE = 10.0  # seconds it stays for the next run of the same process
_ROOM = 1 << 28  # bytes: less is a full disk, and the copy of a log and what is said in it have to leave as much
_SESSIONS = "sessions"  # the file it leaves them in


@dataclass(frozen=True, slots=True)
class _Asked:
    """What the reader is to read: a log."""

    log: Log
    account: str | None
    seconds: float
    folder: Path  # for what it needs on disk, and for the sessions it finds
    pricing: PricingTable | None  # None for the same as before
    began: float = field(default_factory=time.monotonic)


@dataclass(frozen=True, slots=True)
class _AskedForCopies:
    """Or what is still to be erased in a vault, as it was erased in another copy."""

    vault_dir: Path
    seconds: float


@dataclass(frozen=True, slots=True)
class _Raised:
    """An exception that no single log is to answer for. Not every one of them survives being sent as it is."""

    kind: type[Exception]
    args: tuple[Any, ...]

    @classmethod
    def by(cls, exc: Exception) -> _Raised:
        if isinstance(exc, VaultError):
            return cls(VaultError, (exc.code, str(exc).removeprefix(f"{exc.code}: ")))
        if isinstance(exc, OSError):
            return cls(OSError, (exc.errno, exc.strerror, exc.filename))
        return cls(ValueError, (type(exc).__name__,))


class LogReader:
    """Reads logs for one run, which gives it a ``folder`` of its own for as long. To be used as a context manager: the
    process ends with it, or shortly after."""

    def __init__(self, folder: Path, step: Step = nobody) -> None:
        self._folder, self._step = folder, step
        self._process: _Process | None = None
        self._lost: Counter[str | None] = Counter()  # logs that the reader did not come back from, by account
        self._left: dict[str | None, float] = {None: math.inf}  # seconds; behind one's own logs waits nobody else
        self._counted: set[tuple[str | None, str]] = set()  # chunks of an account that it was given time for
        self._asked = 0
        self.given = 0  # bytes: what all the sessions it read come to

    def __enter__(self) -> LogReader:
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._process is not None:
            self._process.let_go()

    def erased_copies(self, vault_dir: Path) -> tuple[list[Span], list[Address]]:
        """:func:`siftd.capture.vault.find_erased_copies`, which reads logs line by line, and a log may have been
        written anew any number of times. TimeoutError when the reader does not come back from that."""
        asked = _AskedForCopies(vault_dir, 2 * PATIENCE)
        self._send(asked)
        try:
            return self._receive(asked)[0]
        except _Gone:
            said = "there was not the time or the memory to look for what was erased in every other copy of it"
            raise TimeoutError(errno.ETIMEDOUT, said, str(vault_dir)) from None

    def read(
        self, logs: Iterable[Log], pricing: PricingTable, *, account: str | None, of: int = 0
    ) -> Iterator[DecodedVaultSource]:
        """What each of ``logs`` of ``account`` comes to, in order. The sessions of one are to be taken before the next
        is asked for; the process reads that one meanwhile. ``of``: how many there are, for whoever looks on."""
        following = each(logs, self._step, "reading logs", of=of)
        ahead = self._begin(next(following, None), pricing, account)
        while ahead is not None:
            asked, told = ahead
            read = told or self._finish(asked)
            ahead = self._begin(next(following, None), pricing, account)
            if isinstance(read, Unread):
                yield unread_source(asked.log, read, account=account)
            elif read.status == "live":
                yield replace(read, sessions=_kept(asked.folder))
            else:
                yield read
            shutil.rmtree(asked.folder, ignore_errors=True)

    def _begin(
        self, log: Log | None, pricing: PricingTable, account: str | None
    ) -> tuple[_Asked, DecodedVaultSource | Unread | None] | None:
        """Have the process begin with ``log``; or what can be said of it without reading it."""
        if log is None:
            return None
        told: DecodedVaultSource | Unread | None = erased_source(log) or log.unread
        seconds = self._seconds_for(log, account) if told is None else 0.0
        self._asked += 1
        folder = self._folder / f"log-{self._asked}"
        asked = _Asked(log, account, seconds, folder, pricing)
        if told is None and not seconds:
            told = Unread("not-tried", "daily")
        elif told is None:
            folder.mkdir()
            self._send(asked)
        return asked, told

    def _seconds_for(self, log: Log, account: str | None) -> float:
        """How long the process may be busy with ``log``; 0 when there is no time left for those of ``account``."""
        gen = log.generation
        size, lines = (gen.through_byte, gen.through_line) if gen is not None else (0, 0)
        seconds = max(PATIENCE * 0.5 ** self._lost[account], 1.0) + size / _BYTES_A_SECOND + lines / _LINES_A_SECOND
        stored = 0
        for sha in {chunk.sha256 for chunk in gen.chunks} if gen is not None else ():
            if (account, sha) not in self._counted:
                self._counted.add((account, sha))
                with contextlib.suppress(OSError):  # Whoever reads the log will say so.
                    stored += (log.vault_dir / "chunks" / sha[:2] / f"{sha}.zst").stat().st_size
        left = self._left[account] = self._left.get(account, ACCOUNT_SECONDS) + stored / _STORED_A_SECOND
        return min(seconds, left) if left >= 1 else 0.0

    def _finish(self, asked: _Asked) -> DecodedVaultSource | Unread:
        try:
            answer: DecodedVaultSource | Unread
            answer, took = self._receive(asked)
        except _Gone as gone:
            answer = Unread("out-of-time" if gone.out_of_time else "died", "daily")
            took = min(asked.seconds, time.monotonic() - asked.began)
            self._lost[asked.account] += 1
        self._left[asked.account] -= took
        if isinstance(answer, DecodedVaultSource):
            self.given += (asked.folder / _SESSIONS).stat().st_size
        elif answer.again == "always":  # The files of this log are at fault, and not all there are?
            with reading(asked.account, asked.log.vault_dir):
                require_vault(asked.log.vault_dir)
        return answer

    def _send(self, asked: _Asked | _AskedForCopies) -> None:
        if self._process is None:
            self._process = _Process.at_hand()
        self._process.send(asked)

    def _receive(self, asked: _Asked | _AskedForCopies) -> tuple[Any, float]:
        """The answer to ``asked``, which was sent last, and the seconds the process was busy with it; :class:`_Gone`
        when there never will be one."""
        while True:
            assert self._process is not None
            try:
                answer = self._process.receive()
            except _Gone as gone:
                self._process = None
                if not gone.before_reading:
                    raise
                self._send(asked)
                continue
            if isinstance(answer[0], _Raised):
                raise answer[0].kind(*answer[0].args)
            return answer


def _kept(folder: Path) -> Iterator[FoldedSession]:
    """The sessions the process has left in ``folder``, one at a time."""
    with (folder / _SESSIONS).open("rb") as kept, contextlib.suppress(EOFError):
        while True:
            yield pickle.load(kept)


class _Gone(Exception):
    """The process ended: by itself, as it does between two logs, or while it read."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.before_reading, self.out_of_time = status == 0, status == -signal.SIGALRM


class _Process:
    """The reader as whoever asks it sees it. One that is let go of stays a while for the next run in this process."""

    _spare: list[_Process] = []

    def __init__(self, memory: int) -> None:
        self._pipe, theirs = Pipe()
        self._memory, self._busy = memory, False
        self._pricing: PricingTable | None = None  # what it was told last
        nowhere = subprocess.DEVNULL
        with theirs:
            run = f"from siftd.index.reading import answer; answer({theirs.fileno()}, {memory})"
            self._popen = subprocess.Popen(
                [sys.executable, "-P", "-c", run],
                env={**os.environ, "OPENBLAS_NUM_THREADS": "1"},  # What numpy sets aside for each is not for logs.
                stdin=nowhere,
                stdout=nowhere,
                stderr=nowhere,
                pass_fds=[theirs.fileno()],
            )
        try:
            self._pipe.recv()
        except (EOFError, OSError) as exc:
            self._pipe.close()
            raise RuntimeError(f"the process that reads logs did not start (status {self._popen.wait()})") from exc

    @classmethod
    def at_hand(cls) -> _Process:
        memory = int(machine_memory() * MEMORY_SHARE)
        with contextlib.suppress(IndexError):
            if (spare := cls._spare.pop())._memory == memory:
                return spare
            spare.end()
        return cls(memory)

    def let_go(self) -> None:
        if self._busy or self._spare:
            self.end()
        else:
            self._spare.append(self)

    def send(self, asked: _Asked | _AskedForCopies) -> None:
        self._busy = True
        if isinstance(asked, _Asked):
            known, self._pricing = self._pricing, asked.pricing
            asked = replace(asked, pricing=None) if asked.pricing is known else asked
        with contextlib.suppress(ConnectionError):  # It is gone, as whoever waits for its answer will hear.
            self._pipe.send(asked)

    def receive(self) -> Any:
        try:
            answer = self._pipe.recv()
        except (EOFError, ConnectionError):
            self._pipe.close()
            raise _Gone(self._popen.wait()) from None
        self._busy = False
        return answer

    def end(self) -> int:
        self._pipe.close()
        self._popen.kill()
        return self._popen.wait()


@atexit.register
def _end_spare() -> None:
    while _Process._spare:
        _Process._spare.pop().end()


def answer(handle: int, memory: int) -> None:
    """What the process does: read what it is asked for, until nobody asks. It says that it is there first."""
    pipe: Connection = Connection(handle)
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is for the run, which ends this one.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGALRM])
    _confine(memory)
    trial = open_staging_index(None)
    pipe.send(None)
    pricing = None
    vaults: dict[Path, Reader] = {}
    while pipe.poll(_IDLE):
        try:
            asked: _Asked | _AskedForCopies = pipe.recv()
        except EOFError:
            return
        # Nothing in a log can keep the alarm from ending the process: no handler of ours has to run.
        signal.setitimer(signal.ITIMER_REAL, asked.seconds)
        began = time.process_time()
        if isinstance(asked, _Asked):
            pricing = asked.pricing or pricing
            assert pricing is not None
            said = _read(asked, vaults, pricing, trial)
        else:
            said = _look_for_copies(asked)
        signal.setitimer(signal.ITIMER_REAL, 0)
        pipe.send((said, time.process_time() - began))
        del asked, said
        if _most_taken() > min(_LEAN, memory // 2):
            return


def _most_taken() -> int:
    """The most bytes of memory that this process has had. On Linux getrusage says at least what the process had that
    started it, as that goes through fork and exec: started from a large one, a reader would be large from the start."""
    with contextlib.suppress(OSError):
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) * 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)


def _confine(memory: int) -> None:
    """Let a log that needs more than ``memory`` fail in here, before the kernel picks somebody to kill for it; and if
    it has to, let it be this process. macOS knows neither, and swaps until the time is up."""
    with contextlib.suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("1000")
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_DATA, (memory, memory))


def machine_memory() -> int:
    """The bytes of memory there are: the machine's, or less where the control group of this process has less."""
    most = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    with contextlib.suppress(OSError, ValueError):
        top = Path("/sys/fs/cgroup")
        group = top / Path("/proc/self/cgroup").read_text().rpartition("0::/")[2].strip()
        for place in (group, *group.parents):
            if not place.is_relative_to(top):
                break
            with contextlib.suppress(OSError, ValueError):  # "max", or no such file at the top
                most = min(most, int((place / "memory.max").read_text()))
    return most


def _look_for_copies(asked: _AskedForCopies) -> tuple[list[Span], list[Address]] | _Raised:
    try:
        spans, unsure = find_erased_copies(Reader(asked.vault_dir))
        if unsure:
            require_vault(asked.vault_dir)
        return spans, unsure
    except Exception as exc:
        return _Raised.by(exc)


def _read(
    asked: _Asked, vaults: dict[Path, Reader], pricing: PricingTable, trial: sqlite3.Connection
) -> DecodedVaultSource | Unread | _Raised:
    """Read a log and leave its sessions in the folder; or why nobody can."""
    log, free = asked.log, shutil.disk_usage(asked.folder).free
    if free < _ROOM:
        return _Raised(OSError, (errno.ENOSPC, f"less than {_ROOM >> 20} MB are free", str(asked.folder.parent)))
    if log.generation is not None and 2 * log.generation.through_byte > free - _ROOM:
        return Unread("no-room", "daily")
    tempfile.tempdir = str(asked.folder)
    try:
        vault = vaults.get(log.vault_dir) or vaults.setdefault(log.vault_dir, Reader(log.vault_dir))
        decoded = decode_vault_source(vault, log, pricing, account=asked.account)
        with (asked.folder / _SESSIONS).open("wb") as kept:
            for folded in decoded.sessions:
                _try_rows(trial, folded)
                pickle.dump(folded, kept, protocol=pickle.HIGHEST_PROTOCOL)
                del folded
        return replace(decoded, sessions=())
    except Exception as exc:
        return _Raised.by(exc) if isinstance(exc, OSError) and exc.errno in RAN_OUT else unread_because(exc)


def _try_rows(trial: sqlite3.Connection, folded: FoldedSession) -> None:
    """Raise what a table would when it cannot hold ``folded``: half a surrogate pair, say, or a number too large."""
    try:
        if folded.workspace is not None:
            insert_workspace(trial, folded.workspace)
        insert_folded_session(trial, folded)
    finally:
        trial.rollback()
    for text in (part.text for part in (*folded.search_units, *folded.search_chunks)):
        text.encode()
