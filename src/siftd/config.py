"""Configuration management for siftd (``~/.config/siftd/config.toml``)."""

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import subprocess
import tomllib
from collections.abc import Callable, Iterable, Iterator, MutableMapping
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any

import tomlkit
from harnesslog import Harness
from harnesslog.decoders import HARNESSES

from siftd.keys import as_device, as_folders, as_switch, checked, dotted, parts_of, unknown_keys
from siftd.paths import atomic_write_secure, config_file

#: What is shown in the place of a secret that is set.
SET = "(set)"
# The last part of a key that holds a secret: auth.token, embed.api_key, serve.auth.static_token, client_secret,
# delegation_token. Not token_command, api_key_command or token_endpoint, which say where one comes from.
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


class SecretError(ValueError):
    """Why a secret cannot be had, in words that have nothing of it. ``quoted`` is what a command said of that itself:
    nobody knows what is in it, so whoever shows it decides that."""

    def __init__(self, said: str, quoted: str = "") -> None:
        super().__init__(said)
        self.quoted = quoted


def referred(ref: str, *, what: str = "the token") -> str:
    """The secret that a setting stands for: ``env:NAME``, ``file:PATH``, or itself. ``what`` it is, for a message."""
    kind, _, rest = ref.partition(":")
    if kind == "env":
        if not (value := os.environ.get(rest)):
            raise SecretError(f"{what} is to come from the environment, and {rest} is not set")
        return value
    if kind == "file":
        try:
            return Path(rest).expanduser().read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise SecretError(f"cannot read {what} from {rest}: {exc.strerror}") from None
        except (UnicodeDecodeError, RuntimeError):  # RuntimeError: no home for a ~
            raise SecretError(f"cannot read {what} from {rest}") from None
    return ref


def printed_by(command: str, *, key: str) -> str:
    """The secret that ``command`` prints, which config.toml has under ``key``."""
    try:
        done = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=60, check=False)
    except subprocess.TimeoutExpired:
        raise SecretError(f"{key} did not finish") from None
    except UnicodeDecodeError:
        raise SecretError(f"{key} printed what is no text") from None
    if done.returncode:
        raise SecretError(f"{key} failed", quoted=done.stderr.strip()[:300])
    return done.stdout.strip()


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Read config.toml as a plain dict (empty dict when absent)."""
    cfg = path or config_file()
    if not cfg.exists():
        return {}
    return tomllib.loads(cfg.read_text(encoding="utf-8"))


def get_config(key: str, *, default: Any = None, path: Path | None = None) -> Any:
    """Read a dotted key (e.g. ``serve.host`` or ``device.name``) from config."""
    node: Any = load_config(path)
    for part in parts_of(key):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def set_config(key: str, typed: str, *, path: Path | None = None) -> Any:
    """Write what somebody ``typed`` for a dotted key into config.toml atomically, preserving formatting, and answer the
    value it is. ValueError where siftd reads no such key, or not such a value."""
    cfg, value, parts = path or config_file(), checked(key, typed), parts_of(key)
    if parts[0] == "adapters" and parts[1] not in _HARNESSES:
        raise ValueError(f"adapters.{parts[1]}: {_NO_SUCH_HARNESS}")
    doc = tomlkit.parse(cfg.read_text(encoding="utf-8")) if cfg.exists() else tomlkit.document()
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
    return value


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
        return as_device(raw)
    except ValueError as exc:
        mends = "" if where in ("--device", "SIFTD_DEVICE") else "; `siftd config set device.name NAME` sets one"
        raise ValueError(f"{where}: {exc}{mends}") from None


@dataclass(frozen=True)
class HarnessSetting:
    """What ``[adapters.NAME]`` says of a harness: whether siftd takes in its logs, and from which folders where not
    from its own."""

    enabled: bool = True
    folders: tuple[Path, ...] = ()


#: What siftd 0.17 took from web pages, and had the same settings for. They are no harnesses, and wait here for siftd to
#: take in such chats again.
WEB_CHATS = frozenset({"chatgpt_web", "claude_web", "gemini_web"})
_HARNESSES = frozenset(harness.name for harness in HARNESSES)
_NOT_READ_FOR = "siftd knows no harness of this name; nothing is read for it (0.18 takes no adapters of one's own)"
_NO_SUCH_HARNESS = f"siftd knows no harness of this name, but {', '.join(sorted(_HARNESSES))}"


def not_read(path: Path | None = None) -> dict[str, str]:
    """What config.toml says to no effect, each with why: the keys that siftd does not have, with what took their place,
    and the harnesses it does not know; but not one that is turned off, which :func:`harness_settings` refuses."""
    said = load_config(path)
    adapters = said.get("adapters")
    found = unknown_keys(said)
    for name, table in adapters.items() if isinstance(adapters, dict) else ():
        if name not in _HARNESSES | WEB_CHATS:
            with contextlib.suppress(ValueError):
                _harness_settings({name: table}, "")
                found[dotted(["adapters", name])] = _NOT_READ_FOR
    return found


def harness_settings(path: Path | None = None) -> dict[str, HarnessSetting]:
    """What config.toml says of harnesses, by the name of each: ``[adapters.NAME]``, as in siftd 0.17, with
    ``enabled = false`` for one to leave alone, and ``locations`` for the folders to look in and no others. ValueError
    names the key that is none, or whose value is of another kind; of a harness that siftd does not know, only where it
    is one to leave alone."""
    return _harness_settings(load_config(path).get("adapters", {}), f" in {path or config_file()}")


def _harness_settings(said: Any, where: str) -> dict[str, HarnessSetting]:
    if not isinstance(said, dict):
        raise ValueError(f"adapters{where}: {said!r} is no table of harnesses")
    settings = {}
    for name, table in said.items():
        key = f"adapters.{name}"
        if name in WEB_CHATS:
            continue
        if name not in _HARNESSES:
            if isinstance(table, dict) and not _as(as_switch, table.get("enabled", True), f"{key}.enabled{where}"):
                raise ValueError(f"{key}{where}: {_NO_SUCH_HARNESS}")  # somebody said no, and nobody knows to what
            continue
        if not isinstance(table, dict):
            raise ValueError(f"{key}{where}: {table!r} is no table with locations or enabled in it")
        if unknown := sorted(table.keys() - {"enabled", "locations"}):
            raise ValueError(f"{key}.{unknown[0]}{where}: siftd knows only locations and enabled there")
        settings[name] = HarnessSetting(
            _as(as_switch, table.get("enabled", True), f"{key}.enabled{where}"),
            _as(as_folders, table.get("locations", []), f"{key}.locations{where}"),
        )
    return settings


def _as[T](read: Callable[[Any], T], raw: Any, where: str) -> T:
    try:
        return read(raw)
    except ValueError as exc:
        raise ValueError(f"{where}: {exc}") from None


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


def embeds_new(path: Path | None = None) -> bool:
    """Whether an ingest makes vectors for what is new, where there is something to make them: ``embed.auto_index``, as
    in siftd 0.17. ValueError where that is neither yes nor no."""
    said = get_config("embed.auto_index", default=True, path=path)
    return _as(as_switch, said, f"embed.auto_index in {path or config_file()}")


def serve_config(path: Path | None = None) -> dict[str, Any]:
    """Return the ``[serve]`` table (or empty dict)."""
    val = load_config(path).get("serve")
    return dict(val) if isinstance(val, dict) else {}


def lacks_a_name(device: str | None, *, path: Path | None = None) -> str | None:
    """What to say of a server with sign-in that would go by its host name, for ``device`` was not given either."""
    if auth_config(path) is None or given_device_name(device, path=path) is not None:
        return None
    named = device_name(path=path)
    return (
        "a server with sign-in needs a name that stays. What is tagged and erased on it is kept under that name, and "
        f"says who did it only while the server still has it; now it would be the host name, {named!r}. Write name = "
        f"{json.dumps(named)} under [device], or another, and keep it"
    )


def auth_config(path: Path | None = None) -> dict[str, Any] | None:
    """Return the ``[serve.auth]`` table, or None when empty/unset."""
    val = serve_config(path).get("auth")
    if isinstance(val, dict) and val:
        return dict(val)
    return None
