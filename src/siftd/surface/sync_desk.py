"""The server's end of a push or a pull: the store of each account, asked and answered in JSON.

Each method is one step of :class:`siftd.capture.exchange.Side`, and the machine that pushes or pulls makes them. An
account reaches its own store and no other; without sign-in there is one, the server's own.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Any, BinaryIO

from rawcask import normalize_device

from siftd.capture.exchange import Arriving, ExchangeError, Moved, Store, device_named
from siftd.capture.wire import (
    MAX_PACKED,
    MAX_PARCEL,
    MAX_QUESTION,
    PROTOCOL,
    held_from_json,
    held_to_json,
    parcel_from_json,
    parcel_to_json,
    refusal_to_json,
)
from siftd.index.query import damaged_logs
from siftd.paths import account_dirs

__all__ = [
    "MAX_PACKED",
    "MAX_PARCEL",
    "MAX_QUESTION",
    "PROTOCOL",
    "ExchangeError",
    "Moved",
    "SyncDesk",
    "refusal_to_json",
]


class SyncDesk:
    """The stores a server keeps. What a machine must not do raises :class:`ExchangeError`."""

    def __init__(
        self, *, vault_dir: Path, annotations_dir: Path, accounts_dir: Path, device: str, index_path: Path | None = None
    ) -> None:
        self._own, self._index = (vault_dir, annotations_dir), index_path
        self._accounts_dir, self._device = accounts_dir, normalize_device(device)
        self._stores: dict[str | None, Store] = {}

    def _store(self, account: str | None) -> Store:
        """One for each account, however many of its machines push at once: it knows what arrives of them all."""
        vault, annotations = self._own if account is None else account_dirs(self._accounts_dir, account)
        if account not in self._stores:
            damaged = partial(damaged_logs, self._index, account) if self._index is not None else frozenset
            self._stores.setdefault(account, Store(vault, annotations, self._device, damaged))
        return self._stores[account]

    def devices(self, account: str | None) -> dict[str, Any]:
        store = self._store(account)
        store.tidy()  # an exchange begins by asking this
        return {"device": self._device, "devices": store.devices()}

    def held(self, account: str | None, device: str) -> dict[str, Any]:
        """What is held of each log of ``device``."""
        return held_to_json(self._store(account).held(device))

    def lacking(self, account: str | None, device: str, theirs: Any) -> dict[str, Any]:
        """Of the logs in ``theirs``, by what a machine holds of each: what it lacks, as much as one parcel takes."""
        held = held_from_json(theirs)
        for parcel in self._store(account).parcels(device, held, list(held)):
            return parcel_to_json(parcel)
        return {"tails": []}

    def receive(self, account: str | None, device: str, raw: Any) -> tuple[dict[str, Any], Moved | None]:
        """Take a parcel in, or name the chunks that have to come first; and what came in, if anything did.

        No machine writes a log of the server's name: what is said there the server said, whom it was signed in as
        included.
        """
        if device_named(device) == self._device:
            raise ExchangeError(
                f"this server writes under the name {self._device!r} itself: give your machine another ([device] name "
                "in its config.toml)"
            )
        parcel = parcel_from_json(raw)
        store = self._store(account)
        size = sum(len(tail.data) for tail in parcel.tails) + store.waiting(parcel.chunks)
        lacking = store.receive(device, parcel)
        came_in = Moved.of(device_named(device), parcel, size) if parcel.tails and not lacking else None
        return {"lacking": list(lacking)}, came_in

    def open_chunk(self, account: str | None, sha256: str) -> BinaryIO:
        return self._store(account).open_chunk(sha256)

    def arriving(self, account: str | None, sha256: str) -> Arriving:
        return self._store(account).arriving(sha256)
