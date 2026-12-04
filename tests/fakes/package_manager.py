"""Strict fakes for the processes and installation metadata seen by siftd."""

import importlib.util
import json
import os
import subprocess
import sys
from importlib.machinery import ModuleSpec

import pytest


def expect_manager(monkeypatch, argv=None, *, cwd=None, target=None, result=0, apply=None):
    """Permit at most one exact manager invocation, and return its call log."""
    calls = []
    expected_env = os.environ | (target or {})
    expected_cwd = os.fspath(cwd) if cwd is not None else None

    def run(command, *, env, cwd=None, check=False):
        assert argv is not None, f"unexpected package-manager invocation: {command!r}"
        assert not calls, f"package manager invoked again: {command!r}"
        received = [os.fspath(part) for part in command]
        assert received == argv
        assert (os.fspath(cwd) if cwd is not None else None) == expected_cwd
        if env != expected_env:
            # Do not dump the caller's environment (it may contain secrets).
            pytest.fail("package manager did not receive the caller environment with the expected target overrides")
        calls.append(received)
        if result is FileNotFoundError:
            raise FileNotFoundError(command[0])
        if apply is not None:
            apply()
        if check and result:
            raise subprocess.CalledProcessError(result, command)
        return subprocess.CompletedProcess(command, result)

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def optional_modules(monkeypatch, *present):
    """Model only the manager-controlled optional imports, delegating other lookups."""
    modules = set(present)
    find_spec = importlib.util.find_spec

    def lookup(name, *args, **kwargs):
        if name in {"fastembed", "litestar", "mcp"}:
            return ModuleSpec(name, loader=None, is_package=True) if name in modules else None
        return find_spec(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", lookup)
    return modules


def installed_distribution(monkeypatch, directory, prefix, *, source_url=None, user_site=False):
    """Expose a synthetic siftd distribution and sys.prefix, never the user's tool."""
    metadata = directory / "siftd-1.0.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text("Name: siftd\nVersion: 1.0\n")
    if source_url is not None:
        (metadata / "direct_url.json").write_text(json.dumps({"url": source_url, "dir_info": {"editable": True}}))
    monkeypatch.syspath_prepend(str(directory))
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "base_prefix", str(prefix))
    if user_site:
        import site

        (metadata / "RECORD").write_text("siftd-1.0.dist-info/METADATA,,\n")
        monkeypatch.setattr(site, "getusersitepackages", lambda: str(directory))
