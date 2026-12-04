import hashlib
import json
import os
import subprocess
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TAP = "siftd-smoke/local"
FORMULA = f"{TAP}/siftd"
EXTRAS = {
    # uvicorn is also a transitive dependency of mcp. Litestar, not uvicorn,
    # identifies a keg with no serve support.
    "serve": ("litestar", "from litestar import Litestar; import uvicorn; from siftd.serve.app import create_app"),
    "mcp": ("mcp", "from mcp.server.fastmcp import FastMCP"),
    "embed": ("fastembed", "from fastembed import TextEmbedding"),
}


def run(*args):
    print("+", *args, flush=True)
    subprocess.run(args, check=True)


def brew_path(*args):
    return Path(subprocess.check_output(["brew", *args], text=True).strip())


def check_install(opt, keg_version, extras):
    keg = opt.resolve(strict=True)
    assert keg.name == keg_version, f"expected keg {keg_version}, found {keg}"
    receipt = json.loads((keg / "INSTALL_RECEIPT.json").read_text())
    assert receipt["source"]["tap"] == TAP, receipt["source"]
    assert sorted(receipt["used_options"]) == sorted(f"--with-{extra}" for extra in extras), receipt["used_options"]
    for extra, (module, probe) in EXTRAS.items():
        if extra not in extras:
            probe = f"from importlib.util import find_spec; assert find_spec('{module}') is None, '{module}'"
        run(opt / "libexec/bin/python", "-I", "-c", probe)


def probe_inventory(optional_dependencies):
    app_extras = optional_dependencies.keys() - {"dev", "browser"}
    assert EXTRAS.keys() == app_extras, f"missing or stale import probes: {EXTRAS.keys() ^ app_extras}"
    return app_extras


def smoke(tmp):
    prefix = brew_path("--prefix")
    if (brew_path("--cellar") / "siftd").exists() or os.path.lexists(prefix / "bin/siftd"):
        raise RuntimeError("Refusing to replace an existing siftd installation")
    os.environ.update(
        XDG_CONFIG_HOME=str(tmp / "config"),
        GIT_AUTHOR_NAME="CI", GIT_COMMITTER_NAME="CI",
        GIT_AUTHOR_EMAIL="ci@example.invalid", GIT_COMMITTER_EMAIL="ci@example.invalid",
    )
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    version = project["version"]
    app_extras = probe_inventory(project["optional-dependencies"])
    run("uv", "build", "--sdist", "--out-dir", tmp, ROOT)
    sdist = tmp / f"siftd-{version}.tar.gz"
    template = (ROOT / "packaging/homebrew/siftd.rb.in").read_text()
    contents = (
        template.replace("@URL@", sdist.as_uri())
        .replace("@VERSION@", version)
        .replace("@SHA256@", hashlib.sha256(sdist.read_bytes()).hexdigest())
    )

    # Refuse existing taps.
    run("brew", "tap-new", "--no-git", TAP)
    try:
        tap_dir = brew_path("--repository", TAP)
        run("git", "-C", tap_dir, "init")
        formula = tap_dir / "Formula/siftd.rb"
        formula.write_text(contents)
        run("git", "-C", tap_dir, "add", formula)
        run("git", "-C", tap_dir, "commit", "-m", "Install checkout sdist")
        run("brew", "install", FORMULA)
        options = set(subprocess.check_output(["brew", "options", "--compact", FORMULA], text=True).split())
        expected = {f"--with-{extra}" for extra in app_extras}
        assert options == expected, f"formula options {options} != package extras {expected}"
        opt = prefix / "opt/siftd"
        cli = prefix / "bin/siftd"
        enabled = set()
        check_install(opt, version, enabled)
        run(opt / "libexec/bin/python", "-I", "-c", "from cryptography.hazmat.bindings import _rust")
        version_line = f'  version "{version}"\n'
        assert contents.count(version_line) == 1

        def upgrade(revision):
            formula.write_text(contents.replace(version_line, version_line + f"  revision {revision}\n"))
            run("git", "-C", tap_dir, "commit", "-am", f"Bump formula revision to {revision}")
            run("brew", "upgrade", "siftd")
            check_install(opt, f"{version}_{revision}", enabled)

        *before_upgrade, remaining = EXTRAS
        for extra in before_upgrade:
            run(cli, "install", extra)
            enabled.add(extra)
            check_install(opt, version, enabled)

        upgrade(1)
        run(cli, "install", remaining)
        enabled.add(remaining)
        check_install(opt, f"{version}_1", enabled)
        upgrade(2)
        run("brew", "test", FORMULA)
    finally:
        if (brew_path("--cellar") / "siftd").exists():
            run("brew", "uninstall", "--force", FORMULA)
        run("brew", "untap", TAP)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        smoke(Path(tmp).resolve())
