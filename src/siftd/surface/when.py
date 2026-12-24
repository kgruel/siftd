"""Days and times by the clock of the machine siftd runs on, which a person and their agents go by.

The index keeps instants in UTC, and so does whoever asks a server, which knows nobody's clock. The command line and
MCP run where the asker is: "2026-12-15" is that day there, and what is printed is the time it was there.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta, tzinfo

_FORMS = "write 2026-12-15, 2026-12-15T10:00, today, yesterday, 7d or 2w"
_AGO = re.compile(r"(\d+)([dw])")


def bound(value: str | None, zone: tzinfo, *, today: date | None = None) -> str | None:
    """The instant that ``value``, a day or a time by the clock of ``zone``, begins at, as the index takes it. A time
    that says its own zone is read in that one."""
    if not value or not (raw := value.strip()):
        return None
    try:
        if (day := _day(raw.lower(), today or datetime.now(zone).date())) is not None:
            began = datetime.combine(day, time(), zone)
        else:
            began = datetime.fromisoformat(raw)
            began = began.replace(tzinfo=zone) if began.tzinfo is None else began
        return began.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{raw!r} is no day or time siftd knows: {_FORMS}") from exc


def _day(said: str, today: date) -> date | None:
    if said in ("today", "yesterday"):
        return today - timedelta(days=int(said == "yesterday"))
    if ago := _AGO.fullmatch(said):
        return today - timedelta(days=int(ago[1]) * (7 if ago[2] == "w" else 1))
    return date.fromisoformat(said) if len(said) == len("2026-12-15") else None


def told(stamp: str | None, zone: tzinfo) -> str:
    """A stamp of the index by the clock of ``zone``, to the minute; ``""`` where there is none."""
    if not stamp:
        return ""
    at = datetime.fromisoformat(stamp)
    return (at.replace(tzinfo=UTC) if at.tzinfo is None else at).astimezone(zone).strftime("%Y-%m-%d %H:%M")


__all__ = ["bound", "told"]
