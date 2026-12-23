"""Tests for ``siftd.serve`` routes, wire/error contracts, UI static hosting, and auth/IDOR."""

from __future__ import annotations

import datetime
import functools
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import anyio
import httpx
import pytest

pytest.importorskip("litestar")
pytest.importorskip("jwt")

pytestmark = pytest.mark.serve

import jwt  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from faceplate import Caller  # noqa: E402
from ftsvec import EmbedderUnavailable  # noqa: E402
from jwt.algorithms import RSAAlgorithm  # noqa: E402
from litestar.testing import TestClient  # noqa: E402
from verify.helpers import ConceptStubEmbedder, build_rich_v16_db, seed_topic_vault  # noqa: E402

from siftd.index import (  # noqa: E402
    EMBEDDER_BACKENDS,
    IndexBusyError,
    IndexUnavailableError,
    open_index_rw,
    resolve_embedder,
)
from siftd.index import query as idx_query  # noqa: E402
from siftd.index import rebuild as idx_rebuild  # noqa: E402
from siftd.index import tagmut as idx_tagmut  # noqa: E402
from siftd.index.columns import encode_columns  # noqa: E402
from siftd.peek.board import LiveBoard  # noqa: E402
from siftd.serve.app import create_app  # noqa: E402
from siftd.surface.live import LiveDesk  # noqa: E402
from siftd.surface.ops import CallContext, build_faces  # noqa: E402

ISSUER = "https://idp.example.test/oauth/siftd"


@functools.cache
def _rsa_keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
    jwk["kid"] = "k1"
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return pem, jwt.PyJWKSet.from_dict({"keys": [jwk]})


def _mint_jwt(
    sub: str,
    *,
    scopes: str = "",
    extra_claims: dict[str, Any] | None = None,
    issuer: str = ISSUER,
    audience: str = "siftd",
    expired: bool = False,
) -> str:
    now = datetime.datetime.now(datetime.UTC)
    delta = datetime.timedelta(minutes=-5) if expired else datetime.timedelta(hours=1)
    payload: dict[str, Any] = {
        "sub": sub,
        "iss": issuer,
        "aud": audience,
        "iat": now,
        "exp": now + delta,
    }
    if scopes:
        payload["scope"] = scopes
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, _rsa_keypair()[0], algorithm="RS256", headers={"kid": "k1"})


@dataclass
class _StubBackend:
    """Owner-aware in-memory backend stub for exercising the archive's 13 Sieve routes + health + tag."""

    calls: list[tuple[str, dict[str, Any]]]

    def __init__(self) -> None:
        self.calls = []
        self.sessions: dict[str, dict[str, Any]] = {
            "s_alice1": {
                "id": "s_alice1",
                "owner": "alice",
                "workspace": "/code/alpha",
                "workspace_id": "w_alpha",
                "tags": ["work"],
            },
            "s_bob1": {
                "id": "s_bob1",
                "owner": "bob",
                "workspace": "/code/beta",
                "workspace_id": "w_beta",
                "tags": ["personal"],
            },
        }
        self.events: dict[str, dict[str, Any]] = {
            "e_alice1": {"id": "e_alice1", "owner": "alice", "kind": "tool_call", "tool_call": {"tool_name": "Read"}},
            "e_bob1": {"id": "e_bob1", "owner": "bob", "kind": "tool_call", "tool_call": {"tool_name": "Bash"}},
        }
        self.workspaces: dict[str, dict[str, Any]] = {
            "w_alpha": {"id": "w_alpha", "owner": "alice", "path": "/code/alpha"},
            "w_beta": {"id": "w_beta", "owner": "bob", "path": "/code/beta"},
        }

    def _visible_sessions(self, owner: str | None) -> list[dict[str, Any]]:
        return [s for s in self.sessions.values() if owner is None or s["owner"] == owner]

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def get_health(index_path: Path, *, include_counts: bool = True) -> dict[str, Any]:
            self.calls.append(("health", {"include_counts": include_counts}))
            body: dict[str, Any] = {"status": "ok", "index_ready": True}
            if include_counts:
                body["conversations"] = len(self.sessions)
                body["db_size_bytes"] = 4096
            return body

        def list_conversations(index_path: Path, **kw: Any) -> dict[str, Any]:
            self.calls.append(("conversations", kw))
            rows = self._visible_sessions(kw.get("owner"))
            if kw.get("fields") == frozenset({"id"}):
                return {"conversations": [{"id": r["id"]} for r in rows]}
            return {"conversations": rows[: kw.get("n", 50)]}

        def get_conversation_detail(index_path: Path, sid: str, **kw: Any) -> dict[str, Any] | None:
            self.calls.append(("detail", {"id": sid, **kw}))
            s = self.sessions.get(sid)
            if s is None or (kw.get("owner") is not None and s["owner"] != kw["owner"]):
                return None
            return {"conversation": {**s, "turns": []}}

        def get_related(index_path: Path, sid: str, **kw: Any) -> dict[str, Any] | None:
            self.calls.append(("related", {"id": sid, **kw}))
            s = self.sessions.get(sid)
            if s is None or (kw.get("owner") is not None and s["owner"] != kw["owner"]):
                return None
            return {"id": sid, "status": "no_index", "basis": "vectors", "related": []}

        def get_conversation_files(index_path: Path, sid: str, **kw: Any) -> dict[str, Any] | None:
            self.calls.append(("files", {"id": sid, **kw}))
            s = self.sessions.get(sid)
            if s is None or (kw.get("owner") is not None and s["owner"] != kw["owner"]):
                return None
            return {"id": sid, "files": [], "shared": [], "coverage": {"harness": "claude_code", "recorded": True}}

        def get_event_detail(index_path: Path, eid: str, **kw: Any) -> dict[str, Any] | None:
            self.calls.append(("event", {"event_id": eid, **kw}))
            ev = self.events.get(eid)
            if ev is None or (kw.get("owner") is not None and ev["owner"] != kw["owner"]):
                return None
            return ev

        def search_index(index_path: Path, q: str, **kw: Any) -> dict[str, Any]:
            self.calls.append(("search", {"q": q, **kw}))
            rows = self._visible_sessions(kw.get("owner"))
            return {"q": q, "mode": "fts", "results": [{"conversation_id": r["id"], "score": 1.0} for r in rows]}

        def get_stats(index_path: Path, **kw: Any) -> dict[str, Any]:
            self.calls.append(("stats", kw))
            return {"counts": {"conversations": len(self._visible_sessions(kw.get("owner")))}}

        def get_stats_economy(index_path: Path, **kw: Any) -> dict[str, Any]:
            self.calls.append(("economy", kw))
            return {"conversations": len(self._visible_sessions(kw.get("owner"))), "cost": {"total": 0.5}}

        def get_atlas(index_path: Path, **kw: Any) -> dict[str, Any]:
            self.calls.append(("atlas", kw))
            return {
                "status": "no_index",
                "hint": "siftd rebuild",
                "points": {"ids": [], "x": [], "y": [], "cluster": [], "nn": []},
                "clusters": [],
                "unplaced": {"count": 0, "ids": []},
            }

        def list_tags(index_path: Path, **kw: Any) -> dict[str, Any]:
            self.calls.append(("tags", kw))
            rows = self._visible_sessions(kw.get("owner"))
            tags = sorted({t for r in rows for t in r["tags"]})
            return {"tags": [{"name": t, "conversation_count": 1} for t in tags]}

        def list_workspaces(index_path: Path, **kw: Any) -> dict[str, Any]:
            self.calls.append(("workspaces", kw))
            owner = kw.get("owner")
            ws = [w for w in self.workspaces.values() if owner is None or w["owner"] == owner]
            return {"workspaces": ws}

        def get_workspace_detail(index_path: Path, wid: str, **kw: Any) -> dict[str, Any] | None:
            self.calls.append(("workspace_detail", {"id": wid, **kw}))
            w = self.workspaces.get(wid)
            if w is None or (kw.get("owner") is not None and w["owner"] != kw["owner"]):
                return None
            return w

        def apply_tag_mutation(**kw: Any) -> dict[str, Any]:
            self.calls.append(("tag", kw))
            action = kw["action"]
            if action in ("apply", "remove"):
                eid = kw["entity_id"]
                s = self.sessions.get(eid)
                if s is None or (kw.get("owner") is not None and s["owner"] != kw["owner"]):
                    raise FileNotFoundError("conversation not found")
                return {
                    "action": action,
                    "results": [
                        {"tag": t, "status": "applied" if action == "apply" else "removed", "count": 1}
                        for t in kw["tags"]
                    ],
                }
            if action == "rename":
                return {"status": "renamed", "old_name": kw["old_name"], "new_name": kw["new_name"]}
            return {"status": "deleted", "tag_name": kw["tag_name"]}

        monkeypatch.setattr(idx_query, "get_health", get_health)
        monkeypatch.setattr(idx_query, "list_conversations", list_conversations)
        monkeypatch.setattr(idx_query, "get_conversation_detail", get_conversation_detail)
        monkeypatch.setattr(idx_query, "get_related", get_related)
        monkeypatch.setattr(idx_query, "get_conversation_files", get_conversation_files)
        monkeypatch.setattr(idx_query, "get_event_detail", get_event_detail)
        monkeypatch.setattr(idx_query, "search_index", search_index)
        monkeypatch.setattr(idx_query, "get_stats", get_stats)
        monkeypatch.setattr(idx_query, "get_stats_economy", get_stats_economy)
        monkeypatch.setattr(idx_query, "get_atlas", get_atlas)
        monkeypatch.setattr(idx_query, "list_tags", list_tags)
        monkeypatch.setattr(idx_query, "list_workspaces", list_workspaces)
        monkeypatch.setattr(idx_query, "get_workspace_detail", get_workspace_detail)
        monkeypatch.setattr(idx_tagmut, "apply_tag_mutation", apply_tag_mutation)


def test_all_sieve_routes_health_static_ui_and_security_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = _StubBackend()
    stub.install(monkeypatch)

    ui_dir = tmp_path / "ui_dist"
    ui_dir.mkdir()
    (ui_dir / "shell.html").write_text("<!doctype html><html><body>Sieve</body></html>", encoding="utf-8")
    (ui_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (ui_dir / "routes.json").write_text(
        json.dumps({"routes": [{"pattern": "/"}, {"pattern": "/c/:id"}]}), encoding="utf-8"
    )

    app = create_app(index_path=tmp_path / "index.db", annotations_dir=tmp_path / "ann", ui_dir=ui_dir)
    with TestClient(app=app) as client:
        # Health + security headers (including wasm-unsafe-eval when ui_dir set)
        r = client.get("/api/v1/health")
        assert r.status_code == 200
        assert r.json()["conversations"] == 2
        assert "'wasm-unsafe-eval'" in r.headers["content-security-policy"]
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["referrer-policy"] == "no-referrer"

        # /auth/config (disabled) & /static/oidc.js
        assert client.get("/auth/config").json() == {"enabled": False}
        oidc = client.get("/static/oidc.js")
        assert oidc.status_code == 200 and "siftdAuth" in oidc.text

        # Sieve UI static files + SPA routes + 404 HTML vs JSON + traversal blocked
        assert client.get("/").status_code == 200 and "Sieve" in client.get("/").text
        assert client.get("/c/s_alice1").status_code == 200 and "Sieve" in client.get("/c/s_alice1").text
        assert client.get("/app.js").headers["content-type"].startswith("text/javascript")
        assert client.get("/no-such-route", headers={"Accept": "text/html"}).status_code == 404
        assert client.get("/no-such-route", headers={"Accept": "application/json"}).status_code == 404
        assert client.get("/../secret.txt").status_code == 404

        # A build keeps its names, so each is asked for again: 304 while the file stands, the new file when it does not
        for path in ("/app.js", "/", "/c/s_alice1"):
            held = {"If-None-Match": client.get(path).headers["etag"]}
            assert (client.get(path, headers=held).status_code, client.get(path, headers=held).content) == (304, b"")
        held = {"If-None-Match": client.get("/app.js").headers["etag"]}
        (ui_dir / "app.js").write_text("console.log('rebuilt');", encoding="utf-8")
        assert "rebuilt" in client.get("/app.js", headers=held).text
        assert client.get("/no-such-route", headers={"Accept": "text/html", **held}).status_code == 404

        # The archive's 13 Sieve data routes
        assert (
            len(client.get("/api/v1/conversations?visible=opening,harness&omit=token_coverage").json()["conversations"])
            == 2
        )
        assert client.get("/api/v1/conversations?fields=id").json() == {
            "conversations": [{"id": "s_alice1"}, {"id": "s_bob1"}]
        }
        assert (
            client.get("/api/v1/conversations/s_alice1?visible=metrics&anchor=at_turn&anchor_value=0").status_code
            == 200
        )
        assert client.get("/api/v1/conversations/s_alice1/related?n=500&kin=flag").status_code == 200
        rel_call = next(c[1] for c in stub.calls if c[0] == "related")
        assert rel_call["n"] == 50 and rel_call["kin"] == "include"
        assert client.get("/api/v1/conversations/s_alice1/files").status_code == 200
        assert client.get("/api/v1/events/e_alice1?neighbors=true").status_code == 200
        assert client.get("/api/v1/search?q=alpha&mode=fts&view=conversations&log=false").status_code == 200
        assert client.get("/api/v1/search?q=alpha&mode=fts&view=passages&ids=s_alice1,s_bob1").status_code == 200
        assert [c[1]["ids"] for c in stub.calls if c[0] == "search"] == [None, {"s_alice1", "s_bob1"}]
        assert client.get("/api/v1/stats").json()["counts"]["conversations"] == 2
        assert client.get("/api/v1/stats/economy?model=sonnet").status_code == 200
        assert client.get("/api/v1/atlas").json()["status"] == "no_index"
        assert client.get("/api/v1/tags?visible=activity").status_code == 200
        assert len(client.get("/api/v1/workspaces").json()["workspaces"]) == 2
        assert client.get("/api/v1/workspaces/w_alpha").json()["path"] == "/code/alpha"

        tag_resp = client.post("/api/v1/tag", json={"action": "apply", "entity_id": "s_alice1", "tags": ["pin"]})
        assert tag_resp.status_code == 200
        assert tag_resp.json()["results"] == [{"tag": "pin", "status": "applied", "count": 1}]
        assert (
            client.post("/api/v1/tag", json={"action": "rename", "old_name": "a", "new_name": "b"}).status_code == 200
        )
        assert client.post("/api/v1/tag", json={"action": "delete", "tag_name": "b"}).status_code == 200


def test_serve_validation_and_error_handling_never_leaks_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _StubBackend()
    stub.install(monkeypatch)
    app = create_app(index_path=tmp_path / "index.db", annotations_dir=tmp_path / "ann")

    with TestClient(app=app) as client:
        # 400 validations
        assert client.get("/api/v1/conversations?omit=bogus").status_code == 400
        assert client.get("/api/v1/conversations?fields=secret").status_code == 400
        assert client.get("/api/v1/conversations?n=-1").status_code == 400
        assert client.get("/api/v1/conversations/s_alice1?anchor=at_turn&anchor_value=notint").status_code == 400
        assert client.get("/api/v1/conversations/s_alice1?format=html").status_code == 400
        assert client.get("/api/v1/conversations/s_alice1/related?kin=invalid").status_code == 400
        assert client.get("/api/v1/search?mode=bogus").status_code == 400
        assert client.get("/api/v1/search?view=bogus").status_code == 400
        assert client.get("/api/v1/workspaces?n=-5").status_code == 400

        # POST /api/v1/tag 400s
        assert (
            client.post("/api/v1/tag", content=b"{bad json", headers={"content-type": "application/json"}).status_code
            == 400
        )
        assert client.post("/api/v1/tag", json=["not", "a", "dict"]).status_code == 400
        assert client.post("/api/v1/tag", json={"action": "drop_table"}).status_code == 400
        assert (
            client.post(
                "/api/v1/tag", json={"action": "apply", "entity_id": "s_alice1", "tags": "notalist"}
            ).status_code
            == 400
        )
        assert client.post("/api/v1/tag", json={"action": "apply", "tags": ["pin"]}).status_code == 400
        assert client.post("/api/v1/tag", json={"action": "rename", "old_name": "a"}).status_code == 400
        assert client.post("/api/v1/tag", json={"action": "delete"}).status_code == 400

        # 404s for unknown entities
        assert client.get("/api/v1/conversations/NOSUCH").status_code == 404
        assert client.get("/api/v1/conversations/NOSUCH/related").status_code == 404
        assert client.get("/api/v1/conversations/NOSUCH/files").status_code == 404
        assert client.get("/api/v1/events/NOSUCH").status_code == 404
        assert client.get("/api/v1/workspaces/NOSUCH").status_code == 404
        assert (
            client.post("/api/v1/tag", json={"action": "apply", "entity_id": "NOSUCH", "tags": ["pin"]}).status_code
            == 404
        )

        # Domain ValueError -> 400; PermissionError -> 403; FileNotFoundError with host path -> scrubbed 404
        monkeypatch.setattr(
            idx_query, "search_index", lambda *a, **kw: (_ for _ in ()).throw(ValueError("bad FTS syntax"))
        )
        r_bad = client.get("/api/v1/search?q=bad")
        assert r_bad.status_code == 400 and "bad FTS syntax" in r_bad.json()["error"]

        monkeypatch.setattr(
            idx_query,
            "get_stats",
            lambda *a, **kw: (_ for _ in ()).throw(FileNotFoundError(2, "No such file", "/home/secret/index.db")),
        )
        r_fnf = client.get("/api/v1/stats")
        assert r_fnf.status_code == 404
        assert "/home/secret" not in r_fnf.text

        monkeypatch.setattr(
            idx_tagmut, "apply_tag_mutation", lambda **kw: (_ for _ in ()).throw(PermissionError("denied"))
        )
        assert (
            client.post("/api/v1/tag", json={"action": "apply", "entity_id": "s_alice1", "tags": ["pin"]}).status_code
            == 403
        )

        # 503 IndexBusyError (with Retry-After: 1) & IndexUnavailableError (path scrubbed)
        monkeypatch.setattr(idx_query, "get_atlas", lambda *a, **kw: (_ for _ in ()).throw(IndexBusyError("locked")))
        r_busy = client.get("/api/v1/atlas")
        assert r_busy.status_code == 503 and r_busy.headers["retry-after"] == "1"

        monkeypatch.setattr(
            idx_query,
            "list_tags",
            lambda *a, **kw: (_ for _ in ()).throw(IndexUnavailableError("missing /var/lib/siftd/index.db")),
        )
        r_unavail = client.get("/api/v1/tags")
        assert r_unavail.status_code == 503 and "/var/lib/siftd" not in r_unavail.text


def test_serve_oidc_scope_policy_scope_claims_and_idor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _StubBackend()
    stub.install(monkeypatch)

    auth_cfg = {
        "issuer": ISSUER,
        "audience": "siftd",
        "browser_client_id": "siftd-browser",
        "scope_claims": ["scope", "roles"],
        "required_scopes": ["siftd:access"],
        "write_scopes": ["siftd:write"],
        "annotate_scopes": ["siftd:annotate"],
        "read_all_scopes": ["siftd:read-all"],
    }
    app = create_app(index_path=tmp_path / "index.db", annotations_dir=tmp_path / "ann", auth_config=auth_cfg)

    # Inject our test JWKS into the app's auth middleware class
    _pem, jwks = _rsa_keypair()
    auth_mw = app.middleware[-1]
    auth_mw._jwks_cache = jwks
    auth_mw._jwks_fetched_at = 10**12  # far future so cache hits cleanly

    tok_alice = _mint_jwt("alice", scopes="siftd:access")
    tok_bob_annotate_via_role = _mint_jwt("bob", scopes="siftd:access", extra_claims={"roles": ["siftd:annotate"]})
    tok_carol_read_all = _mint_jwt("carol", scopes="siftd:access siftd:read-all")
    tok_carol_read_all_annotate = _mint_jwt(
        "carol", scopes="siftd:access", extra_claims={"roles": ["siftd:read-all", "siftd:annotate"]}
    )
    tok_near_miss = _mint_jwt("bob", scopes="siftd:access siftd:read-all:x SIFTD:READ-ALL siftd:annotat")
    tok_no_required = _mint_jwt("alice", scopes="openid")
    tok_wrong_iss = _mint_jwt("alice", scopes="siftd:access", issuer="https://evil.test")
    tok_expired = _mint_jwt("alice", scopes="siftd:access", expired=True)
    tok_anon_sub = _mint_jwt("anonymous", scopes="siftd:access")

    with TestClient(app=app) as client:
        # Public endpoints stay open; health omits counts under auth; CSP includes issuer origin
        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert "conversations" not in health.json() and "db_size_bytes" not in health.json()
        assert "https://idp.example.test" in health.headers["content-security-policy"]
        cfg = client.get("/auth/config").json()
        assert cfg["enabled"] is True and cfg["client_id"] == "siftd-browser" and cfg["issuer"] == ISSUER

        # 401 checks
        assert client.get("/api/v1/conversations").status_code == 401
        for bad in (tok_no_required, tok_wrong_iss, tok_expired, tok_anon_sub):
            assert client.get("/api/v1/conversations", headers={"Authorization": f"Bearer {bad}"}).status_code == 401

        # Alice (owner-scoped, no annotate): sees ONLY alice's data even with ?owner=bob (IDOR blocked!)
        h_alice = {"Authorization": f"Bearer {tok_alice}"}
        assert [
            c["id"] for c in client.get("/api/v1/conversations?owner=bob", headers=h_alice).json()["conversations"]
        ] == ["s_alice1"]
        assert client.get("/api/v1/conversations/s_alice1", headers=h_alice).status_code == 200
        # Who touched a file: every route that can say so asks as alice, about the file she named
        for path, call in (
            ("conversations?fields=id,touched&wrote=db.py", "conversations"),
            ("conversations/s_alice1/files?wrote=db.py", "files"),
            ("search?q=db&wrote=db.py&mode=fts&log=false", "search"),
        ):
            assert client.get(f"/api/v1/{path}&owner=bob", headers=h_alice).status_code == 200
            asked = [kw for name, kw in stub.calls if name == call][-1]
            assert (asked["owner"], asked["wrote"], asked["file"]) == ("alice", "db.py", None)
        assert client.get("/api/v1/search?q=db&view=files&owner=bob", headers=h_alice).status_code == 200
        assert stub.calls[-1][0] == "search" and stub.calls[-1][1]["owner"] == "alice"
        assert client.get("/api/v1/conversations/s_bob1", headers=h_alice).status_code == 404
        assert client.get("/api/v1/conversations/s_bob1?format=md", headers=h_alice).status_code == 404
        assert client.get("/api/v1/conversations/s_bob1/related", headers=h_alice).status_code == 404
        assert client.get("/api/v1/conversations/s_bob1/files", headers=h_alice).status_code == 404
        assert client.get("/api/v1/events/e_bob1", headers=h_alice).status_code == 404
        assert client.get("/api/v1/workspaces/w_beta", headers=h_alice).status_code == 404
        # Alice lacks annotate -> 403 even on her own conversation (checked before lookup)
        r_tag_refused = client.post(
            "/api/v1/tag", json={"action": "apply", "entity_id": "s_alice1", "tags": ["x"]}, headers=h_alice
        )
        assert r_tag_refused.status_code == 403 and "tagging" in r_tag_refused.text.lower()

        # Bob with siftd:annotate via `roles` claim (scope_claims pooling): tags own (200),
        # cross-owner -> 404 (never 403!)
        h_bob = {"Authorization": f"Bearer {tok_bob_annotate_via_role}"}
        assert (
            client.post(
                "/api/v1/tag", json={"action": "apply", "entity_id": "s_bob1", "tags": ["ok"]}, headers=h_bob
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/tag", json={"action": "apply", "entity_id": "s_alice1", "tags": ["idor"]}, headers=h_bob
            ).status_code
            == 404
        )

        # Near-miss scopes grant neither read-all nor annotate
        h_near = {"Authorization": f"Bearer {tok_near_miss}"}
        assert [c["id"] for c in client.get("/api/v1/conversations", headers=h_near).json()["conversations"]] == [
            "s_bob1"
        ]
        assert (
            client.post(
                "/api/v1/tag", json={"action": "apply", "entity_id": "s_bob1", "tags": ["x"]}, headers=h_near
            ).status_code
            == 403
        )

        # Carol with read-all: reads everyone, ?owner=alice advisory filter works, cannot tag without annotate
        h_carol = {"Authorization": f"Bearer {tok_carol_read_all}"}
        assert len(client.get("/api/v1/conversations", headers=h_carol).json()["conversations"]) == 2
        assert [
            c["id"] for c in client.get("/api/v1/conversations?owner=alice", headers=h_carol).json()["conversations"]
        ] == ["s_alice1"]
        assert (
            client.post(
                "/api/v1/tag", json={"action": "apply", "entity_id": "s_alice1", "tags": ["x"]}, headers=h_carol
            ).status_code
            == 403
        )

        # Carol with read-all + annotate: can tag alice's conversation, actor recorded as 'carol' (not 'alice')
        h_carol_ann = {"Authorization": f"Bearer {tok_carol_read_all_annotate}"}
        stub.calls.clear()
        assert (
            client.post(
                "/api/v1/tag",
                json={"action": "apply", "entity_id": "s_alice1", "tags": ["reviewed"]},
                headers=h_carol_ann,
            ).status_code
            == 200
        )
        tag_call = next(c[1] for c in stub.calls if c[0] == "tag")
        assert tag_call["actor"] == "carol" and tag_call["owner"] is None


def test_columns_say_what_the_rows_say_and_are_confirmed_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``shape=columns``: the rows' facts, read once while the index stands, 304 to its name, never across owners."""
    legacy, idx, ann = tmp_path / "legacy.db", tmp_path / "index.db", tmp_path / "ann"
    build_rich_v16_db(legacy)
    idx_rebuild.rebuild_index(index_path=idx, vault_dir=tmp_path / "vault", annotations_dir=ann, legacy_db=legacy)
    reads: list[Any] = []
    real = idx_query.list_conversations
    monkeypatch.setattr(idx_query, "list_conversations", lambda *a, **kw: reads.append(kw["owner"]) or real(*a, **kw))
    app = create_app(
        index_path=idx,
        annotations_dir=ann,
        auth_config={"issuer": ISSUER, "audience": "siftd", "read_all_scopes": ["siftd:read-all"]},
    )
    app.middleware[-1]._jwks_cache, app.middleware[-1]._jwks_fetched_at = _rsa_keypair()[1], 10**12
    who = {
        name: {"Authorization": f"Bearer {_mint_jwt(name, scopes=scopes)}"}
        for name, scopes in [("alice", "openid"), ("bob", "openid"), ("carol", "openid siftd:read-all")]
    }
    rows_url = "/api/v1/conversations?n=0&visible=opening,harness,remote,lineage,timing,economy&omit=token_coverage"
    url = "/api/v1/conversations?shape=columns&n=0"

    with TestClient(app=app) as client:
        first = {name: client.get(url, headers=h) for name, h in who.items()}
        for name, h in who.items():
            rows = client.get(rows_url, headers=h).json()["conversations"]
            assert first[name].json() == json.loads(json.dumps(encode_columns(rows))), name
        assert 0 < first["alice"].json()["n"] < first["carol"].json()["n"]
        tags = {name: r.headers["etag"] for name, r in first.items()}
        assert len(set(tags.values())) == 3

        # Kept: the same bytes without a read; and to its own name, nothing but the name.
        reads.clear()
        for name, h in who.items():
            again = client.get(url, headers=h)
            assert (again.status_code, again.headers["etag"], again.content) == (200, tags[name], first[name].content)
            for held in (tags[name], f'"other", W/{tags[name]}'):
                same = client.get(url, headers={**h, "If-None-Match": held})
                assert (same.status_code, same.content, same.headers["etag"]) == (304, b"", tags[name])
                assert same.headers["cache-control"] == "private, no-cache"
                assert "Authorization" in same.headers["vary"]
        assert reads == []

        # A name is confirmed only to whom it was given.
        for name, h in who.items():
            for other in tags.keys() - {name}:
                crossed = client.get(url, headers={**h, "If-None-Match": tags[other]})
                assert (crossed.status_code, crossed.content) == (200, first[name].content)
        assert client.get(url, headers={"If-None-Match": tags["alice"]}).status_code == 401

        # The two encodings of one answer are two answers.
        plain = client.get(url, headers={**who["alice"], "Accept-Encoding": "identity"})
        assert "content-encoding" not in plain.headers and first["alice"].headers["content-encoding"] == "gzip"
        assert plain.json() == first["alice"].json() and plain.headers["etag"] != tags["alice"]

        # What is written to the index is seen by the next ask.
        sid = client.get(rows_url, headers=who["alice"]).json()["conversations"][0]["id"]
        idx_tagmut.apply_tag_mutation(
            index_path=idx,
            annotations_dir=ann,
            action="apply",
            entity_id=sid,
            tags=["fresh"],
            actor="alice",
            device="dev",
        )
        after = client.get(url, headers={**who["alice"], "If-None-Match": tags["alice"]})
        assert (
            after.status_code == 200 and "fresh" in str(after.json()["tags"]) and after.headers["etag"] != tags["alice"]
        )

        for bad in ("shape=rowwise", "shape=columns&visible=opening", "shape=columns&fields=id"):
            assert client.get(f"/api/v1/conversations?{bad}", headers=who["carol"]).status_code == 400


def test_an_index_of_another_version_is_unavailable_and_the_server_healthy(tmp_path: Path) -> None:
    """The container stays up on it, and every other route says what to do."""
    idx = tmp_path / "index.db"
    idx_rebuild.rebuild_index(index_path=idx, vault_dir=tmp_path / "vault", annotations_dir=tmp_path / "ann")
    conn = open_index_rw(idx, ensure_schema=False)
    try:
        conn.execute("UPDATE index_meta SET value = '1' WHERE key = 'schema_version'")
        conn.commit()
    finally:
        conn.close()
    with TestClient(app=create_app(index_path=idx, annotations_dir=tmp_path / "ann")) as client:
        health = client.get("/api/v1/health")
        assert (health.status_code, health.json()["migration_pending"]) == (200, True)
        refused = [
            client.get(f"/api/v1/{route}") for route in ("conversations", "conversations?shape=columns", "stats")
        ]
        refused.append(client.post("/api/v1/tag", json={"action": "apply", "entity_id": "s_1", "tags": ["pin"]}))
        for answer in refused:
            assert answer.status_code == 503 and "run 'siftd ingest'" in answer.json()["error"]


def test_a_conversation_is_saved_as_the_file_siftd_export_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``?format=md``: the words of ``siftd export``, as a file whose name a person and any filesystem can keep."""
    legacy, idx = tmp_path / "legacy.db", tmp_path / "index.db"
    build_rich_v16_db(legacy)
    idx_rebuild.rebuild_index(
        index_path=idx, vault_dir=tmp_path / "vault", annotations_dir=tmp_path / "ann", legacy_db=legacy
    )
    ctx = CallContext(
        index_path=idx,
        vault_dir=tmp_path / "vault",
        annotations_dir=tmp_path / "ann",
        vectors_dir=tmp_path / "vectors",
    )
    export = next(op for op in build_faces().ops if op.name == "export")
    real, titles = idx_query.get_conversation_detail, {}

    def titled(index_path: Path, sid: str, **kw: Any) -> Any:
        found = real(index_path, sid, **kw)
        found["conversation"].update(titles)
        return found

    monkeypatch.setattr(idx_query, "get_conversation_detail", titled)
    with TestClient(app=create_app(index_path=idx, annotations_dir=tmp_path / "ann")) as client:

        def saved(sid: str) -> tuple[str, str]:
            answer = client.get(f"/api/v1/conversations/{sid}?format=md")
            assert (answer.status_code, answer.headers["content-type"]) == (200, "text/markdown; charset=utf-8")
            how, name = answer.headers["content-disposition"].split("; filename*=UTF-8''")
            assert how == "attachment"
            return unquote(name), answer.text

        rows = client.get("/api/v1/conversations?n=0&visible=opening").json()["conversations"]
        assert len(rows) > 3 and any(r["title"] for r in rows)
        for row in rows:
            name, text = saved(row["id"])
            assert text == export.fn(ids=(row["id"],), caller=Caller("test", ctx)).data["content"] + "\n"
            assert "## Turn 1" in text and name.startswith(row["started_at"][:10]) and name.endswith(".md")

        for title, workspace, name in (
            ("Mend the lock: a/b\n<v2>?", "/w/siftd", "2026-11-20 Mend the lock a b v2.md"),
            ("Café 東京", "/w/siftd", "2026-11-20 Café 東京.md"),
            ("../../etc/passwd", "/w/siftd", "2026-11-20 .. .. etc passwd.md"),
            ("", "/w/siftd", "2026-11-20 siftd.md"),
            ("", None, "2026-11-20 01X.md"),
            ("so " * 90, "/w/siftd", f"2026-11-20 {('so ' * 90)[:89].rstrip()}.md"),
        ):
            project = Path(workspace).name if workspace else None
            titles.update(id="01X", title=title, project=project, started_at="2026-11-20T10:05:00Z")
            assert saved(rows[0]["id"])[0] == name


def test_live_routes_answer_whoever_may_read_everything_and_nobody_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A log does not say whose it is, so a caller held to their own conversations learns nothing from it."""
    _StubBackend().install(monkeypatch)
    log = tmp_path / "logs" / "proj" / "test-session-1.jsonl"
    log.parent.mkdir(parents=True)
    log.write_bytes((Path(__file__).parent / "fixtures" / "claude_code_minimal.jsonl").read_bytes())
    desk = LiveDesk(LiveBoard(roots={"claude_code": [tmp_path / "logs"]}))
    (row,) = desk.sessions()["sessions"]
    at = f"/api/v1/live/{row['id']}"
    where = {"index_path": tmp_path / "index.db", "annotations_dir": tmp_path / "ann"}

    with TestClient(app=create_app(**where)) as client:  # The server was not told to read this machine's logs.
        assert client.get("/api/v1/live").json() == {"live": False}
        assert client.get(at).status_code == 404

    with TestClient(app=create_app(**where, live=desk)) as client:  # No auth: everybody who can ask may read.
        (told,) = client.get("/api/v1/live").json()["sessions"]
        assert (told["id"], told["project"]) == (row["id"], Path(row["workspace"]).name)
        assert client.get("/api/v1/live?minutes=0").status_code == 400
        opened = client.get(f"{at}?include_tool_content=true").json()["conversation"]
        assert (opened["id"], opened["project"]) == (row["id"], told["project"])
        call = next(b["tool_call_id"] for t in opened["turns"] for b in t["narrative"] if b["type"] == "tool_call")
        assert client.get(f"/api/v1/events/{call}").json()["kind"] == "tool_call"
        assert client.get("/api/v1/live/s_nosuchsession").status_code == 404

    auth_cfg = {
        "issuer": ISSUER,
        "audience": "siftd",
        "required_scopes": ["siftd:access"],
        "read_all_scopes": ["siftd:read-all"],
    }
    app = create_app(**where, live=desk, auth_config=auth_cfg)
    _pem, jwks = _rsa_keypair()
    app.middleware[-1]._jwks_cache, app.middleware[-1]._jwks_fetched_at = jwks, 10**12
    with TestClient(app=app) as client:
        paths = ("/api/v1/live", at, f"/api/v1/events/{call}")
        assert [client.get(p).status_code for p in paths] == [401, 401, 401]
        alice = {"Authorization": f"Bearer {_mint_jwt('alice', scopes='siftd:access')}"}
        assert client.get("/api/v1/live", headers=alice).json() == {"live": False}
        assert [client.get(p, headers=alice).status_code for p in paths[1:]] == [404, 404]
        carol = {"Authorization": f"Bearer {_mint_jwt('carol', scopes='siftd:access siftd:read-all')}"}
        assert len(client.get("/api/v1/live", headers=carol).json()["sessions"]) == 1
        assert [client.get(p, headers=carol).status_code for p in paths[1:]] == [200, 200]


def test_serve_static_token_and_config_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _StubBackend()
    stub.install(monkeypatch)
    monkeypatch.setenv("SIFTD_TEST_SECRET", "top-secret-token")

    # Invalid auth config fails loudly at boot
    with pytest.raises(ValueError, match="names no auth mode"):
        create_app(index_path=tmp_path / "index.db", auth_config={"required_scopes": ["a"]})
    with pytest.raises(ValueError, match="annotate_scopes is set without write_scopes"):
        create_app(
            index_path=tmp_path / "index.db", auth_config={"static_token": "x", "annotate_scopes": ["siftd:annotate"]}
        )

    app = create_app(
        index_path=tmp_path / "index.db",
        annotations_dir=tmp_path / "ann",
        auth_config={"static_token": "env:SIFTD_TEST_SECRET", "identity": "alice", "write_scopes": ["siftd:write"]},
    )
    with TestClient(app=app) as client:
        assert client.get("/api/v1/conversations").status_code == 401
        assert client.get("/api/v1/conversations", headers={"Authorization": "Bearer wrong"}).status_code == 401
        ok = client.get("/api/v1/conversations", headers={"Authorization": "Bearer top-secret-token"})
        assert ok.status_code == 200
        assert [c["id"] for c in ok.json()["conversations"]] == ["s_alice1"]
        tag_ok = client.post(
            "/api/v1/tag",
            json={"action": "apply", "entity_id": "s_alice1", "tags": ["pin"]},
            headers={"Authorization": "Bearer top-secret-token"},
        )
        assert tag_ok.status_code == 200


def test_serve_introspection_mode_and_scope_claims(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    stub = _StubBackend()
    stub.install(monkeypatch)

    responses: dict[str, dict[str, Any]] = {
        "tok-bob": {"active": True, "username": "bob", "groups": ["siftd:annotate"]},
        "tok-inactive": {"active": False},
        "tok-no-id": {"active": True, "groups": ["siftd:annotate"]},
    }

    class _FakeResp:
        status_code = 200

        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def json(self) -> dict[str, Any]:
            return self._payload

    class _FakeAsyncClient:
        async def __aenter__(self) -> _FakeAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kw: Any) -> _FakeResp:
            token = kw["data"]["token"]
            return _FakeResp(responses.get(token, {"active": False}))

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    app = create_app(
        index_path=tmp_path / "index.db",
        annotations_dir=tmp_path / "ann",
        auth_config={
            "introspection_url": "https://idp.example.test/introspect",
            "scope_claims": ["groups"],
            "write_scopes": ["siftd:write"],
            "annotate_scopes": ["siftd:annotate"],
        },
    )
    app.middleware[-1]._introspection_cache.clear()
    with TestClient(app=app) as client:
        assert client.get("/api/v1/conversations", headers={"Authorization": "Bearer tok-inactive"}).status_code == 401
        assert client.get("/api/v1/conversations", headers={"Authorization": "Bearer tok-no-id"}).status_code == 401

        h_bob = {"Authorization": "Bearer tok-bob"}
        assert [c["id"] for c in client.get("/api/v1/conversations", headers=h_bob).json()["conversations"]] == [
            "s_bob1"
        ]
        assert (
            client.post(
                "/api/v1/tag", json={"action": "apply", "entity_id": "s_bob1", "tags": ["ok"]}, headers=h_bob
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/tag", json={"action": "apply", "entity_id": "s_alice1", "tags": ["nope"]}, headers=h_bob
            ).status_code
            == 404
        )


def test_serve_embedder_wiring_search_modes_atlas_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve E2E: lazy per-app SearchEmbedder reuse under concurrency, semantic/hybrid/auto/fts, atlas, 400/503."""
    vault_dir, ann_dir, vec_dir, idx_path = (
        tmp_path / "vault",
        tmp_path / "annotations",
        tmp_path / "vectors",
        tmp_path / "index.db",
    )
    seed_topic_vault(vault_dir, tmp_path / "logs", prefix="sv", device="serve-dev")

    stub_builds: list[bool] = []
    build_delay = [0.0]

    def _stub_factory(settings: Any, allow_download: bool) -> ConceptStubEmbedder:
        if build_delay[0] > 0:
            time.sleep(build_delay[0])
        stub_builds.append(allow_download)
        return ConceptStubEmbedder(identity=f"stub:{settings.model or 'serve-v1'}")

    monkeypatch.setitem(EMBEDDER_BACKENDS, "stub", _stub_factory)
    monkeypatch.setitem(
        EMBEDDER_BACKENDS,
        "stub-fail",
        lambda settings, _dl: ConceptStubEmbedder(identity=f"stub:{settings.model or 'serve-v1'}", fail=True),
    )

    monkeypatch.delenv("SIFTD_DEVICE", raising=False)
    cfg_stub = tmp_path / "stub.toml"
    cfg_stub.write_text('[device]\nname = "cfg-host"\n\n[embed]\nbackend = "stub"\n', encoding="utf-8")
    embedder = resolve_embedder(cfg_stub, allow_download=True)
    assert embedder is not None and stub_builds == [True]
    stub_builds.clear()
    rb = idx_rebuild.rebuild_index(
        index_path=idx_path,
        vault_dir=vault_dir,
        annotations_dir=ann_dir,
        vectors_dir=vec_dir,
        embedder=embedder,
        build_atlas=True,
    )
    assert rb.sessions_indexed == 4 and rb.atlas_status == "ready"

    # 1. Configured app: lazy resolve once per app (even under concurrent requests), FTS never resolves, DI safe
    app_stub = create_app(index_path=idx_path, annotations_dir=ann_dir, vectors_dir=vec_dir, config_path=cfg_stub)
    assert stub_builds == []
    with TestClient(app=app_stub) as client:
        r_schema = client.get("/schema/openapi.json")
        assert r_schema.status_code == 200
        search_params = [p["name"] for p in r_schema.json()["paths"]["/api/v1/search"]["get"]["parameters"]]
        assert "search_embedder" not in search_params

        r_atlas = client.get("/api/v1/atlas")
        assert r_atlas.status_code == 200 and r_atlas.json()["status"] == "ready"
        first_sid = r_atlas.json()["points"]["ids"][0]
        r_tag = client.post("/api/v1/tag", json={"action": "apply", "entity_id": first_sid, "tags": ["wired"]})
        assert r_tag.status_code == 200 and (ann_dir / "cfg-host.jsonl").is_file()

        r_fts = client.get("/api/v1/search?q=containers+orchestration&mode=fts&search_embedder=ignored")
        assert r_fts.status_code == 200 and r_fts.json()["mode"] == "fts" and r_fts.json()["result_count"] == 0
        assert stub_builds == []

    # Concurrent semantic/hybrid/auto requests hit the worker thread pool and construct the backend ONCE
    build_delay[0] = 0.02

    async def _concurrent_searches() -> list[httpx.Response]:
        responses: list[httpx.Response] = []
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_stub), base_url="http://testserver") as ac:

            async def _fetch(mode: str) -> None:
                responses.append(await ac.get(f"/api/v1/search?q=containers+orchestration&mode={mode}"))

            async with anyio.create_task_group() as tg:
                for mode in ("auto", "semantic", "hybrid", "auto", "semantic", "hybrid"):
                    tg.start_soon(_fetch, mode)
        return responses

    conc_responses = anyio.run(_concurrent_searches)
    build_delay[0] = 0.0
    assert len(conc_responses) == 6
    for resp in conc_responses:
        assert resp.status_code == 200
        body = resp.json()
        assert body["mode"] == "hybrid" and body["result_count"] >= 1
        assert body["results"][0]["workspace"] == "/work/ops"
    assert stub_builds == [False]

    # A second app resolves independently (no module-level/process-wide cache)
    app_stub_2 = create_app(index_path=idx_path, annotations_dir=ann_dir, vectors_dir=vec_dir, config_path=cfg_stub)
    with TestClient(app=app_stub_2) as client2:
        assert client2.get("/api/v1/search?q=containers+orchestration&mode=semantic").status_code == 200
    assert stub_builds == [False, False]

    # 2. Error status mappings: config error -> 400, unbuilt model -> 400, runtime unavailable -> 503
    monkeypatch.setitem(sys.modules, "fastembed", None)
    for name, raw_toml, expected_status, expected_snippet in (
        ("fastembed", '[embed]\nbackend = "fastembed"\n', 400, "embed-local"),
        ("other-model", '[embed]\nbackend = "stub"\nmodel = "unbuilt-model"\n', 400, "siftd rebuild"),
        ("fail", '[embed]\nbackend = "stub-fail"\n', 503, "siftd rebuild"),
    ):
        cfg = tmp_path / f"{name}.toml"
        cfg.write_text(raw_toml, encoding="utf-8")
        app_case = create_app(index_path=idx_path, annotations_dir=ann_dir, vectors_dir=vec_dir, config_path=cfg)
        with TestClient(app=app_case) as client:
            r_auto = client.get("/api/v1/search?q=kubernetes&mode=auto")
            assert r_auto.status_code == 200 and r_auto.json()["mode"] == "fts" and r_auto.json()["result_count"] >= 1
            for err_mode in ("semantic", "hybrid"):
                r_err = client.get(f"/api/v1/search?q=kubernetes&mode={err_mode}")
                assert r_err.status_code == expected_status
                assert expected_snippet in r_err.json()["error"]
                assert str(tmp_path) not in r_err.text

    # 3. Direct EmbedderUnavailable exception handler returns 503 and scrubs paths
    monkeypatch.setattr(
        idx_query,
        "search_index",
        lambda *a, **kw: (_ for _ in ()).throw(EmbedderUnavailable(f"missing {tmp_path}/model.onnx")),
    )
    with TestClient(app=app_stub) as client:
        r_direct = client.get("/api/v1/search?q=kubernetes&mode=semantic")
        assert r_direct.status_code == 503
        assert r_direct.json()["error"] == "embedder unavailable"
        assert str(tmp_path) not in r_direct.text
