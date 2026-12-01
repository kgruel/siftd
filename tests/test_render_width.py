"""Width ratchet: a settled render fits the terminal it claims to fit.

The static-surface companion of ``test_progress_view``'s live-frame ratchet.
A table that renders wider than the terminal soft-wraps, and a wrapped row
reads as two rows — which is how ``peek`` came to draw a ~100-column table at
``COLUMNS=60``: seven columns, one ``Fill`` whose ``min_width`` floor could not
absorb the shortfall, and painted (correctly) overflowing rather than silently
dropping a column. Choosing which column is dispensable is the caller's
knowledge, expressed as ``Col.drop_rank``; this pins that the choice is made.

Scope: surfaces that *claim* to fit — the width-budgeted tables and listings.
Transcript bodies are deliberately excluded: they word-wrap, so a long line is
the renderer working, not failing.
"""

from __future__ import annotations

import io
import time
from types import SimpleNamespace

import pytest


class _FakeTTY(io.StringIO):
    """A capable terminal: the budget only applies to a Unicode TTY."""

    encoding = "utf-8"

    def isatty(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def _themed():
    from painted import use_theme

    from siftd.output.theme import siftd_theme

    with use_theme(siftd_theme):
        yield


def _text(block) -> str:
    return "\n".join(
        "".join(cell.char for cell in block.row(y)) for y in range(block.height)
    )


def _sessions():
    return [
        SimpleNamespace(
            session_id="01ABCDEFGHJKMNPQRSTVWXYZ01",
            workspace_name="siftd-term-discipline",
            branch="term/discipline",
            last_activity=time.time() - 300,
            exchange_count=12,
            preview_available=True,
            model="claude-opus-4-5-20251101",
            adapter_name="claude_code",
            parent_session_id=None,
        )
    ]


def _conversations():
    return [
        SimpleNamespace(
            id="01ABCDEFGHJKMNPQRSTVWXYZ01",
            started_at="2026-11-30T20:39:00Z",
            workspace_path="/home/someone/code/strange-loops-next/.claude/worktrees/agent-ae4c",
            model="claude-opus-4-5-20251101",
            turn_count=42,
            total_tokens=1_234_567,
            response_count=42,
            prompt_count=42,
            total_cost=1.25,
            tags=["review", "terminal"],
        )
    ]


def _render_peek(_columns):
    from siftd.output.painted_bridge import render_peek_list_block

    return render_peek_list_block(_sessions(), {})


def _render_query(_columns):
    from painted import Fidelity

    from siftd.output.painted_bridge import render_list_block

    return render_list_block(_conversations(), Fidelity(depth=1), caveats=[])


def _render_stats_workspaces(_columns):
    from siftd.output.listing import StatusReport

    report = StatusReport()
    report.table_section(
        "Workspaces (top 10)",
        ["workspace", "conversations", "last activity"],
        [
            ["~/code/strange-loops-next/.claude/worktrees/agent-ae4c166f39f9c6792",
             "36", "2026-11-28 02:22"],
            ["~/code/siftd", "172", "2026-12-01 08:51"],
        ],
        keep_tail=["workspace"],
    )
    return report.to_block()


def _render_adapters(_columns):
    from siftd.output.table import render_string_table, table_budget

    width, as_ascii = table_budget()
    rows = [
        ["claude_code", "builtin", "core", "~/.claude/projects", "2 files (present)"],
        ["antigravity_cli", "builtin", "contrib",
         "~/.gemini/antigravity-cli/sessions", "0 files (absent)"],
    ]
    # Same headers and per-column policy as ``cli.meta.cmd_adapters``; the check
    # is on the table atom honouring them, not on the command assembling them.
    return render_string_table(
        ["name", "origin", "tier", "locations", "mirror"],
        rows,
        width=width,
        as_ascii=as_ascii,
        keep_tail=["locations"],
        drop_order=["mirror", "origin", "tier"],
    )


RENDERERS = {
    "peek list": _render_peek,
    "query list": _render_query,
    "db stats workspaces": _render_stats_workspaces,
    "adapters": _render_adapters,
}


@pytest.mark.parametrize("columns", [60, 80, 120])
@pytest.mark.parametrize("name", sorted(RENDERERS))
def test_rendered_surface_fits_the_terminal(monkeypatch, columns, name):
    from painted.core._text_width import display_width

    # COLUMNS is the real lever (term_width reads it through
    # shutil.get_terminal_size), so every renderer sees the same width however it
    # imported the helper.
    monkeypatch.setenv("COLUMNS", str(columns))
    monkeypatch.setattr("sys.stdout", _FakeTTY())
    monkeypatch.setattr("siftd.output.terminal.supports_unicode", lambda: True)

    block = RENDERERS[name](columns)
    assert block is not None
    for line in _text(block).splitlines():
        assert display_width(line.rstrip()) <= columns, (name, columns, line)
