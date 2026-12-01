"""`cli/` and `doctor/` format byte counts through one place: `fmt_bytes`.

Before this ratchet, five byte-formatting conventions coexisted (`db info`
printed `932040.0 KB` with no scaling, `embed --status` had its own private
`_human_size`, the freelist check hand-built `KB`/`MB` strings with no space
— see the terminal-UX audit, finding I1). `output.common.fmt_bytes` (which
delegates to `domain.progress.ByteCount`, the same rule push/pull's tally
already uses) is now the one formatter. A bare `/ 1024` dividing a byte count
back into that business is exactly the regression: it means a new site
reinvented the scaling instead of importing the formatter.

This is the enumerable-property form: walk every division by a power of 1024
in `cli/` and `doctor/` source and fail unless the site is allowlisted. It
cannot tell *why* a division by 1024 exists (a real one could be a page-size
ratio, not a byte-display scale) — it can only say the pattern needs eyes, so
the allowlist exists for that case and nothing else.
"""

import ast

from architecture.support import SRC, source_files

# Division sites allowlisted as not byte-formatting. Shrink-only: an entry
# here is a diff a reviewer sees and questions, not a place to stash a new
# byte-display shortcut.
ALLOWLIST: set[tuple[str, int]] = set()

_ROOTS = (SRC / "cli", SRC / "doctor")


def _is_power_of_1024(value: object) -> bool:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return False
    n = value
    while n % 1024 == 0:
        n //= 1024
    return n == 1


def _divisions_by_1024(path):
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)):
            continue
        try:
            value = ast.literal_eval(node.right)
        except (ValueError, TypeError):
            continue
        if _is_power_of_1024(value):
            yield node.lineno


def _offenders():
    found = []
    for root in _ROOTS:
        for path in source_files(root):
            for lineno in _divisions_by_1024(path):
                found.append((path.relative_to(SRC).as_posix(), lineno))
    return found


def test_no_bare_1024_division_in_cli_or_doctor():
    offenders = [o for o in _offenders() if o not in ALLOWLIST]
    assert not offenders, (
        "Found a bare division by a power of 1024 outside fmt_bytes — use "
        "siftd.output.common.fmt_bytes (or domain.progress.ByteCount) instead "
        f"of reinventing the scale: {offenders}"
    )


def test_allowlist_only_shrinks():
    assert ALLOWLIST == set(), (
        "ALLOWLIST is shrink-only and currently empty. A new /1024 site in "
        "cli/ or doctor/ needs fmt_bytes, not an allowlist entry."
    )
