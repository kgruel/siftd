"""How an exchange (:mod:`siftd.capture.exchange`) is written in JSON, for the server and its client alike.

What comes in is checked for its shape here, and for what it says by the store that takes it in. A chunk is not JSON:
it goes over as it is kept.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from siftd.capture.exchange import (
    MAX_ABOUT_ALL,
    MAX_CHUNK,
    PARCEL_LOG_BYTES,
    Damaged,
    Diverged,
    ExchangeError,
    Held,
    Misplaced,
    Parcel,
    StandIn,
    Tail,
    TooLarge,
    Unexplained,
)

#: What a server and a client must have in common. Up to siftd 0.17 it was 1, and that client goes no further when it
#: is told a higher number: it says to upgrade.
PROTOCOL = 2

#: The most bytes that a machine sends in one request, and a server reads. In a parcel each byte of a log takes two at
#: most, since no line of JSON has a control character in it, and the chunks that it names are named once more beside
#: it. A question names :data:`siftd.surface.remote.ASKED_AT_ONCE` logs, whose paths are 4096 characters at most. And
#: what does not pack grows by a 256th.
MAX_PARCEL, MAX_QUESTION, MAX_PACKED = 4 * PARCEL_LOG_BYTES, 1 << 21, MAX_CHUNK + (MAX_CHUNK >> 7)

#: And the most that a machine reads of an answer that is none of these. What is held of a device comes at once, in some
#: 150 bytes a log: this is enough for 100,000 conversations captured on one machine. A log of tags or of erasures comes
#: whole. Anything else is a few names or words. JSON may take twenty times its size in memory, so no more than that.
MAX_HELD, MAX_WHOLE, MAX_WORDS = 1 << 26, 2 * MAX_ABOUT_ALL + MAX_PARCEL, 1 << 20

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_REFUSALS: dict[str, type[ExchangeError]] = {
    "diverged": Diverged,
    "damaged": Damaged,  # before what it is one of
    "unexplained": Unexplained,
    "too-large": TooLarge,
    "misplaced": Misplaced,
    "exchange": ExchangeError,
}


def _shaped(ok: object, what: str) -> None:
    if not ok:
        raise ExchangeError(f"{what} is not in the form this siftd reads")


def _held(raw: Any) -> Held:
    _shaped(isinstance(raw, list) and len(raw) == 2, "what is held of a log")
    size, sha256 = raw
    _shaped(type(size) is int and size >= 0 and _is_sha256(sha256), "what is held of a log")
    return Held(size, sha256)


def _is_sha256(raw: object) -> bool:
    return isinstance(raw, str) and _SHA256.match(raw) is not None


def held_to_json(held: Mapping[str, Held]) -> dict[str, Any]:
    return {log: [there.size, there.sha256] for log, there in held.items()}


def held_from_json(raw: Any) -> dict[str, Held]:
    _shaped(isinstance(raw, dict), "what is held of a device")
    return {log: _held(there) for log, there in raw.items()}


def parcel_to_json(parcel: Parcel) -> dict[str, Any]:
    """The logs go over as text: they are lines of JSON, and come back as the same bytes."""
    try:
        return {
            "tails": [
                {
                    "log": tail.log,
                    "after": [tail.after.size, tail.after.sha256],
                    "data": tail.data.decode("utf-8"),
                    "chunks": list(tail.chunks),
                    "stand_ins": [list(one) for one in tail.stand_ins],
                }
                for tail in parcel.tails
            ]
        }
    except UnicodeDecodeError as exc:
        raise ExchangeError("a log is not written in UTF-8") from exc


def parcel_from_json(raw: Any) -> Parcel:
    _shaped(isinstance(raw, dict) and isinstance(raw.get("tails"), list), "a parcel")
    return Parcel(tuple(_tail(tail) for tail in raw["tails"]))


def _tail(raw: Any) -> Tail:
    _shaped(isinstance(raw, dict), "the end of a log")
    log, data, chunks, stand_ins = raw.get("log"), raw.get("data"), raw.get("chunks"), raw.get("stand_ins")
    _shaped(isinstance(log, str) and isinstance(data, str), "the end of a log")
    _shaped(isinstance(chunks, list) and all(map(_is_sha256, chunks)), "the chunks of a log")
    _shaped(isinstance(stand_ins, list), "what stands in for chunks of a log")
    try:
        return Tail(log, _held(raw.get("after")), data.encode("utf-8"), tuple(chunks), tuple(map(_stand_in, stand_ins)))
    except UnicodeEncodeError as exc:  # half a surrogate pair, which JSON can spell and no file holds
        raise ExchangeError("a log is not written in UTF-8") from exc


def _stand_in(raw: Any) -> StandIn:
    _shaped(isinstance(raw, list) and len(raw) == 3, "what stands in for a chunk")
    generation, first_line, sha256 = raw
    _shaped(_is_place(generation) and _is_place(first_line) and _is_sha256(sha256), "what stands in for a chunk")
    return StandIn(generation, first_line, sha256)


def _is_place(raw: Any) -> bool:
    return type(raw) is int and raw > 0


def refusal_to_json(exc: ExchangeError) -> dict[str, str]:
    return {"error": str(exc), "kind": next(kind for kind, cls in _REFUSALS.items() if isinstance(exc, cls))}


def refusal_from_json(raw: Any) -> ExchangeError | None:
    """The refusal a side answered with, to be raised here as that side raised it; None for any other answer."""
    if isinstance(raw, dict) and isinstance(raw.get("error"), str) and raw.get("kind") in _REFUSALS:
        return _REFUSALS[raw["kind"]](raw["error"])
    return None
