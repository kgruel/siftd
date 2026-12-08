"""Who reads, tags, pushes and pulls what under `[serve.auth]`'s scope lists, in every auth mode.

The archive's four topics have four owners: lighthouse is alice's, glacier
bob's, orchard the push machine's, and compiler nobody's (ingested on the
server). The policy:

    write_scopes    = ["siftd:write"]      push, and tag
    annotate_scopes = ["siftd:annotate"]   tag what you can read, never push
    read_all_scopes = ["siftd:read-all"]   read everyone's; push and pull stay your own

Each caller kind runs every data route under OIDC (JWKS) and introspection,
with real tokens through the real middleware; the static token has its own
tests, and a server that sets only write_scopes is shown to behave as it did
before these lists existed. ``scope_claims`` has its own class: a role or
group claim it lists is pooled with ``scope`` for every list.
"""

from __future__ import annotations

import datetime
import functools
import json
import shutil
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import pytest

pytest.importorskip("litestar")

pytestmark = pytest.mark.serve

from fakes.archive import Archive, build_archive
from fakes.embedding_corpus import use_backend
from fakes.embeddings import FakeBackend
from litestar.testing import TestClient

from siftd.serve.app import create_app

ISSUER = "https://idp.test/application/o/siftd/"
POLICY = {
    "write_scopes": ["siftd:write"],
    "annotate_scopes": ["siftd:annotate"],
    "read_all_scopes": ["siftd:read-all"],
}
OWNER_OF = {"lighthouse": "alice", "glacier": "bob", "orchard": "svc-push", "compiler": None}
EVERY_TOPIC = frozenset(OWNER_OF)
WORKSPACE_OF = {"lighthouse": "/home/u/alpha", "glacier": "/home/u/alpha", "orchard": "/home/u/beta",
                "compiler": "/home/u/gamma"}
# One conversation per topic: lighthouse1 is a sub-agent, so it has lineage.
TARGET = {"lighthouse": "lighthouse1", "glacier": "glacier0", "orchard": "orchard0", "compiler": "compiler0"}


@dataclass(frozen=True)
class Caller:
    sub: str
    scopes: tuple[str, ...]
    reads: frozenset[str]  # topics
    owns: frozenset[str]  # topics: what pull returns
    may_tag: bool
    may_push: bool
    # More claims the token (or its introspection answer) carries, such as roles; these win over `scope`.
    claims: dict = field(default_factory=dict, hash=False)


CALLERS = {
    "owner A": Caller("alice", ("siftd:write",), frozenset({"lighthouse"}), frozenset({"lighthouse"}), True, True),
    "B": Caller("bob", ("openid", "profile"), frozenset({"glacier"}), frozenset({"glacier"}), False, False),
    "B read-all": Caller("bob", ("openid", "siftd:read-all"), EVERY_TOPIC, frozenset({"glacier"}), False, False),
    "B read-all annotate": Caller(
        "bob", ("siftd:read-all", "siftd:annotate"), EVERY_TOPIC, frozenset({"glacier"}), True, False,
    ),
    "B annotate": Caller("bob", ("siftd:annotate",), frozenset({"glacier"}), frozenset({"glacier"}), True, False),
    # Near misses: matching is exact membership, never prefix, case or substring.
    "B near misses": Caller(
        "bob", ("siftd:read-all:x", "SIFTD:READ-ALL", "siftd:annotat", "siftd:writes"),
        frozenset({"glacier"}), frozenset({"glacier"}), False, False,
    ),
    "machine (write only)": Caller(
        "svc-push", ("siftd:write",), frozenset({"orchard"}), frozenset({"orchard"}), True, True,
    ),
}


# -- the archive --------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def template(tmp_path_factory) -> Archive:
    """The archive, owned as OWNER_OF says, one ``topic:<topic>`` tag per conversation, searchable."""
    from siftd.api.search import rebuild_fts_index
    from siftd.storage.sqlite import open_database
    from siftd.storage.tags import apply_tag, get_or_create_tag

    arch = build_archive(tmp_path_factory.mktemp("archive"))
    conn = open_database(arch.db, read_only=False)
    try:
        for cid, topic in arch.topic_of.items():
            if OWNER_OF[topic]:
                conn.execute("INSERT INTO conversation_owners VALUES (?,?,?,?)",
                             (cid, OWNER_OF[topic], None, "2026-11-01T00:00:00Z"))
            apply_tag(conn, "conversation", cid, get_or_create_tag(conn, f"topic:{topic}"))
        rebuild_fts_index(conn)
        conn.commit()
    finally:
        conn.close()
    return arch


@pytest.fixture
def archive(template) -> Archive:
    """A fresh copy, where the server looks for its database and the paired index."""
    from siftd.api.atlas import clear_atlas_cache
    from siftd.paths import db_path, embeddings_db_path

    for src, dst in ((template.db, db_path()), (template.embed_db, embeddings_db_path())):
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    clear_atlas_cache()
    yield Archive(db=db_path(), embed_db=embeddings_db_path(), ids=template.ids, topic_of=template.topic_of)
    clear_atlas_cache()


@pytest.fixture(autouse=True)
def _backend():
    """A usable embedding backend, which the atlas and related need."""
    with pytest.MonkeyPatch.context() as mp:
        use_backend(mp, FakeBackend())
        yield


# -- tokens, and a server per auth mode ----------------------------------------------------------


@functools.cache
def _signing_key():
    """One RS256 key for the module, and the JWKS that publishes it."""
    import jwt
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jwt.algorithms import RSAAlgorithm

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
    jwk["kid"] = "scopes-test"
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    return pem, jwt.PyJWKSet.from_dict({"keys": [jwk]})


def _jwt(caller: Caller) -> str:
    import jwt

    now = datetime.datetime.now(datetime.UTC)
    claims = {"sub": caller.sub, "iss": ISSUER, "aud": "siftd", "iat": now,
              "exp": now + datetime.timedelta(hours=1), "scope": " ".join(caller.scopes), **caller.claims}
    return jwt.encode(claims, _signing_key()[0], algorithm="RS256", headers={"kid": "scopes-test"})


MODES = {
    "jwks": {"issuer": ISSUER, "audience": "siftd"},
    "introspection": {"introspection_url": "https://idp.test/introspect", "client_id": "siftd",
                      "client_secret": "not-a-secret"},
}


class Server:
    """A served archive under one auth mode, and each caller's bearer token for it."""

    def __init__(self, client: TestClient, archive: Archive, tokens: dict[str, str]):
        self.client, self.archive, self.tokens = client, archive, tokens

    def as_(self, name: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens[name]}"}

    def get(self, name: str, path: str, **params):
        return self.client.get(path, params=params, headers=self.as_(name))

    def topics(self, ids) -> set[str]:
        return {self.archive.topic_of[cid] for cid in ids}


@pytest.fixture
def serve(archive, monkeypatch):
    """``serve(mode, policy, callers, live=)``: a Server whose middleware knows every caller's token, offline.

    JWKS mode is primed with the test key; introspection with each token's
    answer. Everything after that is the real middleware and the real routes.
    """
    from siftd.serve import auth

    opened = []
    real = auth.create_auth_middleware  # once: a second server's middleware is not primed by the first's

    def start(mode: str, policy: dict, callers: dict[str, Caller] = CALLERS, *, live: bool = True) -> Server:
        tokens = {name: (_jwt(c) if mode == "jwks" else f"opaque-{i}") for i, (name, c) in enumerate(callers.items())}

        def primed(config):
            mw = real(config)
            if mode == "jwks":
                mw._jwks_cache, mw._jwks_fetched_at = _signing_key()[1], time.time()
            else:
                for name, token in tokens.items():
                    answer = {"active": True, "username": callers[name].sub,
                              "scope": " ".join(callers[name].scopes), **callers[name].claims}
                    mw._introspection_cache[mw._cache_key(token)] = (answer, time.time() + 600)
            return mw

        monkeypatch.setattr(auth, "create_auth_middleware", primed)
        app = create_app(db_path=archive.db, auth_config={**MODES[mode], **policy}, allow_live_endpoints=live)
        client = TestClient(app, raise_server_exceptions=False)
        client.__enter__()
        opened.append(client)
        return Server(client, archive, tokens)

    yield start
    for client in opened:
        client.__exit__(None, None, None)


def _ok(resp):
    assert resp.status_code == 200, resp.text
    return resp.json()


def _reads(srv: Server, name: str) -> dict[str, set[str]]:
    """The topics each listing read shows this caller."""
    stats = _ok(srv.get(name, "/api/v1/stats"))["counts"]
    tags = _ok(srv.get(name, "/api/v1/tags"))["tags"]
    return {
        "list": srv.topics(c["id"] for c in _ok(srv.get(name, "/api/v1/conversations", n=100))["conversations"]),
        "search": srv.topics(r["conversation_id"] for r in _ok(
            srv.get(name, "/api/v1/search", q="look", mode="fts", n=100))["results"]),
        "export": srv.topics(c["id"] for c in _ok(srv.get(name, "/api/v1/export", last=100))["conversations"]),
        "atlas": srv.topics(_ok(srv.get(name, "/api/v1/atlas"))["points"]["ids"]),
        "tags": {t["name"].removeprefix("topic:") for t in tags if t["conversation_count"]},
        "stats": {f"{stats['conversations'] / 9:g} topics"},
    }


def _as_if_reading(topics) -> dict[str, set[str]]:
    """What :func:`_reads` returns for a caller who reads exactly ``topics``."""
    reads = dict.fromkeys(("list", "search", "export", "atlas", "tags"), set(topics))
    return reads | {"stats": {f"{len(topics)} topics"}}


def _per_conversation(srv: Server, name: str, topic: str) -> dict[str, int]:
    """The status of every read of one conversation of ``topic``."""
    cid = srv.archive.ids[TARGET[topic]]
    with closing(sqlite3.connect(srv.archive.db)) as conn:
        event = conn.execute("SELECT id FROM events WHERE conversation_id = ? LIMIT 1", (cid,)).fetchone()[0]
    return {
        "show": srv.get(name, f"/api/v1/conversations/{cid}").status_code,
        "lineage": srv.get(name, f"/api/v1/conversations/{cid}", visible="lineage").status_code,
        "turn window": srv.get(name, f"/api/v1/conversations/{cid}", anchor="at_turn", anchor_value="1",
                               window_start="0", window_end="0").status_code,
        "related": srv.get(name, f"/api/v1/conversations/{cid}/related").status_code,
        "files": srv.get(name, f"/api/v1/conversations/{cid}/files").status_code,
        "event": srv.get(name, f"/api/v1/events/{event}").status_code,
    }


def _workspaces(srv: Server, name: str) -> dict[str, int]:
    """Path -> conversations, as the workspace list and each workspace's detail report them."""
    listed = {w["path"]: w["conversations"] for w in _ok(srv.get(name, "/api/v1/workspaces"))["workspaces"]}
    for path, count in listed.items():
        wid = next(w["id"] for w in srv.get(name, "/api/v1/workspaces").json()["workspaces"] if w["path"] == path)
        assert _ok(srv.get(name, f"/api/v1/workspaces/{wid}"))["sessions"] == count
    return listed


def _pulled(srv: Server, name: str, tmp_path: Path, **params) -> set[str]:
    resp = srv.get(name, "/api/v1/pull", **params)
    assert resp.status_code == 200, resp.text
    slice_db = tmp_path / f"pulled-{len(list(tmp_path.iterdir()))}.db"
    slice_db.write_bytes(resp.content)
    with closing(sqlite3.connect(slice_db)) as conn:
        return srv.topics(row[0] for row in conn.execute("SELECT id FROM conversations"))


def _tag(srv: Server, name: str, cid: str, action: str = "apply"):
    return srv.client.post("/api/v1/tag", headers=srv.as_(name),
                           json={"action": action, "tags": ["seen"], "entity_id": cid})


def _tagged(archive: Archive, tag: str = "seen") -> set[str]:
    with closing(sqlite3.connect(archive.db)) as conn:
        rows = conn.execute("SELECT a.target_id FROM tag_assignments a JOIN tags t ON t.id = a.tag_id "
                            "WHERE a.target_kind = 'conversation' AND t.name = ?", (tag,))
        return {archive.topic_of[r[0]] for r in rows}


def _slice_bytes(tmp_path: Path, external_id: str) -> bytes:
    from siftd.api.slice import slice_database
    from siftd.storage.sqlite import (
        create_database,
        get_or_create_harness,
        get_or_create_workspace,
        insert_conversation,
    )

    source = tmp_path / f"source-{external_id}.db"
    conn = create_database(source)
    harness = get_or_create_harness(conn, "h", source="t", log_format="jsonl")
    workspace = get_or_create_workspace(conn, "/pushed", "2026-12-01T00:00:00Z")
    insert_conversation(conn, external_id=external_id, harness_id=harness, workspace_id=workspace,
                        started_at="2026-12-01T10:00:00Z")
    conn.commit()
    conn.close()
    out = tmp_path / f"slice-{external_id}.db"
    slice_database(source, out, rebuild_fts=False)
    return out.read_bytes()


def _owner_of_pushed(archive: Archive, external_id: str) -> list[str]:
    with closing(sqlite3.connect(archive.db)) as conn:
        return [r[0] for r in conn.execute(
            "SELECT o.user_id FROM conversation_owners o JOIN conversations c ON c.id = o.conversation_id "
            "WHERE c.external_id = ?", (external_id,))]


# -- the matrix -----------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", CALLERS)
class TestMatrix:
    def test_every_read_shows_what_the_caller_may_read(self, serve, mode, name):
        srv, who = serve(mode, POLICY), CALLERS[name]
        assert _reads(srv, name) == _as_if_reading(who.reads)
        for topic in EVERY_TOPIC:
            code = 200 if topic in who.reads else 404
            assert _per_conversation(srv, name, topic) == dict.fromkeys(
                ("show", "lineage", "turn window", "related", "files", "event"), code), topic
        expected = {}
        for topic in who.reads:
            expected[WORKSPACE_OF[topic]] = expected.get(WORKSPACE_OF[topic], 0) + 9
        assert _workspaces(srv, name) == expected

    def test_what_a_reader_follows_from_a_conversation_stays_readable(self, serve, mode, name):
        """Neighbours, shared files and lineage name only conversations the caller may read."""
        srv, who = serve(mode, POLICY), CALLERS[name]
        for topic in who.reads:
            cid = srv.archive.ids[TARGET[topic]]
            related = _ok(srv.get(name, f"/api/v1/conversations/{cid}/related"))["related"]
            shared = _ok(srv.get(name, f"/api/v1/conversations/{cid}/files"))["shared"]
            assert srv.topics(r["id"] for r in related) <= who.reads
            assert srv.topics(s["id"] for s in shared) <= who.reads
        if "lighthouse" in who.reads:
            body = _ok(srv.get(name, f"/api/v1/conversations/{srv.archive.ids['lighthouse1']}", visible="lineage"))
            assert body["conversation"]["parent_id"] == srv.archive.ids["lighthouse0"]
        # compiler0 reads alpha's lamp.py, as lighthouse does: shared only with who reads compiler.
        if "lighthouse" in who.reads:
            shared = _ok(srv.get(name, f"/api/v1/conversations/{srv.archive.ids['lighthouse0']}/files"))["shared"]
            assert (srv.archive.ids["compiler0"] in {s["id"] for s in shared}) == ("compiler" in who.reads)

    def test_the_owner_param_narrows_a_reader_of_all_and_binds_nobody_else(self, serve, mode, name):
        srv, who = serve(mode, POLICY), CALLERS[name]
        expected = {"lighthouse"} if who.reads == EVERY_TOPIC else set(who.reads)
        listed = _ok(srv.get(name, "/api/v1/conversations", n=100, owner="alice"))["conversations"]
        found = _ok(srv.get(name, "/api/v1/search", q="look", mode="fts", n=100, owner="alice"))["results"]
        exported = _ok(srv.get(name, "/api/v1/export", last=100, owner="alice"))["conversations"]
        assert srv.topics(c["id"] for c in listed) == expected
        assert srv.topics(r["conversation_id"] for r in found) == expected
        assert srv.topics(c["id"] for c in exported) == expected

    def test_tagging_needs_the_scope_and_reaches_only_what_the_caller_reads(self, serve, mode, name):
        srv, who = serve(mode, POLICY), CALLERS[name]
        missing = _tag(srv, name, "01NOSUCHCONVERSATION0000000")
        for topic in sorted(EVERY_TOPIC):
            resp = _tag(srv, name, srv.archive.ids[TARGET[topic]])
            if not who.may_tag:
                assert resp.status_code == 403 and resp.json()["detail"] == "Insufficient scope for tagging"
            elif topic in who.reads:
                assert resp.status_code == 200, resp.text
            else:  # unreadable answers exactly as missing does
                assert (resp.status_code, resp.json()) == (missing.status_code, missing.json()) == (
                    404, {"error": "no matching entities found"})
        assert _tagged(srv.archive) == (set(who.reads) if who.may_tag else set())
        if who.may_tag:
            for topic in who.reads:
                assert _tag(srv, name, srv.archive.ids[TARGET[topic]], "remove").status_code == 200
            assert _tagged(srv.archive) == set()

    def test_the_web_ui_tags_the_same_way(self, serve, mode, name):
        srv, who = serve(mode, POLICY), CALLERS[name]
        for topic in sorted(EVERY_TOPIC):
            resp = srv.client.post("/tag", headers={**srv.as_(name), "HX-Request": "true"},
                                   data={"id": srv.archive.ids[TARGET[topic]], "tag": "seen", "action": "apply"})
            expected = 403 if not who.may_tag else 201 if topic in who.reads else 404
            assert resp.status_code == expected, (topic, resp.text[:200])
        assert _tagged(srv.archive) == (set(who.reads) if who.may_tag else set())

    def test_queueing_a_tag_on_a_live_session_needs_write(self, serve, mode, name):
        """A queued tag names a session id, not a conversation the caller reads, and lands
        on whoever's conversation that session is: write, as push, never annotate."""
        srv, who = serve(mode, POLICY), CALLERS[name]
        resp = srv.client.post("/api/v1/sessions/live-session-1/tags", headers=srv.as_(name), json={"tags": ["seen"]})
        if who.may_push:
            assert resp.status_code == 200, resp.text
        else:
            assert (resp.status_code, resp.json()["detail"]) == (403, "Insufficient scope for write operation")

    def test_push_needs_write_and_is_owned_by_the_pusher(self, serve, mode, name, tmp_path):
        srv, who = serve(mode, POLICY), CALLERS[name]
        ext = f"pushed-by-{name.replace(' ', '-')}"
        resp = srv.client.post("/api/v1/push", content=_slice_bytes(tmp_path, ext),
                               headers={**srv.as_(name), "Content-Type": "application/octet-stream",
                                        "X-Siftd-Identity": "mallory"})
        if who.may_push:
            assert resp.status_code == 200 and resp.json()["status"] == "merged", resp.text
            assert _owner_of_pushed(srv.archive, ext) == [who.sub]
        else:
            assert resp.status_code == 403
            assert resp.json()["detail"] == "Insufficient scope for write operation"
            assert _owner_of_pushed(srv.archive, ext) == []

    def test_pull_is_always_the_callers_own(self, serve, mode, name, tmp_path):
        srv, who = serve(mode, POLICY), CALLERS[name]
        assert _pulled(srv, name, tmp_path) == who.owns
        assert _pulled(srv, name, tmp_path, owner="alice") == who.owns


@pytest.mark.parametrize("mode", MODES)
class TestWhatTheAuditAndTagNamesKeep:
    def test_a_reader_of_all_who_tags_anothers_conversation_is_audited_as_themselves(self, serve, mode):
        srv = serve(mode, POLICY)
        cid = srv.archive.ids["lighthouse1"]
        assert _tag(srv, "B read-all annotate", cid).status_code == 200
        with closing(sqlite3.connect(srv.archive.db)) as conn:
            actor, target = conn.execute(
                "SELECT actor, target FROM audit_log WHERE action = 'tag.apply' ORDER BY rowid DESC LIMIT 1",
            ).fetchone()
        assert (actor, target) == ("bob", cid)

    def test_renaming_a_tag_others_use_needs_reading_their_conversations(self, serve, mode):
        """A tag name spans owners: only a caller who reads every use of it may rename it."""
        srv = serve(mode, POLICY)
        body = {"action": "rename", "old_name": "topic:lighthouse", "new_name": "topic:beacon"}
        refused = srv.client.post("/api/v1/tag", headers=srv.as_("B annotate"), json=body)
        assert (refused.status_code, refused.json()) == (404, {"error": "Tag not found: topic:lighthouse"})
        assert srv.client.post("/api/v1/tag", headers=srv.as_("B read-all annotate"), json=body).status_code == 200
        assert _tagged(srv.archive, "topic:beacon") == {"lighthouse"}

    def test_a_reader_of_all_with_write_still_pushes_as_themselves(self, serve, mode, tmp_path):
        both = Caller("carol", ("siftd:write", "siftd:read-all"), EVERY_TOPIC, frozenset(), True, True)
        srv = serve(mode, POLICY, {"carol": both})
        resp = srv.client.post("/api/v1/push", content=_slice_bytes(tmp_path, "carols"),
                               headers={**srv.as_("carol"), "Content-Type": "application/octet-stream"})
        assert resp.status_code == 200, resp.text
        assert _owner_of_pushed(srv.archive, "carols") == ["carol"]
        pulled = srv.get("carol", "/api/v1/pull", dry_run=1)
        assert pulled.headers["x-siftd-conversations"] == "1"  # what she pushed, not all she reads


# -- the static token ------------------------------------------------------------------------------


class TestStaticToken:
    """One shared secret, one identity: the token holds every scope the operator configured."""

    def _start(self, archive, policy):
        config = {"static_token": "op-secret", "identity": "operator", **policy}
        return TestClient(create_app(db_path=archive.db, auth_config=config), raise_server_exceptions=False)

    # scope_claims names where an issuer's token carries scopes; a static token has no claims to read.
    @pytest.mark.parametrize("claims", [{}, {"scope_claims": ["roles"]}], ids=["scope", "roles"])
    def test_with_read_all_configured_the_token_reads_and_tags_everything(self, archive, tmp_path, claims):
        headers = {"Authorization": "Bearer op-secret"}
        with self._start(archive, {**POLICY, **claims}) as client:
            listed = _ok(client.get("/api/v1/conversations", params={"n": 100}, headers=headers))["conversations"]
            assert {archive.topic_of[c["id"]] for c in listed} == EVERY_TOPIC
            cid = archive.ids["lighthouse1"]
            assert client.post("/api/v1/tag", headers=headers,
                               json={"tags": ["seen"], "entity_id": cid}).status_code == 200
            resp = client.post("/api/v1/push", content=_slice_bytes(tmp_path, "op-push"),
                               headers={**headers, "Content-Type": "application/octet-stream"})
            assert resp.status_code == 200, resp.text
            pulled = client.get("/api/v1/pull", params={"dry_run": 1}, headers=headers)
        assert _owner_of_pushed(archive, "op-push") == ["operator"]
        assert pulled.headers["x-siftd-conversations"] == "1"  # pull stays the operator's own

    def test_without_read_all_the_token_is_bound_to_its_identity_as_before(self, archive):
        headers = {"Authorization": "Bearer op-secret"}
        policy = {"write_scopes": ["siftd:write"], "annotate_scopes": ["siftd:annotate"]}
        with self._start(archive, policy) as client:
            listed = _ok(client.get("/api/v1/conversations", params={"n": 100}, headers=headers))["conversations"]
            tagged = client.post("/api/v1/tag", headers=headers,
                                 json={"tags": ["seen"], "entity_id": archive.ids["lighthouse1"]})
        assert listed == []  # "operator" owns nothing here
        assert tagged.status_code == 404


# -- unconfigured: exactly today's behaviour ------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", CALLERS)
def test_without_the_new_lists_every_caller_is_bound_to_their_own_and_tags_with_write(serve, mode, name, tmp_path):
    """A server that sets only write_scopes: the scope names mean nothing, as before they existed."""
    srv, who = serve(mode, {"write_scopes": ["siftd:write"]}), CALLERS[name]
    writes = "siftd:write" in who.scopes
    assert _reads(srv, name) == _as_if_reading(who.owns)
    cid = srv.archive.ids[TARGET["lighthouse"]]
    expected = 403 if not writes else 200 if "lighthouse" in who.owns else 404
    tagged = _tag(srv, name, cid)
    assert tagged.status_code == expected
    if not writes:  # in write's words, as before tagging had a scope of its own
        assert tagged.json()["detail"] == "Insufficient scope for write operation"
    queued = srv.client.post("/api/v1/sessions/s/tags", headers=srv.as_(name), json={"tags": ["seen"]})
    assert queued.status_code == (200 if writes else 403)
    pushed = srv.client.post("/api/v1/push", content=_slice_bytes(tmp_path, "today"),
                             headers={**srv.as_(name), "Content-Type": "application/octet-stream"})
    assert pushed.status_code == (200 if writes else 403)


# -- where a caller's scopes come from: scope_claims ------------------------------------------------

# An issuer with roles (an introspection reply's `roles`, say): the auditor role reads everyone's.
ROLES_POLICY = {**POLICY, "read_all_scopes": ["siftd:read-all", "siftd-auditor"]}
GLACIER = frozenset({"glacier"})


def _bob(**claims) -> Caller:
    """bob, whose `scope` names nothing the policy lists, carrying ``claims`` beside it."""
    return Caller("bob", ("openid",), GLACIER, GLACIER, False, False, claims=claims)


def _push(srv: Server, name: str, tmp_path: Path, external_id: str):
    return srv.client.post("/api/v1/push", content=_slice_bytes(tmp_path, external_id),
                           headers={**srv.as_(name), "Content-Type": "application/octet-stream"})


@pytest.mark.parametrize("mode", MODES)
class TestScopeClaims:
    """A caller's scopes are every name the listed claims carry, pooled; every list matches that one set."""

    @pytest.mark.parametrize("roles", [["engineer", "siftd-auditor"], "engineer siftd-auditor"], ids=["list", "string"])
    def test_a_role_grants_read_all_only_where_its_claim_is_listed(self, serve, mode, roles):
        callers = {"auditor": _bob(roles=roles)}
        unset = serve(mode, ROLES_POLICY, callers)
        spelled = serve(mode, {**ROLES_POLICY, "scope_claims": ["scope"]}, callers)
        listed = serve(mode, {**ROLES_POLICY, "scope_claims": ["scope", "roles"]}, callers)
        assert _reads(unset, "auditor") == _reads(spelled, "auditor") == _as_if_reading(GLACIER)
        assert _reads(listed, "auditor") == _as_if_reading(EVERY_TOPIC)

    def test_a_listed_claim_is_all_that_is_read(self, serve, mode, tmp_path):
        """With ``["roles"]`` the ``scope`` claim grants nothing: not read-all, not write."""
        scoped = Caller("bob", ("siftd:read-all", "siftd:write"), EVERY_TOPIC, GLACIER, True, True,
                        claims={"roles": ["engineer"]})
        roles_only = serve(mode, {**ROLES_POLICY, "scope_claims": ["roles"]}, {"scoped": scoped})
        assert _reads(roles_only, "scoped") == _as_if_reading(GLACIER)
        tagged = _tag(roles_only, "scoped", roles_only.archive.ids["glacier0"])
        assert (tagged.status_code, tagged.json()["detail"]) == (403, "Insufficient scope for tagging")
        pushed = _push(roles_only, "scoped", tmp_path, "roles-only")
        assert (pushed.status_code, pushed.json()["detail"]) == (403, "Insufficient scope for write operation")
        both = serve(mode, {**ROLES_POLICY, "scope_claims": ["scope", "roles"]}, {"scoped": scoped})
        assert _reads(both, "scoped") == _as_if_reading(EVERY_TOPIC)

    @pytest.mark.parametrize("junk", [
        5, 1.5, True, None, "", [], {"siftd-auditor": True}, [["siftd-auditor"]],
        [1, None, False, {"role": "siftd-auditor"}],
    ], ids=repr)
    def test_a_role_claim_of_any_other_shape_grants_nothing_and_answers_normally(self, serve, mode, junk):
        callers = {"junk": _bob(roles=junk), "auditor": _bob(roles=["siftd-auditor"])}
        srv = serve(mode, {**ROLES_POLICY, "scope_claims": ["scope", "roles"]}, callers)
        assert _reads(srv, "junk") == _as_if_reading(GLACIER)  # every read answers 200
        for topic in EVERY_TOPIC:
            code = 200 if topic in GLACIER else 404
            assert set(_per_conversation(srv, "junk", topic).values()) == {code}, topic
        tagged = _tag(srv, "junk", srv.archive.ids["glacier0"])
        assert (tagged.status_code, tagged.json()["detail"]) == (403, "Insufficient scope for tagging")
        assert _reads(srv, "auditor") == _as_if_reading(EVERY_TOPIC)  # beside it, a role that grants

    def test_a_list_entry_is_one_name_and_a_string_is_split_on_spaces(self, serve, mode):
        """A role named "siftd-auditor engineer" is that one name, which no scope list can hold;
        a string claim is a space-delimited list of names, as ``scope`` is."""
        callers = {"entry": _bob(roles=["siftd-auditor engineer"]), "string": _bob(roles="siftd-auditor engineer")}
        srv = serve(mode, {**ROLES_POLICY, "scope_claims": ["scope", "roles"]}, callers)
        assert _reads(srv, "entry") == _as_if_reading(GLACIER)
        assert _reads(srv, "string") == _as_if_reading(EVERY_TOPIC)

    def test_every_list_matches_the_pooled_names(self, serve, mode, tmp_path):
        """required, write and annotate match the same pooled set read-all does: one namespace, so a
        group named like a scope grants it."""
        policy = {**POLICY, "required_scopes": ["siftd"], "scope_claims": ["scope", "groups"]}
        callers = {
            "writer": Caller("alice", ("openid", "siftd"), frozenset({"lighthouse"}), frozenset({"lighthouse"}),
                             True, True, claims={"groups": ["staff", "siftd:write"]}),
            "tagger": Caller("bob", ("openid",), GLACIER, GLACIER, True, False,
                             claims={"groups": ["siftd", "siftd:annotate"]}),
            "outsider": Caller("carol", ("openid", "siftd:write"), frozenset(), frozenset(), False, False,
                               claims={"groups": ["staff"]}),
        }
        srv = serve(mode, policy, callers)
        assert _push(srv, "writer", tmp_path, "by-group").status_code == 200
        assert _owner_of_pushed(srv.archive, "by-group") == ["alice"]
        assert _tag(srv, "tagger", srv.archive.ids["glacier0"]).status_code == 200
        assert _push(srv, "tagger", tmp_path, "tagger-push").status_code == 403
        refused = srv.get("outsider", "/api/v1/conversations")
        assert refused.status_code == 401 and "siftd" in refused.text


@pytest.mark.parametrize("config", [MODES["jwks"], MODES["introspection"], {"static_token": "s"}],
                         ids=["jwks", "introspection", "static"])
@pytest.mark.parametrize("value", ["roles", [], ["roles", ""]], ids=repr)
def test_a_scope_claims_that_names_no_claim_does_not_boot(archive, config, value):
    with pytest.raises(ValueError, match="scope_claims must be a non-empty list of claim names"):
        create_app(db_path=archive.db, auth_config={**config, **POLICY, "scope_claims": value})


# -- tag names: a name held beyond the caller is not there, to them ------------------------------


def _tag_rows(archive: Archive) -> tuple[list, list]:
    with closing(sqlite3.connect(archive.db)) as conn:
        assigned = conn.execute("SELECT t.name, a.target_kind, a.target_id FROM tag_assignments a "
                                "JOIN tags t ON t.id = a.tag_id ORDER BY 1, 2, 3").fetchall()
        pending = conn.execute("SELECT harness_session_id, tag_name FROM pending_tags ORDER BY 1, 2").fetchall()
    return assigned, pending


def _named(body: dict, name: str) -> str:
    """A response body with the tag name it echoes masked, so two answers compare."""
    return json.dumps(body, sort_keys=True).replace(name, "<name>")


@pytest.mark.parametrize("mode", MODES)
class TestTagNamesHeldElsewhere:
    """A tag name spans owners. To a caller bound to their own conversations, a name they do
    not hold every use of answers as a missing one, and nothing changes."""

    @pytest.mark.parametrize("action", ["rename", "delete"])
    @pytest.mark.parametrize("held", ["topic:lighthouse", "topic:compiler"])  # alice's; nobody's
    def test_rename_and_delete_answer_as_for_a_missing_tag(self, serve, mode, action, held):
        srv = serve(mode, POLICY)
        before = _tag_rows(srv.archive)

        def attempt(tag):
            body = ({"action": "rename", "old_name": tag, "new_name": "renamed"} if action == "rename"
                    else {"action": "delete", "tag_name": tag})
            return srv.client.post("/api/v1/tag", headers=srv.as_("B annotate"), json=body)

        refused, missing = attempt(held), attempt("topic:nosuch")
        assert (refused.status_code, missing.status_code) == (404, 404), refused.text
        assert _named(refused.json(), held) == _named(missing.json(), "topic:nosuch")
        assert _tag_rows(srv.archive) == before

    def test_removing_a_tag_the_caller_does_not_hold_answers_as_a_missing_tag(self, serve, mode):
        srv = serve(mode, POLICY)
        own = srv.archive.ids["glacier0"]

        def remove(tag):
            return srv.client.post("/api/v1/tag", headers=srv.as_("B annotate"),
                                   json={"action": "remove", "tags": [tag], "entity_id": own})

        held, missing = remove("topic:lighthouse"), remove("topic:nosuch")
        assert (held.status_code, missing.status_code) == (200, 200), held.text
        assert _named(held.json(), "topic:lighthouse") == _named(missing.json(), "topic:nosuch")

    def test_a_tag_the_caller_holds_every_use_of_is_theirs_to_rename_and_delete(self, serve, mode):
        srv = serve(mode, POLICY)
        post = functools.partial(srv.client.post, "/api/v1/tag", headers=srv.as_("B annotate"))
        assert post(json={"action": "rename", "old_name": "topic:glacier", "new_name": "topic:ice"}).status_code == 200
        assert _tagged(srv.archive, "topic:ice") == {"glacier"}
        assert post(json={"action": "delete", "tag_name": "topic:ice"}).status_code == 200
        assert _tagged(srv.archive, "topic:ice") == set()

    def test_a_queued_tag_of_the_name_keeps_it_from_an_owner_scoped_delete(self, serve, mode):
        """Queued tags belong to nobody until they land: deleting the name would drop them."""
        srv = serve(mode, POLICY)
        queued = srv.client.post("/api/v1/sessions/someone-elses-session/tags", headers=srv.as_("owner A"),
                                 json={"tags": ["topic:glacier"]})
        assert queued.status_code == 200, queued.text
        before = _tag_rows(srv.archive)
        resp = srv.client.post("/api/v1/tag", headers=srv.as_("B annotate"),
                               json={"action": "delete", "tag_name": "topic:glacier"})
        assert (resp.status_code, resp.json()) == (404, {"error": "Tag not found: topic:glacier"})
        assert _tag_rows(srv.archive) == before
        assert ("someone-elses-session", "topic:glacier") in before[1]


# -- personal state: the caller's own, whatever they read -----------------------------------------


@pytest.fixture
def _search_log(monkeypatch):
    """Capture is opt-in (`[search] log`); these test it."""
    monkeypatch.setattr("siftd.config.get_search_log_enabled", lambda: True)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.usefixtures("_search_log")
class TestPersonalStateIsTheCallers:
    def test_a_reader_of_all_searches_into_their_own_log(self, serve, mode):
        """``owner`` narrows what a reader of all searches; it never names whose log it is."""
        srv = serve(mode, POLICY)
        _ok(srv.get("B read-all", "/api/v1/search", q="look", mode="fts", owner="alice"))
        _ok(srv.get("B read-all", "/api/v1/search", q="look", mode="fts"))
        found = srv.client.get("/query", params={"search": "look", "owner": "alice"},
                               headers={**srv.as_("B read-all"), "HX-Request": "true"})
        assert found.status_code == 200
        with closing(sqlite3.connect(srv.archive.db)) as conn:
            owners = [r[0] for r in conn.execute("SELECT owner FROM search_events ORDER BY issued_at, rowid")]
        assert owners == ["bob", "bob", "bob"]

    def test_a_reader_of_all_never_binds_an_open_to_anothers_search(self, serve, mode):
        srv = serve(mode, POLICY)
        hits = _ok(srv.get("owner A", "/api/v1/search", q="look", mode="fts"))["results"]
        cid = hits[0]["conversation_id"]
        with closing(sqlite3.connect(srv.archive.db)) as conn:
            (event,) = conn.execute("SELECT id FROM search_events WHERE owner = 'alice'").fetchone()

        def open_as(name):
            resp = srv.client.get("/folio", params={"id": cid, "search_event_id": event},
                                  headers={**srv.as_(name), "HX-Request": "true"})
            assert resp.status_code == 200, resp.text[:200]
            with closing(sqlite3.connect(srv.archive.db)) as conn:
                return conn.execute("SELECT count(*) FROM search_opens WHERE search_event_id = ?",
                                    (event,)).fetchone()[0]

        assert open_as("B read-all") == 0
        assert open_as("owner A") == 1  # her own click still binds

    def test_a_reader_of_all_pins_as_themselves(self, serve, mode):
        """Pins are personal: never in the shared '' bucket, never seen by another reader of all."""
        both = ("siftd:read-all", "siftd:annotate")
        callers = {who: Caller(who, both, EVERY_TOPIC, frozenset(), True, False) for who in ("bob", "carol")}
        srv = serve(mode, POLICY, callers)
        ws = next(w["id"] for w in _ok(srv.get("bob", "/api/v1/workspaces"))["workspaces"]
                  if w["path"] == WORKSPACE_OF["lighthouse"])
        htmx = {**srv.as_("bob"), "HX-Request": "true"}
        assert srv.client.post("/tag/pin", headers=htmx, data={"tag": "topic:lighthouse"}).status_code == 201
        assert srv.client.post("/workspace/pin", headers=htmx, data={"ws": ws}).status_code == 201
        with closing(sqlite3.connect(srv.archive.db)) as conn:
            tag_pins = conn.execute("SELECT owner FROM tag_pins").fetchall()
            ws_pins = conn.execute("SELECT owner FROM workspace_pins").fetchall()
        assert (tag_pins, ws_pins) == ([("bob",)], [("bob",)])

        def pinned(name):
            page = srv.client.get("/view/tags", headers={**srv.as_(name), "HX-Request": "true"}).text
            return "pin pin--on" in page

        assert (pinned("bob"), pinned("carol")) == (True, False)


# -- identities that name nobody --------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_a_token_whose_identity_is_anonymous_is_not_authenticated(serve, mode):
    """`anonymous` is the token-less caller's: a token claiming it is refused before any route.

    Released servers (v0.16.0) answered such a token with every owner's conversations.
    """
    nobody = Caller("anonymous", ("siftd:read-all", "siftd:write"), EVERY_TOPIC, EVERY_TOPIC, True, True)
    srv = serve(mode, POLICY, {"nobody": nobody})
    for path in ("/api/v1/conversations", "/api/v1/pull"):
        assert srv.get("nobody", path).status_code == 401, path


@pytest.mark.parametrize("identity", ["", "anonymous"])
def test_a_static_token_that_names_nobody_does_not_boot(archive, identity):
    with pytest.raises(ValueError, match="identity must name the static token's owner"):
        create_app(db_path=archive.db, auth_config={"static_token": "s", "identity": identity, **POLICY})


# -- lineage, live sessions and archive-wide counts -------------------------------------------------


def test_a_continuation_names_no_parent_its_reader_cannot_read(serve):
    """bob's fork of alice's conversation says what it continues by the source's own id."""
    from siftd.storage.sqlite import insert_response

    srv = serve("jwks", POLICY)
    fork, parent = srv.archive.ids["lighthouse4"], srv.archive.ids["lighthouse0"]
    with closing(sqlite3.connect(srv.archive.db)) as conn:
        conn.execute("UPDATE conversation_owners SET user_id = 'bob' WHERE conversation_id = ?", (fork,))
        insert_response(conn, fork, None, None, None, "preamble-1", "2026-01-01T00:00:00Z")
        conn.commit()

    def shown(name):
        detail = srv.get(name, f"/api/v1/conversations/{fork}")
        folio = srv.client.get("/folio", params={"id": fork}, headers={**srv.as_(name), "HX-Request": "true"})
        exported = srv.get(name, "/api/v1/export", id=fork, format="md")
        assert (detail.status_code, folio.status_code, exported.status_code) == (200, 200, 200), detail.text[:200]
        assert "(fork)" in exported.text  # the export names what the preamble continues too
        return detail.text + folio.text + exported.text

    assert parent[:12] in shown("B read-all")  # a reader of both sees the stored parent
    assert parent[:12] not in shown("B")
    assert "lighthouse0 (fork)" in shown("B")


def _host_sessions(monkeypatch, tmp_path) -> list[str]:
    """One live session on the server host, and a record of every read of the host's sessions."""
    from siftd.domain.peek import SessionInfo

    reads: list[str] = []
    transcript = tmp_path / "live.jsonl"
    shutil.copyfile(Path(__file__).parent / "fixtures" / "claude_code_minimal.jsonl", transcript)
    session = SessionInfo(session_id="hostlive0001", file_path=transcript, workspace_path="/home/u/gamma",
                          workspace_name="gamma", model="m", last_activity=time.time(), exchange_count=1,
                          adapter_name="claude_code")

    def listing(**kwargs):
        reads.append("list")
        return [session]

    def finding(sid):
        reads.append("find")
        return transcript

    monkeypatch.setattr("siftd.api.peek.list_active_sessions", listing)
    monkeypatch.setattr("siftd.peek.list_active_sessions", listing)
    monkeypatch.setattr("siftd.api.peek.find_session_file", finding)
    return reads


def test_the_hosts_live_sessions_are_for_a_caller_the_door_leaves_unfiltered(serve, monkeypatch, tmp_path):
    reads = _host_sessions(monkeypatch, tmp_path)
    srv = serve("jwks", POLICY)
    htmx = {"HX-Request": "true"}

    def page(name, path, **params):
        resp = srv.client.get(path, params=params, headers={**srv.as_(name), **htmx})
        assert resp.status_code == 200, resp.text[:200]
        return resp.text

    missing = page("B", "/follow", sid="nosuchsess01")
    assert "hostlive0001" not in page("B", "/view/sessions")
    assert page("B", "/follow", sid="hostlive0001") == missing.replace("nosuchsess01", "hostlive0001")
    assert reads == []
    assert "hostlive0001" in page("B read-all", "/view/sessions")
    assert "Session not found" not in page("B read-all", "/follow", sid="hostlive0001")


def test_with_live_endpoints_off_no_caveat_counts_the_hosts_sessions(serve, monkeypatch, tmp_path):
    reads = _host_sessions(monkeypatch, tmp_path)
    srv = serve("jwks", POLICY, live=False)
    listed = _ok(srv.get("B read-all", "/api/v1/conversations", workspace="gamma"))
    found = srv.client.get("/query", params={"workspace": "gamma"},
                           headers={**srv.as_("B read-all"), "HX-Request": "true"})
    assert found.status_code == 200
    assert "active-sessions" not in json.dumps(listed.get("caveats", []))
    assert reads == []


def test_health_under_auth_leaves_out_the_archives_counts(serve):
    srv = serve("jwks", POLICY)
    body = _ok(srv.client.get("/api/v1/health"))
    assert body["status"] and not {"conversations", "db_size_bytes"} & set(body)


def test_a_pull_estimate_is_scaled_by_the_callers_own_conversations(serve):
    """Against the file size, a share of the whole archive would tell how many conversations others have."""
    srv = serve("jwks", POLICY)
    resp = srv.get("owner A", "/api/v1/pull", dry_run=1)
    assert resp.headers["x-siftd-conversations"] == "9"
    assert int(resp.headers["x-siftd-estimated-size"]) == srv.archive.db.stat().st_size
