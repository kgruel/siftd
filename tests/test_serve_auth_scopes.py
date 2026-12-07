"""Who reads, tags, pushes and pulls what under `[serve.auth]`'s scope lists, in every auth mode.

The archive's four topics have four owners: lighthouse is alice's, glacier
bob's, orchard the push machine's, and compiler nobody's (ingested on the
server). The policy:

    write_scopes    = ["siftd:write"]      push, and tag
    annotate_scopes = ["siftd:annotate"]   tag what you can read, never push
    read_all_scopes = ["siftd:read-all"]   read everyone's; push and pull stay your own

Each caller kind runs every data route under OIDC (JWKS) and introspection,
with real tokens through the real middleware; the static token has its own
tests, and the last class proves a server that sets only write_scopes behaves
as it did before these lists existed.
"""

from __future__ import annotations

import datetime
import functools
import json
import shutil
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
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
              "exp": now + datetime.timedelta(hours=1), "scope": " ".join(caller.scopes)}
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
    """``serve(mode, policy)``: a Server whose middleware knows every caller's token, offline.

    JWKS mode is primed with the test key; introspection with each token's
    answer. Everything after that is the real middleware and the real routes.
    """
    from siftd.serve import auth

    opened = []

    def start(mode: str, policy: dict, callers: dict[str, Caller] = CALLERS) -> Server:
        tokens = {name: (_jwt(c) if mode == "jwks" else f"opaque-{i}") for i, (name, c) in enumerate(callers.items())}
        real = auth.create_auth_middleware

        def primed(config):
            mw = real(config)
            if mode == "jwks":
                mw._jwks_cache, mw._jwks_fetched_at = _signing_key()[1], time.time()
            else:
                for name, token in tokens.items():
                    answer = {"active": True, "username": callers[name].sub,
                              "scope": " ".join(callers[name].scopes)}
                    mw._introspection_cache[mw._cache_key(token)] = (answer, time.time() + 600)
            return mw

        monkeypatch.setattr(auth, "create_auth_middleware", primed)
        client = TestClient(create_app(db_path=archive.db, auth_config={**MODES[mode], **policy}),
                            raise_server_exceptions=False)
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

    def test_queueing_a_tag_on_a_live_session_needs_the_tagging_scope(self, serve, mode, name):
        srv, who = serve(mode, POLICY), CALLERS[name]
        resp = srv.client.post("/api/v1/sessions/live-session-1/tags", headers=srv.as_(name), json={"tags": ["seen"]})
        assert resp.status_code == (200 if who.may_tag else 403), resp.text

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
        assert refused.status_code == 403 and "in use by another owner" in refused.json()["detail"]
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

    def test_with_read_all_configured_the_token_reads_and_tags_everything(self, archive, tmp_path):
        headers = {"Authorization": "Bearer op-secret"}
        with self._start(archive, POLICY) as client:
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
    assert _tag(srv, name, cid).status_code == expected
    queued = srv.client.post("/api/v1/sessions/s/tags", headers=srv.as_(name), json={"tags": ["seen"]})
    assert queued.status_code == (200 if writes else 403)
    pushed = srv.client.post("/api/v1/push", content=_slice_bytes(tmp_path, "today"),
                             headers={**srv.as_(name), "Content-Type": "application/octet-stream"})
    assert pushed.status_code == (200 if writes else 403)
