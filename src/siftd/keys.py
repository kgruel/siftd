"""The keys of config.toml: every one that siftd reads, what it means, and what kind of value it takes.

This is the one list of them. ``siftd config keys`` prints it, ``siftd config set`` writes nothing else, and
:func:`unknown_keys` finds what a file has besides, with what took its place where siftd 0.17 had read it.
"""

from __future__ import annotations

import difflib
import math
import re
import tomllib
from collections.abc import Callable, Iterator, Mapping
from fnmatch import fnmatchcase
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

_DEVICE_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SWITCH = {"true": True, "1": True, "yes": True, "false": False, "0": False, "no": False}  # siftd 0.17 took these words

EVERYTHING = "everything"  # ``push`` set to this instead of a list: every session on this machine
EVERYONE = "everyone"  # ``read_scopes`` set to this instead of a list: whoever can sign in reads


def as_text(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("this takes text, in quotes")  # and does not repeat it: it may be a secret
    return raw


def as_address(raw: Any) -> str:
    try:
        parts = urlsplit(as_text(raw))
        if parts.scheme in ("http", "https") and parts.hostname:
            return raw
    except ValueError:
        pass
    raise ValueError(f"{raw!r} is no address, such as https://siftd.example.com")


def as_device(raw: Any) -> str:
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


def as_count(raw: Any) -> int:
    """A whole number above 0; siftd 0.17 wrote it as text."""
    count = int(raw) if not isinstance(raw, bool) and re.fullmatch("[0-9]{1,9}", str(raw).strip()) else 0
    if count < 1:
        raise ValueError(f"{raw!r} is no whole number above 0")
    return count


def as_switch(raw: Any) -> bool:
    said = raw if isinstance(raw, bool) else _SWITCH.get(raw.strip().lower()) if isinstance(raw, str) else None
    if said is None:
        raise ValueError(f"{raw!r} is neither true nor false")
    return said


def as_minutes(raw: Any) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0 <= raw < math.inf:
        raise ValueError(f"{raw!r} is no number of minutes, which is 0 for never")
    return raw


def as_folders(raw: Any) -> tuple[Path, ...]:
    if not isinstance(raw, list) or not all(isinstance(folder, str) and folder.strip() for folder in raw):
        raise ValueError(f'{raw!r} is no list of folders, such as ["~/logs"]')
    try:
        return tuple(Path(folder).expanduser() for folder in raw)
    except RuntimeError as exc:  # no home for the ~ in one of them
        raise ValueError(f"{raw!r}: {exc}") from None


def _as_names(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list) or not all(isinstance(name, str) and name for name in raw):
        raise ValueError(f'{raw!r} is no list, such as ["one", "two"]')
    return tuple(raw)


def names_or(word: str, raw: Any) -> tuple[str, ...] | None:
    """The names in a list of at least one, or None for the ``word`` that stands for all there are."""
    if raw == word:
        return None
    if not isinstance(raw, list) or not raw or not all(isinstance(name, str) and name for name in raw):
        raise ValueError(f'{raw!r} is neither "{word}" nor a list, such as ["one", "two"]')
    return tuple(raw)


def _itself(typed: str) -> str:
    return typed


def _switched(typed: str) -> bool | str:
    return {"true": True, "false": False}.get(typed.lower(), typed)


def _as_toml(typed: str) -> Any:
    try:
        return tomllib.loads(f"value = {typed}")["value"]
    except tomllib.TOMLDecodeError:
        return typed  # a word: everything, or one that is none


class Kind(NamedTuple):
    """What kind of value a key takes."""

    says: str
    read: Callable[[Any], object]  # what the value comes to, or ValueError where it is of another kind
    typed: Callable[[str], Any] = _as_toml  # the value that is written for what somebody types


TEXT = Kind("text", as_text, _itself)
PLACE = Kind("a path", as_text, _itself)
ADDRESS = Kind("an address, https://...", as_address, _itself)
DEVICE = Kind("a name", as_device)
PORT = Kind("a port", as_port)
COUNT = Kind("a whole number", as_count)
SWITCH = Kind("true or false", as_switch, _switched)
MINUTES = Kind("minutes, or 0", as_minutes)
NAMES = Kind("a list of names", _as_names)
FOLDERS = Kind("a list of folders", as_folders)
READERS = Kind(f'a list of names, or "{EVERYONE}"', partial(names_or, EVERYONE))
PUSHED = Kind(f'a list of names, or "{EVERYTHING}"', partial(names_or, EVERYTHING))


class Key(NamedTuple):
    """A key, dotted, with ``NAME`` where a name of somebody's own stands."""

    name: str
    kind: Kind
    means: str
    default: Any = None  # what siftd goes by where nothing is set; None where that is nothing, or depends


def _sign_in(table: str, whose: str) -> tuple[Key, ...]:
    """The keys of a table that says how to sign in to a server from here."""
    return (
        Key(f"{table}.token", TEXT, f"The token to show {whose}: itself, env:NAME or file:PATH"),
        Key(f"{table}.token_command", TEXT, f"A command that prints the token to show {whose}"),
        Key(f"{table}.issuer", ADDRESS, f"The sign-in service of {whose}, for siftd auth login"),
        Key(f"{table}.client_id", TEXT, "What siftd is called at that service; no secret"),
        Key(f"{table}.scope", TEXT, "The scopes to ask it for, with spaces between them", "openid offline_access"),
        Key(f"{table}.device_authorization_endpoint", ADDRESS, "Where a sign-in begins, if the service does not say"),
        Key(f"{table}.token_endpoint", ADDRESS, "Where a sign-in is renewed, if the service does not say"),
    )


KEYS: tuple[Key, ...] = (
    Key("vault.path", PLACE, "Where the vault is: the logs themselves, as they were captured"),
    Key("annotations.path", PLACE, "Where the tags are"),
    Key("accounts.path", PLACE, "Where a server keeps what each person pushed"),
    Key("index.path", PLACE, "Where the index is, which siftd makes from the others"),
    Key("vectors.path", PLACE, "Where the vectors for search by meaning are"),
    Key("legacy.path", PLACE, "Where the database of siftd 0.17 is"),
    Key("db.path", PLACE, "The same, as siftd 0.17 called it"),
    Key("device.name", DEVICE, "What this machine is called in its vault and its tags; unset, its host name"),
    Key("adapters.NAME.enabled", SWITCH, "Whether to take in the logs of the harness NAME", True),
    Key("adapters.NAME.locations", FOLDERS, "Where to look for the logs of the harness NAME, and nowhere else"),
    Key(
        "embed.backend",
        TEXT,
        "What makes the vectors for search by meaning: fastembed or ollama, on this machine; voyage, openai, gemini, "
        "jina or mistral, which are sent the text of every conversation; custom; or off",
    ),
    Key("embed.api_key", TEXT, "The key to show whoever makes the vectors: itself, env:NAME or file:PATH"),
    Key("embed.api_key_command", TEXT, "A command that prints that key"),
    Key("embed.model", TEXT, "The model that makes the vectors, where not the usual one; ollama and custom need it"),
    Key("embed.model_path", PLACE, "The folder with the files of that model, for fastembed without a network"),
    Key("embed.dimensions", COUNT, "How long the vectors are to be, for a model that can make shorter ones"),
    Key("embed.base_url", ADDRESS, "Where whoever makes the vectors answers, up to /embeddings; custom needs it"),
    Key("embed.document_prefix", TEXT, "What goes in front of each text of a conversation, for ollama and custom"),
    Key("embed.query_prefix", TEXT, "What goes in front of what is searched for, for ollama and custom"),
    Key("embed.auto_index", SWITCH, "Whether siftd ingest makes vectors for what is new", True),
    Key("embed.db_path", PLACE, "Where siftd 0.17 kept its vectors, if not beside its database"),
    Key("serve.host", TEXT, "The address that siftd serve listens at", "127.0.0.1"),
    Key("serve.port", PORT, "The port that siftd serve listens at", 8484),
    Key("serve.hosts", NAMES, "What else a server without sign-in is reached by, without http:// or a port"),
    Key("serve.ui_dir", PLACE, "The folder of a web page to serve in the place of siftd's own"),
    Key("serve.live", SWITCH, "Whether to show this machine's running sessions; unset, only where nobody signs in"),
    Key(
        "serve.ingest_every",
        MINUTES,
        "How often to take in this machine's logs, for siftd serve; else 5, or 0 with sign-in",
    ),
    Key("serve.auth.static_token", TEXT, "The one token that lets in, or env:NAME"),
    Key("serve.auth.identity", TEXT, "Who somebody with that one token is", "local"),
    Key("serve.auth.issuer", ADDRESS, "The sign-in service (OIDC) whose tokens let in"),
    Key("serve.auth.audience", TEXT, "Whom the tokens of the issuer must be for", "siftd"),
    Key("serve.auth.jwks_url", ADDRESS, "The keys of the issuer, if it does not say where they are"),
    Key("serve.auth.introspection_url", ADDRESS, "Where to ask what a token is worth, in the place of an issuer"),
    Key("serve.auth.client_id", TEXT, "As whom to ask at the introspection_url"),
    Key("serve.auth.client_secret", TEXT, "With which secret to ask there, or env:NAME"),
    Key("serve.auth.identity_claim", TEXT, "The claim that says who a caller is; unset, sub, or username if asked"),
    Key("serve.auth.scope_claims", NAMES, "The claims to read a caller's scopes from", ["scope"]),
    Key("serve.auth.required_scopes", NAMES, "The scopes that everybody needs, all of them"),
    Key("serve.auth.read_scopes", READERS, "The scopes to read with; a server with sign-in does not start without"),
    Key("serve.auth.annotate_scopes", NAMES, "The scopes to tag with"),
    Key("serve.auth.write_scopes", NAMES, "The scopes to push, tag and erase one's own with; unset, everybody may"),
    Key("serve.auth.admin_scopes", NAMES, "The scopes to erase anybody's with; unset, nobody may"),
    Key("serve.auth.browser_client_id", TEXT, "What the web page is called at the issuer, to sign in there"),
    Key(
        "serve.auth.browser_scopes",
        NAMES,
        "The scopes the web page asks for",
        ["openid", "profile", "email", "offline_access"],
    ),
    *_sign_in("auth", "a server"),
    Key("sync.remotes.NAME.path", ADDRESS, "The address of a siftd server, to push to and pull from as NAME"),
    Key("sync.remotes.NAME.push", PUSHED, "The projects that the server NAME is sent; unset, nothing"),
    *_sign_in("sync.remotes.NAME.auth", "the server NAME"),
)

_NO_SSH = "siftd goes to a server over HTTP, and `sync.remotes.NAME.path` is its address"
_FIVE_MINUTES = "siftd waits for a server up to 5 minutes, and nothing changes that"
_FROM_HERE = "every command answers from this machine's own index, and `siftd db pull NAME` brings what a server has"
_A_PROXY = "siftd counts nobody's requests, which a proxy in front of it can"
_ASKED = "the two ends compare what they have at each push and pull, and only what lacks goes over"

#: What siftd 0.17 read and this one does not, with what took its place; ``*`` is one name. It goes with siftd 1.0.
_IN_0_17: dict[str, str] = {
    "serve.allow_live_endpoints": "`serve.live` is the key for it, but a no still holds under the old name until 1.0",
    "serve.auth.read_all_scopes": "`serve.auth.read_scopes` says who may read, and whoever may reads everything",
    "serve.db": "`index.path` and `vault.path` say what a server reads, as for every command",
    "serve.url": _FROM_HERE,
    "serve.delegate": _FROM_HERE,
    "serve.timeout": _FROM_HERE,
    "serve.rate_limit_per_minute": _A_PROXY,
    "serve.trusted_proxies": _A_PROXY,
    "serve.request_max_body_size": "a push comes in small parts, and nothing sets how large one may be",
    "query.limit": "`siftd query -n N` says how many",
    "query.chars": "`siftd show ID --full` prints everything",
    "query.tool_chars": "`siftd show ID --full` prints everything",
    "ui.theme": "siftd prints in the colours of the terminal",
    "ui.ascii": "siftd writes the same signs everywhere",
    "ingestion.filter_binary": "the vault keeps each log whole",
    "search.log": "siftd does not keep what is searched for",
    "update.check": "siftd looks for a newer one only at `siftd upgrade --check`",
    "tag_prefixes.*": "`siftd query -t shell:` finds every tag that begins so, for any beginning",
    "sync.strategy": _ASKED,
    "sync.remotes.*.strategy": _ASKED,
    **{f"sync.remotes.*.last_{what}": _ASKED for what in ("push", "pull", "sent")},
    **{f"sync.remotes.*.last_{what}_filters": _ASKED for what in ("push", "pull", "sent")},
    "sync.remotes.*.host": _NO_SSH,
    "sync.ssh.*": _NO_SSH,
    "sync.remotes.*.ssh.*": _NO_SSH,
    "sync.*_timeout_s": _FIVE_MINUTES,
    "sync.http.*": _FIVE_MINUTES,
    "sync.remotes.*.*_timeout_s": _FIVE_MINUTES,
    "sync.remotes.*.http.*": _FIVE_MINUTES,
    "sync.remotes.*.filters.*": "`sync.remotes.NAME.push` says which projects go",
}


def parts_of(key: str) -> list[str]:
    """The names in a dotted key as TOML has it: `sync.remotes."box.lan".push` are four. ValueError where it is none."""
    try:
        said = tomllib.loads(f"{key} = 0")
    except tomllib.TOMLDecodeError:
        said = {}
    parts = []
    while isinstance(said, dict) and len(said) == 1:
        (name, said), *_ = said.items()
        parts.append(name)
    if said != 0:
        raise ValueError(f"{key!r} is no key, which is names with dots between them")
    return parts


def dotted(parts: list[str]) -> str:
    return ".".join(name if re.fullmatch("[A-Za-z0-9_-]+", name) else f'"{name}"' for name in parts)


def _fits(name: str, parts: list[str]) -> bool:
    pattern = name.split(".")
    return len(pattern) == len(parts) and all(p == "NAME" or p == part for p, part in zip(pattern, parts, strict=True))


def key_for(key: str) -> Key | None:
    """The entry of the table for ``key``, or None where siftd reads no such key."""
    parts = parts_of(key)
    return next((entry for entry in KEYS if _fits(entry.name, parts)), None)


def _instead(parts: list[str]) -> str | None:
    """What took the place of a key that siftd 0.17 had and this one has not; None for any other."""
    for pattern, note in _IN_0_17.items():
        names = pattern.split(".")
        if len(names) == len(parts) and all(map(fnmatchcase, parts, names)):
            return note
    return None


def _nearest(parts: list[str]) -> str:
    """What to say of a key that no siftd had."""
    like = []
    for entry in KEYS:  # a remote, or a harness, is called what it was called
        names = entry.name.split(".")
        given = parts if len(parts) == len(names) else names
        like.append(dotted([own if name == "NAME" else name for name, own in zip(names, given, strict=True)]))
    near = difflib.get_close_matches(dotted(parts), like, n=1, cutoff=0.8)
    return f"there is no such key, but there is `{near[0]}`" if near else "there is no such key"


def checked(key: str, typed: str) -> Any:
    """The value that ``typed`` is for ``key``. ValueError where siftd reads no such key, or a value of another kind."""
    if (entry := key_for(key)) is None:
        before = _instead(parts := parts_of(key))
        why = f"it was a key of siftd 0.17, and now {before}" if before else _nearest(parts)
        raise ValueError(f"{key}: {why}. `siftd config keys` lists them all")
    value = entry.kind.typed(typed)
    try:
        entry.kind.read(value)
    except ValueError as exc:
        raise ValueError(f"{key}: {exc}") from None
    return value


def _set_in(config: Mapping[str, Any], *above: str) -> Iterator[tuple[list[str], Any]]:
    """Every key that ``config`` sets, with its value; a table is a value only where siftd has a key of that name."""
    for name, value in config.items():
        parts = [*above, name]
        if isinstance(value, Mapping) and not any(_fits(entry.name, parts) for entry in KEYS):
            yield from _set_in(value, *parts)
        else:
            yield parts, value


def unknown_keys(config: Mapping[str, Any]) -> dict[str, str]:
    """The keys that ``config`` sets and siftd does not have, each with what took its place, if anything did. Not those
    of ``[adapters]``, which :func:`siftd.config.not_read` looks at."""
    return {
        dotted(parts): _instead(parts) or _nearest(parts)
        for parts, _ in _set_in(config)
        if parts[0] != "adapters" and not any(_fits(entry.name, parts) for entry in KEYS)
    }


def misread(config: Mapping[str, Any]) -> dict[str, str]:
    """The keys that ``config`` gives a value of another kind than siftd takes, each with what is wrong. Not those of
    ``[adapters]``, as for :func:`unknown_keys`."""
    wrong = {}
    for parts, value in _set_in(config):
        for entry in KEYS:
            if parts[0] != "adapters" and _fits(entry.name, parts):
                try:
                    entry.kind.read(value)
                except ValueError as exc:
                    wrong[dotted(parts)] = str(exc)
    return wrong
