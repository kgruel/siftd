"""A list of conversations as columns: the row form's facts, one array a field, for a page that wants them all.

:func:`encode_columns` takes the rows :func:`siftd.index.query.list_conversations` answers with every ``visible``
value on, and leaves out only what the page does not keep (``responses``, ``token_coverage``, ``came_from``, an opening
past the few words that tell a machine's run). ``ui/lib/columns.ts`` reads it back; the two are held together by one
property (``ui/tests/columns.test.ts``, which runs this file): ``decodeColumns(encode(rows))`` equals
``rows.map(toConversation)``. A change to the shape changes :data:`COLUMNS_VERSION`, here and there, in one commit.

Most of the row form's bytes are facts its other fields already say, so a column holds what is left:

- a repeated value is written once, and each row says how far back from the newest it stands;
- an instant is its distance from the row before, an end its distance from the beginning;
- a parent in the list is its place in the list;
- a folder is one account's: its path, its remote and whose it is are each written once a folder, and a path that two
  people have is there twice;
- a sum of other columns is not sent at all (``None``) while it holds in every row;
- a dollar is what its tokens at its model's rate do not come to: 0 for nearly every row, and never a rounding
  lost, because the encoder does the reader's own sum and sends the difference.

Standard library only, and runnable by path: ``python3 columns.py < rows.json`` turns a JSON list of rows into a
JSON object of columns. That is how the UI's stand-in servers and its tests speak this encoding without a second
encoder.
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter
from collections.abc import Hashable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from itertools import islice
from typing import Any

COLUMNS_VERSION = 5

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MS = timedelta(milliseconds=1)
_ID_CHARS = 26
_STEM = 60

# What the four parts of a cost are charged on, in the order `rates` and `paid` hold them.
_RATE_SAMPLE = 200
_PARTS = ("cost_uncached_input", "cost_cache_read", "cost_cache_write", "cost_output")


def _ms(instant: str | None) -> int | None:
    """Whole milliseconds since the epoch, cut as ``Date.parse`` cuts them (never through a float)."""
    return None if not instant else (datetime.fromisoformat(instant) - _EPOCH) // _MS


def _micro(dollars: float | None) -> int | None:
    """Dollars as whole micro-dollars, which is all the fold keeps of them."""
    return None if dollars is None else round(dollars * 1e6)


def _ids(ids: list[str]) -> list[str] | str:
    """Session ids are 15 random bytes in base32, a quarter of the answer: end to end, they cost no more than that."""
    if ids and all(len(i) == _ID_CHARS and i.startswith("s_") for i in ids):
        return "".join(i[2:] for i in ids)
    return ids


def _stem(text: str) -> str:
    """How an opening begins, or ``''`` for one shorter than that, counted as the reader counts: in UTF-16 units."""
    long = len(text) >= _STEM or len(text.encode("utf-16-le", "surrogatepass")) >= 2 * _STEM
    return text[:_STEM] if long else ""


def _stems(rows: Sequence[Mapping[str, Any]]) -> Iterable[str | None]:
    """Each row's stem; None where its title's is the same, as nearly every one is."""
    for r in rows:
        stem = _stem(r.get("opening") or "")
        yield None if stem == _stem(r.get("title") or "") else stem


def _words(values: Iterable[Hashable]) -> list[Any]:
    """A column of repeated values: ``[each value once, in order of appearance; which of them each row has]``.

    Which is counted back from the newest seen: 0 is one not seen before, 1 the newest, 2 the one before it. A run of
    like rows is then a run of like numbers, however far down the list it stands.
    """
    places: dict[Hashable, int] = {}
    back: list[int] = []
    for value in values:
        seen = len(places)
        back.append(seen - places.setdefault(value, seen))
    return [list(places), back]


def _tallies(rows: Iterable[Mapping[str, int]]) -> list[Any]:
    """A column of small counters: ``[names; each set of them once: how many, then their places in names; which set each
    row has; each row's counts]``. Which is counted back, as in :func:`_words`.

    A row's counters come in the order of their names' places, not of their counts: like rows then read alike.
    """
    places: dict[str, int] = {}
    sets: dict[tuple[int, ...], int] = {}
    back: list[int] = []
    counts: list[int] = []
    for tally in rows:
        held = sorted((places.setdefault(name, len(places)), count) for name, count in tally.items())
        seen = len(sets)
        back.append(seen - sets.setdefault(tuple(place for place, _ in held), seen))
        counts.extend(count for _, count in held)
    return [list(places), [len(names) for names in sets], [place for names in sets for place in names], back, counts]


def _unless(said: list[int], derived: list[int]) -> list[int] | None:
    """A column the reader can derive: nothing when that is right in every row, else the column itself."""
    return None if said == derived else said


def _at_rate(tokens: int, rate: float) -> int:
    """Micro-dollars for ``tokens`` at ``rate`` dollars a million, to the nearest: the reader's sum, to the bit."""
    return math.floor(tokens * rate + 0.5)


def _rate(charged: Iterable[tuple[int, int | None]]) -> float:
    """The commonest dollars a million tokens in the first of some ``(tokens, micro-dollars)`` (0 when none says)."""
    said = (round(micro / tokens, 3) for tokens, micro in charged if micro and tokens)
    seen = Counter(islice(said, _RATE_SAMPLE))
    return seen.most_common(1)[0][0] if seen else 0


def _dollars(rows: Sequence[Mapping[str, Any]], tokens: Sequence[Sequence[int]]) -> dict[str, list[Any]]:
    """The six dollar columns, each as what is left once its tokens are paid for at its model's rate."""
    paid = [[_micro(r.get(key)) for r in rows] for key in _PARTS]
    of_model: dict[str | None, list[int]] = {}
    for i, r in enumerate(rows):
        of_model.setdefault(r.get("model"), []).append(i)
    # One row a model, in the order the model column names them.
    rates = [
        [_rate((part[i], spent[i]) for i in mine) for part, spent in zip(tokens, paid, strict=True)]
        for mine in of_model.values()
    ]
    charged: list[list[float]] = [[0.0] * len(rows) for _ in _PARTS]
    for rate, mine in zip(rates, of_model.values(), strict=True):
        for column, dear in zip(charged, rate, strict=True):
            for i in mine:
                column[i] = dear
    over = [
        [None if m is None else m - _at_rate(t, rate) for t, rate, m in zip(part, column, spent, strict=True)]
        for part, column, spent in zip(tokens, charged, paid, strict=True)
    ]
    parts = [[m or 0 for m in spent] for spent in paid]
    whole = [
        None if (total := r.get("cost")) is None else round(total * 1e6) - a - b - c - d
        for r, a, b, c, d in zip(rows, *parts, strict=True)
    ]
    # What the cached tokens would have cost uncached, less what they did cost.
    saved = [
        None
        if (dividend := row.get("cache_dividend")) is None
        else round(dividend * 1e6) - (_at_rate(r + w, rate) - from_cache - to_cache)
        for row, r, w, rate, from_cache, to_cache in zip(
            rows, tokens[1], tokens[2], charged[0], parts[1], parts[2], strict=True
        )
    ]
    return {"rates": rates, "paid": over, "cost": whole, "dividend": saved}


def encode_columns(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """``rows`` as columns, in the rows' order. ``ui/lib/columns.ts`` is the reader."""
    ids = [r["id"] for r in rows]
    place = {sid: i for i, sid in enumerate(ids)}
    began = [_ms(r.get("started_at")) or 0 for r in rows]
    ended = [_ms(r.get("ended_at")) for r in rows]
    entered, output = [r["input_tokens"] for r in rows], [r["output_tokens"] for r in rows]
    read = [r["cache_read_tokens"] or 0 for r in rows]
    written = [r["cache_creation_tokens"] or 0 for r in rows]
    written_5m = [r.get("cache_creation_5m_tokens") or 0 for r in rows]
    written_1h = [r.get("cache_creation_1h_tokens") or 0 for r in rows]
    # Below 0 where a harness counts its cache apart from its input.
    fresh = [i - r - w for i, r, w in zip(entered, read, written, strict=True)]
    failed = [r.get("tool_errors") or {} for r in rows]
    # A folder by whose it is and its path; what the rows of one say of its remote is one thing. A project is a
    # conversation's: two that ran in one folder may be in two.
    folder = [(r.get("owner"), r.get("workspace")) for r in rows]
    folders = dict(zip(folder, rows, strict=True))
    return {
        "v": COLUMNS_VERSION,
        "n": len(ids),
        "id": _ids(ids),
        "title": _words(r.get("title") or "" for r in rows),
        "stem": _words(_stems(rows)),
        "began": [a - b for a, b in zip([0, *began], began, strict=False)],
        "took": [None if e is None else e - a for a, e in zip(began, ended, strict=True)],
        "turns": [r["prompts"] + (1 if r.get("preamble") else 0) for r in rows],
        "workspace": [[path for _, path in folders], _words(folder)[1]],
        # One of each a folder, in the order the column above names them.
        "owner": [owner for owner, _ in folders],
        "remote": [r.get("git_remote") for r in folders.values()],
        "project": _words(r.get("project") for r in rows),
        "model": _words(r.get("model") for r in rows),
        "harness": _words(r.get("harness") for r in rows),
        "branch": _words(r.get("branch") for r in rows),
        "agent": _words(r.get("agent_type") for r in rows),
        "task": _words(r.get("agent_description") for r in rows),
        "links": _words(" ".join(sorted({ln["kind"] for ln in r.get("links") or ()})) for r in rows),
        "parent": [None if (p := r.get("parent_id")) is None else place.get(p, p) for r in rows],
        "tags": [r.get("tags") or [] for r in rows],
        "tools": _tallies(r.get("tool_calls") or {} for r in rows),
        "failed": _tallies(failed),
        "shell": _tallies(r.get("tool_tags") or {} for r in rows),
        "errors": _unless([r.get("error_count") or 0 for r in rows], [sum(f.values()) for f in failed]),
        "fresh": fresh,
        "read": read,
        "written": [w - a - b for w, a, b in zip(written, written_5m, written_1h, strict=True)],
        "written5m": written_5m,
        "written1h": written_1h,
        "output": output,
        "reasoning": [r.get("reasoning_tokens") or 0 for r in rows],
        "tokens": _unless([r["tokens"] for r in rows], [i + o for i, o in zip(entered, output, strict=True)]),
        **_dollars(rows, ([max(0, f) for f in fresh], read, written, output)),
    }


if __name__ == "__main__":
    json.dump(encode_columns(json.load(sys.stdin)), sys.stdout, ensure_ascii=False, separators=(",", ":"))
