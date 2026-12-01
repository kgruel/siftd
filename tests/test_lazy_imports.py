"""Import-budget assertions: the CLI start path must stay cheap.

These are properties of *import time*, so they run in a fresh interpreter: inside
the pytest process every optional module is already warm, which is exactly the
state a user's first `siftd search` is not in.
"""

import subprocess
import sys
from pathlib import Path

import pytest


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


@pytest.mark.parametrize(
    "entrypoint, command",
    [
        ("_push_ssh", "db receive"),
        ("_pull_ssh", "db send"),
        ("_preflight_ssh", "db sync-status"),
        ("_process_remote_ssh", "db process"),
    ],
)
def test_ssh_entrypoints_resolve_the_transport_on_first_call(tmp_path, entrypoint, command):
    slice_path = tmp_path / "slice.db"
    slice_path.write_bytes(b"test slice")
    probe = """
import asyncio
import sys
from pathlib import Path
from types import ModuleType

from siftd.api import sync
from siftd.domain.sync import SyncRemote
from fakes.ssh import FakeSSH, FakeSSHResult

assert "asyncssh" not in sys.modules
assert "asyncssh" not in vars(sync)

fake = FakeSSH({
    "db receive": FakeSSHResult(stdout='{"status":"merged"}'),
    "db send": FakeSSHResult(stdout="fixture", stderr='{"conversations":1}'),
    "db sync-status": FakeSSHResult(stdout='{"capabilities":["stage"]}'),
    "db process": FakeSSHResult(),
})
transport = ModuleType("asyncssh")
transport.connect = lambda *args, **kwargs: fake
sys.modules["asyncssh"] = transport

entrypoint, command, filename = sys.argv[1:]
remote = SyncRemote(name="fixture", host="example.invalid", path="team.db")
path = Path(filename)
args = {
    "_push_ssh": (remote, path),
    "_pull_ssh": (remote, path, None, {}, True),
    "_preflight_ssh": (remote,),
    "_process_remote_ssh": (remote,),
}
asyncio.run(getattr(sync, entrypoint)(*args[entrypoint]))
assert len(fake.commands_run) == 1, fake.commands_run
assert command in fake.commands_run[0], fake.commands_run
"""
    result = subprocess.run(
        [sys.executable, "-c", probe, entrypoint, command, str(slice_path)],
        cwd=Path(__file__).resolve().parent,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
