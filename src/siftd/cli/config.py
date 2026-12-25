"""``siftd config``: what config.toml sets, one key of it, and every key that there is."""

from __future__ import annotations

import argparse
import json
import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, TextIO

from siftd import paths
from siftd.config import SET, get_config, load_config, set_config, without_secrets
from siftd.keys import KEYS, Key, dotted, key_for, parts_of
from siftd.surface.render import render_json

# Where each store lies by itself, for `siftd config get`, as siftd 0.17 answered for db.path.
_PLACES = {
    "vault.path": paths.vault_dir,
    "annotations.path": paths.annotations_dir,
    "accounts.path": paths.accounts_dir,
    "index.path": paths.index_db_path,
    "vectors.path": paths.vectors_dir,
    "legacy.path": paths.legacy_db_path,
    "db.path": paths.legacy_db_path,
}


def add_parser(subparsers: argparse._SubParsersAction, shared: argparse.ArgumentParser) -> None:
    what = "Print what config.toml sets, or read or write one key of it"
    parser = subparsers.add_parser(
        "config", help=what, description=f"{what}. A secret is shown as {SET}.", parents=[shared]
    )
    commands = parser.add_subparsers(dest="config_command", metavar="COMMAND")
    get = commands.add_parser(
        "get", help="Print the value of a key, a secret too, or what siftd goes by unset", parents=[shared]
    )
    write = commands.add_parser("set", help='Write a value, a list as TOML has it: \'["a", "b"]\'', parents=[shared])
    for one in (get, write):
        one.add_argument("key", metavar="KEY", help="A key with dots in it, such as serve.port")
    write.add_argument("value", metavar="VALUE", help="What it is to be")
    commands.add_parser("keys", help="List every key, with what it means and takes", parents=[shared])
    commands.add_parser("path", help="Print where config.toml is", parents=[shared])


def run(ns: argparse.Namespace, config_path: Path | None, *, stdout: TextIO, stderr: TextIO) -> int:
    def answer(data: Mapping[str, Any], *lines: str) -> int:
        if ns.out_json:
            lines = (render_json(data),)
        stdout.writelines(f"{line}\n" for line in lines)
        return 0

    key, where = getattr(ns, "key", ""), config_path or paths.config_file()
    if ns.config_command == "path":
        return answer({"path": str(where)}, str(where))
    if ns.config_command == "keys":
        rows = [{"key": k.name, "takes": k.kind.says, "default": k.default, "means": k.means} for k in KEYS]
        return answer({"keys": rows}, *map(_entry, KEYS))
    try:
        config = load_config(config_path)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError) as exc:
        stderr.write(f"error: {where} cannot be read: {exc}\n")
        return 2
    if ns.config_command is None:
        shown = without_secrets(config)
        return answer({"config": shown}, *([*_settings(shown)] or [f"Nothing is set in {where}."]))
    try:
        if ns.config_command == "set":
            shown = without_secrets(set_config(key, ns.value, path=config_path), key)
            line = f"Set {key} = {shown if shown == SET else _toml(shown)} in {where}."
            return answer({"key": key, "value": shown, "path": str(where)}, *(() if ns.quiet else (line,)))
        value, entry = get_config(key, path=config_path), key_for(key)
    except ValueError as exc:
        stderr.write(f"error: {exc}\n")
        return 2
    if isinstance(value, dict):  # one secret asked for by its name is given
        value = without_secrets(value, key)
        return answer({"key": key, "found": True, "value": value}, *_settings(value, *parts_of(key)))
    found = value is not None
    if not found and entry is not None:
        value = str(_PLACES[entry.name](config_path)) if entry.name in _PLACES else entry.default
    if value is None:
        stderr.write(f"error: {key} is not set\n" if entry else f"error: {key}: there is no such key\n")
        return answer({"key": key, "found": False, "value": None}, *()) or 1
    line = value if isinstance(value, str) else _toml(value)
    note = " (unset)" if not found and stdout.isatty() else ""
    return answer({"key": key, "found": found, "value": value}, f"{line}{note}")


def _toml(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _entry(key: Key) -> str:
    unset = "" if key.default is None else f"; {key.default if isinstance(key.default, str) else _toml(key.default)}"
    return f"{key.name} ({key.kind.says}{unset}{' if unset' if unset else ''}): {key.means}"


def _settings(table: Mapping[str, Any], *above: str) -> Iterator[str]:
    """What ``table`` sets as lines of dotted keys, each value written as config.toml has it."""
    for name, value in table.items():
        if isinstance(value, Mapping):
            yield from _settings(value, *above, name)
        else:
            yield f"{dotted([*above, name])} = {value if value == SET else _toml(value)}"
