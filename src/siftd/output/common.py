"""Common formatting utilities for CLI output.

Shared by peek, query, search, and export commands.
"""

import re
from datetime import tzinfo
from pathlib import Path

from siftd.dateparse import to_utc
from siftd.domain.progress import ByteCount
from siftd.domain.search_types import MATCH_CLOSE, MATCH_OPEN
from siftd.domain.stats import ConversationTokenCoverage
from siftd.output.terminal import prefers_ascii as prefers_ascii
from siftd.output.terminal import should_use_ansi as should_use_ansi
from siftd.output.terminal import supports_unicode as supports_unicode
from siftd.output.terminal import term_width as term_width

_MATCH_RE = re.compile(re.escape(MATCH_OPEN) + r"(.*?)" + re.escape(MATCH_CLOSE), re.DOTALL)


def split_match_segments(text: str) -> list[tuple[str, bool]]:
    """Split FTS5 snippet text into ``(segment, is_match)`` runs.

    Matched terms arrive wrapped in the ``MATCH_OPEN``/``MATCH_CLOSE`` delimiters
    embedded in the data by the snippet() SQL. This yields the alternating literal
    and matched runs so each formatter can style the matches its own way (terminal
    → accent span, markdown → ``**bold**``) instead of leaking the raw ``>>>``/
    ``<<<`` markers. Unbalanced markers (an open with no close) stay literal text.
    The painted-free splitter shared by every search renderer.
    """
    out: list[tuple[str, bool]] = []
    last = 0
    for m in _MATCH_RE.finditer(text):
        if m.start() > last:
            out.append((text[last : m.start()], False))
        out.append((m.group(1), True))
        last = m.end()
    if last < len(text):
        out.append((text[last:], False))
    return out or [(text, False)]


_ROLE_ABBREV = {"assistant": "asst"}


def role_label(role: str, *, abbrev: bool = False) -> str:
    """Normalize a role / display label to its lowercase presentation token.

    Detail surfaces pass the role through full (you're reading a transcript);
    search passes ``abbrev=True`` for the dense scan list, where ``assistant``
    collapses to ``asst``. The brackets and styling stay with each renderer — this
    owns only the casing and the abbreviation, so the terminal detail and search
    paths render the same role identically instead of drifting (full/UPPER/abbrev).
    """
    token = role.lower()
    return _ROLE_ABBREV.get(token, token) if abbrev else token


def preamble_heading(turn: object) -> str | None:
    """The header of a turn that has no prompt, or None for an ordinary turn.

    Every transcript surface (terminal, markdown, html folio, ...) heads the
    preamble turn with this one string, so the stored preamble reads the same
    wherever it is shown. It names the conversation it continues when the turn
    carries a lineage link, else says only where it sits.
    """
    if not getattr(turn, "preamble", False):
        return None
    parent = getattr(turn, "continued_from", None)
    return f"Continued from {parent}" if parent else "Before the first prompt"


def live_input_tokens(exchange) -> int:
    """Input for a live token total, falling back to native counts on legacy exchanges."""
    inclusive = getattr(exchange, "cache_inclusive_input_tokens", None)
    return inclusive if inclusive is not None else getattr(exchange, "input_tokens", 0) or 0


def fmt_usage_observations(coverage: ConversationTokenCoverage | None) -> str:
    """Describe where counts are recorded, including cumulative harness snapshots."""
    if coverage is None or coverage.responses == coverage.with_input == coverage.with_output:
        return ""
    return (
        f"input on {coverage.with_input}/{coverage.responses} responses, "
        f"output on {coverage.with_output}/{coverage.responses}"
    )


def fmt_tokens(n: int) -> str:
    """Format token count: 1234 -> '1.2k', 1_500_000 -> '1.5M', 46_590_000_000 -> '46.6B'.

    Rolls over through k/M/B so billion-scale corpora (post cache-fold) read
    sanely instead of overflowing the 'k' suffix (e.g. '46822076.3k'). The 'M'/'B'
    forms are round-trip compatible with the adapter token parsers that read them.
    """
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.1f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1000:
        return f"{n / 1000:.1f}k"
    return str(n)


def pluralize(n: int, noun: str, *, plural: str | None = None) -> str:
    """``"<n> <noun>"`` with the correct singular/plural form: 1 exchange, 2 exchanges.

    The house pluralizer — one point of control so a count-plus-noun phrase never
    leaks the raw ``f"{n} {noun}s"`` singular bug (``1 exchanges``). Pass ``plural``
    for irregular forms; the default is the regular English ``+s``.
    """
    word = noun if n == 1 else (plural or f"{noun}s")
    return f"{n} {word}"


def fmt_count(n: int) -> str:
    """Format an exact integer for display with digit grouping: 46590 -> '46,590'.

    The house formatter for user-facing counts (conversations, files, row counts)
    — the exact-count sibling of ``fmt_tokens`` (which abbreviates to k/M/B). One
    point of control so every count reads the same; small values are unaffected
    (``fmt_count(5) == '5'``).
    """
    return f"{n:,}"


def fmt_workspace(path: str | None) -> str:
    """Format workspace path for display. Shows (root) for root/empty paths."""
    if path is None:
        return ""
    if path == "/" or path == "":
        return "(root)"
    return Path(path).name


def fmt_path(path: str | Path | None) -> str:
    """Format a filesystem path for display, contracting ``$HOME`` to ``~``.

    The one place the CLI decides how a path *looks*. ``adapters`` listed some
    locations as ``~/.claude/projects`` (the configured string, untouched) and
    others as ``/home/me/.codex/sessions`` (resolved), in one column — the same
    directory written two ways. Contracting here means every surface shows the
    shorter, home-relative form regardless of which end of the config the string
    came from, and narrow terminals spend fewer columns on a prefix the reader
    already knows.
    """
    if path is None:
        return ""
    text = str(path)
    if not text:
        return ""
    home = str(Path.home()).rstrip("/")
    if home and (text == home or text.startswith(home + "/")):
        return "~" + text[len(home):]
    return text


def fmt_ago(seconds: float) -> str:
    """Format seconds as a human-readable 'ago' string.

    Examples:
        30 -> "just now"
        120 -> "2m ago"
        3700 -> "1h 1m ago"
        7200 -> "2h ago"
        2592000 -> "30d ago"

    Caps out at days (there is no month/year unit) — a day unit is what keeps a
    30-day gap from reading as "720h ago".
    """
    minutes = int(seconds / 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes}m ago"
    hours = minutes // 60
    if hours >= 24:
        days = hours // 24
        remaining_hours = hours % 24
        if remaining_hours:
            return f"{days}d {remaining_hours}h ago"
        return f"{days}d ago"
    remaining = minutes % 60
    if remaining:
        return f"{hours}h {remaining}m ago"
    return f"{hours}h ago"


def fmt_duration(seconds: float) -> str:
    """Format a span of seconds for display: '48s', '13h 31m', '2d 3h'.

    The spans sibling of ``fmt_ago`` — a duration between two points, not a
    distance from now, so it carries no trailing "ago" and never collapses to
    "just now". Rolls over through s/m/h/d; each tier shows at most two units
    (the coarser one plus its remainder), dropping the remainder when it is
    zero (``3600`` -> ``"1h"``, not ``"1h 0m"``).
    """
    total = int(seconds)
    if total < 60:
        return f"{total}s"
    if total < 3600:
        minutes, secs = divmod(total, 60)
        return f"{minutes}m {secs}s" if secs else f"{minutes}m"
    if total < 86400:
        hours, rem = divmod(total, 3600)
        minutes = rem // 60
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    days, rem = divmod(total, 86400)
    hours = rem // 3600
    return f"{days}d {hours}h" if hours else f"{days}d"


def fmt_bytes(n: int) -> str:
    """Format a byte count for display: 954408960 -> '910.2 MiB'.

    The one formatter for every byte quantity the CLI surfaces — db size,
    backup/vacuum/restore/slice totals, embed index size, the freelist check
    — delegating to ``ByteCount`` (the push/pull tally's own humanizer) so the
    rule lives in exactly one place regardless of which layer renders it.
    """
    return str(ByteCount(n))


def fmt_timestamp(
    iso_timestamp: str | None,
    *,
    time_only: bool = False,
    local_tz: tzinfo | None = None,
) -> str:
    """Format ISO timestamp for display in local time when timezone info exists.

    Args:
        iso_timestamp: ISO 8601 timestamp string (e.g., "2024-01-15T10:23:45Z")
        time_only: If True, return just HH:MM. Otherwise YYYY-MM-DD HH:MM.
        local_tz: Optional local timezone override for tests/callers.

    Returns:
        Formatted timestamp string, or empty string if input is None.
        For date-only strings (<16 chars), returns raw string if not time_only.

    Every caller passes a value read out of a timestamp column — `started_at`,
    a turn's `timestamp`, `last_ingest`, `last_activity` — so a naive one is
    UTC that lost its designator and is shifted like any other (see `to_utc`).
    It used to be rendered unshifted, on the reading that no designator meant
    the writer had already localized it, which displayed those rows off by the
    host's offset.
    """
    if not iso_timestamp:
        return ""
    if len(iso_timestamp) < 16:
        # Date-only or short string: return raw for full mode, empty for time_only
        return "" if time_only else iso_timestamp

    try:
        dt = to_utc(iso_timestamp.strip())
    except ValueError:
        if time_only:
            return iso_timestamp[11:16]
        return iso_timestamp[:16].replace("T", " ")

    dt = dt.astimezone() if local_tz is None else dt.astimezone(local_tz)
    return dt.strftime("%H:%M" if time_only else "%Y-%m-%d %H:%M")


def truncate_text(text: str, limit: int, *, suffix: str = "...") -> str:
    """Truncate text to limit characters, adding suffix if truncated.

    The default ``...`` is the *file/machine* marker (markdown export, HTML):
    their text is a contract and must not vary with the terminal that happens to
    be attached. Terminal renderers pass ``suffix=output.terminal.ellipsis()``,
    the one marker the tables and snippets already use (``…``, degrading to
    ``...`` on a non-UTF-8 stream) — so a single screen stops showing one value
    cut with ``…`` and another with ``...``.

    Args:
        text: Text to truncate
        limit: Maximum characters (0 means no truncation)
        suffix: String to append when truncated (default: "...")

    Returns:
        Truncated text with suffix, or original if under limit.
    """
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit] + suffix


def fmt_model(model: str | None, *, strip_date: bool = True) -> str:
    """Format model name for display.

    Args:
        model: Model identifier (e.g., "claude-opus-4-5-20251101")
        strip_date: If True, remove trailing YYYYMMDD date suffix

    Returns:
        Formatted model name, or empty string if None.
    """
    if not model:
        return ""
    if strip_date and "-" in model:
        # e.g. "claude-opus-4-5-20251101" -> "claude-opus-4-5"
        parts = model.rsplit("-", 1)
        if len(parts) == 2 and parts[1].isdigit() and len(parts[1]) == 8:
            return parts[0]
    return model


def format_refs_annotation(refs: list, *, max_shown: int = 5) -> str:
    """Compact one-liner: 'refs: file(r) file(w) +N more'."""
    if not refs:
        return ""

    # Deduplicate: same basename+op shown once
    seen = set()
    unique = []
    for ref in refs:
        key = (ref.basename, ref.op)
        if key not in seen:
            seen.add(key)
            unique.append(ref)

    shown = unique[:max_shown]
    parts = [f"{r.basename}({r.op})" for r in shown]
    overflow = len(unique) - max_shown
    if overflow > 0:
        parts.append(f"+{overflow} more")

    return "refs: " + " ".join(parts)


def print_refs_content(
    all_refs: list, filter_basenames: list[str] | None = None
) -> None:
    """Print file reference content dump section."""
    if not all_refs:
        return

    # Deduplicate by path+op (keep first occurrence for point-in-time snapshot)
    seen = set()
    unique = []
    for ref in all_refs:
        key = (ref.path, ref.op)
        if key not in seen:
            seen.add(key)
            unique.append(ref)

    # Apply basename filter if provided
    if filter_basenames:
        filter_set = {b.lower() for b in filter_basenames}
        unique = [r for r in unique if r.basename.lower() in filter_set]
        if not unique:
            names = ", ".join(filter_basenames)
            # Lazy import: output.status imports from this module, so a top-level
            # import would cycle. By call time both modules are fully loaded.
            from siftd.output import status

            status.info(f"No file references matching: {names}")
            return

    op_labels = {"r": "read", "w": "write", "e": "edit"}

    print(f"\n{'─── File References ─' * 1}{'─' * 30}")
    print()

    for i, ref in enumerate(unique, 1):
        op_label = op_labels.get(ref.op, ref.op)
        print(f"[{i}] {ref.basename} ({op_label})")
        print(f"    {ref.path}")
        print("────")
        if ref.content:
            print(ref.content)
        else:
            print("(no content available)")
        print("────")
        print()
