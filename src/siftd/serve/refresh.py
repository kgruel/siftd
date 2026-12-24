"""Bringing the index up to date after a push, and with this machine's own logs, in processes of their own.

Reading sessions into the index keeps a processor busy, for minutes after somebody's first push, and in this process
every other request would wait. Several pushes at once are taken together. One that comes while an update runs is
taken by the next. An update that fails, because the index is busy say, is tried again after a while. No log can keep
one busy for long (:mod:`siftd.index.reading`); one that does not end for whatever other reason is ended, and what it
has embedded by then the next one need not.

A new survey of the atlas takes longer than all the rest and changes nothing that is found or shown of a conversation.
So it is no part of an update, but a second process (:func:`siftd.index.update.make_due_survey`), beside whatever
update comes next.

This machine's logs are taken in by a clock: a third process captures them, and then an update is asked for, as for a
push. So neither a push nor an erasure waits for the logs. The clock starts anew when that is done. While the machine
sleeps it stands still: nothing piles up, and after it wakes the next run comes when the time that was left is over.
Where somebody else runs an ingest too, at the same time, neither waits: whoever comes later finds little left to do.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator, Sequence
from typing import Any

_log = logging.getLogger("siftd.serve")

# The three things it runs, each by what the log says of it when it fails, and when it goes well after that.
_CAPTURE = "this machine's logs were not taken in", "this machine's logs are taken in again"
_UPDATE = "the index was not updated", "the index is updated again"
_SURVEY = "the atlas was not surveyed", "the atlas is surveyed again"
# The same trouble has another path at each try, where it is met by a file made for the time being.
_PATH = re.compile(r"\S*/\S*")


class Refresher:
    """Runs ``command`` once pushes have been quiet for ``quiet`` seconds, or have gone on for ``patience``; and
    ``at_start``, for what came in before. One that fails is tried ``again`` after so many seconds at first, twice as
    many each time, and so many at most. One that takes more seconds than its ``limit`` has failed. When it is to end,
    or the server does, it has ``to_stop`` seconds to do so itself.

    ``capture`` is run first of all, and again ``every`` so many seconds after the update that follows it; never, with
    0. With it there is no other update ``at_start``: a first index would be made twice.

    ``survey`` is run after each update that went well, one at a time, with as many seconds of its own. Neither an
    update nor whoever waits for one waits for it. It has nothing to do unless an update found a survey due; one that
    fails is made after the next update.

    What fails is said once in the log and not at each try, and so is that it goes well again."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        survey: Sequence[str] = (),
        capture: Sequence[str] = (),
        every: float = 0.0,
        at_start: bool = False,
        quiet: float = 3.0,
        patience: float = 60.0,
        again: tuple[float, float] = (5.0, 900.0),
        limit: float = 12 * 3600.0,
        to_stop: float = 10.0,
    ) -> None:
        self._command, self._survey, self._quiet, self._patience = tuple(command), tuple(survey), quiet, patience
        self._capture, self._every = tuple(capture), every
        self._again, self._limit, self._to_stop = again, limit, to_stop
        self._pushed, self._hurry, self._went_well = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self._waiting: list[asyncio.Future[bool]] = []
        self._failing: dict[tuple[str, str], str] = {}  # what does not go well, and what was said of it
        if at_start and not every:
            self._pushed.set()

    @property
    def failed(self) -> bool:
        """Whether the last update did, or the last capture, so that the index lacks what came in since."""
        return not self._failing.keys().isdisjoint((_UPDATE, _CAPTURE))

    def pushed(self) -> None:
        """Something came in. To be called on the server's event loop."""
        self._pushed.set()

    async def updated(self) -> bool:
        """Have the index updated now, and wait for it: for an erasure, which must not be found any more once somebody
        was told that it is done. Whether it went well."""
        done = asyncio.get_running_loop().create_future()
        self._waiting.append(done)
        self._hurry.set()
        self._pushed.set()
        return await done

    @contextlib.asynccontextmanager
    async def running(self, _app: Any) -> AsyncIterator[None]:
        """While the server runs, so does this. An update that is under way when the server stops is stopped too, and
        leaves the index as it was; so does a survey."""
        tasks = [asyncio.create_task(run) for run in (self._run(), self._run_surveys(), self._run_clock())]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            for done in self._waiting:
                done.cancel()

    async def _run(self) -> None:
        soonest, latest = self._again
        wait: float | None = None  # until the next try, after one that failed
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._pushed.wait(), wait)
            await self._until_quiet()
            waiting, self._waiting = self._waiting, []
            went_well = False
            try:
                went_well = await self._does(self._command, _UPDATE)
            finally:
                for done in waiting:
                    if not done.done():
                        done.set_result(went_well)
            if went_well:
                self._went_well.set()
            wait = None if went_well else min(2 * wait if wait else soonest, latest)

    async def _run_surveys(self) -> None:
        while self._survey:
            await self._went_well.wait()
            self._went_well.clear()  # an update that goes well from now on may find one due that this one leaves out
            await self._does(self._survey, _SURVEY)

    async def _run_clock(self) -> None:
        while self._every:
            await self._does(self._capture, _CAPTURE)
            await self.updated()  # also after a capture that failed: it may have taken some in
            await asyncio.sleep(self._every)

    async def _until_quiet(self) -> None:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(self._patience):
                while self._pushed.is_set() and not self._hurry.is_set():
                    self._pushed.clear()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._hurry.wait(), self._quiet)
        self._pushed.clear()
        self._hurry.clear()

    async def _does(self, command: Sequence[str], what: tuple[str, str]) -> bool:
        """Whether ``command`` went well; if not, the log says of ``what`` it does that it was not done, and why."""
        not_done, again = what
        try:
            returned, said = await self._run_command(command)
        except OSError as exc:
            returned, said = 1, str(exc)
        if returned:
            why = _PATH.sub("", said)
            if self._failing.get(what) != why:
                _log.error("%s, and siftd goes on trying: %s", not_done, said.strip()[-500:])
            self._failing[what] = why
        elif self._failing.pop(what, None) is not None:
            _log.warning(again)
        return not returned

    async def _run_command(self, command: Sequence[str]) -> tuple[int, str]:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(self._limit):
                _, said = await process.communicate()
        except TimeoutError:
            await self._stop(process)
            return 1, f"it did not end within {self._limit:,.0f} seconds"
        except asyncio.CancelledError:
            await self._stop(process)
            raise
        return process.returncode or 0, said.decode("utf-8", "replace")

    async def _stop(self, process: asyncio.subprocess.Process) -> None:
        for stop in (process.terminate, process.kill):
            with contextlib.suppress(ProcessLookupError):
                stop()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), self._to_stop)
                return
