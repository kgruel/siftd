"""Bringing the index up to date after a push, in a process of its own.

Reading sessions into the index keeps a processor busy, for minutes after somebody's first push, and in this process
every other request would wait. Several pushes at once are taken together. One that comes while an update runs is
taken by the next; what an update misses for any reason, the next one finds.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any

_log = logging.getLogger("siftd.serve")


class Refresher:
    """Runs ``command`` once pushes have been quiet for ``quiet`` seconds, or have gone on for ``patience``; and
    ``at_start``, for what came in while the server was down."""

    def __init__(
        self, command: Sequence[str], *, at_start: bool = False, quiet: float = 3.0, patience: float = 60.0
    ) -> None:
        self._command, self._quiet, self._patience = tuple(command), quiet, patience
        self._pushed = asyncio.Event()
        if at_start:
            self._pushed.set()

    def pushed(self) -> None:
        """Something came in. To be called on the server's event loop."""
        self._pushed.set()

    @contextlib.asynccontextmanager
    async def running(self, _app: Any) -> AsyncIterator[None]:
        """While the server runs, so does this. An update that is under way when the server stops is stopped too, and
        leaves the index as it was."""
        task = asyncio.create_task(self._run())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _run(self) -> None:
        while True:
            await self._pushed.wait()
            await self._until_quiet()
            try:
                await self._update()
            except OSError as exc:
                _log.error("the index was not updated after a push: %s", exc)

    async def _until_quiet(self) -> None:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(self._patience):
                while self._pushed.is_set():
                    self._pushed.clear()
                    await asyncio.sleep(self._quiet)
        self._pushed.clear()

    async def _update(self) -> None:
        process = await asyncio.create_subprocess_exec(
            *self._command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, said = await process.communicate()
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            await process.wait()
            raise
        if process.returncode:
            _log.error("the index was not updated after a push: %s", said.decode("utf-8", "replace").strip()[-500:])
