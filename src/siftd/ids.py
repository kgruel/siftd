"""Deterministic, URL-safe, slash-free identities and canonical sln refs.

Every durable identity starts from a canonical typed reference:
- Session:    ``session:<harness>/<sid>``
- Annotation: ``edge:tagged:session:<harness>/<sid>:<tag>``
- Capture:    ``cap:<device>/<source>@<generation>:<line>``

Wire/URL identifiers (``session_id``, ``event_id``, ``workspace_id``) are
derived deterministically from versioned, domain-labeled SHA-256 preimages
encoded in lowercase RFC 4648 base32 (no padding, no slashes, no percent
encoding needed in Litestar paths or Sieve routes).

On a server that several people push to, each of them has an account, and an
account's ids are made of its name and the reference: two people's copies of one
session are two sessions. A personal machine has no accounts, and its ids are
made of the reference alone.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import re
import string
from pathlib import PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote, unquote_to_bytes

if TYPE_CHECKING:
    from harnesslog import SessionKey

ID_VERSION = 1

#: Under what `siftd db import` keeps the rows of ``siftd.db``, the database of siftd 0.17, in a vault: all of a
#: conversation that nothing else has; and beside the log of one that siftd holds, only those that say what it was
#: called and of which project it is, or all again where they say more than the log. No harness has a name with a dot in
#: it.
OLD_ROWS, OLD_NAMES, OLD_MORE = OLD_KINDS = ("siftd.db", "siftd.db-names", "siftd.db-more")

_SESSION_PREFIX = "s_"
_EVENT_PREFIX = "e_"
_WORKSPACE_PREFIX = "w_"
_HASH_BYTES = 15  # 120 bits -> 24 base32 chars -> 26 chars total with 2-char prefix

_SAFE_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")
_HARNESS_RE = re.compile(r"\A[a-z][a-z0-9_]*\Z")
_FOLDER_LETTERS = frozenset(string.ascii_lowercase + string.digits)
_CAPITAL_RE = re.compile(r"\^([a-z])")
_FILE_NAME_MAX = 255  # bytes, on every file system siftd runs on
_SESSION_REF_RE = re.compile(r"\Asession:([a-z][a-z0-9_]*)/([^\s]+)\Z")


def _digest_id(domain: str, prefix: str, *parts: str, account: str | None = None) -> str:
    """Domain-labeled, versioned deterministic ID (26 chars, lowercase base32).

    An account goes first, and its length stands in the label, so that neither a reference nor another account's name
    can spell the same bytes.
    """
    h = hashlib.sha256()
    h.update(f"siftd:{domain}:v{ID_VERSION}".encode())
    if account is not None:
        if not account:
            raise ValueError("an account has a name")
        h.update(f":{len(account.encode('utf-8'))}".encode())
        parts = (account, *parts)
    for part in parts:
        h.update(b"\x00")
        h.update(part.encode("utf-8"))
    token = base64.b32encode(h.digest()[:_HASH_BYTES]).decode("ascii").lower()
    return f"{prefix}{token}"


def canonical_sid(
    harness: str,
    external_id: str,
    path_key: SessionKey | None = None,
) -> str:
    """Resolve the canonical per-harness session identifier (``<sid>``).

    When a path-derived :class:`harnesslog.SessionKey` is available, its ``sid``
    takes precedence (path key wins over content disagreements). Otherwise,
    strips the leading ``<harness>::`` prefix from ``external_id`` and normalizes
    Claude sub-agent ``<session>::agent::<agent_id>`` to ``<session>.<agent_id>``
    so legacy v16 DB rows match captured raw logs identically. Pi Roam keeps a
    session's agents in one file with it, so there the ``external_id`` says which
    of them it is, and never the path.
    """
    if path_key is not None and path_key.sid and harness != "pi_roam":
        return path_key.sid
    raw = external_id.strip()
    lead = f"{harness}::"
    if raw.startswith(lead):
        raw = raw[len(lead) :].strip()
    if not raw:
        raise ValueError(f"cannot derive canonical sid for harness={harness!r}, external_id={external_id!r}")
    if harness in ("claude_code", "pi_roam") and "::agent::" in raw:
        raw = raw.replace("::agent::", ".", 1)
    elif harness == "aider":
        raw = raw.replace(" ", "T")
    if any(ch.isspace() for ch in raw):
        raw = "".join("".join(f"%{b:02X}" for b in ch.encode("utf-8")) if ch.isspace() else ch for ch in raw)
    return raw


def session_ref(harness: str, sid: str) -> str:
    """Canonical sln session reference: ``session:<harness>/<sid>``."""
    if not _HARNESS_RE.fullmatch(harness):
        raise ValueError(f"invalid harness name: {harness!r}")
    if not sid or any(ch.isspace() for ch in sid):
        raise ValueError(f"invalid session sid: {sid!r}")
    return f"session:{harness}/{sid}"


def parse_session_ref(ref: str) -> tuple[str, str]:
    """Parse ``session:<harness>/<sid>`` into ``(harness, sid)``."""
    m = _SESSION_REF_RE.fullmatch(ref)
    if not m:
        raise ValueError(f"invalid canonical session ref: {ref!r}")
    return m.group(1), m.group(2)


def session_with_agents(canonical_ref: str) -> str | None:
    """The session whose log holds this conversation, where a harness keeps a session and its agents in one, as Pi Roam
    does: ``session:pi_roam/<session>``, also for ``session:pi_roam/<session>.<agent>``. None for any other harness."""
    harness, sid = parse_session_ref(canonical_ref)
    return session_ref(harness, re.sub(r"\.[0-9]+\Z", "", sid)) if harness == "pi_roam" else None


def imported_source(canonical_ref: str, kind: str = OLD_ROWS) -> str:
    """The vault source for what ``siftd.db`` had of a conversation: ``siftd.db/<harness>%2F<sid>``.

    It says whose rows they are also when they are erased, which is how an erased conversation stays gone.
    """
    harness, sid = parse_session_ref(canonical_ref)
    return f"{kind}/{quote(f'{harness}/{sid}', safe='')}"


def imported_ref(source: str) -> str | None:
    """The conversation whose rows a vault source of ``siftd.db`` holds, of any kind; None for any other source."""
    kind, _, name = source.partition("/")
    if kind not in OLD_KINDS:
        return None
    ref = f"session:{unquote(name)}"
    with contextlib.suppress(ValueError):
        parse_session_ref(ref)
        if imported_source(ref, kind) == source:
            return ref
    return None


def session_id(canonical_ref: str, *, account: str | None = None) -> str:
    """URL-safe, slash-free deterministic session ID (``s_<24 base32>``), of an account's copy when one is named."""
    parse_session_ref(canonical_ref)
    return _digest_id("session-id", _SESSION_PREFIX, canonical_ref, account=account)


def event_id(canonical_ref: str, kind: str, event_key: str, *, account: str | None = None) -> str:
    """URL-safe, slash-free deterministic event ID (``e_<24 base32>``).

    ``event_key`` is a stable key within ``(canonical_ref, kind)`` — e.g.
    ``native:<id>``, ``line:<n>:<i>``, or ``seq:<ord>`` for legacy unaddressed rows.
    """
    parse_session_ref(canonical_ref)
    if not kind or not event_key:
        raise ValueError(f"event_id requires non-empty kind and event_key, got {kind!r}, {event_key!r}")
    return _digest_id("event-id", _EVENT_PREFIX, canonical_ref, kind, event_key, account=account)


def normalize_workspace_path(path: str) -> str:
    """Normalize trailing slashes on a workspace path while preserving root ``/``."""
    cleaned = path.strip()
    if not cleaned:
        raise ValueError("workspace path cannot be empty")
    if cleaned == "/":
        return "/"
    return str(PurePosixPath(cleaned)).rstrip("/") or "/"


def workspace_id(path: str, *, account: str | None = None) -> str:
    """URL-safe, slash-free deterministic workspace ID (``w_<24 base32>``): one path on two people's machines is two
    folders."""
    return _digest_id("workspace-id", _WORKSPACE_PREFIX, normalize_workspace_path(path), account=account)


def account_folder(account: str) -> str:
    """The name of the folder that keeps ``account``'s files: ``ada@example.org``, or ``^ada%20^lovelace``.

    An account is called whatever its sign-in says. Small letters, digits and ``-_.@+`` stand for themselves (but for
    punctuation at the start, so that no folder is hidden or reads as an option), ``^a`` is a capital, and any other
    character is its UTF-8 bytes as ``%xx``. All of it is ASCII and in small letters, so two accounts have two folders
    also where a file system ignores case. A name that is empty, unprintable or too long for a file name is a
    ``ValueError``.
    """
    if not account or not account.isprintable():
        raise ValueError(f"not an account's name: {account!r:.80}")

    def spelled(at: int, ch: str) -> str:
        if ch in _FOLDER_LETTERS or (at and ch in "-_.@+"):
            return ch
        return f"^{ch.lower()}" if ch.isascii() and ch.isupper() else "".join(f"%{b:02x}" for b in ch.encode("utf-8"))

    folder = "".join(spelled(at, ch) for at, ch in enumerate(account))
    if len(folder) > _FILE_NAME_MAX:
        raise ValueError(f"an account's name too long for a folder's: {account!r:.80}")
    return folder


def account_of_folder(folder: str) -> str | None:
    """The account whose folder is called ``folder`` (:func:`account_folder`), or None when no account's is."""
    unescaped = _CAPITAL_RE.sub(lambda m: m[1].upper(), folder)
    with contextlib.suppress(ValueError):  # UnicodeDecodeError is one
        account = unquote_to_bytes(unescaped).decode("utf-8")
        if account_folder(account) == folder:
            return account
    return None


def annotation_edge_ref(canonical_session_ref: str, tag: str) -> str:
    """Canonical sln edge reference: ``edge:tagged:<session_ref>:<tag>``."""
    parse_session_ref(canonical_session_ref)
    if not tag or any(ch.isspace() for ch in tag) or not tag.isprintable():
        raise ValueError(f"invalid tag name: {tag!r}")
    return f"edge:tagged:{canonical_session_ref}:{tag}"


def capture_address_ref(device: str, source: str, generation: int, line: int) -> str:
    """Canonical capture address reference: ``cap:<device>/<source>@<gen>:<line>``."""
    if not device or "/" in device or any(ch.isspace() for ch in device):
        raise ValueError(f"invalid device: {device!r}")
    if not source or any(ch.isspace() for ch in source):
        raise ValueError(f"invalid source: {source!r}")
    if generation < 1 or line < 1:
        raise ValueError(f"generation and line must be >= 1, got {generation}, {line}")
    return f"cap:{device}/{source}@{generation}:{line}"


def is_safe_id(value: str) -> bool:
    """True when ``value`` is a URL-safe, slash-free identifier."""
    return bool(_SAFE_ID_RE.fullmatch(value))
