"""Import-budget assertions: the CLI start path must stay cheap.

These are properties of *import time*, so they run in a fresh interpreter: inside
the pytest process every optional module is already warm, which is exactly the
state a user's first `siftd search` is not in.
"""

import subprocess
import sys


def _modules_after_import(code: str) -> dict[str, bool]:
    probe = (
        "import sys\n"
        f"{code}\n"
        "print('asyncssh' in sys.modules)\n"
        "print('siftd.api.caveats' in sys.modules)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    ).stdout.split()
    return {"asyncssh": out[0] == "True", "caveats": out[1] == "True"}


def test_cli_import_skips_the_ssh_transport_and_caveat_producers():
    """Neither optional subsystem is part of a plain CLI start.

    `asyncssh` costs ~73 ms (agent, public-key, crypto) and `siftd.api.caveats`
    ~50 ms of doctor/storage imports; together they were 58% of `import siftd.cli`
    before this split. Only sync commands and dispatch's render step need them,
    and both import lazily. Drop the eager imports, not the assertion: an
    `import siftd.api.sync` elsewhere in a package __init__ would silently
    restore the cost, and nothing else would fail.
    """
    state = _modules_after_import("import siftd.cli")
    assert state == {"asyncssh": False, "caveats": False}


def test_library_import_skips_them_too():
    """`import siftd.api` is the documented library entry point; keep it lean."""
    state = _modules_after_import("import siftd.api")
    assert state == {"asyncssh": False, "caveats": False}


def test_the_lazy_attributes_still_resolve():
    """Deferral must not cost correctness: both names stay reachable."""
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "from siftd.api import sync\n"
            "from siftd.api import caveats\n"
            "print(sync.asyncssh.__name__, len(caveats._producers) > 0)",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert out == ["asyncssh", "True"]
