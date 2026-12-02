"""Every prysk acceptance file is collected, wherever the checkout lives."""

import subprocess
import sys

from architecture.support import REPO_ROOT


def test_every_acceptance_file_is_collected():
    files = sorted(p.name for p in (REPO_ROOT / "tests" / "acceptance").glob("*.t"))
    assert files, "no acceptance files found"
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-n0", "-p", "no:cacheprovider",
         "tests/acceptance"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=False,
    ).stdout
    collected = sorted(line.split("::")[0].rsplit("/", 1)[-1] for line in out.splitlines() if "::" in line)
    assert collected == files
