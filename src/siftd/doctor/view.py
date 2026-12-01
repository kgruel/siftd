"""Painted progress and findings reports for doctor checks."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from siftd.output.common import pluralize
from siftd.output.row import row_line

# The severity vocabulary lives in the output layer (output.status, beside the
# callout severity map) so every surface that lays out its own marks reaches it
# without a ``cli -> doctor`` import; doctor is just another consumer.
from siftd.output.status import severity_glyph, severity_mark, severity_rank
from siftd.output.terminal import term_height, term_width

if TYPE_CHECKING:
    from painted import Block, Style

    from siftd.doctor.contract import Finding

__all__ = ["render_findings_block", "render_progress_block", "severity_glyph"]


def _fit(segments: list[tuple[str, Style | None]], width: int) -> Block:
    """One row of ``(text, style)`` segments, truncated to ``width`` columns.

    Keeps a long message from overflowing the terminal and tearing the in-place
    frame; the settled report (which the terminal soft-wraps) does not truncate.
    painted's block ``truncate`` appends the ambient ``IconSet.ellipsis`` (an
    honest, ASCII-degrading cut) and is a no-op when the row already fits.
    """
    from painted import truncate

    line = row_line(segments)
    return truncate(line.to_block(line.width), width)


def _issue_segments(finding: Finding) -> list[tuple[str, Style | None]]:
    """The shared issue line — ``<glyph> check: message`` — one definition for the
    live feed and the settled report (so the two read identically)."""
    from painted import Style

    glyph, style = severity_mark(finding.severity)
    return [(f"{glyph} ", style), (f"{finding.check}: ", Style(bold=True)), (finding.message, None)]


def _summary_segments(
    findings: list[Finding], total_checks: int
) -> list[tuple[str, Style | None]]:
    """The severity tally as ``(text, style)`` segments — ``⚠ 1 warning  ✓ 13 passed``.

    The report's verdict line. ``passed`` is ``total_checks`` minus the distinct
    checks with findings.
    """
    parts: list[tuple[str, Style | None]] = []
    for sev in ("error", "warning", "info"):
        count = sum(1 for f in findings if f.severity == sev)
        if count:
            glyph, style = severity_mark(sev)
            # "info" is uncountable ("2 info", not "2 infos") — only error/warning
            # take the regular plural.
            text = pluralize(count, sev, plural="info") if sev == "info" else pluralize(count, sev)
            parts.append((f"{glyph} {text}", style))
    passed = total_checks - len({f.check for f in findings})
    if passed > 0:
        glyph, style = severity_mark(None)
        parts.append((f"{glyph} {passed} passed", style))

    segments: list[tuple[str, Style | None]] = []
    for i, part in enumerate(parts):
        if i:
            segments.append(("  ", None))
        segments.append(part)
    return segments


# Rows the live panel keeps for its own chrome and the surrounding command
# output: the progress bar, the blank separator, and headroom for the prompt.
_PANEL_RESERVE = 5


def render_progress_block(
    check_names: list[str],
    completed: dict[str, list[Finding]],
    *,
    current: str | None = None,
):
    """Show check completions and an abridged issue feed on stderr."""
    from painted import Block, current_icons, current_palette, join_vertical, truncate
    from painted.core._text_width import display_width, truncate_ellipsis

    from siftd.output.live import bar_row, spinner_glyph
    from siftd.output.theme import live_style

    pal = current_palette()
    ic = current_icons()

    tw = term_width(stream=sys.stderr) - 1
    height = term_height(stream=sys.stderr)
    if tw <= 0 or height <= 1:
        return Block.empty(0, 0)
    total = len(check_names)
    done = len(completed)
    fraction = done / total if total > 0 else 0.0
    settled = total > 0 and done >= total

    # Widths: the label column is the widest check name (capped) so the bar never
    # jumps as the current check changes; the bar takes the rest. The label is
    # stolen from first when the terminal is too narrow for a >=6-wide bar — so no
    # width is ever derived negative (the crash class stays dissolved).
    if settled:
        glyph, glyph_style, frac = ic.ok, pal.success, 1.0
    else:
        # The spinner advances once per resolved check (done) — discrete activity
        # tied to real progress, not a faked continuous animation.
        glyph, glyph_style, frac = spinner_glyph(done), live_style(), fraction
    count = f"{done}/{total}"
    # leading gap + two trailing gaps around segments + the trailing glyph.
    reserve = display_width(count) + display_width(glyph) + 6
    max_name = max((display_width(n) for n in check_names), default=8)
    label_width = min(max_name, 24)
    bar_width = tw - label_width - reserve
    if bar_width < 6:
        label_width = max(1, tw - reserve - 6)
        bar_width = max(1, tw - label_width - reserve)

    label = truncate_ellipsis(current or f"checking{ic.ellipsis}", label_width, ellipsis=ic.ellipsis)
    bar = bar_row(
        label, frac, label_width=label_width, bar_width=bar_width,
        segments=[(count, pal.muted)], glyph=glyph, glyph_style=glyph_style,
        label_style=pal.muted, fill_style=live_style(), empty_style=pal.muted,
        filled_char="━", empty_char="─",
    )

    parts: list[Block] = [bar]

    issues = sorted(
        (f for fs in completed.values() for f in fs),
        key=lambda f: (severity_rank(f.severity), f.check),
    )
    room = min(height - 3, max(1, height - _PANEL_RESERVE))
    if issues and room > 0:
        keep = room if len(issues) <= room else room - 1
        parts.append(Block.empty(0, 1))
        parts.extend(_fit(_issue_segments(f), tw) for f in issues[:keep])
        if hidden := len(issues) - keep:
            parts.append(_fit([(f"  {ic.ellipsis} +{hidden} more", pal.muted)], tw))

    return truncate(join_vertical(*parts), tw)


def render_findings_block(
    findings: list[Finding],
    show_fixes: bool = False,
    total_checks: int = 0,
):
    """The settled findings report as a ``StatusReport`` block — the final frame.

    The issue feed (the same ``<glyph> check: message`` line the live panel uses,
    with a ``↳`` fix-command continuation), the severity tally as a note, and —
    when ``show_fixes`` — a "To fix" section. Composed from the same
    report-structure atoms ``cmd_status`` uses, so doctor's verdict reads as one
    family.
    """
    from painted import current_palette

    from siftd.output.listing import StatusReport

    muted = current_palette().muted
    report = StatusReport()

    if not findings:
        glyph, style = severity_mark(None)
        message = f"All {total_checks} checks passed." if total_checks else "All checks passed."
        report.note([(f"{glyph} ", style), (message, style)])
        return report.to_block()

    ordered = sorted(findings, key=lambda f: (severity_rank(f.severity), f.check))
    items: list[list[tuple[str, Style | None]]] = []
    for f in ordered:
        items.append(_issue_segments(f))
        if f.fix_command and not show_fixes:
            items.append([("  ↳ ", muted), (f.fix_command, muted)])
    report.note(*items)

    report.note(_summary_segments(findings, total_checks))

    if show_fixes:
        seen: set[str] = set()
        commands: list[str] = []
        for f in ordered:
            if f.fix_available and f.fix_command and f.fix_command not in seen:
                commands.append(f.fix_command)
                seen.add(f.fix_command)
        if commands:
            report.lines_section("To fix", commands)

    return report.to_block()
