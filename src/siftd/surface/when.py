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


def told(stamp: str | None, zone: tzinfo, *, zone_too: bool = False) -> str:
    """A stamp of the index by the clock of ``zone``, to the minute; ``""`` where there is none. ``zone_too`` says
    which clock that is, for a time that stands alone."""
    if not stamp:
        return ""
    at = datetime.fromisoformat(stamp)
    at = (at.replace(tzinfo=UTC) if at.tzinfo is None else at).astimezone(zone)
    return at.strftime("%Y-%m-%d %H:%M %Z" if zone_too else "%Y-%m-%d %H:%M")


def ago(seconds: float) -> str:
    """How long ago something was, roughly: "just now", "5 min ago", "3 h ago", "2 days ago"."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // (24 * 60)} days ago"


def lately(stamp: str, zone: tzinfo, *, now: datetime | None = None) -> str:
    """When something was, for whoever wants to know how recent it is: "5 min ago", "yesterday 22:10", or the day."""
    now, at = now or datetime.now(zone), datetime.fromisoformat(stamp).astimezone(zone)
    days, seconds = (now.date() - at.date()).days, now.timestamp() - at.timestamp()
    if days <= 0 or seconds < 6 * 3600:  # right after midnight, what was before it is as recent as ever
        return ago(seconds)
    return f"yesterday {at:%H:%M}" if days == 1 else f"{at:%Y-%m-%d %H:%M}"


__all__ = ["ago", "bound", "lately", "told"]
