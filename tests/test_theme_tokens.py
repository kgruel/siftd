"""Parity: the CLI's copy of the web identity's tokens equals ``ui/app.tamber``.

One identity, three mirrors. The web canvases already keep two copies of these
tokens (a canvas cannot read a CSS token) and hold them equal by test; the
terminal is the third, and ``theme.WEB_TOKENS`` is its copy. A copied constant
with no test is a constant that drifts, so this parses the source of truth and
compares.

The ``ui/`` tree does not exist on every branch (the terminal and web lines are
developed apart and meet on ``main``), so this skips when it is absent and starts
enforcing automatically the moment the two trees sit in one checkout. Point
``SIFTD_UI_TAMBER`` at an ``app.tamber`` to run it against another checkout.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from siftd.output.theme import WEB_TOKENS

# ``  ink.soft = light-dark(#3d4b5c, #becde1)`` — the Day value first.
_TOKEN_RE = re.compile(
    r"^\s*([A-Za-z][\w.]*)\s*=\s*light-dark\(\s*(#[0-9a-fA-F]{6})\s*,\s*(#[0-9a-fA-F]{6})\s*\)",
    re.MULTILINE,
)


def tamber_path() -> Path | None:
    """The ``app.tamber`` to compare against, or ``None`` when there isn't one."""
    override = os.environ.get("SIFTD_UI_TAMBER")
    if override:
        path = Path(override)
        return path if path.is_file() else None
    path = Path(__file__).resolve().parents[1] / "ui" / "app.tamber"
    return path if path.is_file() else None


def parse_tamber_tokens(text: str) -> dict[str, tuple[str, str]]:
    """Every ``name = light-dark(day, night)`` declaration, lowercased."""
    return {
        name: (day.lower(), night.lower())
        for name, day, night in _TOKEN_RE.findall(text)
    }


def test_copied_tokens_match_the_web_source():
    path = tamber_path()
    if path is None:
        pytest.skip("ui/app.tamber not in this checkout (the web tree lives on its own branch)")
    tokens = parse_tamber_tokens(path.read_text(encoding="utf-8"))
    assert tokens, f"no light-dark() tokens parsed from {path} — the format changed"
    missing = sorted(set(WEB_TOKENS) - set(tokens))
    assert not missing, f"{path} no longer declares: {', '.join(missing)}"
    drifted = {
        name: (copied, tokens[name])
        for name, copied in WEB_TOKENS.items()
        if tuple(c.lower() for c in copied) != tokens[name]
    }
    assert not drifted, (
        "theme.WEB_TOKENS has drifted from ui/app.tamber (copied vs source): "
        + "; ".join(f"{n}: {c} != {s}" for n, (c, s) in drifted.items())
    )


def test_the_parser_reads_the_tamber_format():
    # Runs with or without the ui/ tree: a skipped parity test that was never
    # proven to parse anything is worse than no test, so the format itself is
    # pinned on a literal sample taken from ui/app.tamber.
    sample = """tamber assay

theme
  AccentColor = light-dark(#7d5402, #f4be42)
  ink.soft = light-dark(#3d4b5c, #becde1)
  // a comment line
  kept.wash = light-dark(#e8dfc5, #2a2715)
  ore.clay = light-dark(#bc533b, #e6836b)
"""
    assert parse_tamber_tokens(sample) == {
        "AccentColor": ("#7d5402", "#f4be42"),
        "ink.soft": ("#3d4b5c", "#becde1"),
        "kept.wash": ("#e8dfc5", "#2a2715"),
        "ore.clay": ("#bc533b", "#e6836b"),
    }
