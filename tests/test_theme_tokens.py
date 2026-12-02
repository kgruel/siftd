"""The terminal's copied tokens track the Sieve UI's light/dark colours."""

import os
import re
from pathlib import Path

from siftd.output.theme import WEB_TOKENS

# Verbatim excerpt from ui/app.tamber at 06284fd6, for checkouts without the UI.
# If the UI ships a new palette, refresh this excerpt with its token declarations.
_WEB_TOKEN_EXCERPT = """
  ink = light-dark(#131f2e, #eaf0f6)
  ink.soft = light-dark(#3d4b5c, #becde1)
  ink.mute = light-dark(#566270, #a8bbd3)
  ink.faint = light-dark(#8b949e, #415978)
  kept = light-dark(#ad7408, #f4be42)
  kept.ink = light-dark(#7d5402, #f4be42)
  moss = light-dark(#4a6718, #9edcae)
  line.strong = light-dark(#131f2e, #406291)
  ore.clay = light-dark(#bc533b, #e6836b)
  ore.jade = light-dark(#1d716b, #54c6bd)
  ore.lapis = light-dark(#2658a8, #61a2ea)
  ore.slate = light-dark(#6f7e8d, #77889b)
"""


def _read_tokens(text: str) -> dict[str, tuple[str, str]]:
    return {
        name: (day.lower(), night.lower()) for name, day, night in re.findall(
            r"^\s*([A-Za-z][\w.]*)\s*=\s*light-dark\(\s*(#[0-9a-fA-F]{6})\s*,\s*"
            r"(#[0-9a-fA-F]{6})\s*\)",
            text, re.MULTILINE,
        )
    }


def test_copied_tokens_match_the_web_source():
    path = Path(__file__).resolve().parents[1] / "ui" / "app.tamber"
    override = os.environ.get("SIFTD_UI_TAMBER")
    if override:
        path = Path(override)
    excerpt = _read_tokens(_WEB_TOKEN_EXCERPT)
    tokens = _read_tokens(path.read_text(encoding="utf-8")) if override or path.is_file() else excerpt
    assert WEB_TOKENS.keys() >= excerpt.keys()
    assert WEB_TOKENS.keys() <= tokens.keys()
    assert WEB_TOKENS == {name: tokens[name] for name in WEB_TOKENS}
