"""Parity: the CLI's copy of the web identity's tokens equals ``ui/app.tamber``."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from siftd.output.theme import WEB_TOKENS, Pair

# ``  ink.soft = light-dark(#3d4b5c, #becde1)`` — the Day value first.
_TOKEN_RE = re.compile(
    r"^\s*([A-Za-z][\w.]*)\s*=\s*light-dark\(\s*(#[0-9a-fA-F]{6})\s*,\s*(#[0-9a-fA-F]{6})\s*\)",
    re.MULTILINE,
)


def tamber_path() -> Path | None:
    override = os.environ.get("SIFTD_UI_TAMBER")
    if override:
        path = Path(override)
        return path if path.is_file() else None
    path = Path(__file__).resolve().parents[1] / "ui" / "app.tamber"
    return path if path.is_file() else None


def parse_tamber_tokens(text: str) -> dict[str, Pair]:
    return {
        name: Pair(day.lower(), night.lower())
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
    sample = """tamber assay

theme
  AccentColor = light-dark(#7d5402, #f4be42)
  ink.soft = light-dark(#3d4b5c, #becde1)
  // a comment line
  kept.wash = light-dark(#e8dfc5, #2a2715)
  ore.clay = light-dark(#bc533b, #e6836b)
"""
    assert parse_tamber_tokens(sample) == {
        "AccentColor": Pair("#7d5402", "#f4be42"),
        "ink.soft": Pair("#3d4b5c", "#becde1"),
        "kept.wash": Pair("#e8dfc5", "#2a2715"),
        "ore.clay": Pair("#bc533b", "#e6836b"),
    }
