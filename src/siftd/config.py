"""Configuration management for siftd (``~/.config/siftd/config.toml``)."""

from __future__ import annotations

import os
import re
import socket
import tomllib
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import tomlkit

from siftd.paths import atomic_write_secure, config_file

_DEVICE_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")

#: What is shown in the place of a secret that is set.
SET = "(set)"
# The last part of a key that holds a secret: auth.token, embed.api_key, serve.auth.static_token, client_secret,
# delegation_token. Not token_command or token_endpoint, which say where a token comes from.
_SECRET_RE = re.compile(r"(^|_)(token|secret|password|api_key)$")


def is_secret(key: str) -> bool:
    """Whether the dotted ``key`` holds a secret."""
    return _SECRET_RE.search(key.rsplit(".", 1)[-1]) is not None


def without_secrets(value: Any, key: str = "") -> Any:
    """``value``, what config.toml has under ``key``, with :data:`SET` for each secret in it. A setting that only says
    where a secret is (``env:NAME``, ``file:PATH``) is none, and neither is an empty one."""
    if isinstance(value, dict):
        return {name: without_secrets(under, name) for name, under in value.items()}
    if isinstance(value, list):
        return [without_secrets(under, key) for under in value]
    if not is_secret(key) or value == "" or str(value).startswith(("env:", "file:")):
        return value
    return SET


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Read config.toml as a plain dict (empty dict when absent)."""
    cfg = path or config_file()
    if not cfg.exists():
        return {}
    return tomllib.loads(cfg.read_text(encoding="utf-8"))


def get_config(key: str, *, default: Any = None, path: Path | None = None) -> Any:
    """Read a dotted key (e.g. ``serve.host`` or ``device.name``) from config."""
    node: Any = load_config(path)
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def set_config(key: str, value: Any, *, path: Path | None = None) -> Path:
    """Write a dotted key into config.toml atomically, preserving formatting."""
    cfg = path or config_file()
    doc = tomlkit.parse(cfg.read_text(encoding="utf-8")) if cfg.exists() else tomlkit.document()
    parts = key.split(".")
    if not parts or any(not p for p in parts):
        raise ValueError(f"invalid config key: {key!r}")
    target: MutableMapping[str, Any] = doc
    for part in parts[:-1]:
        existing = target.get(part)
        if not isinstance(existing, MutableMapping):
            tbl = tomlkit.table()
            target[part] = tbl
            target = tbl
        else:
            target = existing
    target[parts[-1]] = value
    atomic_write_secure(cfg, tomlkit.dumps(doc))
    return cfg


def given_device_name(override: str | None = None, *, path: Path | None = None) -> str | None:
    """The name somebody gave this device, or None where only its host name says what it is called."""
    return override or os.environ.get("SIFTD_DEVICE") or get_config("device.name", path=path) or None


def device_name(override: str | None = None, *, path: Path | None = None) -> str:
    """Resolve the local device identifier for rawcask & annotations.jsonl."""
    raw = given_device_name(override, path=path) or socket.gethostname()
    cleaned = _DEVICE_SAFE_RE.sub("-", str(raw).strip()).strip("-.")
    if not cleaned:
        raise ValueError(f"invalid device name: {raw!r}")
    return cleaned


def serve_config(path: Path | None = None) -> dict[str, Any]:
    """Return the ``[serve]`` table (or empty dict)."""
    val = load_config(path).get("serve")
    return dict(val) if isinstance(val, dict) else {}


def auth_config(path: Path | None = None) -> dict[str, Any] | None:
    """Return the ``[serve.auth]`` table, or None when empty/unset."""
    val = serve_config(path).get("auth")
    if isinstance(val, dict) and val:
        return dict(val)
    return None
