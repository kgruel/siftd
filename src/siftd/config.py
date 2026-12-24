"""Configuration management for siftd (``~/.config/siftd/config.toml``)."""

from __future__ import annotations

import os
import re
import socket
import tomllib
from collections.abc import Callable, Iterable, Iterator, MutableMapping
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any

import tomlkit
from harnesslog import Harness
from harnesslog.decoders import HARNESSES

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
    """Write a dotted key into config.toml atomically, preserving formatting. ValueError where it cannot be that."""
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
    if check := _CHECKS.get(key):
        check(value)
    if parts[0] == "adapters":
        said = doc.unwrap()["adapters"]
        _harness_settings({parts[1]: said[parts[1]]} if len(parts) > 1 else said, "")
    atomic_write_secure(cfg, tomlkit.dumps(doc))
    return cfg


def given_device_name(override: str | None = None, *, path: Path | None = None) -> tuple[str, Any] | None:
    """The name somebody gave this device and where, or None where only its host name says what it is called."""
    if override:
        return "--device", override
    if named := os.environ.get("SIFTD_DEVICE"):
        return "SIFTD_DEVICE", named
    if named := get_config("device.name", path=path):
        return f"device.name in {path or config_file()}", named
    return None


def device_name(override: str | None = None, *, path: Path | None = None) -> str:
    """Resolve the local device identifier for rawcask & annotations.jsonl."""
    where, raw = given_device_name(override, path=path) or ("the host name", socket.gethostname())
    try:
        return _as_device(raw)
    except ValueError as exc:
        mends = "" if where in ("--device", "SIFTD_DEVICE") else "; `siftd config device.name --value NAME` sets one"
        raise ValueError(f"{where}: {exc}{mends}") from None


def _as_device(raw: Any) -> str:
    cleaned = _DEVICE_SAFE_RE.sub("-", str(raw).strip()).strip("-.")
    if isinstance(raw, (dict, list)) or not re.search("[A-Za-z0-9]", cleaned):
        raise ValueError(f"{raw!r} is no device name, which has a letter from a to z or a digit in it")
    return cleaned


def as_port(raw: Any) -> int:
    """The port that somebody typed, or wrote into the config."""
    port = int(raw) if str(raw).isdecimal() else -1
    if not 0 <= port <= 65535:
        raise ValueError(f"{raw!r} is no port, which is a number up to 65535")
    return port


#: Of keys whose value is good or bad whatever else the config says: a bad one is refused before it is written.
_CHECKS: dict[str, Callable[[Any], object]] = {"device.name": _as_device, "serve.port": as_port}


@dataclass(frozen=True)
class HarnessSetting:
    """What ``[adapters.NAME]`` says of a harness: whether siftd takes in its logs, and from which folders where not
    from its own."""

    enabled: bool = True
    folders: tuple[Path, ...] = ()


#: What siftd 0.17 took from web pages, and had the same settings for. They are no harnesses, and wait here for siftd to
#: take in such chats again.
WEB_CHATS = frozenset({"chatgpt_web", "claude_web", "gemini_web"})
_SWITCH = {"true": True, "1": True, "yes": True, "false": False, "0": False, "no": False}  # siftd 0.17 took these words


def harness_settings(path: Path | None = None) -> dict[str, HarnessSetting]:
    """What config.toml says of harnesses, by the name of each: ``[adapters.NAME]``, as in siftd 0.17, with
    ``enabled = false`` for one to leave alone, and ``locations`` for the folders to look in and no others. ValueError
    names the key that is none, or whose value is of another kind."""
    return _harness_settings(load_config(path).get("adapters", {}), f" in {path or config_file()}")


def _harness_settings(said: Any, where: str) -> dict[str, HarnessSetting]:
    if not isinstance(said, dict):
        raise ValueError(f"adapters{where}: {said!r} is no table of harnesses")
    names = {harness.name for harness in HARNESSES}
    settings = {}
    for name, table in said.items():
        key = f"adapters.{name}"
        if name in WEB_CHATS:
            continue
        if name not in names:
            raise ValueError(f"{key}{where}: siftd knows no harness of this name, but {', '.join(sorted(names))}")
        if not isinstance(table, dict):
            raise ValueError(f"{key}{where}: {table!r} is no table with locations or enabled in it")
        if unknown := sorted(table.keys() - {"enabled", "locations"}):
            raise ValueError(f"{key}.{unknown[0]}{where}: siftd knows only locations and enabled there")
        settings[name] = HarnessSetting(
            _as_switch(table.get("enabled", True), f"{key}.enabled{where}"),
            tuple(_as_folders(table.get("locations", []), f"{key}.locations{where}")),
        )
    return settings


def _as_switch(raw: Any, where: str) -> bool:
    said = raw if isinstance(raw, bool) else _SWITCH.get(raw.strip().lower()) if isinstance(raw, str) else None
    if said is None:
        raise ValueError(f"{where}: {raw!r} is neither true nor false")
    return said


def _as_folders(raw: Any, where: str) -> Iterator[Path]:
    if not isinstance(raw, list) or not all(isinstance(folder, str) and folder.strip() for folder in raw):
        raise ValueError(f'{where}: {raw!r} is no list of folders, such as ["~/logs"]')
    for folder in raw:
        try:
            yield Path(folder).expanduser()
        except RuntimeError as exc:
            raise ValueError(f"{where}: {folder!r}: {exc}") from None


def harnesses(path: Path | None = None, *, name: str | None = None) -> tuple[Harness, ...]:
    """The harnesses whose logs siftd takes in from this machine, each looking where config.toml says, or the one with
    this ``name``. Whoever looks for logs gets them here. What a vault holds of the others it goes on holding."""
    settings = harness_settings(path)
    if name is not None and name not in (names := [harness.name for harness in HARNESSES]):
        raise ValueError(f"unknown harness {name!r}; expected one of: {', '.join(sorted(names))}")
    if name is not None and name in settings and not settings[name].enabled:
        raise ValueError(f"{name} is turned off: adapters.{name}.enabled is false in {path or config_file()}")
    there = []
    for harness in HARNESSES:
        setting = settings.get(harness.name, HarnessSetting())
        if not setting.enabled or name not in (None, harness.name):
            continue
        if folders := setting.folders:
            look = partial(_look_in, harness.discover, folders)
            harness = replace(harness, roots=tuple(str(folder) for folder in folders), discover=look)
        there.append(harness)
    return tuple(there)


def _look_in(
    discover: Callable[[Iterable[str | Path] | None], Iterator[Path]],
    folders: tuple[Path, ...],
    roots: Iterable[str | Path] | None,
) -> Iterator[Path]:
    return discover(folders if roots is None else roots)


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
