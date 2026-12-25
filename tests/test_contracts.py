"""Stage 0 core contract tests (IDs, annotations, pricing, disposable index schema & swap)."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import sqlite3
import stat
import tempfile
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

import pytest
from ftsvec import Index as SearchIndex
from harnesslog import SessionKey
from hypothesis import example, given, settings
from hypothesis import strategies as st
from rawcask import Address
from rawcask.address import disk_name

from siftd.annotations import (
    AnnotationEvent,
    append_annotation,
    append_annotations,
    device_log_path,
    effective_tags_by_session,
    fold_annotations,
    format_utc_instant,
    lines_of_other_kinds,
    of_another_kind,
    parse_utc_instant,
    read_annotations,
    read_device_log,
)
from siftd.config import SET, set_config, without_secrets
from siftd.ids import (
    OLD_KINDS,
    account_folder,
    account_of_folder,
    annotation_edge_ref,
    canonical_sid,
    capture_address_ref,
    clean_remote,
    event_id,
    folder_ref,
    imported_ref,
    imported_source,
    is_project_name,
    is_safe_id,
    normalize_workspace_path,
    parse_session_ref,
    parse_target,
    placement_edge_ref,
    project_ref,
    repository_address,
    repository_ref,
    session_id,
    session_ref,
    workspace_id,
)
from siftd.index.projects import KNOWN, Placed
from siftd.index.query import CapturedLog, OwnConversation
from siftd.index.schema import (
    INDEX_SCHEMA_VERSION,
    finalize_and_swap_index,
    open_index_ro,
    open_index_rw,
    open_staging_index,
    read_schema_version,
)
from siftd.paths import accounts_dir, list_accounts
from siftd.pricing import (
    DEFAULT_CACHE_CREATION_MULTIPLIER,
    DEFAULT_CACHE_READ_MULTIPLIER,
    CostBreakdown,
    PriceEntry,
    PricingTable,
    compute_cost,
    load_pricing_reference,
    uncached_input_tokens,
)
from siftd.surface.credentials import Credential
from siftd.surface.sync import choose

_HARNESS_ST = st.sampled_from(
    [
        "claude_code",
        "codex_cli",
        "pi_agent",
        "pi_roam",
        "antigravity_cli",
        "aider",
        "opencode",
        "vscode",
        "copilot_cli",
        "gemini_cli",
    ]
)
_SID_ST = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_.", min_size=1, max_size=40)
_TAG_ST = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_:", min_size=1, max_size=24)
_ACTOR_ST = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_", min_size=1, max_size=16)


@given(harness=_HARNESS_ST, sid=_SID_ST)
@settings(max_examples=100)
def test_session_id_is_deterministic_url_safe_and_slash_free(harness: str, sid: str) -> None:
    ref = session_ref(harness, sid)
    assert parse_session_ref(ref) == (harness, sid)
    sid_val = session_id(ref)
    assert sid_val == session_id(ref)
    assert sid_val.startswith("s_") and len(sid_val) == 26
    assert "/" not in sid_val and "%" not in sid_val and is_safe_id(sid_val)


def test_canonical_sid_aligns_claude_subagent_vault_and_legacy() -> None:
    path_key = SessionKey("claude_code", "sess-1.agent-a", "sess-1")
    from_vault = canonical_sid("claude_code", "claude_code::other::agent::x", path_key=path_key)
    from_legacy = canonical_sid("claude_code", "claude_code::sess-1::agent::agent-a")
    assert from_vault == from_legacy == "sess-1.agent-a"
    assert session_id(session_ref("claude_code", from_vault)) == session_id(session_ref("claude_code", from_legacy))


def test_canonical_sid_goes_by_what_a_log_of_several_says_and_not_by_its_path() -> None:
    path_key = SessionKey("pi_roam", "sess-1")
    said = ("pi_roam::sess-1", "pi_roam::sess-1::agent::7")
    assert [canonical_sid("pi_roam", one, path_key=path_key) for one in said] == ["sess-1", "sess-1.7"]


def test_canonical_sid_normalizes_aider_and_whitespace() -> None:
    aider_sid = canonical_sid("aider", "aider::f8e74e127577::2025-07-15 14:32:01")
    assert aider_sid == "f8e74e127577::2025-07-15T14:32:01"
    assert canonical_sid("aider", f"aider::{aider_sid}") == aider_sid
    assert session_ref("aider", aider_sid) == "session:aider/f8e74e127577::2025-07-15T14:32:01"

    other_sid = canonical_sid("vscode", "  vscode::my chat\t1  ")
    assert other_sid == "my%20chat%091"
    assert session_id(session_ref("vscode", other_sid)).startswith("s_")

    for bad in ("", "   ", "aider::", "aider::   "):
        with pytest.raises(ValueError):
            canonical_sid("aider", bad)


def test_event_workspace_and_sln_refs() -> None:
    ref = session_ref("codex_cli", "abc-123")
    e1 = event_id(ref, "prompt", "line:1:0")
    e2 = event_id(ref, "response", "line:1:0")
    assert e1 != e2 and e1.startswith("e_") and is_safe_id(e1)
    assert workspace_id("/home/me/proj/") == workspace_id("/home/me/proj")
    assert workspace_id("/home/me/proj").startswith("w_")
    assert annotation_edge_ref(ref, "work:review") == "edge:tagged:session:codex_cli/abc-123:work:review"
    assert capture_address_ref("laptop", "claude_code/s1", 1, 42) == "cap:laptop/claude_code/s1@1:42"


def _built(build: Callable[..., object], *args: object) -> object:
    """What ``build`` returns, or None when it rejects its input with ValueError."""
    try:
        return build(*args)
    except ValueError:
        return None


def _documented_id(domain: str, prefix: str, *parts: str, account: str | None = None) -> str:
    """The ids docstring's derivation: v1 domain-labeled SHA-256, NUL before each part, lowercase base32. An account's
    length goes in the label and its name before the parts."""
    whose = () if account is None else (account,)
    h = hashlib.sha256(f"siftd:{domain}:v1{''.join(f':{len(name.encode())}' for name in whose)}".encode())
    for part in (*whose, *parts):
        h.update(b"\x00" + part.encode())
    return prefix + base64.b32encode(h.digest()[:15]).decode().lower()


_FREE_TEXT_ST = st.text(st.characters(codec="utf-8"), min_size=1, max_size=10)
_PATH_ST = st.sampled_from(["/", "//", "///", "."]) | st.text(alphabet="/aX. \t", max_size=10)
# Mixes valid characters with the ones a grammar forbids (slash, whitespace, non-printable). Each builder below also
# draws a known-valid value about half the time, so every rule gets checked with the others satisfied.
_REF_PART_ST = st.text(alphabet="ab/:.é\x00 \t\u00a0", max_size=4)


@given(
    harness=_HARNESS_ST,
    sid=_SID_ST,
    kind=_FREE_TEXT_ST,
    key=_FREE_TEXT_ST,
    path=_PATH_ST,
    account=st.none() | _FREE_TEXT_ST,
)
@settings(max_examples=150)
def test_ids_are_the_documented_digests(
    harness: str, sid: str, kind: str, key: str, path: str, account: str | None
) -> None:
    """IDs are a wire format (URLs, Sieve routes): the v1 derivation is pinned, not just the shape."""
    ref = session_ref(harness, sid)
    pairs = [
        (session_id(ref, account=account), _documented_id("session-id", "s_", ref, account=account)),
        (event_id(ref, kind, key, account=account), _documented_id("event-id", "e_", ref, kind, key, account=account)),
    ]
    if path.strip():
        place = normalize_workspace_path(path)
        pairs.append(
            (workspace_id(path, account=account), _documented_id("workspace-id", "w_", place, account=account))
        )
    for got, want in pairs:
        assert got == want and is_safe_id(got)


_NAME_ST = st.text(alphabet="ab\x00", max_size=3)


@given(
    one=st.tuples(st.none() | _NAME_ST, _NAME_ST),
    other=st.tuples(st.none() | _NAME_ST, _NAME_ST),
)
@example(one=("a", "b"), other=(None, "b\x00a"))
@example(one=("a\x00session:h/b", "c"), other=("a", "b\x00session:h/c"))
@settings(max_examples=300)
def test_nobody_s_id_is_another_s(one: tuple[str | None, str], other: tuple[str | None, str]) -> None:
    """The ids of two copies are one only when account and reference both are, whatever either is made of: no reference
    spells an account and a reference. An account without a name is none."""

    def made(account: str | None, sid: str) -> object:
        return _built(lambda: session_id(f"session:h/{sid}", account=account))

    assert (made(*one) is None) == (one[0] == "" or not one[1])
    if made(*one) is not None:
        assert (made(*one) == made(*other)) == (one == other)


_ODD_SID_ST = st.text(st.sampled_from("aAbZ09-_.:/%~é編") | st.characters(codec="utf-8"), min_size=1, max_size=12)


@given(
    harness=_HARNESS_ST,
    sid=_ODD_SID_ST.filter(lambda sid: not any(map(str.isspace, sid))),
    kinds=st.permutations(OLD_KINDS),
    junk=st.text(alphabet="aA/%2F.", max_size=8),
)
@settings(max_examples=300)
def test_rows_of_siftd_db_are_kept_under_the_name_of_their_conversation(
    harness: str, sid: str, kinds: list[str], junk: str
) -> None:
    """A source of any kind says whose rows it holds by its name alone, in one spelling, and no two are one on a disk
    that knows no capitals. No harness has a source of that name, and no other source is taken for one."""
    ref, (kind, *others) = session_ref(harness, sid), kinds
    source = imported_source(ref, kind)
    assert Address("laptop", source).source == source and source.count("/") == 1
    assert imported_ref(source) == ref
    of_others = [imported_source(ref, other) for other in others]
    for another in (*of_others, imported_source(session_ref(harness, sid.swapcase()), kind)):
        assert (disk_name(another).casefold() == disk_name(source).casefold()) == (another == source)
    with pytest.raises(ValueError):
        session_ref(kind, sid)
    for name in (f"{harness}/{source.partition('/')[2]}", f"{source}/{junk}", f"{kind}/{junk}", kind, junk):
        found = imported_ref(name)
        assert found is None or imported_source(found, kind) == name


# What a sign-in may call somebody, in the letters a folder's name has to spell another way.
_ACCOUNT_ST = st.sampled_from(["ada@example.org", "Ada Lovelace", "..", ".ada", "-rf"]) | st.text(
    st.sampled_from("aAbBzZ09.-_@+ /\\:^%~ßéÉİK編") | st.characters(codec="utf-8"), min_size=1, max_size=12
)


@given(account=_ACCOUNT_ST, folder=st.text(alphabet="aA.^%4e1@-", max_size=6), data=st.data())
@settings(max_examples=400)
def test_an_account_has_a_folder_of_its_own(account: str, folder: str, data: st.DataObject) -> None:
    """An account's folder says whose it is, and no two accounts share one, also where a file system ignores case. It
    is one plain name in sight. A folder that no account's name is written as is nobody's."""
    if not account.isprintable():
        assert _built(account_folder, account) is None
        return
    kept = account_folder(account)
    assert account_of_folder(kept) == account
    assert re.fullmatch(r"[a-z0-9^%][a-z0-9^%.@+_-]*", kept)
    other = data.draw(st.sampled_from([account.swapcase(), account.casefold(), f"{account}.", kept]) | _ACCOUNT_ST)
    if (others := _built(account_folder, other)) is not None:
        assert (str(others).casefold() == kept.casefold()) == (other == account)
    whose = account_of_folder(folder)
    assert whose is None or account_folder(whose) == folder


def test_accounts_are_named_readably_and_within_a_file_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    named = {"ada@example.org": "ada@example.org", "Ada Lovelace": "^ada%20^lovelace", ".ada": "%2eada"}
    assert {account: account_folder(account) for account in named} == named
    assert len(account_folder("a" * 255)) == 255
    for bad in ("", "a" * 256, "é" * 100, "ada\n", "a\x00b", "\ud800"):
        with pytest.raises(ValueError):
            account_folder(bad)
    kept = tmp_path / "kept"
    for name in (*named.values(), "Ada", ".cache", "%41da"):
        (kept / name).mkdir(parents=True)
    (kept / "notes").touch()
    assert list_accounts(kept) == (sorted(named), [kept / n for n in ("%41da", ".cache", "Ada")])
    assert list_accounts(tmp_path / "gone") == ([], [])
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert accounts_dir() == tmp_path / "data" / "siftd" / "accounts"
    set_config("accounts.path", str(kept))
    assert accounts_dir() == kept


@given(
    harness=st.just("codex_cli") | st.text(alphabet="ab_9Z-", max_size=4),
    sid=st.just("abc-123") | _REF_PART_ST,
    tag=_REF_PART_ST,
    kind=st.text(alphabet="k", max_size=1),
    key=st.text(alphabet="k", max_size=1),
    device=st.just("laptop") | _REF_PART_ST,
    source=st.just("claude_code/s1") | _REF_PART_ST,
    generation=st.integers(-1, 3),
    line=st.integers(-1, 3),
)
@settings(max_examples=300)
def test_ref_builders_accept_exactly_the_documented_grammar(
    harness: str, sid: str, tag: str, kind: str, key: str, device: str, source: str, generation: int, line: int
) -> None:
    def token(s: str) -> bool:
        return bool(s) and not any(ch.isspace() for ch in s)

    ref_ok = re.fullmatch(r"[a-z][a-z0-9_]*", harness) is not None and token(sid)
    ref = f"session:{harness}/{sid}"
    assert _built(session_ref, harness, sid) == (ref if ref_ok else None)
    assert _built(parse_session_ref, ref) == ((harness, sid) if ref_ok else None)
    assert _built(annotation_edge_ref, ref, "pin") == (f"edge:tagged:{ref}:pin" if ref_ok else None)
    assert (_built(event_id, ref, "k", "k") is not None) == ref_ok
    valid = session_ref("codex_cli", "abc-123")
    tag_ok = token(tag) and tag.isprintable()
    assert _built(annotation_edge_ref, valid, tag) == (f"edge:tagged:{valid}:{tag}" if tag_ok else None)
    assert (_built(event_id, valid, kind, key) is not None) == bool(kind and key)
    cap_ok = token(device) and "/" not in device and token(source) and generation >= 1 and line >= 1
    cap = f"cap:{device}/{source}@{generation}:{line}"
    assert _built(capture_address_ref, device, source, generation, line) == (cap if cap_ok else None)


@given(path=_PATH_ST)
@settings(max_examples=200)
def test_normalize_workspace_path_names_the_same_path_without_a_trailing_slash(path: str) -> None:
    cleaned = path.strip()
    if not cleaned:
        assert _built(normalize_workspace_path, path) is None
        return
    norm = normalize_workspace_path(path)
    assert norm == "/" or not norm.endswith("/")
    assert normalize_workspace_path(cleaned + "/") == norm
    assert workspace_id(cleaned + "/") == workspace_id(path)
    # "//" is POSIX's implementation-defined alias of root; it is the one spelling folded into "/"
    named = PurePosixPath(cleaned)
    assert PurePosixPath(norm) == named or (norm == "/" and named == PurePosixPath("//"))


@pytest.mark.xfail(strict=True, reason="normalize_workspace_path trims whitespace before it strips the trailing slash")
@given(path=_PATH_ST)
@example(path="/proj /")
def test_normalize_workspace_path_is_idempotent(path: str) -> None:
    norm = _built(normalize_workspace_path, path)
    assert norm is None or normalize_workspace_path(str(norm)) == norm


# No "%" (so percent-decoding is exact) and no letters that spell "agent" or a harness prefix
_SID_BODY_ST = st.text(alphabet="ab1-.:T \t\u00a0\u3000", min_size=1, max_size=10)


@given(harness=_HARNESS_ST, session=_SID_BODY_ST, agent=_SID_BODY_ST, pad=st.sampled_from(["", " ", "\t "]))
@settings(max_examples=200)
def test_canonical_sid_escapes_whitespace_and_folds_each_harness_spelling(
    harness: str, session: str, agent: str, pad: str
) -> None:
    lead = f"{harness}::"
    if not session.strip():
        assert _built(canonical_sid, harness, f"{pad}{lead}{session}") is None
        return
    sid = canonical_sid(harness, f"{pad}{lead}{session}{pad}")
    assert sid == canonical_sid(harness, session)
    assert session_ref(harness, sid) and canonical_sid(harness, sid) == sid
    if harness == "aider":
        assert sid == canonical_sid(harness, session.strip().replace(" ", "T"))
    else:
        assert unquote(sid) == session.strip()
    # The id of a sub-agent in a log and its dotted form in the vault are one session, where a harness has such ids
    s, a = session.strip(), agent.strip() or "x"
    sub = canonical_sid(harness, f"{s}::agent::{a}")
    assert ("::agent::" in sub) == (harness not in ("claude_code", "pi_roam"))
    if harness in ("claude_code", "pi_roam"):
        assert sub == canonical_sid(harness, f"{s}.{a}")


@pytest.mark.xfail(strict=True, reason="canonical_sid strips one '<harness>::' and rewrites one '::agent::'")
@given(
    harness=_HARNESS_ST,
    external=st.lists(
        st.sampled_from(["a", ".", ":", " ", "::agent::", "claude_code::", "codex_cli::"]), min_size=1
    ).map("".join),
)
@example(harness="claude_code", external="s::agent::a::agent::b")
@example(harness="codex_cli", external="codex_cli::codex_cli::s")
def test_canonical_sid_is_idempotent(harness: str, external: str) -> None:
    sid = _built(canonical_sid, harness, external)
    assert sid is None or canonical_sid(harness, str(sid)) == sid


@st.composite
def _annotation_events(draw) -> list[AnnotationEvent]:
    base = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
    target = session_ref(draw(_HARNESS_ST), draw(_SID_ST))
    n = draw(st.integers(min_value=0, max_value=12))
    out: list[AnnotationEvent] = []
    for _ in range(n):
        ts = format_utc_instant(base + timedelta(seconds=draw(st.integers(0, 5))))
        out.append(
            AnnotationEvent(
                target=target,
                tag=draw(_TAG_ST),
                state=draw(st.sampled_from(["present", "absent"])),
                at=ts,
                by=draw(_ACTOR_ST),
            )
        )
    return out


@given(events=_annotation_events(), perm=st.randoms())
@settings(max_examples=80)
def test_annotation_fold_is_commutative_and_idempotent(events: list[AnnotationEvent], perm) -> None:
    shuffled = list(events)
    perm.shuffle(shuffled)
    duplicated = shuffled + events
    assert fold_annotations(events) == fold_annotations(shuffled) == fold_annotations(duplicated)
    assert effective_tags_by_session(events) == effective_tags_by_session(shuffled)


def test_annotation_tie_break_add_wins_and_per_device_roundtrip(tmp_path: Path) -> None:
    target = session_ref("claude_code", "s1")
    ts = "2026-12-09T12:00:00.000000Z"
    ev_rm = append_annotation(tmp_path, "laptop", target=target, tag="pin", state="absent", by="zoe", at=ts)
    ev_add = append_annotation(tmp_path, "bench", target=target, tag="pin", state="present", by="ada", at=ts)
    assert ev_rm.edge == ev_add.edge == f"edge:tagged:{target}:pin"
    loaded = read_annotations(tmp_path)
    assert len(loaded) == 2
    effective = effective_tags_by_session(loaded)
    # On exact timestamp tie, 'present' beats 'absent' regardless of actor order
    assert effective[target]["pin"] == ev_add


_SESSIONS_ST = st.sampled_from([session_ref("claude_code", "s1"), session_ref("codex_cli", "s2")])
_CONTESTED_ST = {
    "at": st.sampled_from([format_utc_instant(datetime(2026, 12, 9, 12, 0, s, tzinfo=UTC)) for s in range(3)]),
    "by": st.sampled_from(["ada", "bob", "zoe"]),
}
_CONTESTED_EVENTS_ST = st.lists(
    st.builds(
        AnnotationEvent,
        target=_SESSIONS_ST | st.just(project_ref("siftd")),
        tag=st.sampled_from(["pin", "work:review"]),
        state=st.sampled_from(["present", "absent"]),
        **_CONTESTED_ST,
    )
    | st.builds(
        AnnotationEvent,
        target=_SESSIONS_ST,
        tag=st.just("pin"),
        state=st.just("present"),
        was=st.sampled_from(["work:review", "draft"]),
        **_CONTESTED_ST,
    )
    | st.builds(
        AnnotationEvent.placing,
        _SESSIONS_ST | st.just(folder_ref("/code")),
        st.sampled_from(["siftd", "notes", None]),
        **_CONTESTED_ST,
    )
    | st.builds(
        AnnotationEvent.placing,
        _SESSIONS_ST,
        st.sampled_from(["siftd", "notes", None]),
        by_agent=st.just(True),
        **_CONTESTED_ST,
    ),
    max_size=12,
)


@given(lines=_CONTESTED_EVENTS_ST)
@settings(max_examples=150)
def test_annotation_fold_keeps_the_latest_then_present_then_greatest_actor(lines: list[AnnotationEvent]) -> None:
    """Of each tag of a target, and of the one project it is in: there the greatest name wins what is left of a tie. One
    that was renamed is as good as two lines, that the new one is there and the old one not. What agents say is no part
    of that, and has a last word of its own."""

    def rank(ev: AnnotationEvent) -> tuple[datetime, bool, str, str]:
        return parse_utc_instant(ev.at), ev.state == "present", ev.by, ev.project or ev.was or ""

    events = lines + [AnnotationEvent(ev.target, ev.was, "absent", ev.at, ev.by) for ev in lines if ev.was is not None]
    keys = {(ev.by_agent, ev.target, ev.tag) for ev in events}
    last = {k: max((ev for ev in events if (ev.by_agent, ev.target, ev.tag) == k), key=rank) for k in keys}
    winners, by_agents = ({k[1:]: ev for k, ev in last.items() if k[0] is agents} for agents in (False, True))
    assert fold_annotations(lines) == winners and fold_annotations(lines, by_agents=True) == by_agents
    active: dict[str, dict[str, AnnotationEvent]] = {}
    for (target, tag), ev in winners.items():
        if ev.state == "present" and tag is not None and target.startswith("session:"):
            active.setdefault(target, {})[tag] = ev
    assert effective_tags_by_session(lines) == active


_SPELLINGS = ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S.%fZ")


@pytest.mark.xfail(
    strict=True, reason="two accepted spellings of one instant tie, and the fold keeps whichever came first"
)
@given(spellings=st.lists(st.sampled_from(_SPELLINGS), min_size=1, max_size=4))
@example(spellings=[_SPELLINGS[0], _SPELLINGS[1]])
def test_annotation_fold_is_order_independent_across_spellings_of_one_instant(spellings: list[str]) -> None:
    instant = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    target = session_ref("claude_code", "s1")
    events = [AnnotationEvent(target, "pin", "present", instant.strftime(s), "ada") for s in spellings]
    assert fold_annotations(events) == fold_annotations(events[::-1])


# Letters, numbers, punctuation and symbols: printable, never whitespace, often non-ASCII
_WORD_ST = st.text(st.characters(categories=["L", "N", "P", "S"]), min_size=1, max_size=8)
_MOMENT_ST = st.datetimes(min_value=datetime(2000, 1, 1), max_value=datetime(2100, 1, 1), timezones=st.just(UTC))
_SAID_ST = {"at": _MOMENT_ST.map(format_utc_instant), "by": _ACTOR_ST | _WORD_ST.map(lambda w: f"{w} {w}")}
_SESSION_ST = st.builds(session_ref, _HARNESS_ST, _SID_ST | _WORD_ST)
_PROJECT_ST = st.lists(_WORD_ST, min_size=1, max_size=3).map(" ".join)
_FOLDER_ST = st.lists(_WORD_ST.filter(lambda part: "/" not in part and set(part) != {"."}), max_size=4).map(
    lambda parts: f"/{'/'.join(parts)}"
)
_HOST_ST = st.from_regex(r"[a-z0-9]([a-z0-9-]{0,6}[a-z0-9])?(\.[a-z]{2,3})?", fullmatch=True)
_ADDRESS_ST = st.tuples(_HOST_ST, st.lists(st.from_regex(r"[a-z0-9_-]{1,8}", fullmatch=True), max_size=3)).map(
    lambda parts: "/".join([parts[0], *parts[1]])
)
_TAG_EVENT_ST = st.builds(
    AnnotationEvent,
    target=_SESSION_ST | _PROJECT_ST.map(project_ref),
    tag=_TAG_ST | _WORD_ST,
    state=st.sampled_from(["present", "absent"]),
    **_SAID_ST,
)
_PLACING_ST = st.builds(
    AnnotationEvent.placing,
    _SESSION_ST | _FOLDER_ST.map(folder_ref) | _ADDRESS_ST.map(repository_ref),
    st.none() | _PROJECT_ST,
    **_SAID_ST,
)
_RENAMED_ST = st.builds(
    lambda tags, **said: AnnotationEvent(said["target"], tags[0], "present", said["at"], said["by"], was=tags[1]),
    st.lists(_TAG_ST | _WORD_ST, min_size=2, max_size=2, unique=True),
    target=_SESSION_ST | _PROJECT_ST.map(project_ref),
    **_SAID_ST,
)
_BY_AGENT_ST = st.builds(
    AnnotationEvent.placing, _SESSION_ST, st.none() | _PROJECT_ST, by_agent=st.just(True), **_SAID_ST
)
_EVENT_ST = _TAG_EVENT_ST | _PLACING_ST | _BY_AGENT_ST | _RENAMED_ST
_NON_STR_ST = st.none() | st.integers() | st.booleans() | st.lists(st.integers(), min_size=1)


@given(ev=_EVENT_ST)
@settings(max_examples=150)
def test_annotation_event_round_trips_through_its_canonical_json_line(ev: AnnotationEvent) -> None:
    record = ev.to_dict()
    if ev.tag is not None:
        what = {"edge": annotation_edge_ref(ev.target, ev.tag), "tag": ev.tag}
    else:  # What takes a project back names none.
        edge = f"edge:{'placed-by-agent' if ev.by_agent else 'placed'}:{ev.target}"
        what = {"edge": edge, "project": None if ev.state == "absent" else ev.project}
    assert record == {
        **what,
        **({"was": ev.was} if ev.was is not None else {}),
        "target": ev.target,
        "state": ev.state,
        "at": ev.at,
        "by": ev.by,
    }
    assert AnnotationEvent.from_dict(record) == ev
    line = ev.to_json_line()
    assert json.loads(line) == record
    # Compact canonical JSON: sorted keys, no spaces, UTF-8 left unescaped, one line
    canonical = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    assert line == canonical + b"\n"


_BAD_FIELD_ST = {
    "target": st.sampled_from(
        ["", "s1", "session:/s1", "session:Claude/s1", "session:claude_code/s 1", "folder:code", "folder:/code/../etc"]
        + ["folder:/code/", "folder:/a b", "repository:GitHub.com/acme", "repository:/srv/x", "project:", "place:/code"]
    ),
    "tag": st.sampled_from(["", "a b", "a\tb", "a\x00b"]),
    "project": st.sampled_from(["", " api", "api\n", "a\x00b"]),
    "state": st.sampled_from(["", "Present", "ABSENT", "deleted"]),
    "at": st.sampled_from(["", "2026-12-09T12:00:00", "2026-12-09T12:00:00+00:00", "2026-12-09T12:00:00z", "noonZ"]),
    "by": st.sampled_from(["", "ada\x00", "ada\nzoe", "\u2028"]),
}


@given(ev=_EVENT_ST, field=st.sampled_from(sorted(_BAD_FIELD_ST)), data=st.data())
@settings(max_examples=150)
def test_annotation_record_rejects_each_malformed_field(ev: AnnotationEvent, field: str, data: st.DataObject) -> None:
    record: dict[str, object] = dict(ev.to_dict())
    field = {"tag": "project", "project": "tag"}.get(field, field) if field not in record else field
    missing = {k: v for k, v in record.items() if k != field}
    no_text = data.draw(_NON_STR_ST.filter(lambda value: value is not record[field]))
    for bad in (missing, {**record, field: data.draw(_BAD_FIELD_ST[field])}, {**record, field: no_text}):
        with pytest.raises(ValueError):
            AnnotationEvent.from_dict(bad)
    wrong_edge = data.draw(st.text().filter(lambda e: e != record["edge"]))
    with pytest.raises(ValueError):
        AnnotationEvent.from_dict({**record, "edge": wrong_edge})
    without = {k: v for k, v in record.items() if k != "edge"}
    if ev.tag is not None:
        assert AnnotationEvent.from_dict(without) == ev
    else:  # Its edge alone tells whether an agent said so.
        with pytest.raises(ValueError):
            AnnotationEvent.from_dict(without)
    # A line says one thing: of a tag or of a project, and it names a project unless it takes one back.
    other = {"project": "api"} if ev.tag is not None else {"tag": "pin"}
    with pytest.raises(ValueError):
        AnnotationEvent.from_dict({k: v for k, v in {**record, **other}.items() if k != "edge"})
    if ev.tag is None or ev.was is not None:
        turned = {**record, "state": "absent" if ev.state == "present" else "present"}
        with pytest.raises(ValueError):
            AnnotationEvent.from_dict(turned)
    # Only a tag that is on now had another name before, which is a tag too.
    for was in (None, 7, "", "a b", ev.tag, *(["pin"] if ev.tag is None or ev.state == "absent" else [])):
        with pytest.raises(ValueError):
            AnnotationEvent.from_dict({**record, "was": was})


@given(name=_PROJECT_ST | st.text(max_size=6), folder=_FOLDER_ST | st.text(alphabet="/.a ", max_size=8))
@example(name="siftd", folder="/")
@example(name="a:b/c%2F", folder="/code/my notes")
def test_each_thing_that_something_is_said_of_has_one_reference(name: str, folder: str) -> None:
    ref = _built(project_ref, name)
    assert (ref is not None) is is_project_name(name) is bool(name and name.isprintable() and name == name.strip())
    if ref is not None:
        assert parse_target(str(ref)) == ("project", name)
        assert _built(placement_edge_ref, ref) is None  # a project is in no other
    ref = _built(folder_ref, folder)
    path = str(_built(normalize_workspace_path, folder))  # "None", which is no whole path either
    parts = path.split("/")
    whole = parts[0] == "" and "" not in parts[1:-1] and not {".", ".."} & set(parts)
    assert (ref is not None) is (whole and path == path.strip())
    if ref is not None:
        kind, named = parse_target(str(ref))
        assert (kind, folder_ref(named)) == ("folder", ref) and named == normalize_workspace_path(folder)
        assert _built(annotation_edge_ref, ref, "pin") is None  # and a folder has no tags
        for one, tag in ((str(ref), None), (session_ref("claude_code", "s"), "pin")):  # nor an agent a word on it
            with pytest.raises(ValueError):
                AnnotationEvent(one, tag, "absent", "2026-12-09T12:00:00Z", "mcp", by_agent=True)


@given(address=_ADDRESS_ST, user=st.sampled_from(["", "git@", "x-token:abc@"]), port=st.sampled_from(["", ":2222"]))
@example(address="github.com/acme/api", user="git@", port="")
def test_a_repository_has_one_address_however_git_writes_it(address: str, user: str, port: str) -> None:
    host, slash, path = address.partition("/")
    spelled = [f"{scheme}://{user}{host}{port}{slash}{path}{end}" for scheme in ("https", "ssh") for end in ("", "/")]
    if path:
        spelled += [f"https://{host.upper()}/{path.title()}.git", f"ssh://{user}{host}{port}/{path}.git/"]
        spelled += [f"{user if ':' not in user else ''}{host}:{path}.git"]
    assert {repository_address(remote) for remote in [address, *spelled]} == {address}
    assert not any("abc" in str(clean_remote(remote)) for remote in spelled if "abc" not in address)
    assert {repository_address(clean_remote(remote)) for remote in [address, *spelled]} == {address}
    assert parse_target(repository_ref(address)) == ("repository", address)
    for nowhere in (None, "", f"/{path}", f"file://{host}/{path}", f"../{path}", f"~/{path}", "a b/c"):
        assert repository_address(nowhere) is None


@given(
    said=st.lists(_EVENT_ST, max_size=3),
    kind=st.from_regex(r"[a-z][a-z0-9_-]{0,9}", fullmatch=True).filter(lambda kind: kind not in ("tagged", "placed")),
    at=st.integers(0, 3),
)
@settings(max_examples=25, deadline=None)
def test_a_line_of_a_newer_siftd_is_kept_and_says_nothing(said: list[AnnotationEvent], kind: str, at: int) -> None:
    """Only a line that is whole: what, when and by whom. Anything else in a log is damage, and stops its reader."""
    newer = {"edge": f"edge:{kind}:x:y", "target": "x:y", "at": "2026-12-09T12:00:00Z", "by": "ada", "more": 1}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        append_annotations(root, "laptop", said[:at])
        with (path := device_log_path(root, "laptop")).open("ab") as log:
            log.write(json.dumps(newer).encode() + b"\n")
        append_annotations(root, "laptop", said[at:])
        assert read_annotations(root) == said
        assert lines_of_other_kinds(root) == {kind: 1}
        for broken in ({**newer, "at": "noon"}, {**newer, "by": ""}, {**newer, "target": 7}, {**newer, "edge": "x"}):
            assert of_another_kind(broken) is None
            path.write_text(json.dumps(broken) + "\n")
            with pytest.raises(ValueError):
                read_annotations(root)


@given(
    moment=st.datetimes(
        min_value=datetime(2000, 1, 1),
        max_value=datetime(2100, 1, 1),
        timezones=st.sampled_from([UTC, timezone(timedelta(hours=-6)), timezone(timedelta(hours=5, minutes=45))]),
    ),
    suffix=st.sampled_from(["", "z", "+00:00", "Q", " "]),
    junk=_NON_STR_ST,
)
@settings(max_examples=150)
def test_utc_instants_round_trip_and_only_z_strings_parse(moment: datetime, suffix: str, junk: object) -> None:
    text = format_utc_instant(moment)
    parsed = parse_utc_instant(text)
    assert parsed == moment and parsed.utcoffset() == timedelta(0)
    assert format_utc_instant(parsed) == text
    for bad in (text[:-1] + suffix, junk):
        with pytest.raises(ValueError):
            parse_utc_instant(bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        format_utc_instant(moment.replace(tzinfo=None))


@given(device=st.sampled_from(["", ".", "..", "...", "a/b", "a b"]) | st.text(alphabet="a.-/ \t\u00a0", max_size=4))
@settings(max_examples=150)
def test_device_log_path_accepts_exactly_the_safe_file_stems(device: str) -> None:
    ok = bool(device) and "/" not in device and device not in (".", "..") and not any(c.isspace() for c in device)
    root = Path("/annotations")
    assert _built(device_log_path, root, device) == (root / f"{device}.jsonl" if ok else None)


_DEVICES = st.sampled_from(["laptop", "bench", "a.b", "a", "Desk-2", "None"])


@given(writes=st.lists(st.tuples(_DEVICES, _EVENT_ST), max_size=6), server=st.none() | _DEVICES)
@settings(max_examples=25, deadline=None)
def test_annotations_round_trip_through_per_device_logs(
    writes: list[tuple[str, AnnotationEvent]], server: str | None
) -> None:
    """Every device's log comes back as it was written. In an account's folder on a server, what the account's own
    machines say is by the account, and only the server's own log says by whom; without a server no log is its."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "data" / "annotations"  # neither exists yet: the first append makes both
        by_device: dict[str, list[AnnotationEvent]] = {}
        for device, ev in writes:
            if ev.tag is None or ev.was is not None:
                append_annotations(root, device, [ev])
            else:
                said = {"target": ev.target, "tag": ev.tag, "state": ev.state, "by": ev.by, "at": ev.at}
                assert append_annotation(root, device, **said) == ev
            by_device.setdefault(device, []).append(ev)
        for device, evs in by_device.items():
            path = device_log_path(root, device)
            assert read_device_log(path) == evs
            assert stat.S_IMODE(path.stat().st_mode) & 0o111 == 0  # a data file, never executable
            # Blank lines (a hand edit, a concatenation) are skipped wherever they fall
            path.write_bytes(b"\n" + b"".join(ev.to_json_line() + b"  \n\n" for ev in evs))
            assert read_device_log(path) == evs
        in_file_order = sorted(by_device, key=lambda device: f"{device}.jsonl")
        assert read_annotations(root) == [ev for device in in_file_order for ev in by_device[device]]
        whose = [(ev.by if device == server else "Ada L") for device in in_file_order for ev in by_device[device]]
        said = read_annotations(root, account="Ada L", server=server)
        assert [ev.by for ev in said] == whose
        assert [replace(ev, by="-") for ev in said] == [replace(ev, by="-") for ev in read_annotations(root)]


def test_pricing_reference_and_resolution_rules() -> None:
    entries = load_pricing_reference()
    assert len(entries) > 0
    table = PricingTable(
        [
            PriceEntry("claude-sonnet-4-5", "anthropic", 3.0, 15.0, None, None, "ref", "2026-01-01"),
            PriceEntry("claude-sonnet-4-5", "openrouter", 3.5, 16.0, 0.35, 4.0, "ref", "2026-01-01"),
            PriceEntry("claude-sonnet-4-5", "incomplete", 3.0, None, None, None, "ref", "2026-01-01"),
        ]
    )
    # Serving provider beats maker when complete
    assert table.resolve("claude-sonnet-4-5", provider="openrouter", creator="anthropic").provider == "openrouter"  # type: ignore[union-attr]
    # Incomplete serving provider does NOT shadow maker price
    assert table.resolve("claude-sonnet-4-5", provider="incomplete", creator="anthropic").provider == "anthropic"  # type: ignore[union-attr]
    # Unknown model stays None (unpriced != $0)
    assert table.resolve("local-llama", provider="ollama", creator=None) is None
    assert compute_cost(None, input_tokens=1000, output_tokens=500).total is None

    # Cache-aware 4-component cost: Anthropic exclusive input vs OpenAI inclusive input
    anth = table.resolve("claude-sonnet-4-5", provider="anthropic", creator="anthropic")
    c_anth = compute_cost(
        anth,
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
        cache_creation_tokens=1_000_000,
        harness_source="anthropic",
    )
    assert c_anth.total == pytest.approx(3.0 + 0.3 + 3.75 + 15.0)
    assert c_anth.cache_dividend == pytest.approx(1.95)
    assert c_anth.total + c_anth.cache_dividend == pytest.approx(3 * 3.0 + 15.0)


_RATE_ST = st.integers(0, 100_000).map(lambda n: n / 1000)  # $/Mtok, to the tenth of a cent
_TOKENS_ST = st.integers(-1_000, 10_000_000)
# (input, output, cache read, cache creation) $/Mtok; a cache rate left out is derived from the input rate
_RATES_ST = st.tuples(_RATE_ST, _RATE_ST, st.none() | _RATE_ST, st.none() | _RATE_ST)
_USAGE_ST = st.fixed_dictionaries(
    {
        "input_tokens": _TOKENS_ST,
        "output_tokens": _TOKENS_ST,
        "cache_read_tokens": _TOKENS_ST,
        "cache_creation_tokens": _TOKENS_ST,
        "harness_source": st.sampled_from([None, "anthropic", "openai"]),
        "harness_name": st.sampled_from([None, "opencode", "codex_cli"]),
        "inclusive_input": st.booleans(),
    }
)


@given(rates=_RATES_ST, usage=_USAGE_ST)
@settings(max_examples=200)
def test_compute_cost_components_sum_to_total_and_unpriced_stays_none(
    rates: tuple[float, float, float | None, float | None], usage: dict
) -> None:
    rate_in, rate_out, cache_read, cache_creation = rates
    incomplete = (
        PriceEntry("m", "p", None, rate_out, cache_read, cache_creation, None, None),
        PriceEntry("m", "p", rate_in, None, cache_read, cache_creation, None, None),
    )
    for unpriced in (None, *incomplete):
        assert compute_cost(unpriced, **usage) == CostBreakdown(total=None)  # every component None, never $0
    assert all(entry.effective_rates() is None for entry in incomplete)
    price = PriceEntry("m", "p", rate_in, rate_out, cache_read, cache_creation, None, None)
    # Priced but unused costs exactly $0, and a negative count is an absent one
    nothing = CostBreakdown(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    assert compute_cost(price, input_tokens=0, output_tokens=0) == nothing
    negative = {k: -1 for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens")}
    assert compute_cost(price, **negative) == nothing
    cost = compute_cost(price, **usage)
    # An explicit cache rate wins; otherwise it is the documented multiple of the input rate
    read_rate = rate_in * DEFAULT_CACHE_READ_MULTIPLIER if cache_read is None else cache_read
    write_rate = rate_in * DEFAULT_CACHE_CREATION_MULTIPLIER if cache_creation is None else cache_creation
    assert price.effective_rates() == (rate_in, read_rate, write_rate, rate_out)

    def per_mtok(tokens: int, rate: float) -> float:
        return tokens * rate / 1_000_000

    fresh = uncached_input_tokens(
        usage["input_tokens"],
        usage["cache_read_tokens"],
        harness_source=usage["harness_source"],
        harness_name=usage["harness_name"],
        inclusive_input=usage["inclusive_input"],
        cache_creation_tokens=usage["cache_creation_tokens"],
    )
    read, write, out = (max(0, usage[k]) for k in ("cache_read_tokens", "cache_creation_tokens", "output_tokens"))
    parts = (cost.uncached_input, cost.cache_read, cost.cache_creation, cost.output)
    priced = (per_mtok(fresh, rate_in), per_mtok(read, read_rate), per_mtok(write, write_rate), per_mtok(out, rate_out))
    for got, want in zip(parts, priced, strict=True):
        assert got is not None and math.isclose(got, want, rel_tol=1e-12)
    assert cost.total is not None and math.isclose(cost.total, math.fsum(priced), rel_tol=1e-12)
    # The dividend is what the cache saved: total + dividend prices every input token at the uncached rate
    assert cost.cache_dividend is not None
    full = per_mtok(fresh + read + write, rate_in) + per_mtok(out, rate_out)
    assert abs(cost.total + cost.cache_dividend - full) <= 1e-9 * (full + cost.total + abs(cost.cache_dividend))


_COUNT_ST = st.integers(0, 10_000_000)


@given(
    fresh=_COUNT_ST,
    read=_COUNT_ST,
    write=_COUNT_ST,
    reported=st.integers(-1_000_000, 10_000_000),
    negative=st.integers(-1_000_000, -1),
    source=st.sampled_from([None, "openai", "google", "openrouter"]),
    name=st.sampled_from([None, "codex_cli", "claude_code", "gemini_cli"]),
)
@settings(max_examples=200)
def test_uncached_input_tokens_agrees_across_reporting_conventions(
    fresh: int, read: int, write: int, reported: int, negative: int, source: str | None, name: str | None
) -> None:
    """``fresh`` uncached tokens, reported under each provider's convention, normalize back to ``fresh``."""
    # Exclusive reporters (Anthropic, OpenCode) already leave cache tokens out of input_tokens
    assert uncached_input_tokens(fresh, read, harness_source="anthropic", harness_name=name) == fresh
    assert uncached_input_tokens(fresh, read, harness_source=source, harness_name="opencode") == fresh
    # Inclusive reporters (OpenAI and the default) count cache reads inside input_tokens
    assert uncached_input_tokens(fresh + read, read, harness_source=source, harness_name=name) == fresh
    assert uncached_input_tokens(read, read, harness_source=source, harness_name=name) == 0  # all of it cached
    # Whole-session usage counts cache reads and writes inside input_tokens, whoever reported it
    for src in (source, "anthropic"):
        session_in = fresh + read + write
        assert (
            uncached_input_tokens(
                session_in,
                read,
                harness_source=src,
                harness_name=name,
                inclusive_input=True,
                cache_creation_tokens=write,
            )
            == fresh
        )
    assert uncached_input_tokens(fresh + read, read, inclusive_input=True) == fresh  # no cache writes unless given
    # A negative count is an absent one; the result is never negative and never more than was reported
    for src in (source, "anthropic"):
        for inclusive in (False, True):
            assert (
                uncached_input_tokens(
                    negative, negative, harness_source=src, inclusive_input=inclusive, cache_creation_tokens=negative
                )
                == 0
            )
            assert uncached_input_tokens(
                reported, negative, harness_source=src, inclusive_input=inclusive, cache_creation_tokens=negative
            ) == max(0, reported)
            got = uncached_input_tokens(
                reported,
                read,
                harness_source=src,
                harness_name=name,
                inclusive_input=inclusive,
                cache_creation_tokens=write,
            )
            assert 0 <= got <= max(0, reported)


_TOML_WORD_ST = st.text(alphabet="abc-._é/", min_size=1, max_size=6)
_PRICE_FIELDS = (
    "input_per_mtok",
    "output_per_mtok",
    "cache_read_per_mtok",
    "cache_creation_per_mtok",
    "source",
    "as_of",
)


@st.composite
def _override_rows(draw: st.DrawFn, shipped_keys: list[tuple[str, str]]) -> list[dict[str, object]]:
    rows = []
    for _ in range(draw(st.integers(0, 5))):
        model, provider = draw(st.sampled_from(shipped_keys) | st.tuples(_TOML_WORD_ST, _TOML_WORD_ST))
        row: dict[str, object] = {"model": model, "provider": provider}
        for field in _PRICE_FIELDS:
            value = draw(st.none() | (_TOML_WORD_ST if field in ("source", "as_of") else _RATE_ST))
            if value is not None:
                row[field] = value
        # A row without its (model, provider) key is skipped, and the rows after it still load
        for key in draw(st.sampled_from([(), (), (), ("model",), ("provider",)])):
            del row[key]
        rows.append(row)
    return rows


def _toml_table(row: dict[str, object]) -> str:
    values = (json.dumps(v, ensure_ascii=False) if isinstance(v, str) else repr(v) for v in row.values())
    return "[[price]]\n" + "".join(f"{key} = {value}\n" for key, value in zip(row, values, strict=True))


@given(data=st.data())
@settings(max_examples=40, deadline=None)
def test_user_pricing_override_replaces_shipped_entries_field_for_field(data: st.DataObject) -> None:
    with tempfile.TemporaryDirectory() as tmp, pytest.MonkeyPatch.context() as mp:
        mp.setenv("XDG_CONFIG_HOME", tmp)
        shipped = {(e.model, e.provider): e for e in load_pricing_reference()}  # no override file yet
        rows = data.draw(_override_rows(sorted(shipped)))
        override = Path(tmp) / "siftd" / "pricing.toml"
        override.parent.mkdir()
        override.write_text("".join(_toml_table(row) for row in rows), encoding="utf-8")
        expected = dict(shipped)
        for row in rows:
            if "model" in row and "provider" in row:
                fields = {f: row.get(f) for f in _PRICE_FIELDS}
                expected[(str(row["model"]), str(row["provider"]))] = PriceEntry(
                    model=str(row["model"]), provider=str(row["provider"]), **fields
                )
        loaded = load_pricing_reference()
        assert len(loaded) == len(expected)
        assert {(e.model, e.provider): e for e in loaded} == expected


def test_disposable_index_schema_ftsvec_and_atomic_swap(tmp_path: Path) -> None:
    live = tmp_path / "index.db"
    staged = tmp_path / "index.db.staging"

    # Initial live index (v1)
    conn_live = open_index_rw(live)
    assert read_schema_version(conn_live) == INDEX_SCHEMA_VERSION
    assert SearchIndex(conn_live).present
    conn_live.execute(
        "INSERT INTO sessions (id, canonical_ref, harness, sid, external_id, source_kind, started_at) "
        "VALUES ('s_old', 'session:claude_code/old', 'claude_code', 'old', 'claude_code::old', 'vault', "
        "'2026-12-09T00:00:00Z')"
    )
    conn_live.commit()
    conn_live.close()
    assert not Path(f"{live}-wal").exists() and not Path(f"{live}-shm").exists()

    # Hold an active read-only connection on the old inode while rebuilding & swapping
    ro_old = open_index_ro(live)
    with pytest.raises(sqlite3.OperationalError):
        ro_old.execute("DELETE FROM sessions")

    # Build fresh staging index and swap atomically with pre-swap annotation replay
    staged_conn = open_staging_index(staged)
    staged_conn.execute(
        "INSERT INTO sessions (id, canonical_ref, harness, sid, external_id, source_kind, started_at) "
        "VALUES ('s_new', 'session:claude_code/new', 'claude_code', 'new', 'claude_code::new', 'vault', "
        "'2026-12-09T01:00:00Z')"
    )

    def replay_tags(c: sqlite3.Connection) -> None:
        c.execute(
            "INSERT INTO session_tags (session_id, tag, source, applied_at, applied_by) "
            "VALUES ('s_new', 'kept', 'user', '2026-12-09T01:05:00Z', 'ada')"
        )

    finalize_and_swap_index(staged_conn, staged, live, on_before_swap=replay_tags)

    # Zero persistent WAL/SHM sidecars after swap
    assert not Path(f"{live}-wal").exists() and not Path(f"{live}-shm").exists()
    # Old reader still reads its pinned snapshot cleanly without error
    assert [r["id"] for r in ro_old.execute("SELECT id FROM sessions")] == ["s_old"]
    ro_old.close()

    # Fresh reader immediately sees the swapped index + replayed tag
    ro_new = open_index_ro(live)
    assert [r["id"] for r in ro_new.execute("SELECT id FROM sessions")] == ["s_new"]
    assert [r["tag"] for r in ro_new.execute("SELECT tag FROM session_tags")] == ["kept"]
    ro_new.close()


@given(
    began=st.floats(1e9, 2e9),
    life=st.floats(600, 90 * 86400),
    every=st.floats(0.05, 0.45),
    first=st.floats(0, 1),
    says_when=st.booleans(),
)
def test_a_client_that_runs_twice_in_a_sign_ins_life_renews_it_before_it_ends(
    began: float, life: float, every: float, first: float, says_when: bool
) -> None:
    """Whenever it runs, one of its runs finds the sign-in due and still good; and once due, it stays due."""
    claims = base64.urlsafe_b64encode(json.dumps({"iat": began}).encode()).decode()
    credential = Credential("i", f"h.{claims}.s", "r", began + life, began if says_when else None)
    step = every * (life - 240)
    runs = [began + (first + n) * step for n in range(int(life / step) + 2)]
    due = [credential.due(at) for at in runs]
    assert due == sorted(due) and any(is_due and not credential.expired(at) for is_due, at in zip(due, runs))
    assert not credential.due(began) and credential.due(began + life)


_PLACE_ST = st.just(Placed()) | st.builds(
    Placed, st.sampled_from(["api", "notes"]), st.sampled_from([*KNOWN, "sender", "files", "folder", "elsewhere"])
)


@given(
    logs=st.lists(
        st.builds(
            lambda source, held, current: CapturedLog(source, tuple(held.values()), tuple(held), current),
            source=st.sampled_from(["claude_code/a", "claude_code/b", "aider/path-c", "opencode/d"]),
            held=st.dictionaries(st.sampled_from([f"session:x/{c}" for c in "abc"]), _PLACE_ST),
            current=st.booleans(),
        ),
        max_size=4,
        unique_by=lambda log: log.source,
    ),
    conversations=st.fixed_dictionaries(
        {
            f"session:x/{c}": st.builds(
                OwnConversation,
                _PLACE_ST,
                ran_in=st.frozensets(st.sampled_from(["folder:/w", "folder:/w/api", "repository:host"])),
                given_by=st.frozensets(st.sampled_from(["work", "other"])),
            )
            for c in "abc"
        }
    ),
    names=st.sets(st.sampled_from(["api", "notes", "gone"]), min_size=1).map(sorted),
)
def test_a_log_is_sent_only_when_all_in_it_is_known_to_be_of_a_named_project(
    logs: list[CapturedLog], conversations: dict[str, OwnConversation], names: list[str]
) -> None:
    """And it is told of a conversation only what that has to do with: where it ran, and the names it was given. What
    is not sent and is not plainly another project's is counted. A guess is said to be one, with its conversation."""
    choice = choose(logs, conversations, names, device="laptop", server="work")
    silent = 0
    for log in logs:
        projects = {place.project for place in log.places}
        of_many = log.source.startswith("opencode/")  # which keeps the sessions of every project in one file
        theirs = log.current and not of_many and bool(projects) and projects <= set(names)
        known = all(place.by in KNOWN for place in log.places)
        assert (("laptop", log.source) in choice.chosen.logs) is (theirs and known)
        guessed = {session_id(ref) for ref, place in zip(log.refs, log.places, strict=True) if place.by not in KNOWN}
        assert not theirs or guessed <= {guess.id for guess in choice.guesses}
        plainly_not = projects.isdisjoint(names) and (of_many or (log.current and None not in projects))
        silent += plainly_not or (theirs and not known)
    assert len(choice.chosen.logs) + choice.unread + choice.mixed + choice.in_none + silent == len(logs)
    assert all(guess.project in names and guess.project_by not in KNOWN for guess in choice.guesses)

    of_them = {r: c for r, c in conversations.items() if c.place.project in names and c.place.by in KNOWN}
    assert choice.chosen.refs == of_them.keys() | {r for r, c in conversations.items() if "work" in c.given_by}
    assert choice.chosen.places == frozenset().union(*(c.ran_in for c in of_them.values()))
    assert choice.chosen.projects == set(names)
    counts = {name: sum(c.place.project == name for c in of_them.values()) for name in names}
    assert {p.name: p.sessions for p in choice.projects} == {name: count for name, count in counts.items() if count}
    assert set(choice.unknown) == set(names) - {c.place.project for c in conversations.values()}


_SECRET_KEYS = ("token", "api_key", "client_secret", "static_token", "delegation_token")
_PLAIN_KEYS = ("token_command", "token_endpoint", "client_id", "path", "hosts")


@given(
    at=st.lists(st.sampled_from(["auth", "serve", "sync", "remotes", "lab", "token"]), max_size=4),
    key=st.sampled_from(_SECRET_KEYS + _PLAIN_KEYS),
    value=st.text(min_size=1).filter(lambda text: not text.startswith(("env:", "file:"))) | st.integers(),
    referred=st.sampled_from(["env:SIFTD_TOKEN", "file:/run/token", ""]),
)
def test_a_secret_of_the_config_is_never_among_what_is_listed(
    at: list[str], key: str, value: str | int, referred: str
) -> None:
    """Wherever it stands. What is no secret is listed as it is, and so is a setting that only says where one is."""

    def under(leaf: object) -> object:
        for name in reversed([*at, key]):
            leaf = {name: leaf}
        return leaf

    assert without_secrets(under(value)) == under(SET if key in _SECRET_KEYS else value)
    assert without_secrets(under(referred)) == under(referred)
