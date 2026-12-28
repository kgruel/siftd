"""Tests for ``siftd.serve`` routes, wire/error contracts, UI static hosting, and auth."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import functools
import hashlib
import io
import itertools
import json
import os
import re
import shlex
import shutil
import sys
import time
import tomllib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote

import anyio
import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

pytestmark = pytest.mark.serve

import jwt  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from faceplate import Caller  # noqa: E402
from ftsvec import EmbedderUnavailable  # noqa: E402
from harnesslog.decoders import HARNESSES, aider, claude_code, pi_roam  # noqa: E402
from jwt.algorithms import RSAAlgorithm  # noqa: E402
from litestar.testing import TestClient  # noqa: E402
from rawcask import Address, Reader, Vault, VaultError  # noqa: E402
from rawcask._zstd import compress as zstd_packed  # noqa: E402
from rawcask._zstd import decompress as zstd_unpacked  # noqa: E402
from verify.helpers import (  # noqa: E402
    ConceptStubEmbedder,
    RoamSession,
    asks_of_every_data_route,
    build_rich_v16_db,
    is_read,
    seed_topic_vault,
)

from siftd.annotations import (  # noqa: E402
    AnnotationEvent,
    append_annotation,
    append_annotations,
    read_annotations,
)
from siftd.capture import HostFacts, capture_source, erase_source  # noqa: E402
from siftd.capture.exchange import (  # noqa: E402
    ANNOTATIONS,
    ERASURES,
    PARCEL_LOG_BYTES,
    Diverged,
    ExchangeError,
    Held,
    Misplaced,
    Moved,
    Parcel,
    Store,
    Tail,
    pull,
    push,
    received_logs,
)
from siftd.capture.vault import Cut, cut_sources, naming, note_received  # noqa: E402
from siftd.capture.wire import MAX_PACKED, MAX_PARCEL, MAX_QUESTION, held_to_json  # noqa: E402
from siftd.cli import main  # noqa: E402
from siftd.ids import folder_ref, project_ref, session_id, session_ref, workspace_id  # noqa: E402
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
from siftd.index import update as idx_update  # noqa: E402
from siftd.index.columns import encode_columns  # noqa: E402
from siftd.paths import account_dirs, log_file  # noqa: E402
from siftd.peek.board import LiveBoard  # noqa: E402
from siftd.serve.app import create_app  # noqa: E402
from siftd.serve.origin import configured_hosts, refusal  # noqa: E402
from siftd.serve.refresh import Refresher, Replaced  # noqa: E402
from siftd.surface import journal  # noqa: E402
from siftd.surface.erase import CannotErase, erase_conversation  # noqa: E402
from siftd.surface.importing import import_old_database  # noqa: E402
from siftd.surface.live import LiveDesk  # noqa: E402
from siftd.surface.mcp_server import build_mcp_server  # noqa: E402
from siftd.surface.ops import CallContext, build_faces  # noqa: E402
from siftd.surface.remote import ASKED_AT_ONCE, HttpSide, Remote, RemoteError  # noqa: E402
from siftd.surface.render import sized  # noqa: E402
from siftd.surface.sync import pull_from  # noqa: E402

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
    """In-memory backend stub for exercising the archive's 13 Sieve routes + health + tag; its lists filter by owner."""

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
            "e_alice1": {"id": "e_alice1", "kind": "tool_call", "tool_call": {"tool_name": "Read"}},
            "e_bob1": {"id": "e_bob1", "kind": "tool_call", "tool_call": {"tool_name": "Bash"}},
        }
        self.workspaces: dict[str, dict[str, Any]] = {
            "w_alpha": {"id": "w_alpha", "path": "/code/alpha"},
            "w_beta": {"id": "w_beta", "path": "/code/beta"},
        }

    def _sessions_of(self, owner: str | None) -> list[dict[str, Any]]:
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
            rows = self._sessions_of(kw.get("owner"))
            if kw.get("fields") == frozenset({"id"}):
                return {"conversations": [{"id": r["id"]} for r in rows]}
            return {"conversations": rows[: kw.get("n", 50)]}

        def get_conversation_detail(index_path: Path, sid: str, **kw: Any) -> dict[str, Any] | None:
            self.calls.append(("detail", {"id": sid, **kw}))
            s = self.sessions.get(sid)
            if s is None:
                return None
            return {"conversation": {**s, "turns": []}}

        def get_related(index_path: Path, sid: str, **kw: Any) -> dict[str, Any] | None:
            self.calls.append(("related", {"id": sid, **kw}))
            s = self.sessions.get(sid)
            if s is None:
                return None
            return {"id": sid, "status": "no_index", "basis": "vectors", "related": []}

        def get_conversation_files(index_path: Path, sid: str, **kw: Any) -> dict[str, Any] | None:
            self.calls.append(("files", {"id": sid, **kw}))
            s = self.sessions.get(sid)
            if s is None:
                return None
            return {"id": sid, "files": [], "shared": [], "coverage": {"harness": "claude_code", "recorded": True}}

        def get_event_detail(index_path: Path, eid: str, **kw: Any) -> dict[str, Any] | None:
            self.calls.append(("event", {"event_id": eid, **kw}))
            return self.events.get(eid)

        def search_index(index_path: Path, q: str, **kw: Any) -> dict[str, Any]:
            self.calls.append(("search", {"q": q, **kw}))
            rows = self._sessions_of(kw.get("owner"))
            return {"q": q, "mode": "fts", "results": [{"conversation_id": r["id"], "score": 1.0} for r in rows]}

        def get_stats(index_path: Path, **kw: Any) -> dict[str, Any]:
            self.calls.append(("stats", kw))
            return {"counts": {"conversations": len(self.sessions)}}

        def get_stats_economy(index_path: Path, **kw: Any) -> dict[str, Any]:
            self.calls.append(("economy", kw))
            return {"conversations": len(self.sessions), "cost": {"total": 0.5}}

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
            rows = self.sessions.values()
            tags = sorted({t for r in rows for t in r["tags"]})
            return {"tags": [{"name": t, "conversation_count": 1} for t in tags]}

        def list_workspaces(index_path: Path, **kw: Any) -> dict[str, Any]:
            self.calls.append(("workspaces", kw))
            return {"workspaces": list(self.workspaces.values())}

        def get_workspace_detail(index_path: Path, wid: str, **kw: Any) -> dict[str, Any] | None:
            self.calls.append(("workspace_detail", {"id": wid, **kw}))
            return self.workspaces.get(wid)

        def apply_tag_mutation(**kw: Any) -> dict[str, Any]:
            self.calls.append(("tag", kw))
            action = kw["action"]
            if action in ("apply", "remove"):
                eid = kw["entity_id"]
                s = self.sessions.get(eid)
                if s is None:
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
        assert r.headers["referrer-policy"] == "same-origin"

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
        assert client.get("/" + "a" * 300).status_code == 404  # no disk has a name of that length

        # A build keeps its names, so each is asked for again: 304 while the file stands, the new file when it does not
        for path in ("/app.js", "/", "/c/s_alice1"):
            held = {"If-None-Match": client.get(path).headers["etag"]}
            assert (client.get(path, headers=held).status_code, client.get(path, headers=held).content) == (304, b"")
        held = {"If-None-Match": client.get("/app.js").headers["etag"]}
        was = (ui_dir / "app.js").stat()
        (ui_dir / "app.js").write_text("console.log('rebuilt');", encoding="utf-8")
        assert "rebuilt" in client.get("/app.js", headers=held).text
        # An upgrade's files may be as old and as long as the last version's: another server goes by what is in them
        (ui_dir / "app.js").write_text("console.log('up');", encoding="utf-8")
        os.utime(ui_dir / "app.js", ns=(was.st_atime_ns, was.st_mtime_ns))
        assert (ui_dir / "app.js").stat().st_size == was.st_size
        upgraded = create_app(index_path=tmp_path / "index.db", annotations_dir=tmp_path / "ann", ui_dir=ui_dir)
        with TestClient(app=upgraded) as after:
            assert "up" in after.get("/app.js", headers=held).text
        assert client.get("/no-such-route", headers={"Accept": "text/html", **held}).status_code == 404
        assert client.get("/?in=siftd&t=19").status_code == 200, "a page's address says what the page likes"
        for old, now in (("?view=search&id=01A&mode=trace", "/c/01A"), ("?id=//other.site", "/c/%2F%2Fother.site")):
            r = client.get(f"/{old}", follow_redirects=False)
            assert (r.status_code, r.headers["location"]) == (302, now), "a link into the page of 0.17"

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


def test_a_name_that_fits_several_answers_with_them(tmp_path: Path) -> None:
    """Two people hold one session: the id it has on their own machines fits both, wherever a route takes an id."""
    accounts, log = tmp_path / "accounts", tmp_path / "logs" / "both.jsonl"
    log.parent.mkdir()
    said = {"type": "user", "uuid": "u1", "timestamp": "2026-12-20T10:00:00Z", "message": {"content": "Mend it"}}
    log.write_text(json.dumps(said) + "\n")
    ref = session_ref("claude_code", "both")
    for name in ("ada", "bob"):
        vault, _tags = account_dirs(accounts, name)
        capture_source(Vault(vault, "laptop"), claude_code.HARNESS, log, force=True)
    idx = tmp_path / "index.db"
    idx_rebuild.rebuild_index(index_path=idx, accounts_dir=accounts, build_atlas=False)
    both = sorted(session_id(ref, account=name) for name in ("ada", "bob"))
    asked = session_id(ref)

    app = create_app(index_path=idx, annotations_dir=tmp_path / "tags", accounts_dir=accounts)
    with TestClient(app=app) as client:
        answers = [client.get(f"/api/v1/conversations/{asked}{part}") for part in ("", "/files", "/related")]
        answers.append(client.post("/api/v1/tag", json={"action": "apply", "entity_id": asked, "tags": ["pin"]}))
        for answer in answers:
            told = answer.json()
            assert (answer.status_code, told["kind"], told["matched_ids"]) == (400, "ambiguous_prefix", both)
            assert asked in told["error"] and told["total"] == 2
        assert client.get(f"/api/v1/conversations/{both[0]}").json()["conversation"]["id"] == both[0]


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
        assert client.get("/api/v1/conversations?n=1&n=2").json() == {"error": "one 'n' at a time"}
        asked = client.get("/api/v1/conversations?tag=a&tag=b&no_tag=c&all_tags=d")
        assert asked.status_code == 200 and stub.calls[-1][1]["tags"] == (("a", "b"), ("d",), ("c",))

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


def test_serve_oidc_scope_policy_and_scope_claims(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
        "read_scopes": ["siftd:read", "siftd:audit"],
    }
    app = create_app(index_path=tmp_path / "index.db", annotations_dir=tmp_path / "ann", auth_config=auth_cfg)

    # Inject our test JWKS into the app's auth middleware class
    _pem, jwks = _rsa_keypair()
    auth_mw = app.middleware[-1]
    auth_mw._jwks_cache = jwks
    auth_mw._jwks_fetched_at = 10**12  # far future so cache hits cleanly

    def bearer(sub: str, scopes: str = "siftd:access", **claims: Any) -> dict[str, str]:
        return {"Authorization": f"Bearer {_mint_jwt(sub, scopes=scopes, extra_claims=claims)}"}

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

        def listed(who: dict[str, str], query: str = "") -> list[str]:
            answer = client.get(f"/api/v1/conversations?{query}", headers=who)
            assert answer.status_code == 200, answer.text
            return [c["id"] for c in answer.json()["conversations"]]

        def tags(who: dict[str, str], **body: Any) -> httpx.Response:
            return client.post("/api/v1/tag", json={"action": "apply", "tags": ["x"], **body}, headers=who)

        # Any one of the listed scopes, in any claim that is read, lets a caller read everybody's; `owner` is a filter
        for reader in (bearer("alice", "siftd:access siftd:read"), bearer("alice", roles=["siftd:audit"])):
            assert listed(reader) == ["s_alice1", "s_bob1"]
            assert listed(reader, "owner=bob") == ["s_bob1"] and listed(reader, "owner=nobody") == []
            assert client.get("/api/v1/conversations/s_bob1", headers=reader).status_code == 200
        for path, call in (
            ("conversations?fields=id,touched&wrote=db.py", "conversations"),
            ("search?q=db&wrote=db.py&mode=fts&log=false", "search"),
        ):
            assert client.get(f"/api/v1/{path}&owner=bob", headers=reader).status_code == 200
            name, asked = stub.calls[-1]
            assert (name, asked["owner"], asked["wrote"], asked["file"]) == (call, "bob", "db.py", None)

        # A caller without one, or with something like one, reads nothing, not even their own, and is told so plainly
        stub.calls.clear()
        near = bearer("alice", "siftd:access siftd:read:x SIFTD:READ siftd:rea", groups=["siftd:read"])
        for who in (bearer("alice"), near, bearer("alice", "siftd:access siftd:write")):
            for path in ("conversations", "conversations?owner=alice", "conversations/s_alice1", "search?q=db"):
                refused = client.get(f"/api/v1/{path}", headers=who)
                assert refused.status_code == 403 and "you may not read" in refused.text, path
            # Whoever may push may tag, but nobody tags what they may not read
            assert "you may not read" in tags(who, entity_id="s_alice1").text
        assert stub.calls == []

        # Tagging is a permission of its own, checked before anything is looked up
        reader = bearer("alice", "siftd:access siftd:read")
        for target in ("s_alice1", "NOSUCH"):
            refused = tags(reader, entity_id=target)
            assert refused.status_code == 403 and "tagging" in refused.text
        assert stub.calls == []
        for grant in ("siftd:annotate", "siftd:write"):  # push permits tagging too
            tagger = bearer("carol", "siftd:access siftd:read", roles=[grant])
            assert tags(tagger, entity_id="s_alice1").status_code == 200
            assert (stub.calls[-1][0], stub.calls[-1][1]["actor"]) == ("tag", "carol")
            assert tags(tagger, entity_id="NOSUCH").status_code == 404


def _running(root: Path) -> LiveDesk:
    """A desk over one log that has just grown, whose clock stands."""
    log = root / "logs" / "proj" / "test-session-1.jsonl"
    log.parent.mkdir(parents=True)
    log.write_bytes((Path(__file__).parent / "fixtures" / "claude_code_minimal.jsonl").read_bytes())
    now = time.time()
    return LiveDesk(LiveBoard(HARNESSES, roots={"claude_code": [root / "logs"]}, clock=lambda: now))


def test_every_data_route_answers_whoever_may_read_alike_and_nobody_else(tmp_path: Path) -> None:
    """One pool: on every route the app serves, two callers who may read get the same bytes, whosever conversations
    they are; one who is signed in and may not read, or may only push, gets a 403 that says nothing of what is there;
    and one without a sign-in a 401. With ``"everyone"`` a sign-in is enough."""
    legacy, idx, ann = tmp_path / "legacy.db", tmp_path / "index.db", tmp_path / "ann"
    meta = build_rich_v16_db(legacy)
    idx_rebuild.rebuild_index(index_path=idx, annotations_dir=ann, legacy_db=legacy)
    desk = _running(tmp_path)
    sid = idx_query.resolve_session_id(idx, meta["bob_legacy_ids"][0])
    detail = idx_query.get_conversation_detail(idx, str(sid))
    assert detail is not None
    names = {
        "session": str(sid),
        "event": detail["conversation"]["turns"][0]["prompt_id"],
        "workspace": workspace_id(detail["conversation"]["workspace"]),
        "running": desk.sessions()["sessions"][0]["id"],
    }

    def served(**auth: Any) -> TestClient:
        cfg = {"issuer": ISSUER, "audience": "siftd", "write_scopes": ["siftd:write"], **auth}
        app = create_app(index_path=idx, annotations_dir=ann, live=desk, auth_config=cfg)
        app.middleware[-1]._jwks_cache, app.middleware[-1]._jwks_fetched_at = _rsa_keypair()[1], 10**12
        return TestClient(app=app)

    def who(sub: str, scopes: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {_mint_jwt(sub, scopes=scopes)}"}

    with served(read_scopes=["siftd:read"]) as client:
        asks = asks_of_every_data_route(client.app, **names)
        assert {"/api/v1/live", "/api/v1/tag", f"/api/v1/live/{names['running']}"} <= {a["url"] for a in asks}
        reads = [ask for ask in asks if is_read(ask)]
        nowhere = asks_of_every_data_route(client.app, **dict.fromkeys(names, "nosuch"))
        for ask in asks + nowhere:
            assert client.request(**ask).status_code == 401, ask
            told = [client.request(**ask, headers=who("bob", scopes)) for scopes in ("openid", "siftd:write")]
            assert [r.status_code for r in told] == [403, 403] and told[0].content == told[1].content, ask
            assert "you may not read" in told[0].json()["detail"], ask
        for ask in reads:
            alice, stranger = (client.request(**ask, headers=who(sub, "siftd:read")) for sub in ("alice", "stranger"))
            assert (alice.status_code, alice.content) == (200, stranger.content), ask
        for ask in asks:
            misspelt = client.request(**ask, params={"no_tags": "secret"}, headers=who("bob", "siftd:read siftd:write"))
            assert misspelt.status_code == 400 and "no parameter 'no_tags' here" in misspelt.json()["error"], ask
        for listed in ("/api/v1/conversations", "/api/v1/search?q=a"):
            assert client.get(listed, params={"owner": "alice"}, headers=who("bob", "siftd:read")).is_success
    with served(read_scopes="everyone") as client:
        for ask in reads:
            assert client.request(**ask).status_code == 401, ask
            assert client.request(**ask, headers=who("bob", "openid")).status_code == 200, ask


SIGN_INS = {
    "static": {"static_token": "x"},
    "oidc": {"issuer": ISSUER},
    "introspection": {"introspection_url": "https://idp.example.test/introspect"},
}


@pytest.mark.parametrize("mode", SIGN_INS)
def test_a_server_with_sign_in_starts_only_once_it_says_who_reads(tmp_path: Path, mode: str) -> None:
    """A config of 0.17, or one that names no reader, stops the start with a message that says what changed and what
    to write; each line it offers, written, starts the server."""

    def start(**said: Any) -> None:
        create_app(index_path=tmp_path / "index.db", annotations_dir=tmp_path, auth_config={**SIGN_INS[mode], **said})

    for said, named in (
        ({}, "does not say who may read"),
        ({"read_scopes": []}, "names nobody"),
        ({"read_scopes": ""}, "names nobody"),
        ({"read_scopes": True}, "names nobody"),
        ({"read_scopes": "siftd:read"}, "neither a list of scopes nor the word 'everyone'"),
        ({"read_scopes": "Everyone"}, "neither a list of scopes nor the word 'everyone'"),
        ({"read_all_scopes": []}, "read_all_scopes is no longer a setting"),
        ({"read_all_scopes": ["a:all", "b"]}, 'write read_scopes = ["a:all", "b"]'),
        ({"read_all_scopes": ["a:all"], "read_scopes": ["a:all"]}, "read_all_scopes is no longer a setting"),
    ):
        with pytest.raises(ValueError) as refused:
            start(**said)
        message = str(refused.value)
        assert named in message and "only their own" in message and "every conversation on this server" in message
        offered = re.findall(r'read_scopes = (?:\[".*?"\]|"\w+")', message)
        assert len({*offered}) == 2 and 'read_scopes = "everyone"' in offered, message
        for line in offered:
            start(**tomllib.loads(line))
    with pytest.raises(ValueError, match="read_scopes must be a list of scope names, one word each"):
        start(read_scopes=["siftd read"])


def test_columns_say_what_the_rows_say_and_are_confirmed_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``shape=columns``: the rows' facts, read once while the index stands, 304 to its name, and one answer for
    whoever may read."""
    legacy, idx, ann, accounts = (tmp_path / name for name in ("legacy.db", "index.db", "ann", "accounts"))
    build_rich_v16_db(legacy)
    accounts.mkdir()
    idx_rebuild.rebuild_index(index_path=idx, annotations_dir=ann, legacy_db=legacy, accounts_dir=accounts)
    reads: list[Any] = []
    real = idx_query.list_conversations
    monkeypatch.setattr(idx_query, "list_conversations", lambda *a, **kw: reads.append(kw["owner"]) or real(*a, **kw))
    app = create_app(
        index_path=idx,
        annotations_dir=ann,
        auth_config={"issuer": ISSUER, "audience": "siftd", "read_scopes": ["siftd:read"]},
    )
    app.middleware[-1]._jwks_cache, app.middleware[-1]._jwks_fetched_at = _rsa_keypair()[1], 10**12
    alice, bob, carol = (
        {"Authorization": f"Bearer {_mint_jwt(name, scopes=scopes)}"}
        for name, scopes in [("alice", "siftd:read"), ("bob", "siftd:read"), ("carol", "openid")]
    )
    rows_url = "/api/v1/conversations?n=0&visible=opening,harness,remote,lineage,timing,economy&omit=token_coverage"
    url = "/api/v1/conversations?shape=columns&n=0"
    urls = {None: url, "alice": f"{url}&owner=alice", "bob": f"{url}&owner=bob"}

    with TestClient(app=app) as client:
        first = {owner: client.get(at, headers=alice) for owner, at in urls.items()}
        for owner, answer in first.items():
            rows = client.get(rows_url + (f"&owner={owner}" if owner else ""), headers=alice).json()["conversations"]
            assert answer.json() == json.loads(json.dumps(encode_columns(rows))), owner
        assert first[None].json()["n"] == first["alice"].json()["n"] + first["bob"].json()["n"]
        tags = {owner: r.headers["etag"] for owner, r in first.items()}
        assert len(set(tags.values())) == 3

        # Kept: the same bytes without a read; and to its own name, nothing but the name; whoever asks.
        reads.clear()
        for owner, at in urls.items():
            again = client.get(at, headers=bob)
            assert (again.status_code, again.headers["etag"], again.content) == (200, tags[owner], first[owner].content)
            for held in (tags[owner], f'"other", W/{tags[owner]}'):
                same = client.get(at, headers={**bob, "If-None-Match": held})
                assert (same.status_code, same.content, same.headers["etag"]) == (304, b"", tags[owner])
                assert same.headers["cache-control"] == "private, no-cache"
                assert "Authorization" in same.headers["vary"]
            for other in tags.keys() - {owner}:
                crossed = client.get(at, headers={**bob, "If-None-Match": tags[other]})
                assert (crossed.status_code, crossed.content) == (200, first[owner].content)
        assert reads == []

        # The name of an answer lets nobody in.
        assert client.get(url, headers={**carol, "If-None-Match": tags[None]}).status_code == 403
        assert client.get(url, headers={"If-None-Match": tags[None]}).status_code == 401

        # The two encodings of one answer are two answers.
        plain = client.get(url, headers={**alice, "Accept-Encoding": "identity"})
        assert "content-encoding" not in plain.headers and first[None].headers["content-encoding"] == "gzip"
        assert plain.json() == first[None].json() and plain.headers["etag"] != tags[None]

        # What is written to the index is seen by the next ask.
        sid = client.get(rows_url, headers=alice).json()["conversations"][0]["id"]
        idx_tagmut.apply_tag_mutation(
            index_path=idx,
            annotations_dir=ann,
            accounts_dir=accounts,
            action="apply",
            entity_id=sid,
            tags=["fresh"],
            actor="alice",
            device="dev",
        )
        after = client.get(url, headers={**alice, "If-None-Match": tags[None]})
        assert after.status_code == 200 and "fresh" in str(after.json()["tags"]) and after.headers["etag"] != tags[None]

        for bad in ("shape=rowwise", "shape=columns&visible=opening", "shape=columns&fields=id"):
            assert client.get(f"/api/v1/conversations?{bad}", headers=alice).status_code == 400


@pytest.mark.parametrize("version", ["1", "99"], ids=["older", "newer"])
def test_an_index_of_another_version_is_unavailable_and_the_server_healthy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], version: str
) -> None:
    """The container stays up on it, and every other route says what to do: to make an older one anew, and to restart
    the server for one that a newer siftd made, which the log says once and the health check too."""
    idx = tmp_path / "index.db"
    idx_rebuild.rebuild_index(index_path=idx, vault_dir=tmp_path / "vault", annotations_dir=tmp_path / "ann")
    conn = open_index_rw(idx, ensure_schema=False)
    try:
        conn.execute("UPDATE index_meta SET value = ? WHERE key = 'schema_version'", (version,))
        conn.commit()
    finally:
        conn.close()
    with TestClient(app=create_app(index_path=idx, annotations_dir=tmp_path / "ann")) as client:
        health = client.get("/api/v1/health")
        newer = version == "99"
        assert (health.status_code, health.json()["migration_pending"]) == (200, not newer)
        assert health.json().get("restart", "").startswith("restart siftd serve") is newer
        refused = [
            client.get(f"/api/v1/{route}") for route in ("conversations", "conversations?shape=columns", "stats")
        ]
        refused.append(client.post("/api/v1/tag", json={"action": "apply", "entity_id": "s_1", "tags": ["pin"]}))
        for answer in refused:
            assert answer.status_code == 503 and ("run 'siftd ingest'" in answer.json()["error"]) is not newer
            assert ("restart siftd serve" in answer.json()["error"]) is newer
    assert capsys.readouterr().err.count("restart siftd serve") == newer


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
            assert "## Turn 0" in text and name.startswith(row["started_at"][:10]) and name.endswith(".md")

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


def test_live_routes_show_what_runs_where_the_server_reads_its_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """To whoever may read, as every other route. One who may not is refused, and never told that nothing is live."""
    _StubBackend().install(monkeypatch)
    desk = _running(tmp_path)
    (row,) = desk.sessions()["sessions"]
    at = f"/api/v1/live/{row['id']}"
    where = {"index_path": tmp_path / "index.db", "annotations_dir": tmp_path / "ann"}

    with TestClient(app=create_app(**where)) as client:  # The server was not told to read this machine's logs.
        assert client.get("/api/v1/live").json() == {"live": False}
        assert client.get(at).status_code == 404

    with TestClient(app=create_app(**where, live=desk)) as client:  # No auth: everybody who can ask may read.
        (told,) = client.get("/api/v1/live").json()["sessions"]
        assert (told["id"], told["project"], told["git_remote"]) == (row["id"], "workspace", None)
        # What is said of its folder holds as soon as it is said, before any index has the conversation.
        at_once = {"at": "2026-12-20T10:00:00Z", "by": "ada"}
        rule = AnnotationEvent.placing(folder_ref(str(Path(row["workspace"]).parent)), "kit", **at_once)
        tags = [AnnotationEvent(project_ref("kit"), tag, "present", **at_once) for tag in ("spring", "team")]
        ref = session_ref("claude_code", "test-session-1")
        own = [AnnotationEvent(ref, "team", "absent", **at_once), AnnotationEvent(ref, "mine", "present", **at_once)]
        append_annotations(tmp_path / "ann", "laptop", [rule, *tags, *own])
        (told,) = client.get("/api/v1/live").json()["sessions"]
        assert (told["id"], told["project"]) == (row["id"], "kit")
        assert client.get("/api/v1/live?minutes=0").status_code == 400
        opened = client.get(f"{at}?include_tool_content=true").json()["conversation"]
        assert (opened["id"], opened["project"], opened["project_by"]) == (row["id"], "kit", "place")
        assert opened["project_from"] == {"folder": str(Path(row["workspace"]).parent)}
        assert (opened["project_tags"], opened["tags"]) == (["spring"], ["mine", "spring"])
        call = next(b["tool_call_id"] for t in opened["turns"] for b in t["narrative"] if b["type"] == "tool_call")
        assert client.get(f"/api/v1/events/{call}").json()["kind"] == "tool_call"
        assert client.get("/api/v1/live/s_nosuchsession").status_code == 404

    auth_cfg = {"issuer": ISSUER, "audience": "siftd", "read_scopes": ["siftd:read"]}
    paths = ("/api/v1/live", at, f"/api/v1/events/{call}")
    for reads_logs, answers in ((desk, [200, 200, 200]), (None, [200, 404, 404])):
        app = create_app(**where, live=reads_logs, auth_config=auth_cfg)
        app.middleware[-1]._jwks_cache, app.middleware[-1]._jwks_fetched_at = _rsa_keypair()[1], 10**12
        with TestClient(app=app) as client:
            assert [client.get(p).status_code for p in paths] == [401, 401, 401]
            bob, alice = (
                {"Authorization": f"Bearer {_mint_jwt(sub, scopes=scopes)}"}
                for sub, scopes in (("bob", "openid"), ("alice", "siftd:read"))
            )
            refused = [client.get(p, headers=bob) for p in paths]
            assert [r.status_code for r in refused] == [403, 403, 403]
            assert not any(row["id"] in r.text or '"live"' in r.text for r in refused)
            assert [client.get(p, headers=alice).status_code for p in paths] == answers
            assert client.get("/api/v1/live", headers=alice).json()["live"] is (reads_logs is not None)


def test_serve_static_token_and_config_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _StubBackend()
    stub.install(monkeypatch)
    monkeypatch.setenv("SIFTD_TEST_SECRET", "top-secret-token")

    # Invalid auth config fails loudly at boot
    with pytest.raises(ValueError, match="names no auth mode"):
        create_app(index_path=tmp_path / "index.db", auth_config={"required_scopes": ["a"]})
    with pytest.raises(ValueError, match="annotate_scopes is set without write_scopes"):
        create_app(
            index_path=tmp_path / "index.db",
            auth_config={"static_token": "x", "read_scopes": "everyone", "annotate_scopes": ["siftd:annotate"]},
        )

    app = create_app(
        index_path=tmp_path / "index.db",
        annotations_dir=tmp_path / "ann",
        auth_config={
            "static_token": "env:SIFTD_TEST_SECRET",
            "identity": "alice",
            "read_scopes": ["siftd:read"],
            "write_scopes": ["siftd:write"],
        },
    )
    with TestClient(app=app) as client:
        assert client.get("/api/v1/conversations").status_code == 401
        assert client.get("/api/v1/conversations", headers={"Authorization": "Bearer wrong"}).status_code == 401
        ok = client.get("/api/v1/conversations", headers={"Authorization": "Bearer top-secret-token"})
        assert ok.status_code == 200, "a static token holds every scope the lists name"
        assert [c["id"] for c in ok.json()["conversations"]] == ["s_alice1", "s_bob1"]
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
        "tok-bob": {"active": True, "username": "bob", "groups": ["siftd:annotate", "siftd:read"]},
        "tok-eve": {"active": True, "username": "eve", "groups": ["siftd:annotate"], "scope": "siftd:read"},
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
            "read_scopes": ["siftd:read"],
            "write_scopes": ["siftd:write"],
            "annotate_scopes": ["siftd:annotate"],
        },
    )
    app.middleware[-1]._introspection_cache.clear()
    with TestClient(app=app) as client:
        assert client.get("/api/v1/conversations", headers={"Authorization": "Bearer tok-inactive"}).status_code == 401
        assert client.get("/api/v1/conversations", headers={"Authorization": "Bearer tok-no-id"}).status_code == 401

        h_bob = {"Authorization": "Bearer tok-bob"}
        rows = client.get("/api/v1/conversations", headers=h_bob).json()["conversations"]
        assert [c["id"] for c in rows] == ["s_alice1", "s_bob1"]
        body = {"action": "apply", "entity_id": "s_alice1", "tags": ["ok"]}
        assert client.post("/api/v1/tag", json=body, headers=h_bob).status_code == 200
        h_eve = {"Authorization": "Bearer tok-eve"}  # her read scope is in a claim that is not read
        assert client.get("/api/v1/conversations", headers=h_eve).status_code == 403
        assert client.post("/api/v1/tag", json=body, headers=h_eve).status_code == 403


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
        turned = client.get("/api/v1/atlas", params={"dial": 1}).json()
        assert all(len(stop["x"]) == len(turned["points"]["ids"]) for stop in turned.pop("dial")["stops"])
        assert r_atlas.json().items() >= turned.items()
        first_sid = r_atlas.json()["points"]["ids"][0]
        r_tag = client.post("/api/v1/tag", json={"action": "apply", "entity_id": first_sid, "tags": ["wired"]})
        assert r_tag.status_code == 200 and (ann_dir / "cfg-host.jsonl").is_file()

        r_fts = client.get("/api/v1/search?q=containers+orchestration&mode=fts")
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
        ran = "semantic" if resp.request.url.params["mode"] == "semantic" else "hybrid"
        assert body["mode"] == ran and body["result_count"] >= 1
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
        ("other-model", '[embed]\nbackend = "stub"\nmodel = "unbuilt-model"\n', 400, "siftd ingest --embed"),
        ("fail", '[embed]\nbackend = "stub-fail"\n', 503, "weights missing"),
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


# ---------------------------------------------------------------------------
# Push and pull
# ---------------------------------------------------------------------------


class _Pushes:
    """Stands where the refresher does, and counts what it is told."""

    def __init__(self) -> None:
        self.count = 0

    def pushed(self) -> None:
        self.count += 1

    async def updated(self) -> bool:
        return False

    @contextlib.asynccontextmanager
    async def running(self, _app: Any) -> AsyncIterator[None]:
        yield


def _machine(root: Path, device: str, *lines: str) -> Store:
    """A machine's own store, with one session captured that holds ``lines``."""
    store = Store(root / "vault", root / "tags", device)
    if lines:
        log = root / "logs" / "both.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        said = [
            {"type": "user", "uuid": f"u{n}", "timestamp": f"2026-12-20T10:00:0{n}Z", "message": {"content": line}}
            for n, line in enumerate(lines)
        ]
        log.write_text("".join(json.dumps(record) + "\n" for record in said))
        capture_source(Vault(store.vault, device), claude_code.HARNESS, log, force=True)
    return store


def _sync_server(root: Path, *, updates: bool = False, **auth: Any) -> tuple[Any, _Pushes]:
    pushes = _Updates(root) if updates else _Pushes()
    where = {"vault_dir": root / "vault", "annotations_dir": root / "tags", "accounts_dir": root / "accounts"}
    cfg = {"issuer": ISSUER, "read_scopes": ["siftd:read"], "write_scopes": ["siftd:write"], **auth} if auth else None
    app = create_app(
        index_path=root / "index.db", device="Hub", auth_config=cfg, refresher=cast(Refresher, pushes), **where
    )
    if cfg:
        app.middleware[-1]._jwks_cache, app.middleware[-1]._jwks_fetched_at = _rsa_keypair()[1], 10**12
    return app, pushes


def _as(client: TestClient, sub: str, scopes: str = "siftd:write") -> HttpSide:
    auth = {"token": _mint_jwt(sub, scopes=scopes)} if sub else {}
    remote = Remote("hub", str(client.base_url).rstrip("/"), "everything", auth, "[sync.remotes.hub.auth]")
    return HttpSide(remote, client=client)


def _read(store: Store) -> dict[str, list[bytes | None]]:
    vault = Reader(store.vault)
    return {str(at): [line.data for line in vault.lines(at)] for at in vault.sources() if "facts" not in at.source}


def test_each_person_pushes_to_and_pulls_from_their_own_store_only(tmp_path: Path) -> None:
    """Two people hold a session of one name, on machines of one name. What either does leaves the other's as it was."""
    app, pushes = _sync_server(tmp_path / "hub", audience="siftd")
    ada, bob = (_machine(tmp_path / who, "laptop", f"{who} asks", f"{who} adds") for who in ("ada", "bob"))
    tag = {"target": "session:claude_code/both", "tag": "mine", "state": "present", "by": "x"}
    append_annotation(ada.annotations, "laptop", **tag)
    with TestClient(app=app) as client:
        as_ada, as_bob = _as(client, "ada"), _as(client, "bob")
        as_ada.check()
        assert push(ada, as_ada).logs and push(bob, as_bob).logs
        told = pushes.count
        assert told and push(ada, as_ada) == push(bob, as_bob) == Moved() and pushes.count == told
        for who, side, store in (("ada", as_ada, ada), ("bob", as_bob, bob)):
            kept = Store(*account_dirs(tmp_path / "hub" / "accounts", who), "hub")
            assert _read(kept) == _read(store) and side.held("laptop") == kept.held("laptop") == store.held("laptop")
            again = _machine(tmp_path / f"{who}-new", "bench")
            assert pull(again, side).logs and _read(again) == _read(store)
            assert again.held("laptop") == store.held("laptop") and pull(again, side) == Moved()

        # A chunk is asked for by its name alone: another person's is as if there were none
        (theirs,) = {sha for sha, _ in _chunks(bob)} - {sha for sha, _ in _chunks(ada)}
        assert [sha for sha, _ in as_bob.chunks([theirs])] == [theirs]
        with pytest.raises(ExchangeError, match=theirs):
            list(as_ada.chunks([theirs]))

        # Erased by one, on the server and at the next pull on their machines; the other's stays
        line = Address("laptop", "claude_code/both", 1, 1)
        bench = _machine(tmp_path / "ada-new", "bench")
        erase_source(Vault(bench.vault, "bench"), line, reason="mine")
        assert push(bench, as_ada).logs == {("bench", "erasures.jsonl")}
        pull(ada, as_ada)
        for store in (ada, Store(*account_dirs(tmp_path / "hub" / "accounts", "ada"), "hub")):
            assert next(iter(_read(store).values()))[0] is None
        assert _read(Store(*account_dirs(tmp_path / "hub" / "accounts", "bob"), "hub")) == _read(bob)


def test_the_log_of_a_server_has_who_pushed_and_what_was_changed_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A push is many requests and one line, with the account as its folder is called and no mail address; and it is
    as large as the machine says too, chunks and all. A tag that is set there and an erasure are lines as the command
    line's are, and what somebody only reads is none."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    app, updates = _sync_server(tmp_path / "hub", audience="siftd", updates=True)
    who = "Ada@example.org"
    ada, other = _machine(tmp_path / "ada", "laptop", "zanzibar", "more"), tmp_path / "ada" / "other.jsonl"
    other.write_text(json.dumps({"type": "user", "uuid": "u", "message": {"content": "zanzibar"}}) + "\n")
    gone = capture_source(Vault(ada.vault, "laptop"), claude_code.HARNESS, other, force=True).address
    erase_source(Vault(ada.vault, "laptop"), gone, reason="zanzibar")
    user = {"Authorization": f"Bearer {_mint_jwt(who, scopes='siftd:read siftd:write')}"}
    own = session_id(session_ref("claude_code", "both"), account=who)

    with journal.kept(), TestClient(app=app) as client:
        pushed = push(ada, _as(client, who))
        assert pushed.sessions == 2 and push(ada, _as(client, who)) == Moved()
        with pytest.raises(ExchangeError, match="writes under the name"):
            _as(client, who).receive("hub", Parcel(()))
        anyio.run(updates.updated)
        change = {"action": "apply", "entity_id": own, "tags": ["zanzibar"]}
        assert client.post("/api/v1/tag", json=change, headers=user).status_code == 200
        assert client.get(f"/api/v1/conversations/{own}", headers=user).status_code == 200
        assert client.post(f"/api/v1/conversations/{own}/erase", json={}, headers=user).json()["erased"] == [own]
    told = log_file().read_text()
    runs = {run.what: run for run in map(journal.Ran.read, told.splitlines()) if run and run.ended == "ok"}
    assert set(runs) == {"receive from laptop of ^ada@", "tag", "erase"}
    assert runs["receive from laptop of ^ada@"].said == f"2 conversations, 1 erasure, {sized(pushed.size)}"
    assert (runs["tag"].said, runs["erase"].said) == ("1 tag changed", "1 conversation erased")
    (no,) = (run for run in map(journal.Ran.read, told.splitlines()) if run and run.ended == "failed")
    assert no.what == "receive from hub of ^ada@" and no.said.startswith("this server writes under the name 'hub'")
    assert len(told.splitlines()) == 4 and "zanzibar" not in told and "example" not in told


def test_logs_a_machine_has_more_of_are_asked_about_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("siftd.surface.remote.ASKED_AT_ONCE", 8)
    app, _pushes = _sync_server(tmp_path / "hub", audience="siftd")
    laptop, log = _machine(tmp_path / "laptop", "laptop"), tmp_path / "s.jsonl"

    def capture(names: Iterable[str], text: bytes) -> None:
        log.write_bytes(text)
        for name in names:
            Vault(laptop.vault, "laptop").capture(f"claude_code/{name}", log, force=True)

    capture((f"s{n:02}" for n in range(30)), b"one\n")
    with TestClient(app=app) as client:
        side, asked = _as(client, "ada"), list[str]()
        push(laptop, side)
        new = Store(tmp_path / "new" / "vault", tmp_path / "new" / "tags", "new")
        pull(new, side)
        capture((f"s{n:02}" for n in range(30)), b"one\ntwo\n")
        capture(("a", "z"), b"one\n")
        bench = _machine(tmp_path / "bench", "bench")
        shutil.copytree(new.vault, bench.vault)
        push(laptop, side)
        ask = client.stream
        monkeypatch.setattr(client, "stream", lambda how, url, **kw: (asked.append(url), ask(how, url, **kw))[1])
        capture((f"s{n:02}" for n in range(30)), b"one\ntwo\nthree\n")
        assert pull(laptop, side) == Moved() and sum(url.endswith("/lacking") for url in asked) == 4
        asked.clear()
        assert len(pull(bench, side).logs) == 32
        assert bench.held("laptop") == Store(*account_dirs(tmp_path / "hub" / "accounts", "ada"), "hub").held("laptop")
        assert sum(url.endswith("/lacking") for url in asked) <= 5


_OURS = ["localhost", "LocalHost.", "siftd.localhost", "127.0.0.1", "192.168.1.5", "[::1]", "[fe80::1]", "siftd.lan"]
_THEIRS = [
    "evil.example",
    "evillocalhost",
    "localhost.evil.example",
    "127.0.0.1.evil.example",
    "siftd.lan.evil.example",
    "lan",
    "1",
]
_THEIRS += ["", "[::1", "::1", "me@localhost", "evil.example/localhost", "localhost evil.example", "127.0.0.1:80:80"]


@given(
    at=st.sampled_from(_OURS + _THEIRS),
    page=st.none() | st.sampled_from(_OURS + _THEIRS),
    ports=st.tuples(st.sampled_from(["", ":80", ":8484"]), st.sampled_from(["", ":80", ":8484"])),
    method=st.sampled_from(["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"]),
    says_site=st.booleans(),
    into=st.sampled_from(["document", "empty", "image", "iframe"]),
)
def test_a_page_of_another_site_neither_reads_nor_changes_anything(
    at: str, page: str | None, ports: tuple[str, str], method: str, says_site: bool, into: str
) -> None:
    """``page`` is where a browser has a page open, and None a program; ``at`` is the name the request goes to, which
    whoever owns the name may have pointed at this server. The headers are as browsers send them, newer and older. A
    page is kept from reading another origin's answers by the browser itself, so a link to siftd opens; what the page
    would load ``into`` itself is refused where the browser says so."""
    here, there = (f"{name}{port}" for name, port in zip((at, page), ports, strict=True))
    own = page is not None and here.lower() == there.lower()
    headers = {"host": here}
    if page is not None:
        headers |= {"origin": f"http://{there}"} if method not in ("GET", "HEAD") else {}
        site = "same-origin" if own else "cross-site"
        headers |= {"sec-fetch-site": site, "sec-fetch-dest": into} if says_site else {}
    link = into == "document" or not says_site
    comes_in = refusal(method, headers, {"SIFTD.lan"}) is None
    assert comes_in is (at in _OURS and (page is None or own or (method in ("GET", "HEAD") and link)))
    assert at in _THEIRS or refusal(method, headers, None) == refusal(method, headers, {"siftd.lan"})


@given(name=st.from_regex(r"[A-Za-z0-9_.-]{0,40}[A-Za-z0-9_-]", fullmatch=True), port=st.sampled_from(["", ":8484"]))
def test_the_name_a_refusal_says_to_write_is_one_the_config_takes_and_is_enough(name: str, port: str) -> None:
    asked = {"host": f"{name}{port}"}
    if why := refusal("GET", asked, ()):
        assert (said := re.search(r'hosts = \["(.+?)"\]', why)) is not None
        assert refusal("GET", asked, configured_hosts([said[1]])) is None


@pytest.mark.parametrize("hosts", ["siftd.lan", True, [1], [""], ["http://siftd.lan"], ["siftd.lan:8484"], ["*.lan"]])
def test_hosts_that_no_request_could_match_are_refused(hosts: object) -> None:
    with pytest.raises(ValueError, match="hosts must be a list of the names"):
        configured_hosts(hosts)


def test_a_page_of_another_site_changes_nothing_on_a_server_without_sign_in(tmp_path: Path) -> None:
    """Whatever route changes something, also one of push and pull: an erasure needs only to arrive."""
    app, pushes = _sync_server(tmp_path / "hub")
    laptop = _machine(tmp_path / "laptop", "laptop", "asks", "adds")
    before = laptop.held("laptop")
    routes = {(how, route.path) for route in app.routes for how in getattr(route, "methods", ())}
    changing = {(how, path) for how, path in routes if how not in ("GET", "HEAD", "OPTIONS")}
    assert {("POST", "/api/v1/tag"), ("POST", "/api/v1/sync/devices/{name:str}")} < changing
    with TestClient(app=app) as client:
        push(laptop, _as(client, ""))
        hub, told = Store(tmp_path / "hub" / "vault", tmp_path / "hub" / "tags", "hub"), pushes.count
        for how, path in sorted(changing):
            for said in ({"Origin": "http://localhost:8862"}, {"Origin": "null"}, {"Sec-Fetch-Site": "same-site"}):
                sent = client.request(how, re.sub(r"\{.*?\}", "s_1", path), headers=said, content=b'{"agents":true}')
                assert sent.status_code == 403 and "another site" in sent.json()["detail"], (how, path, said)
        assert hub.held("laptop") == before and pushes.count == told

        # Over plain http only Origin tells siftd's own page from those, and a page that may send no referrer sends null
        assert client.get("/api/v1/health").headers["referrer-policy"] == "same-origin"
        own = {"Origin": str(client.base_url).rstrip("/")}
        assert client.post("/api/v1/tag", headers=own, content=b"{}").status_code == 400


def _chunks(store: Store) -> Iterator[tuple[str, bytes]]:
    for path in store.vault.glob("chunks/*/*.zst"):
        if b"asks" in zstd_unpacked(path.read_bytes()):
            yield path.name.removesuffix(".zst"), path.read_bytes()


def test_who_may_push_and_what_a_server_refuses(tmp_path: Path) -> None:
    app, pushes = _sync_server(tmp_path / "hub", audience="siftd")
    ada = _machine(tmp_path / "ada", "laptop", "one")
    with TestClient(app=app) as client:
        assert client.get("/api/v1/sync/status").json()["protocol_version"] > 1  # what stops a siftd 0.17
        for path in ("devices", "devices/laptop", "chunks/" + "0" * 64):
            assert client.get(f"/api/v1/sync/{path}").status_code == 401
        with pytest.raises(RemoteError, match="wants a sign-in"):
            push(ada, _as(client, "", ""))
        with pytest.raises(RemoteError, match="HTTP 403"):  # may read everybody's, and push nothing
            push(ada, _as(client, "ada", "siftd:read"))
        assert not (tmp_path / "hub" / "accounts").exists() and pushes.count == 0

        push(ada, _as(client, "ada"))
        assert pull(_machine(tmp_path / "new", "bench"), _as(client, "ada", "openid")).logs  # one's own, always

        # The server's log says who was signed in, so nobody else writes one of its name
        for name in ("hub", "HUB"):
            with pytest.raises(ExchangeError, match="writes under"):
                push(Store(ada.vault, ada.annotations, name.lower()), _as(client, "ada"))
            sent = client.post(
                f"/api/v1/sync/devices/{name}",
                json={"tails": []},
                headers={"Authorization": f"Bearer {_mint_jwt('ada', scopes='siftd:write')}"},
            )
            assert sent.status_code == 400 and "writes under the name" in sent.json()["error"]

        # A machine that started again under the name of an old one is told at the other end what it would be told here
        again = _machine(tmp_path / "again", "laptop", "something else")
        assert [type(left.why) for left in push(again, _as(client, "ada")).left_out] == [Diverged]
        with pytest.raises(Diverged):
            pull(again, _as(client, "ada"))
        with pytest.raises(ExchangeError, match="damaged"):
            _as(client, "ada").stage([("0" * 64, b"junk")])

        # Of the erasures it names the false one, and has the others
        eve = _machine(tmp_path / "eve", "eve")
        record = {"v": 1, "when": "2026-12-22T10:00:00Z", "reason": "", "lines": 1, "first_byte": 0}
        said = [
            json.dumps(record | {"erase": f"cap:{at}", "bytes": 5}).encode() + b"\n"
            for at in ("laptop/claude_code/both@1:1", "nobody/claude_code/s@1:1")
        ]
        Vault(eve.vault, "eve")
        (eve.vault / "devices" / "eve").mkdir(parents=True)
        (eve.vault / "devices" / "eve" / ERASURES).write_bytes(b"".join(said))
        for _ in range(2):
            (left,) = push(eve, _as(client, "ada")).left_out
            assert isinstance(left.why, Misplaced)
            assert str(left.why).endswith("gives other bytes for cap:laptop/claude_code/both@1:1 than are on hub")
            assert _as(client, "ada").held("eve")[ERASURES] == Held.of(said[1], ERASURES)


class _Counted(httpx.Client):
    """Notes how many bytes each request sends, by the last part of its path."""

    def __init__(self, client: TestClient) -> None:
        self._sends, self.sent = client, list[tuple[str, int]]()

    def stream(self, method: str, url: Any, **said: Any) -> contextlib.AbstractContextManager[httpx.Response]:
        built = httpx.Request(method, url, json=said.get("json"), content=said.get("content"))
        self.sent.append((str(url).rpartition("/")[2], len(built.read())))
        return self._sends.stream(method, url, **said)


def test_the_largest_that_a_machine_sends_is_taken_and_no_request_may_be_much_larger(tmp_path: Path) -> None:
    """A path is what makes a log grow most on its way: it may be long, and all of quotes. The machine moved its log
    from one such place to another, 1,500 times."""
    app, _pushes = _sync_server(tmp_path / "hub")
    laptop, hub = _machine(tmp_path / "laptop", "laptop", "one"), Store(tmp_path / "hub/vault", tmp_path / "hub/t", "h")
    (log,) = (laptop.vault / "devices" / "laptop" / "sources").rglob("both.jsonl")
    record = json.loads(log.read_bytes())
    moved = ({**record, "reason": "unchanged", "chunks": [], "path": f"/{n}/" + '"' * 4000} for n in range(1500))
    with log.open("ab") as fh:
        fh.writelines(json.dumps(again, separators=(",", ":")).encode() + b"\n" for again in moved)
    asked = {f"sources/claude_code/{n:03}{'%2F' * 1300}.jsonl": Held(10**9, "0" * 64) for n in range(ASKED_AT_ONCE)}
    with TestClient(app=app) as client:
        counted = _Counted(client)
        side = HttpSide(_as(client, "")._remote, client=counted)
        push(laptop, side)
        assert hub.held("laptop") == laptop.held("laptop")
        parcels = [size for path, size in counted.sent if path == "laptop"]
        assert len(parcels) > 3 and max(parcels) > 2 * PARCEL_LOG_BYTES * 0.9
        assert client.post("/api/v1/sync/devices/laptop/lacking", json=held_to_json(asked)).json() == {"tails": []}
        no_name = Tail(name := next(iter(asked)), Held.of(b"", name), json.dumps(record).encode() + b"\n")
        with pytest.raises(ExchangeError, match="is not a manifest"):  # no disk could hold it
            hub.receive("laptop", Parcel((no_name,)))
        for path, method, most in (
            ("sync/devices/laptop", "POST", MAX_PARCEL),
            ("sync/devices/laptop/lacking", "POST", MAX_QUESTION),
            ("sync/chunks/" + "0" * 64, "PUT", MAX_PACKED),
            ("tag", "POST", 1 << 16),
        ):
            for size, taken in ((most, True), (most + 1, False)):
                head = {"content-length": str(size)}
                told = client.request(method, f"/api/v1/{path}", content=iter([b"x"]), headers=head)
                assert (told.status_code == 413) is not taken, (path, size, told.text)
            assert most < 40 * PARCEL_LOG_BYTES or path.startswith("sync/chunks")


def test_two_machines_of_one_person_that_push_at_once_are_each_noted_with_their_own_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chunks of one have come and its log has not, when the other begins and is done."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    app, _pushes = _sync_server(tmp_path / "hub", audience="siftd")
    laptop = _machine(tmp_path / "laptop", "laptop", os.urandom(29_000).hex())
    desktop = _machine(tmp_path / "desktop", "desktop", os.urandom(6_000).hex())
    pushed: dict[str, Moved] = {}
    with journal.kept(), TestClient(app=app) as client:
        side, stage = _as(client, "ada"), HttpSide.stage

        def then_the_other(chunks: Iterable[tuple[str, bytes]]) -> None:
            stage(side, chunks)
            pushed["desktop"] = push(desktop, _as(client, "ada"))

        monkeypatch.setattr(side, "stage", then_the_other)
        pushed["laptop"] = push(laptop, side)
    runs = {run.what: run.said for run in map(journal.Ran.read, log_file().read_text().splitlines()) if run}
    assert runs == {f"receive from {name} of ada": f"1 conversation, {sized(it.size)}" for name, it in pushed.items()}


def test_a_push_and_a_pull_say_how_much_has_gone_over(tmp_path: Path) -> None:
    """While it does, for whoever looks on. The logs beside the chunks are too small to count."""
    app, _pushes = _sync_server(tmp_path / "hub")
    laptop = _machine(tmp_path / "laptop", "laptop", *(os.urandom(1 << 20).hex() for _ in range(3)))
    said: list[tuple[str, int, int]] = []
    with TestClient(app=app) as client:
        for store, exchange, what in (
            (laptop, push, "sending to hub, in MiB"),
            (_machine(tmp_path / "bench", "bench"), pull, "receiving from hub, in MiB"),
        ):
            side = HttpSide(_as(client, "")._remote, client=client, step=lambda *step: said.append(step))
            side.check()
            size = exchange(store, side).size
            assert said[0] == ("asking hub what it has", 0, 0) and {step[0] for step in said[1:]} == {what}
            counts = [done for _, done, _ in said[1:]]
            assert counts == sorted(counts) and size >> 20 == counts[-1] >= 3
            said.clear()


def test_a_chunk_that_is_left_half_sent_is_given_up_and_a_slow_one_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each takes room that the others of its account need, for as long as it is on its way."""
    monkeypatch.setattr("siftd.serve.sync_routes.SENT_WITHIN", 0.5)
    monkeypatch.setattr("siftd.serve.sync_routes.AT_LEAST", 1000)
    app, _pushes = _sync_server(tmp_path / "hub")
    text = os.urandom(6000)
    sha256, packed = hashlib.sha256(text).hexdigest(), zstd_packed(text)

    async def answer_to(sent: int) -> int:
        """The status, for one that sends so many pieces, one every tenth of a second, and then no more."""
        pieces, status = itertools.batched(packed, 400), list[int]()

        async def receive() -> dict[str, Any]:
            nonlocal sent
            await asyncio.sleep(0.1 if sent else 3600)
            sent -= 1
            piece = bytes(next(pieces, ()))
            return {"type": "http.request", "body": piece, "more_body": bool(piece)}

        async def send(message: Any) -> None:
            status.extend([message["status"]] if message["type"] == "http.response.start" else [])

        path = f"/api/v1/sync/chunks/{sha256}"
        scope: Any = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT", "path": path}
        scope |= {"raw_path": path.encode(), "root_path": "", "scheme": "http", "query_string": b""}
        scope |= {"headers": [(b"host", b"127.0.0.1")], "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80)}
        async with asyncio.timeout(60):
            await app(scope, receive, send)
        return status[0]

    waiting = tmp_path / "hub" / "vault-incoming"
    assert asyncio.run(answer_to(3)) == 400 and not list(waiting.iterdir())
    assert asyncio.run(answer_to(1000)) == 204 and [path.stem for path in waiting.iterdir()] == [sha256]


def test_a_log_longer_than_a_parcel_is_brought_back_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("siftd.capture.exchange.PARCEL_LOG_BYTES", 1000)
    app, _pushes = _sync_server(tmp_path / "hub")
    laptop, log = _machine(tmp_path / "laptop", "laptop"), tmp_path / "s.jsonl"

    def write(lines: int) -> None:
        for n in range(1, lines + 1):
            log.write_bytes(b"".join(b"line %d\n" % i for i in range(n)))
            for name in ("a", "b"):
                Vault(laptop.vault, "laptop").capture(f"claude_code/{name}", log, force=True)

    write(5)
    with TestClient(app=app) as client:
        side, bench = _as(client, ""), _machine(tmp_path / "bench", "bench")
        push(laptop, side)
        pull(bench, side)
        assert bench.held("laptop") == laptop.held("laptop")
        write(12)
        push(laptop, side)
        for store in (bench, _machine(tmp_path / "new", "new")):
            assert pull(store, side).logs and pull(store, side) == Moved()
            assert store.held("laptop") == laptop.held("laptop") and _read(store) == _read(laptop)


@pytest.mark.parametrize("how", ["gone", "cut", "another text"])
def test_what_a_store_has_lost_of_a_log_comes_back_from_where_it_is_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """To a server with the next push of the machine it is from, and to a machine with the next pull: also of a log that
    takes several parcels, and of one that something was erased from. That a part is there and damaged, the index
    knows, once it was made of that."""
    monkeypatch.setattr("siftd.capture.exchange.PARCEL_LOG_BYTES", 400)
    app, _pushes = _sync_server(tmp_path / "hub")
    hub, index = Store(tmp_path / "hub/vault", tmp_path / "hub/tags", "hub"), tmp_path / "laptop.db"
    laptop = Store(
        tmp_path / "vault", tmp_path / "tags", "laptop", functools.partial(idx_query.damaged_logs, index, None)
    )
    vault, log = Vault(laptop.vault, "laptop"), tmp_path / "s.jsonl"
    for name in ("a", "b"):
        for n in range(6):
            said = {"type": "user", "uuid": f"{name}{n}", "message": {"content": f"{name} says {n}"}}
            with log.open("ab" if n else "wb") as file:
                file.write(json.dumps(said | {"timestamp": f"2026-12-20T10:00:0{n}Z"}).encode() + b"\n")
            vault.capture(f"claude_code/{name}", log, target=50, force=True)
    vault.erase(Address("laptop", "claude_code/b", 1, 2), reason="test")
    whole = _read(laptop)
    with TestClient(app=app) as client:
        side = _as(client, "")
        push(laptop, side)
        for store, at, again in (
            (hub, tmp_path / "hub/index.db", lambda: push(laptop, side)),
            (laptop, index, lambda: pull(laptop, side)),
        ):
            idx_rebuild.rebuild_index(
                index_path=at, vault_dir=store.vault, annotations_dir=store.annotations, build_atlas=False
            )
            chunks = {path: zstd_unpacked(path.read_bytes()) for path in store.vault.glob("chunks/*/*.zst")}
            for text in (b"a says 1", b"a says 4", *([b"b says 4"] if how != "gone" else [])):
                (chunk,) = [path for path, unpacked in chunks.items() if text in unpacked]
                if how == "gone":
                    chunk.unlink()
                else:
                    chunk.write_bytes(chunk.read_bytes()[:-9] if how == "cut" else zstd_packed(b"something else\n"))
            if how != "gone":
                idx_rebuild.rebuild_index(
                    index_path=at, vault_dir=store.vault, annotations_dir=store.annotations, build_atlas=False
                )
                assert {source for _, source in idx_query.damaged_logs(at, None)} == {"claude_code/a", "claude_code/b"}
            with pytest.raises(VaultError):
                _read(store)
            if store is hub:  # who does not have them hears that they are not to be had
                out = pull(_machine(tmp_path / "bench", "bench"), side).left_out
                assert {left.log for left in out} >= {"sources/claude_code/a.jsonl"}
                shutil.rmtree(tmp_path / "bench")
            assert again().left_out == () and _read(store) == whole
            idx_update.update_index(
                index_path=at, vault_dir=store.vault, annotations_dir=store.annotations, build_atlas=False
            )
            assert not idx_query.damaged_logs(at, None) and again() == Moved()


def test_the_largest_that_a_server_answers_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A log of tags that fills many parcels, and a chunk that is larger than nearly all are."""
    monkeypatch.setattr("siftd.surface.remote.TARGET", 1 << 18)
    app, _pushes = _sync_server(tmp_path / "hub")
    hub, bench = Store(tmp_path / "hub/vault", tmp_path / "hub/tags", "hub"), _machine(tmp_path / "bench", "bench")
    log = tmp_path / "s.jsonl"
    log.write_bytes(b"".join(os.urandom(size).hex().encode() + b"\n" for size in (10, 1 << 19, 10, 1 << 19)))
    Vault(hub.vault, "hub").capture("claude_code/large", log, target=1 << 18, force=True)
    for n in range(45):  # each quote takes two bytes in the log, and four on its way
        tag = f"{n}{'"' * 100_000}"
        append_annotation(hub.annotations, "hub", target="session:claude_code/large", tag=tag, state="present", by="x")
    with TestClient(app=app) as client:
        asked = held_to_json({ANNOTATIONS: Held.of(b"")})
        answered = len(client.post("/api/v1/sync/devices/hub/lacking", json=asked).content)
        assert 2 * PARCEL_LOG_BYTES * 0.9 < answered <= MAX_PARCEL
        pull(bench, _as(client, ""))
    assert _read(bench) == _read(hub) and bench.held("hub") == hub.held("hub")


@pytest.mark.parametrize("sign_in", [True, False])
def test_a_route_is_reached_by_one_spelling_of_its_path(tmp_path: Path, sign_in: bool) -> None:
    """Whatever stands in front of a server and lets people through by the path sees the path that siftd goes by."""
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "shell.html").write_text("<!doctype html>")
    app = create_app(index_path=tmp_path / "index.db", ui_dir=ui)
    if sign_in:
        app, _pushes = _sync_server(tmp_path / "hub", audience="siftd")
    routes = {(how, route.path) for route in app.routes for how in getattr(route, "methods", ()) if how != "OPTIONS"}
    assert {("GET", "/api/v1/sync/devices"), ("GET", "/static/{file_path:path}")} < routes
    with TestClient(app=app) as client:
        base = str(client.base_url).rstrip("/")
        for how, path in sorted(routes):
            path = re.sub(r"\{.*?\}", "x-1", path)
            slashes = [i for i, char in enumerate(path) if char == "/"]
            others = [f"{path[: i + 1]}{more}{path[i + 1 :]}" for i in slashes for more in ("/", "%2F", "%2f")]
            others += [path + "//", *(f"{path[:i]}%2F{path[i + 1 :]}" for i in slashes[1:])]
            others += [f"{path[:i]}%{ord(path[i]):02x}{path[i + 1 :]}" for i in range(1, len(path)) if path[i] != "/"]
            if path in ("/", "/x-1"):  # a page of the UI, which its router finds with a slash at the end too
                assert "spelled" not in client.request(how, base + path.rstrip("/") + "/").text
            else:
                others.append(path + "/")
            for other in others:
                told = client.request(how, base + other)
                assert told.status_code == 404 and (how == "HEAD" or "spelled" in told.text), (how, other)
            assert "spelled" not in client.request(how, base + path).text
        nowhere = client.get("/api/v1/nowhere")
        assert (nowhere.status_code, nowhere.json()) == (404, {"error": "there is no such address"})


def test_a_server_without_sign_in_takes_a_push_into_its_own_store(tmp_path: Path) -> None:
    app, pushes = _sync_server(tmp_path / "hub")
    ada = _machine(tmp_path / "ada", "laptop", "one")
    with TestClient(app=app) as client:
        push(ada, _as(client, ""))
        assert pushes.count == 1 and not (tmp_path / "hub" / "accounts").exists()
        assert _read(Store(tmp_path / "hub" / "vault", tmp_path / "hub" / "tags", "hub")) == _read(ada)


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ((200, {"protocol_version": 1, "capabilities": []}), "runs siftd 0.17 or older: upgrade it first"),
        ((200, {"protocol_version": 99}), "runs a newer siftd"),
        ((404, {"error": "not found"}), "no siftd server answers"),
        ((200, "<html>"), "no siftd server answers"),
    ],
)
def test_a_machine_asks_what_answers_before_it_sends_anything(answer: tuple[int, Any], said: str) -> None:
    asked = []

    def server(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(answer[0], json=answer[1])

    client = httpx.Client(transport=httpx.MockTransport(server))
    remote = Remote("hub", "https://hub.example", "everything", {}, "[auth]")
    with pytest.raises(RemoteError, match=said):
        HttpSide(remote, client=client).check()
    assert asked == ["/api/v1/sync/status"]


def _siftd_of(root: Path, machine: str, *argv: str) -> tuple[int, str, str]:
    """Run siftd as one of several machines, each with a folder in ``root`` that ends with its name."""
    out, err, at = io.StringIO(), io.StringIO(), root / machine
    named = {"index": "index.db", "vault": "vault", "annotations": "tags", "accounts": "accounts"}
    named |= {"vectors": "vectors", "legacy-db": "siftd.db"}
    paths = [f"--{flag}={at / name}" for flag, name in named.items()]
    config = root / "config.toml"
    args = [*paths, *([f"--config={config}"] if config.exists() else []), f"--device={at.name}", *argv]
    return main(args, stdout=out, stderr=err), out.getvalue(), err.getvalue()


def _ok(siftd: Callable[..., tuple[int, str, str]], *argv: str) -> tuple[str, str]:
    rc, out, err = siftd(*argv)
    assert rc == 0, err
    return out, err


def _capture_one(
    root: Path,
    sid: str,
    folder: str,
    text: str,
    *,
    git: bool,
    reply: str = "",
    on: str = "laptop",
    names: Sequence[str] = (),
) -> dict[str, Any]:
    """Have the laptop, or the machine ``on``, capture a conversation that ran in ``folder``, by each of the ``names``
    that it had, and say what is asked in its log. Only with ``git`` does anything say that this is a repository."""
    log = root / "logs" / f"{sid}.jsonl"
    log.parent.mkdir(exist_ok=True)
    said = {"type": "user", "uuid": "u1", "cwd": folder, "timestamp": "2026-12-20T10:00:00Z"}
    said |= {"message": {"content": text}, **({"gitBranch": "main"} if git else {})}
    replied = {
        "type": "assistant",
        "uuid": "a1",
        "parentUuid": "u1",
        "cwd": folder,
        "timestamp": "2026-12-20T10:00:05Z",
    }
    replied |= {"message": {"id": "m1", "model": "claude-opus-5", "content": [{"type": "text", "text": reply}]}}
    log.write_text("".join(json.dumps(line) + "\n" for line in (said, *([replied] if reply else []))))
    for name in names or (on,):
        assert _siftd_of(root, on, f"--device={name}", "capture", "--path", str(log), "--force")[0] == 0
    return said


def test_two_that_ran_in_one_folder_go_each_with_its_own_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person says of one of two in a folder that it is another project's, and an agent says it over MCP of a third.
    Each is listed, counted and filtered by its own, at once, in an index that follows and in one made anew; and a
    server for one of the projects gets its own. One whose project is a guess is listed with it, and goes to nobody."""
    app, _pushes = _sync_server(tmp_path / "hub", audience="siftd")
    siftd, ids = functools.partial(_siftd_of, tmp_path), {}

    def capture(sid: str, folder: str, *, git: bool = True) -> None:
        ids[session_id(session_ref("claude_code", sid))] = sid
        _capture_one(tmp_path, sid, folder, f"WORDS-OF-{sid}", git=git)

    def in_project(*argv: str) -> dict[str, str | None]:
        rows = json.loads(siftd("laptop", "query", "-n", "0", "--set-aside", "--json", *argv)[1])["conversations"]
        return {ids[row["id"]]: row["project"] for row in rows}

    capture("one", "/code/api")
    capture("two", "/code/api")
    capture("maybe", "/gone/api", git=False)
    capture("four", "/code/notes")
    ingest = "ingest", "--skip-capture", "--no-atlas"
    assert siftd("laptop", *ingest)[0] == 0 and in_project()["four"] == "notes"
    named, at = {sid: one for one, sid in ids.items()}, tmp_path / "laptop"
    assert siftd("laptop", "project", "diary", named["two"])[0] == 0
    mcp = build_mcp_server(
        index_path=at / "index.db", vault_dir=at / "vault", annotations_dir=at / "tags", device="laptop"
    )
    anyio.run(mcp.call_tool, "say_project", {"id": named["four"], "project": "api"})
    expected: dict[str, str | None] = {"one": "api", "two": "diary", "maybe": "api", "four": "api"}
    for step in ((), ingest, ("rebuild", "--no-atlas")):
        if step == ingest:  # it follows for what is new, by the same rule
            capture("three", "/code/api")
            expected["three"] = "api"
        assert not step or siftd("laptop", *step)[0] == 0
        assert in_project() == expected, step
        for project in ("api", "diary"):
            assert in_project("-p", project) == {sid: at for sid, at in expected.items() if at == project}, step
            found = json.loads(siftd("laptop", "project", project, "--json")[1])["projects"]
            assert [one["conversations"] for one in found] == [list(expected.values()).count(project)], step

    with TestClient(app=app) as client:
        monkeypatch.setattr(
            "siftd.cli.db.HttpSide", lambda remote, **told: HttpSide(remote, **told, client=_Kept(client))
        )
        for project, sent, guessed in (("diary", {"two"}, 0), ("api", {"one", "three", "four"}, 1)):
            token = _mint_jwt(f"for-{project}", scopes="siftd:write")
            remote = f'[sync.remotes.hub]\npath = "{client.base_url}"\npush = ["{project}"]\n'
            (tmp_path / "config.toml").write_text(f'{remote}[auth]\ntoken = "{token}"\n')
            told = json.loads(siftd("laptop", "db", "push", "hub", "--json")[1])
            assert (told["sessions"], len(told["held_back"]["guessed"])) == (len(sent), guessed)
            there = Reader(account_dirs(tmp_path / "hub" / "accounts", f"for-{project}")[0])
            text = b"".join(
                line.data or b"" for at in there.sources() if "facts" not in at.source for line in there.lines(at)
            )
            assert {sid for sid in expected if f"WORDS-OF-{sid}".encode() in text} == sent


def test_wherever_a_conversation_is_named_so_is_the_server_that_alone_vouches_for_it(tmp_path: Path) -> None:
    """Its owner may never have said a word of it. A list, a hit, a turn: who reads one of them may see no other, over
    the shell, the API or MCP."""
    named = {name: session_id(session_ref("claude_code", name)) for name in ("own", "theirs")}
    for name in named:
        _capture_one(tmp_path, name, "/code/api", f"the launch, as {name} has it", git=True, reply="on the 9th")
    note_received(tmp_path / "laptop" / "vault", "laptop", {("laptop", "claude_code/theirs"): "work"})
    siftd = functools.partial(_siftd_of, tmp_path, "laptop")
    assert siftd("ingest", "--skip-capture", "--no-atlas")[0] == 0
    came = {"server": "work", "device": "laptop"}

    def about(answer: Any) -> Iterator[tuple[str, Any]]:
        """Each thing in ``answer`` that is a conversation or is of one, and where it says that came from."""
        for part in answer if isinstance(answer, list) else answer.values() if isinstance(answer, dict) else ():
            yield from about(part)
        if isinstance(answer, dict) and (sid := answer.get("conversation_id", answer.get("id"))) in named.values():
            name = next(name for name, known in named.items() if known == sid)
            yield name, answer.get("came_from") or answer.get("conversation", {}).get("came_from")

    at = {"index_path": tmp_path / "laptop" / "index.db", "annotations_dir": tmp_path / "laptop" / "tags"}
    mcp = build_mcp_server(**at, vault_dir=tmp_path / "laptop" / "vault")

    def over_mcp(tool: str, **given: Any) -> Any:
        return cast(Any, anyio.run(mcp.call_tool, tool, given)).structuredContent

    answers: dict[str, Any] = {}
    with TestClient(app=create_app(**at)) as client:
        for asked in ("conversations", "search?q=launch", "search?q=launch&view=chunks"):
            answers[f"GET {asked}"] = client.get(f"/api/v1/{asked}").json()
        turns = {name: client.get(f"/api/v1/conversations/{sid}").json() for name, sid in named.items()}
        answers["GET conversations/ID"] = list(turns.values())
        said = [turn["conversation"]["turns"][0]["prompt_id"] for turn in turns.values()]
        answers["GET events/ID"] = [client.get(f"/api/v1/events/{one}").json() for one in said]
    for argv in (("query",), ("search", "launch"), ("search", "launch", "--view", "chunks"), ("export",)):
        answers[" ".join(argv)] = json.loads(siftd(*argv, "--json")[1])
    answers["show"] = [json.loads(siftd("show", sid, "--json")[1]) for sid in named.values()]
    answers["MCP list_conversations"] = over_mcp("list_conversations")
    answers["MCP search"] = over_mcp("search", q="launch")
    answers["MCP show"] = [over_mcp("show", id=sid) for sid in named.values()]
    for asked, answer in answers.items():
        found = list(about(answer))
        assert ("own", None) in found and ("theirs", came) in found, asked
        assert all(one in (("own", None), ("theirs", came)) for one in found), asked

    for argv in (("query",), ("query", "--md"), ("search", "launch"), ("search", "launch", "--md")):
        lines = [line for line in siftd(*argv)[1].splitlines() if "Read on" not in line]
        by_name = {name: line for line in lines for name in named if named[name][:12] in line}
        assert "from work" in by_name["theirs"] and "from work" not in by_name["own"], argv


def test_db_push_sends_what_config_says_and_db_pull_brings_it_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commands: a server meant to hold one project gets that, and nothing says there is another. What is only
    guessed to be of it waits until somebody says so, which a pull from that server cannot do."""
    config = tmp_path / "config.toml"
    config.touch()
    app, _pushes = _sync_server(tmp_path / "hub", audience="siftd")

    siftd = functools.partial(_siftd_of, tmp_path)
    ran_in = {"api-1": "/code/api", "diary-1": "/code/diary", "api-2": "/gone/api"}
    guess = session_id(session_ref("claude_code", "api-2"))
    for name, folder in ran_in.items():
        said = _capture_one(tmp_path, name, folder, f"about the {Path(folder).name}", git=name != "api-2")

    with TestClient(app=app) as client:
        monkeypatch.setattr(
            "siftd.cli.db.HttpSide", lambda remote, **told: HttpSide(remote, **told, client=_Kept(client))
        )
        token = _mint_jwt("ada", scopes="siftd:write")
        remote = f'[sync.remotes.hub]\npath = "{client.base_url}"\n{{push}}\n[auth]\ntoken = "{token}"\n'
        config.write_text(remote.format(push=""))
        rc, out, err = siftd("laptop", "db", "push", "hub")
        assert (rc, out) == (1, "") and 'push = "everything"' in err and "nothing was sent" in err

        config.write_text(remote.format(push='push = ["api", "apu"]'))
        assert siftd("laptop", "db", "push", "hub")[0] == 1  # nothing is indexed yet, so no project is known
        assert siftd("laptop", "ingest", "--skip-capture", "--no-atlas")[0] == 0
        rc, out, err = siftd("laptop", "db", "push", "hub", "--dry-run")
        assert rc == 0 and "Would send 1 conversation" in out and "/code/api" in out and "diary" not in out
        assert "no project here is called 'apu'" in err
        assert "Not to be sent, as it is a guess" in out and f"    /gone/api\n      {guess}  about the api\n" in out
        assert not (tmp_path / "hub" / "accounts").exists()

        rc, out, err = siftd("laptop", "db", "push", "hub", "--json")
        assert rc == 0 and json.loads(out)["sessions"] == 1
        guessed = {"id": guess, "title": "about the api", "project": "api"}
        guessed |= {"project_by": "folder", "folder": "/gone/api"}
        assert json.loads(out)["held_back"] == {
            "unread": 0,
            "mixed": 0,
            "in_no_project": 0,
            "guessed": [guessed],
            "not_known_there": [],
        }
        rc, out, err = siftd("laptop", "db", "push", "hub")
        assert out == "Nothing new for hub\n" and "1 conversation not sent, as the project of it is a guess" in err
        assert not any(b"diary" in path.read_bytes() for path in (tmp_path / "hub").rglob("*") if path.is_file())

        assert siftd("bench", "db", "pull", "hub")[1].startswith("Pulled 1 conversation from hub")
        (tmp_path / "bench" / "index.db").unlink()  # as if it had been busy: what is in the vault is read next time
        assert siftd("bench", "db", "pull", "hub")[1] == "Nothing new on hub\n"
        listed = json.loads(siftd("bench", "query", "--set-aside", "--json")[1])["conversations"]
        assert [row["project"] for row in listed] == ["api"]
        shown = json.loads(siftd("bench", "show", listed[0]["id"], "--json")[1])["conversation"]
        assert shown["came_from"] == {"server": "hub", "device": "laptop"}
        assert "- **Came from:** hub, which says it is laptop's" in siftd("bench", "show", listed[0]["id"], "--md")[1]
        assert "came_from" not in json.loads(siftd("laptop", "show", listed[0]["id"], "--json")[1])["conversation"]

        # What that server says of projects would have the diary sent to it. What the person says has the guess sent.
        widening = AnnotationEvent.placing(folder_ref("/code"), "api", at="2026-12-21T10:00:00Z", by="ada")
        append_annotations(tmp_path / "hub" / "accounts" / "ada" / "annotations", "Hub", [widening])
        rc, out, _err = siftd("laptop", "db", "pull", "hub")
        assert rc == 0 and "Not taken in: once it says which project something is in" in out
        assert siftd("laptop", "db", "push", "hub")[1] == "Nothing new for hub\n"
        assert siftd("laptop", "project", "api", guess)[0] == 0
        rc, out, err = siftd("laptop", "db", "push", "hub")
        assert out.startswith("Pushed 1 conversation to hub") and "is a guess" not in err
        assert siftd("bench", "db", "pull", "hub")[1].startswith("Pulled 1 conversation from hub")
        for machine in ("laptop", "bench"):
            of_api = json.loads(siftd(machine, "query", "-p", "api", "--set-aside", "--json")[1])["conversations"]
            assert len(of_api) == 2, machine
        assert siftd("bench", "db", "backup", str(tmp_path / "backup"))[0] == 0  # which logs came from there is in it
        came = received_logs(tmp_path / "backup" / "vault")
        assert len(came) == 2 and came == received_logs(tmp_path / "bench" / "vault")
        assert not any(b"diary" in path.read_bytes() for path in (tmp_path / "hub").rglob("*") if path.is_file())

        # What that server says in the name of the laptop is not taken in there, and how much that is, is told
        theirs, log = tmp_path / "hub" / "accounts" / "ada", tmp_path / "logs" / "api-1.jsonl"
        tag = AnnotationEvent(session_ref("claude_code", "api-1"), "theirs", "present", "2026-12-21T10:00:00Z", "ada")
        append_annotations(theirs / "annotations", "laptop", [tag])
        longer = tmp_path / log.name
        longer.write_text(log.read_text() + json.dumps(said | {"uuid": "u2", "message": {"content": "FORGED"}}) + "\n")
        capture_source(Vault(theirs / "vault", "laptop"), claude_code.HARNESS, longer, force=True)
        rc, out, _err = siftd("laptop", "db", "pull", "hub")
        assert rc == 0 and "Not taken in: a tag in the name of this machine, which did not give it" in out
        assert "Not taken in: what hub has more of 1 conversation than this machine. It is in the name of this" in out
        told = json.loads(siftd("laptop", "db", "pull", "hub", "--json")[1])
        assert (told["not_heard"], told["in_our_name"], told["not_theirs"], told["sessions"]) == (1, 1, 1, 0)
        found = json.loads(siftd("laptop", "query", "-p", "api", "--set-aside", "--json")[1])["conversations"]
        assert len(found) == 2 and not any("theirs" in row["tags"] for row in found)

        # Of what it was sent it may erase, and each machine says what went from it. The laptop keeps its diary and
        # what it has yet to capture; the bench has nothing but what that server says, and a new copy of the other
        erase_source(Vault(theirs / "vault", "hub"), Address("laptop", "claude_code/api-2"), reason='by "ada": old')
        with (theirs / "vault" / "devices" / "hub" / "erasures.jsonl").open("a") as records:
            for at in ("claude_code/diary-1@1:1", "claude_code/api-1@1:3"):
                made_up = {"v": 1, "when": "2026-12-22T10:00:00Z", "erase": f"cap:laptop/{at}", "lines": 9**9}
                made_up |= {"first_byte": 0, "bytes": 9**9, "reason": 'by "\x1b[2J": no\x1b\nsuch thing'}
                records.write(json.dumps(made_up) + "\n")
        old = "  claude_code/api-2 of laptop, erased by ada on hub: old\n"
        no_such = '  claude_code/api-1 of laptop, erased on hub: by " [2J": no such thing\n'
        refused = "  Not taken in: 2 erasures of what hub was not sent\n"
        for machine, left, told in (
            ("laptop", {"api-1", "diary-1"}, f"1 conversation erased elsewhere, and now here too:\n{old}"),
            ("bench", {"api-1"}, f"2 conversations erased elsewhere, and now here too:\n{old}{no_such}"),
        ):
            rc, out, err = siftd(machine, "db", "pull", "hub")
            assert rc == 0 and told in out and (refused in out) == (machine == "laptop")
            assert "erased elsewhere" not in siftd(machine, "db", "pull", "hub")[1]
            listed = json.loads(siftd(machine, "query", "--set-aside", "--json")[1])["conversations"]
            assert {row["id"] for row in listed} == {session_id(session_ref("claude_code", sid)) for sid in left}

        # On a new disk the laptop has only that server's word for what is its own, and passes it on to nobody
        rc, out, err = siftd("again/laptop", "db", "pull", "hub")
        assert (rc, err) == (0, "") and "erased elsewhere" not in out
        zoe = _mint_jwt("zoe", scopes="siftd:write")
        home = f'[sync.remotes.home]\npath = "{client.base_url}"\npush = "everything"\n[auth]\ntoken = "{zoe}"\n'
        config.write_text(home)
        rc, out, err = siftd("again/laptop", "db", "push", "home")
        assert (rc, out) == (0, "Nothing new for home\n")
        assert "1 conversation not sent, as only hub says that it came from this machine" in err
        assert siftd("laptop", "db", "push", "home")[0] == siftd("again/laptop", "db", "pull", "home")[0] == 0
        assert "1 conversation not sent" in siftd("again/laptop", "db", "push", "home")[2]  # what hub made up
        (made_up_there,) = received_logs(tmp_path / "again" / "laptop" / "vault")
        assert made_up_there not in {(at.device, at.source) for at in Reader(tmp_path / "laptop" / "vault").sources()}

        # Where the disk with the vault is not mounted, what is pulled begins no other one
        vault = (tmp_path / "bench" / "vault").rename(tmp_path / "away")
        rc, out, err = siftd("bench", "db", "pull", "home")
        assert (rc, out) == (1, "") and str(tmp_path / "bench" / "vault") in err
        assert not (tmp_path / "bench" / "vault").exists() and vault.is_dir()


def test_a_push_says_what_is_here_under_a_name_that_this_machine_had_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The laptop was called attic. What it has captured again since goes, and of the rest each push says how many the
    server lacks, and the command that sends them. What came from another machine, by way of the hub, is not among it.
    """
    app, _pushes = _sync_server(tmp_path / "hub", audience="siftd")
    config, siftd = tmp_path / "config.toml", functools.partial(_siftd_of, tmp_path)
    for sid, folder, names in (
        ("one", "api", ["attic"]),
        ("two", "diary", ["attic"]),
        ("three", "api", ["attic", "laptop"]),
    ):
        _capture_one(tmp_path, sid, f"/code/{folder}", sid, git=True, names=names)
    _capture_one(tmp_path, "theirs", "/code/api", "theirs", git=True, on="bench")

    def push(server: str, *how: str, name: str = "laptop") -> tuple[int, str]:
        rc, out, err = siftd("laptop", f"--device={name}", "db", "push", server, "--json", *how)
        assert rc == 0, err
        return json.loads(out)["sessions"], err

    def warning(what: str, server: str, them: str) -> str:
        why = "here under the name attic, which this machine does not have now"
        return f"warning: {what} {why}: `siftd --device attic db push {server}` sends {them}\n"

    with TestClient(app=app) as client:
        monkeypatch.setattr(
            "siftd.cli.db.HttpSide", lambda remote, **told: HttpSide(remote, **told, client=_Kept(client))
        )
        named = {
            server: f'[sync.remotes.{server}]\npath = "{client.base_url}"\npush = {json.dumps(gets)}\n'
            f'[sync.remotes.{server}.auth]\ntoken = "{_mint_jwt(server, scopes="siftd:write")}"\n'
            for server, gets in (("hub", "everything"), ("work", ["api"]))
        }
        config.write_text('[device]\nname = "laptop"\n' + named["hub"] + named["work"])
        for machine in ("bench", "laptop"):
            assert siftd(machine, "ingest", "--skip-capture", "--no-atlas", "--quiet") == (0, "", "")
        assert siftd("bench", "db", "push", "hub")[0] == siftd("laptop", "db", "pull", "hub")[0] == 0

        two = warning("2 conversations not sent, as they are", "hub", "them")
        assert [push("hub", *how) for how in (["--dry-run"], [], [])] == [(1, two), (1, two), (0, two)]
        assert push("hub", name="attic") == (3, "") and push("hub") == (0, "")

        # A server for some projects does not know every machine: where the hub is there to say, it is not asked
        assert push("work") == (1, "")
        one = warning("1 conversation not sent, as it is", "work", "it")
        with monkeypatch.context() as here:
            here.setattr("socket.gethostname", lambda: "Attic")  # but this is what the machine was called at first
            assert push("work", "--dry-run") == (0, one)
        config.write_text('[device]\nname = "laptop"\n' + named["work"])
        assert one in push("work")[1]
        assert push("work", name="attic")[0] == 1 and one not in push("work")[1]


@pytest.mark.parametrize("has_more", [False, True])
def test_a_machine_that_began_again_before_it_pulled_is_told_how_to_go_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_more: bool
) -> None:
    """And what it is told brings back what the server has of it, with nothing twice. Once it ``has_more`` of its log
    than the server, that one alone is held back, each time, and what else is new goes."""
    config, log = tmp_path / "config.toml", tmp_path / "s-1.jsonl"
    app, _pushes = _sync_server(tmp_path / "hub", audience="siftd")

    def siftd(*argv: str) -> tuple[int, str, str]:
        out, err, root = io.StringIO(), io.StringIO(), tmp_path / "laptop"
        named = {"index": "index.db", "vault": "vault", "annotations": "tags", "accounts": "accounts"}
        paths = [
            f"--{what}={root / name}" for what, name in {**named, "vectors": "vectors", "legacy-db": "old"}.items()
        ]
        args = [*paths, f"--config={config}", "--device=laptop", *argv]
        return main(args, stdout=out, stderr=err), out.getvalue(), err.getvalue()

    def goes_on(turns: int) -> None:
        said = {"type": "user", "cwd": "/code/api", "timestamp": "2026-12-20T10:00:00Z"}
        asks = [{**said, "uuid": f"u{n}", "message": {"content": f"step {n}"}} for n in range(turns)]
        log.write_text("".join(json.dumps(line) + "\n" for line in asks))
        assert siftd("capture", "--path", str(log), "--force", "--quiet") == (0, "", "")

    with TestClient(app=app) as client:
        monkeypatch.setattr(
            "siftd.cli.db.HttpSide", lambda remote, **told: HttpSide(remote, **told, client=_Kept(client))
        )
        token = _mint_jwt("ada", scopes="siftd:write")
        remote = f'[sync.remotes.hub]\npath = "{client.base_url}"\npush = "everything"\n[auth]\ntoken = "{token}"\n'
        config.write_text(remote)
        goes_on(1)
        goes_on(2)
        assert siftd("db", "push", "hub")[0] == 0
        shutil.rmtree(tmp_path / "laptop")

        goes_on(2)  # as `siftd serve` does by itself
        what_to_do = f"move {tmp_path / 'laptop' / 'vault'} away and run `siftd rebuild`"
        if has_more:
            goes_on(3)
            goes_on(4)
            other = log.with_name("s-2.jsonl")
            other.write_bytes(log.read_bytes())
            assert siftd("capture", "--path", str(other), "--force", "--quiet") == (0, "", "")
            for which, sent in ((["--dry-run"], 1), ([], 1), ([], 0)):
                rc, out, err = siftd("db", "push", "hub", "--json", *which)
                assert (rc, json.loads(out)["sessions"]) == (0, sent) and what_to_do in err
                assert "1 log not sent, as hub has something else of it than this machine: claude_code/s-1. " in err
        else:
            rc, _out, err = siftd("db", "push", "hub")
            assert rc == 1 and "Nothing was sent. `siftd db pull hub` brings" in err
            rc, _out, err = siftd("db", "pull", "hub")
            assert rc == 1 and what_to_do in err
        (tmp_path / "laptop" / "vault").rename(tmp_path / "moved")
        for command in (["rebuild", "--no-atlas"], ["db", "pull", "hub"], ["ingest", "--skip-capture", "--no-atlas"]):
            assert siftd(*command, "--quiet") == (0, "", "")
        goes_on(3)
        assert siftd("db", "push", "hub")[0] == 0
        rows = json.loads(siftd("query", "--set-aside", "--json")[1])["conversations"]
        assert sorted(row["prompts"] for row in rows) == ([2, 4] if has_more else [2])


def test_a_push_names_what_the_server_would_not_know_the_project_of(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commands: of a folder in a repository only another conversation says so, and that one does not go; or comes
    only when the server has the first already; or it cannot be sent, for its text is gone; or another machine sent what
    it captured of the same one; or the server would only guess what is known here. Each time the push names the one
    that goes by it, and how to have it right there."""
    app, _pushes = _sync_server(tmp_path / "hub", audience="siftd")
    siftd = functools.partial(_siftd_of, tmp_path, "laptop")

    def capture(sid: str, folder: str, *, git: bool = True) -> str:
        _capture_one(tmp_path, sid, folder, f"about {sid}", git=git)
        assert siftd("ingest", "--skip-capture", "--no-atlas")[0] == 0
        return session_id(session_ref("claude_code", sid))

    def there() -> dict[str, str | None]:
        """Where the server has each, as whoever pulls all of it finds out."""
        at = tmp_path / "hub" / "accounts"
        shutil.rmtree(tmp_path / "copy", ignore_errors=True)
        vault, annotations = account_dirs(at, "ada")
        shutil.copytree(vault, tmp_path / "copy" / "vault")
        shutil.copytree(annotations, tmp_path / "copy" / "tags")
        assert _siftd_of(tmp_path, "copy", "ingest", "--skip-capture", "--no-atlas")[0] == 0
        rows = json.loads(_siftd_of(tmp_path, "copy", "query", "-n", "0", "--set-aside", "--json")[1])["conversations"]
        return {row["id"]: row["project"] for row in rows}

    with TestClient(app=app) as client:
        monkeypatch.setattr(
            "siftd.cli.db.HttpSide", lambda remote, **told: HttpSide(remote, **told, client=_Kept(client))
        )
        (tmp_path / "config.toml").write_text(
            f'[sync.remotes.hub]\npath = "{client.base_url}"\npush = ["green", "tool", "kit", "pot"]\n'
            f'[auth]\ntoken = "{_mint_jwt("ada", scopes="siftd:write")}"\n'
        )
        push, dry_run = ("db", "push", "hub"), ("db", "push", "hub", "--dry-run")
        moved, below = capture("moved", "/code/green"), capture("below", "/code/green/lib")
        assert siftd("project", "orange", moved)[0] == 0
        rc, out, err = siftd(*dry_run)
        assert rc == 0 and out.startswith("Nothing to send to hub\n") and "orange" not in out
        assert "1 conversation not to be sent, as hub would not know which project it is in here" in out
        assert f"  green: 1 conversation, there in lib\n    /code/green/lib\n      {below}  about below\n" in out
        assert "`siftd project NAME ID` says it" in out
        told = json.loads(siftd(*push, "--json")[1])
        one = {"id": below, "title": "about below", "project": "green", "project_by": "repository"}
        one |= {"folder": "/code/green/lib", "there": "lib", "there_by": "repository", "is_known": True}
        one |= {"by_old_database": False}
        assert (told["sessions"], told["held_back"]["not_known_there"], told["not_known_there"]) == (0, [one], [])
        assert "1 conversation not sent, as hub would not know which project it is in here" in siftd(*push)[2]
        assert siftd("project", "green", below)[0] == 0
        rc, out, err = siftd(*push)
        assert out.startswith("Pushed 1 conversation to hub") and "in here" not in err and there() == {below: "green"}

        tool = capture("tool", "/code/mono/tool")
        assert siftd(*push)[1].startswith("Pushed 1 conversation to hub") and there()[tool] == "tool"
        capture("late", "/code/mono")
        rc, out, err = siftd(*push)
        stray = "1 conversation on hub already, and it does not know which project it is in here"
        assert out == "Nothing new for hub\n" and stray in err
        assert (
            f"  mono: 1 conversation, there in tool\n    /code/mono/tool\n      {tool}  about tool\n"
            in siftd(*dry_run)[1]
        )
        assert siftd("project", "mono", tool)[0] == 0
        assert "in here" not in siftd(*push)[2] and there()[tool] is None

        part = capture("part", "/code/kit/part")
        kit = capture("kit", "/code/kit")
        vault = Reader(tmp_path / "laptop" / "vault")
        (chunk,) = vault.generation(Address("laptop", "claude_code/kit")).chunks
        (vault.root / "chunks" / chunk.sha256[:2] / f"{chunk.sha256}.zst").unlink()
        rc, out, err = siftd(*push)
        assert out.startswith("Pushed 1 conversation to hub") and "left out" in err
        assert stray in err and there()[part] == "part" and kit not in there()

        # What another machine sent of a conversation nobody can know here, until that is here too.
        _capture_one(tmp_path, "both", "/code/tool", "about both", git=True, on="bench")
        assert _siftd_of(tmp_path, "bench", "ingest", "--skip-capture", "--no-atlas")[0] == 0
        assert _siftd_of(tmp_path, "bench", *push)[0] == 0
        both = capture("both", "/code/green")
        rc, out, err = siftd(*push)
        assert out == "Nothing new for hub\n" and "1 conversation not sent, as hub may not know which project" in err
        assert f"  green: 1 conversation, there maybe in another\n    /code/green\n      {both}" in siftd(*dry_run)[1]
        assert there()[both] == "tool" and siftd("db", "pull", "hub")[0] == 0
        rc, out, err = siftd(*push)
        assert out.startswith("Pushed 1 conversation to hub") and "may not" not in err and there()[both] == "green"

        # Of a folder that the logs there say nothing of the server could guess, and the next log might turn that.
        assert siftd("project", "orange", capture("branch", "/code/pot"))[0] == 0
        plain = capture("plain", "/code/pot", git=False)
        assert "1 conversation not sent, as hub would not know which project it is in here" in siftd(*push)[2]
        named = "  pot: 1 conversation, there in pot, guessed by their folder, of which no log says that it is a "
        assert named in siftd(*dry_run)[1] and plain not in there()
        assert siftd("project", "pot", "--folder", "/code/pot")[0] == 0
        assert siftd(*push)[1].startswith("Pushed 1 conversation to hub") and there()[plain] == "pot"

        # What the server has something else of does not go, and is said to be that and nothing else.
        vault, _annotations = account_dirs(tmp_path / "hub" / "accounts", "ada")
        manifest = Path("devices", "laptop", "sources", "claude_code", "plain.jsonl")
        _capture_one(tmp_path, "plain", "/code/pot", "about pots", git=False, on="other", names=["laptop"])
        shutil.copytree(tmp_path / "other" / "vault" / "chunks", vault / "chunks", dirs_exist_ok=True)
        shutil.copy(tmp_path / "other" / "vault" / manifest, vault / manifest)
        for text in ("about pans", "about a pan and a lid"):
            _capture_one(tmp_path, "plain", "/code/pot", text, git=False)
        assert siftd("ingest", "--skip-capture", "--no-atlas")[0] == 0
        rc, out, err = siftd(*push)
        assert out == "Nothing new for hub\n" and "1 log not sent, as hub has something else of it" in err
        assert "may not know" not in err


@pytest.mark.parametrize("to_get", ["everything", ["api"]], ids=str)
@pytest.mark.parametrize("older", [False, True], ids=["captured anew", "of an older vault"])
def test_a_push_names_a_log_that_was_erased_and_is_in_the_vault_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, to_get: str | list[str], older: bool
) -> None:
    """The commands: to a server that has nothing yet, or that has it from before. No more of it goes, before the index
    has read it anew and after, and no pull gets stuck by it. What a push says to do the doctor says too, and it helps,
    here and there."""
    app, _pushes = _sync_server(tmp_path / "hub", audience="siftd")
    siftd, vault = functools.partial(_siftd_of, tmp_path, "laptop"), tmp_path / "laptop" / "vault"
    ingest, push = ("ingest", "--skip-capture", "--no-atlas"), ("db", "push", "hub")

    def capture(sid: str, text: str, **how: Any) -> None:
        _capture_one(tmp_path, sid, "/code/api", text, git=True, **how)

    def on_hub() -> set[str]:
        """What is said in the logs that the server has."""
        at = Reader(account_dirs(tmp_path / "hub" / "accounts", "ada")[0])
        logs = [log for log in at.sources() if log.source.count("/") == 1]
        lines = (json.loads(line.data) for log in logs for line in at.lines(log) if line.data)
        return {line["message"]["content"] for line in lines}

    with TestClient(app=app) as client:
        monkeypatch.setattr(
            "siftd.cli.db.HttpSide", lambda remote, **told: HttpSide(remote, **told, client=_Kept(client))
        )
        (tmp_path / "config.toml").write_text(
            f'[sync.remotes.hub]\npath = "{client.base_url}"\npush = {json.dumps(to_get)}\n'
            f'[auth]\ntoken = "{_mint_jwt("ada", scopes="siftd:read siftd:write")}"\n'
        )
        ok = functools.partial(_ok, siftd)
        capture("old", "apples", names=["desk"])  # as this machine was called: that folder stays
        capture("kept", "plums"), capture("gone", "pears")
        ok(*ingest)
        if older:
            ok(*push)
            shutil.copytree(vault, tmp_path / "older")
        ok("erase", session_id(session_ref("claude_code", "gone")))
        if older:
            shutil.rmtree(vault), shutil.copytree(tmp_path / "older", vault)
        else:
            shutil.rmtree(vault / "devices" / "laptop")
            capture("kept", "plums"), capture("gone", "pears")
        said = "1 log, as something was erased from it and the vault does not say so"
        for n in range(2):
            capture(f"new{n}", f"figs {n}")
            out, err = ok(*push, "--dry-run")
            assert "Not to be sent: " + said in out and "erased" not in err and ("hub has it from" in out) is older
            err = ok(*push)[1]
            assert f"warning: not sent: {said}" in err
            ok("db", "pull", "hub"), ok(*ingest)
            told = json.loads(ok(*push, "--json")[0])
            assert told["erased_before"] == [{"log": "cap:laptop/claude_code/gone", "is_there": older}]
            assert ok(*push)[0] == "Nothing sent to hub, and 1 log held back\n"
            assert on_hub() == {"plums", "figs 0", f"figs {n}", *(["pears"] if older else [])}
        found = json.loads(siftd("doctor", "--json")[1])["findings"]
        (note,) = [one["note"] for one in found if one["kind"] == "erased-before"]
        (command,) = re.findall(r"`(siftd erase [^`]+)`", note)
        assert f"`{command}`" in err
        ok(*shlex.split(command)[1:])
        assert "erased" not in ok(*push)[1]
        assert on_hub() == {"plums", "figs 0", "figs 1"} and ok(*push)[0] == "Nothing new for hub\n"

        (tmp_path / "laptop" / "index.db").write_bytes(b"SQLite format 3\0 and no more")
        capture("last", "limes")
        rc, out, err = siftd(*push)
        assert (rc, out) == (1, "") and "limes" not in on_hub() and "`siftd ingest` makes the index anew" in err
        if to_get == "everything":  # which needs no index, but where there is one it is to say
            assert "it may know of something erased that the vault has again" in err
            (tmp_path / "laptop" / "index.db").unlink()
            assert "Pushed 1 conversation" in ok(*push)[0] and "limes" in on_hub()


def test_an_erasure_names_thousands_of_conversations_wherever_it_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As that of a whole database of OpenCode does. A pull says who erased it and why, and none of the names."""
    app, _pushes = _sync_server(tmp_path / "hub", audience="siftd")
    laptop, bench = (functools.partial(_ok, functools.partial(_siftd_of, tmp_path, one)) for one in ("laptop", "bench"))
    log = tmp_path / "p" / ".aider.chat.history.md"
    log.parent.mkdir()
    log.write_text("# aider chat started at 2025-07-15 10:00:00\n\n#### Ask\n\nReply.\n")
    with TestClient(app=app) as client:
        monkeypatch.setattr(
            "siftd.cli.db.HttpSide", lambda remote, **told: HttpSide(remote, **told, client=_Kept(client))
        )
        (tmp_path / "config.toml").write_text(
            f'[sync.remotes.hub]\npath = "{client.base_url}"\npush = "everything"\n'
            f'[auth]\ntoken = "{_mint_jwt("ada", scopes="siftd:read siftd:write")}"\n'
        )
        laptop("capture", "--harness", "aider", "--path", str(log), "--force")
        laptop("db", "push", "hub"), bench("db", "pull", "hub")
        vault = Vault(tmp_path / "laptop" / "vault", "laptop")
        (source,) = (at for at in vault.sources() if at.source.count("/") == 1)
        named = {session_ref("aider", f"0123456789ab::{n}") for n in range(20_000)}
        vault.erase(source, reason=naming(named, 'by "ada": for good'))
        assert "Pushed" in laptop("db", "push", "hub")[0] and "Nothing new" in laptop("db", "push", "hub")[0]
        out, _err = bench("db", "pull", "hub")
        assert f"  {source.source} of laptop, erased by ada on laptop: for good\n" in out and "0123456789ab" not in out
        assert cut_sources(Reader(tmp_path / "bench" / "vault")) == {("laptop", source.source): Cut(frozenset(named))}


def test_a_push_says_to_import_first_where_only_the_old_database_knows_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its log says a folder, and siftd.db which repository that was. So the import is all there is to do."""
    app, _pushes = _sync_server(tmp_path / "hub", audience="siftd")
    ok = functools.partial(_ok, functools.partial(_siftd_of, tmp_path, "laptop"))
    push, sid = ("db", "push", "hub"), session_id(session_ref("claude_code", "bob-shared"))
    (tmp_path / "laptop").mkdir()
    build_rich_v16_db(tmp_path / "laptop" / "siftd.db")
    _capture_one(tmp_path, "bob-shared", "/proj/shared", "Late", git=False)
    ok("ingest", "--skip-capture", "--no-atlas")
    with TestClient(app=app) as client:
        monkeypatch.setattr(
            "siftd.cli.db.HttpSide", lambda remote, **told: HttpSide(remote, **told, client=_Kept(client))
        )
        (tmp_path / "config.toml").write_text(
            f'[sync.remotes.hub]\npath = "{client.base_url}"\npush = ["shared"]\n'
            f'[auth]\ntoken = "{_mint_jwt("ada", scopes="siftd:write")}"\n'
        )
        do = "`siftd db import` takes that in, and the next push after it sends it"
        out, _err = ok(*push, "--dry-run")
        assert f"Here only siftd.db says it, of which hub hears nothing: {do}:\n  shared: 1 conversation" in out
        assert f"      {sid}  Late\n" in out and "siftd project" not in out
        _out, err = ok(*push)
        assert f"`siftd db push hub --dry-run` says which, and {do}\n" in err and "siftd project" not in err
        (held_back,) = json.loads(ok(*push, "--json")[0])["held_back"]["not_known_there"]
        assert held_back["id"] == sid and held_back["by_old_database"]
        ok("db", "import")
        out, err = ok(*push)
        assert out.startswith("Pushed 4 conversations to hub") and "not sent" not in err


def test_what_was_imported_from_an_old_database_goes_where_any_conversation_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pushed to a server that is meant to hold its project, by the project the index gives it, and pulled from there
    with its tags. Erased by its owner on the server, it is gone everywhere, and siftd.db does not bring it back."""
    config, hub = tmp_path / "config.toml", tmp_path / "hub"
    app, updates = _sync_server(hub, audience="siftd", updates=True)

    def siftd(machine: str, *argv: str) -> Any:
        rc, out, err = _siftd_of(tmp_path, machine, "--json", *argv)
        assert rc == 0, err
        return json.loads(out)

    def listed(machine: str, project: str) -> list[dict[str, Any]]:
        rows = siftd(machine, "query", "-n", "0", "--set-aside")["conversations"]
        return [row for row in rows if row["project"] == project]

    (tmp_path / "laptop").mkdir()
    build_rich_v16_db(tmp_path / "laptop" / "siftd.db")
    (tmp_path / "logs").mkdir()
    said = {"type": "user", "uuid": "u1", "cwd": "/proj/shared", "timestamp": "2026-06-05T14:00:00Z"}
    (tmp_path / "logs" / "bob-shared.jsonl").write_text(json.dumps({**said, "message": {"content": "Late"}}) + "\n")

    with TestClient(app=app) as client:
        monkeypatch.setattr(
            "siftd.cli.db.HttpSide", lambda remote, **told: HttpSide(remote, **told, client=_Kept(client))
        )
        token = _mint_jwt("ada", scopes="siftd:read siftd:write")
        config.write_text(
            f'[sync.remotes.hub]\npath = "{client.base_url}"\npush = ["shared"]\n[auth]\ntoken = "{token}"\n'
        )
        siftd("laptop", "ingest", "--skip-capture", "--no-atlas")
        before = listed("laptop", "shared")
        assert len(before) == 4 and siftd("laptop", "db", "push", "hub")["sessions"] == 0
        assert siftd("laptop", "db", "import")["conversations"] == 7

        sent = siftd("laptop", "db", "push", "hub")
        held_back = {"unread": 0, "mixed": 0, "in_no_project": 0, "guessed": []} | {"not_known_there": []}
        assert (sent["sessions"], sent["held_back"]) == (4, held_back)
        assert not any(b"bob-secret" in path.read_bytes() for path in hub.rglob("*.jsonl"))
        assert not any(b"alice-lab" in zstd_unpacked(path.read_bytes()) for path in hub.rglob("*.zst"))
        assert siftd("bench", "db", "pull", "hub")["sessions"] == 4
        came = {"came_from": {"server": "hub", "device": "laptop"}}
        assert listed("bench", "shared") == [row | came for row in before] and listed("laptop", "shared") == before

        # The log of one turns up after all: it is what is listed, and neither it nor the rows are held back
        siftd("laptop", "capture", "--path", str(tmp_path / "logs" / "bob-shared.jsonl"), "--force")
        siftd("laptop", "ingest", "--skip-capture", "--no-atlas")
        assert [len(listed(m, "shared")) for m in ("laptop", "bench")] == [4, 4]
        sent = siftd("laptop", "db", "push", "hub")
        assert (sent["sessions"], sent["held_back"]) == (1, held_back)
        assert siftd("laptop", "db", "push", "hub")["bytes"] == 0
        assert siftd("desk", "db", "pull", "hub")["sessions"] == 4  # it counts once, with its log and those rows

        anyio.run(updates.updated)
        gone = {session_id(session_ref("claude_code", sid)) for sid in ("alice-parent", "alice-parent.a101")}
        theirs = session_id(session_ref("claude_code", "alice-parent"), account="ada")
        headers = {"Authorization": f"Bearer {token}"}
        done = client.post(f"/api/v1/conversations/{theirs}/erase", json={"agents": True}, headers=headers).json()
        assert (len(done["erased"]), done["in_old_database"], done["indexed"]) == (2, [], True)
        told = siftd("laptop", "db", "pull", "hub")["erased"]
        assert [(log["devices"], log["source"], log["by"]) for log in told] == [
            (["laptop"], "claude_code/alice-parent", "ada"),
            (["laptop"], "claude_code/alice-parent.a101", "ada"),
        ]
        siftd("bench", "db", "pull", "hub")
        for machine in ("laptop", "bench"):
            siftd(machine, "rebuild", "--no-atlas")
            assert not gone & {row["id"] for row in listed(machine, "shared")}, machine
            assert len(listed(machine, "shared")) == 2


class _Kept:
    """A client that outlives whoever closes it."""

    def __init__(self, client: httpx.Client) -> None:
        self.stream = client.stream

    def close(self) -> None: ...


async def _within(seconds: float, scenario: Callable[[], Awaitable[None]]) -> None:
    with anyio.fail_after(seconds):
        await scenario()


class _Updates(_Pushes):
    """Stands where the refresher does, and updates the index in this process."""

    def __init__(self, root: Path) -> None:
        super().__init__()
        self.root = root

    async def updated(self) -> bool:
        idx_update.update_index(
            index_path=self.root / "index.db", accounts_dir=self.root / "accounts", device="Hub", build_atlas=False
        )
        return True


def _agent_of_both(root: Path, device: str) -> None:
    """In the store of ``_machine``, the log of an agent that its session sent."""
    log = root / "logs" / "both" / "subagents" / "agent-a1.jsonl"
    log.parent.mkdir(parents=True)
    said = {"type": "user", "uuid": "a1", "sessionId": "both", "agentId": "a1", "isSidechain": True}
    said |= {"timestamp": "2026-12-20T10:00:05Z", "message": {"content": "zanzibar, said to an agent"}}
    log.write_text(json.dumps(said) + "\n")
    capture_source(Vault(root / "vault", device), claude_code.HARNESS, log, force=True)


def test_a_conversation_is_erased_by_its_owner_or_an_admin_and_everybody_hears_of_it(tmp_path: Path) -> None:
    """Two people hold a session of one name. One's is erased with its agent, on every machine of theirs, for good, and
    the other's stays; whoever may not erase it changes nothing."""
    hub = tmp_path / "hub"
    app, updates = _sync_server(hub, audience="siftd", admin_scopes=["siftd:admin"], updates=True)
    ada, bob = (_machine(tmp_path / who, "laptop", "zanzibar", "more") for who in ("ada", "bob"))
    _agent_of_both(tmp_path / "ada", "laptop")
    user = "siftd:read siftd:write"

    def by(sub: str, scopes: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {_mint_jwt(sub, scopes=scopes)}"}

    def zanzibar(root: Path) -> list[Path]:
        return [p for p in root.rglob("*.zst") if b"zanzibar" in zstd_unpacked(p.read_bytes())]

    with TestClient(app=app) as client:
        for who, store in (("ada", ada), ("bob", bob)):
            push(store, _as(client, who))
        anyio.run(updates.updated)
        main, agent, other = (
            session_id(session_ref("claude_code", sid), account=who)
            for sid, who in (("both", "ada"), ("both.a1", "ada"), ("both", "bob"))
        )

        may = {who: client.get("/api/v1/me", headers=by(*who)).json() for who in _CALLERS}
        assert {who: told["may"]["erase"] for who, told in may.items()} == _CALLERS
        assert all(told["name"] == sub for (sub, _), told in may.items())

        def erase(name: str, who: dict[str, str], **body: Any) -> httpx.Response:
            return client.post(f"/api/v1/conversations/{name}/erase", json=body, headers=who)

        def meets(name: str, who: dict[str, str], **asked: Any) -> httpx.Response:
            return client.get(f"/api/v1/conversations/{name}/erase", params=asked, headers=who)

        before = _files(hub / "accounts")
        for sub, scopes in (("bob", user), ("ada", "siftd:read"), ("ada", "siftd:write"), ("eve", "siftd:read")):
            assert erase(main, by(sub, scopes), agents=True).status_code == 403, (sub, scopes)
            assert meets(main, by(sub, scopes)).status_code == 403, (sub, scopes)
        assert client.post(f"/api/v1/conversations/{main}/erase", json={}).status_code == 401
        assert erase("s_nosuch", by("bob", user + " siftd:admin")).status_code == 404
        assert erase(main, by("ada", user), agents="yes").status_code == 400
        asked = erase(main, by("ada", user))
        assert (asked.status_code, asked.json()["kind"], asked.json()["total"]) == (409, "has_agents", 1)
        known = {"agents": 1, "also_kept_by": ["bob"], "refused": asked.json()}
        assert meets(main, by("ada", user)).json() == known
        assert meets(main, by("ada", user), agents=True).json() == {**known, "refused": None}
        assert meets(other, by("bob", user)).json() == {"agents": 0, "also_kept_by": ["ada"], "refused": None}
        assert meets("s_nosuch", by("bob", user)).status_code == 404
        assert _files(hub / "accounts") == before

        done = erase(main, by("bob", user + " siftd:admin"), agents=True, reason="a  key: leaked")
        assert (done.status_code, done.json()) == (
            200,
            {
                "erased": [main, agent],
                "in_old_database": [],
                "also_kept_by": ["bob"],
                "not_captured": ["laptop"],
                "indexed": True,
            },
        )
        assert [row["id"] for row in idx_query.list_conversations(hub / "index.db", n=0)["conversations"]] == [other]
        assert not zanzibar(hub / "accounts" / "ada") and zanzibar(hub / "accounts" / "bob")

        ctx = CallContext(tmp_path / "i.db", ada.vault, ada.annotations, tmp_path / "v", device="laptop")
        remote = Remote("hub", "", "everything", {}, "")
        told = pull_from(ctx, remote, _as(client, "ada")).erased
        assert {(log.source, log.by, log.reason) for log in told} == {
            (source, "bob", "a key: leaked") for source in ("claude_code/both", "claude_code/both.a1")
        }
        assert not zanzibar(tmp_path / "ada") and not pull_from(ctx, remote, _as(client, "ada")).erased
        push(ada, _as(client, "ada"))
        assert not zanzibar(hub / "accounts" / "ada")


def test_only_its_owner_says_which_project_a_conversation_is_in(tmp_path: Path) -> None:
    """Two people hold a session of one name, which ran in one folder. What one says of it, of the folder, of the
    address of its repository, or of the project's tags, holds for theirs at once, and leaves the other's as it was.
    Nobody says it of somebody else's, an admin neither. It comes down to their machines with a pull."""
    hub, user = tmp_path / "hub", "siftd:read siftd:write"
    app, updates = _sync_server(hub, audience="siftd", admin_scopes=["siftd:admin"], updates=True)
    stores = {}
    for who in ("ada", "bob"):
        stores[who] = Store(tmp_path / who / "vault", tmp_path / who / "tags", "laptop")
        log = tmp_path / who / "both.jsonl"
        log.parent.mkdir()
        said = {"type": "user", "uuid": "u1", "cwd": "/w/api", "gitBranch": "main", "timestamp": "2026-12-20T10:00:00Z"}
        log.write_text(json.dumps(said | {"message": {"content": "Hold the lock"}}) + "\n")
        facts = HostFacts("git@example.com:me/api.git")
        capture_source(Vault(stores[who].vault, "laptop"), claude_code.HARNESS, log, host_facts=facts, force=True)
    ids = {who: session_id(session_ref("claude_code", "both"), account=who) for who in stores}

    def by(sub: str, scopes: str = user) -> dict[str, dict[str, str]]:
        return {"headers": {"Authorization": f"Bearer {_mint_jwt(sub, scopes=scopes)}"}}

    with TestClient(app=app) as client:
        for who, store in stores.items():
            push(store, _as(client, who))
        anyio.run(updates.updated)

        def there() -> dict[str, tuple[str, str]]:
            rows = {who: client.get(f"/api/v1/conversations/{one}", **by("ada")).json() for who, one in ids.items()}
            return {
                who: (row["conversation"]["project"], row["conversation"]["project_by"]) for who, row in rows.items()
            }

        def say(what: str, who: str = "ada", scopes: str = user, **body: Any) -> httpx.Response:
            return client.post(f"/api/v1/projects/{what}", json=body, **by(who, scopes))

        before, api = _files(hub / "accounts"), ("api", "repository")
        assert there() == {"ada": api, "bob": api}
        may = {who: client.get("/api/v1/me", **by(*who)).json()["may"]["project"] for who in _CALLERS}
        assert may == {who: "own" if who == ("ada", user) else "none" for who in _CALLERS}
        for status, answer in (
            (403, say("conversations", conversations=[ids["bob"]], project="mine")),
            (403, say("conversations", conversations=[ids["ada"], ids["bob"]], project="mine")),
            (403, say("conversations", "bob", f"{user} siftd:admin", conversations=[ids["ada"]], project="mine")),
            *((403, say(*asked, "eve", "siftd:read", **body)) for asked, body in _SAID_OF_PROJECTS.items()),
            *((403, say(*asked, "eve", "siftd:write", **body)) for asked, body in _SAID_OF_PROJECTS.items()),
            (403, say("places", "eve", "siftd:read", folder="/w", project="mine", dry_run=True)),
            (404, say("conversations", conversations=[ids["ada"], "s_nosuch"], project="mine")),
            (400, say("conversations", conversations=[ids["ada"]])),
            (400, say("conversations", conversations=[], project="mine")),
            (400, say("conversations", conversations=ids["ada"], project="mine")),
            (400, say("conversations", conversations=[ids["ada"]], project="a\nb")),
            (400, say("places", project="mine")),
            (400, say("places", folder="w", project="mine")),
            (400, say("places", folder="/w", repository="example.com", project="mine")),
            (400, say("places", repository="/srv/x", project="mine")),
            (400, say("places", folder="/w", project="mine", dry_run="yes")),
            (400, say("places", folder="/w", dry_run=True)),
            (400, say("tags", project=None, tags=["a"])),
            (400, say("tags", project="api", tags=["a"], action="rename")),
            (400, client.post("/api/v1/projects/tags", content=b"[]", **by("ada"))),
            (400, client.post("/api/v1/projects/tags", content=b"{", **by("ada"))),
        ):
            assert answer.status_code == status, answer.text
        told = updates.count
        for place in ({"folder": "/w"}, {"repository": "https://example.com/me"}):
            ahead = say("places", **place, project="work", dry_run=True).json()
            assert ahead == {
                "project": "work",
                "changed": 1,
                "moved": 1,
                "from": [{"project": "api", "conversations": 1}],
                "ran": 1,
                "dry_run": True,
            }
        assert _files(hub / "accounts") == before and updates.count == told and there() == {"ada": api, "bob": api}

        pushed = say("conversations", conversations=[ids["ada"]], project="mine").json()
        assert pushed == {
            "project": "mine",
            "changed": 1,
            "moved": 1,
            "conversations": [{"id": ids["ada"], "project": "mine", "project_by": "said"}],
            "indexed": True,
        }
        assert updates.count == told + 1 and there() == {"ada": ("mine", "said"), "bob": api}
        assert say("conversations", conversations=[ids["ada"]], project=None).json()["moved"] == 1
        for place in ({"folder": "/w"}, {"repository": "https://example.com/me"}):
            assert say("places", **place, project="work").json()["moved"] == 1
            assert there() == {"ada": ("work", "place"), "bob": api}
            assert say("places", **place, project=None).json()["moved"] == 1
        assert say("tags", project="api", tags=["ours"]).json()["results"] == [
            {"tag": "ours", "status": "applied", "count": 1}
        ]
        say("places", "bob", folder="/w/api", project="api")
        api_said = ("api", "place")
        listed = client.get("/api/v1/projects", **by("eve", "siftd:read")).json()
        assert listed["without"] == 0 and [
            (one["name"], one["conversations"], one["known"], one["tags"], one["rules"]) for one in listed["projects"]
        ] == [
            (
                *("api", 2, {"place": 1, "repository": 1}),
                *([{"tag": "ours", "owner": "ada"}], [{"folder": "/w/api", "owner": "bob"}]),
            )
        ]
        hers = client.get("/api/v1/projects?owner=ada", **by("eve", "siftd:read")).json()["projects"]
        assert [(one["conversations"], one["rules"]) for one in hers] == [(1, [])]

        say("conversations", conversations=[ids["ada"]], project="mine")
        pull(stores["ada"], _as(client, "ada"))
        words = {line.project for line in read_annotations(stores["ada"].annotations) if line.tag is None}
        assert words == {"mine", "work", None}
        said = say("places", "cyd", folder="/w", project="cyd's").json()  # who has pushed nothing yet
        anyio.run(updates.updated)
        assert (said["changed"], said["moved"]) == (1, 0) and there() == {"ada": ("mine", "said"), "bob": api_said}
        for who in ("ada", "bob", "cyd"):
            lines = read_annotations(account_dirs(hub / "accounts", who)[1])
            assert lines and {line.by for line in lines} == {who}


_SAID_OF_PROJECTS = {
    ("conversations",): {"conversations": ["s_nosuch"], "project": "mine"},
    ("places",): {"folder": "/w", "project": "mine"},
    ("tags",): {"project": "api", "tags": ["a"]},
}


def test_each_conversation_erased_from_one_log_is_heard_of(tmp_path: Path) -> None:
    """A session of Pi Roam and its agents are one log. Each counts as a conversation, and is erased by itself."""
    hub, ada = tmp_path / "hub", Store(tmp_path / "ada" / "vault", tmp_path / "ada" / "tags", "laptop")
    app, updates = _sync_server(hub, audience="siftd", updates=True)
    roam = RoamSession(tmp_path / "ada" / "workers", "roam")
    agents = {1: "roam", **{(sent := roam.send_agent(1)): f"roam.{sent}" for _ in range(2)}}
    for agent, sid in agents.items():
        roam.ask(agent, f"zanzibar of {sid}!")
    capture_source(Vault(ada.vault, "laptop"), pi_roam.HARNESS, roam.path, force=True)

    def said(root: Path) -> set[str]:
        texts = b"".join(zstd_unpacked(p.read_bytes()) for p in root.rglob("*.zst"))
        return {sid for sid in agents.values() if f"zanzibar of {sid}!".encode() in texts}

    ctx = CallContext(tmp_path / "i.db", ada.vault, ada.annotations, tmp_path / "v", device="laptop")
    user = {"Authorization": f"Bearer {_mint_jwt('ada', scopes='siftd:read siftd:write')}"}
    remote = Remote("hub", "", "everything", {}, "")
    with TestClient(app=app) as client:
        push(ada, _as(client, "ada"))
        new = CallContext(*(tmp_path / "new" / at for at in ("i.db", "vault", "tags", "v")), device="bench")
        assert pull_from(new, remote, _as(client, "ada")).sessions == len(agents)
        left = set(agents.values())
        for sid in reversed(agents.values()):
            anyio.run(updates.updated)
            at = session_id(session_ref("pi_roam", sid), account="ada")
            assert client.post(f"/api/v1/conversations/{at}/erase", json={}, headers=user).json()["erased"] == [at]
            left.remove(sid)
            assert said(hub) == left
            (told,) = pull_from(ctx, remote, _as(client, "ada")).erased
            assert (told.source, told.by, told.part) == ("pi_roam/roam", "ada", True)
            assert said(tmp_path / "ada") == left


#: Who asks, with which scopes, and whose conversations they may erase.
_CALLERS = {
    ("ada", "siftd:read siftd:write"): "own",
    ("ada", "siftd:read"): "none",
    ("ada", "siftd:write"): "none",
    ("bob", "siftd:read siftd:admin"): "any",
    ("bob", "siftd:admin"): "none",
}


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_what_siftd_cannot_erase_it_leaves_whole_and_says_why(tmp_path: Path) -> None:
    legacy, idx = tmp_path / "legacy.db", tmp_path / "index.db"
    meta = build_rich_v16_db(legacy)
    idx_rebuild.rebuild_index(index_path=idx, vault_dir=tmp_path / "vault", legacy_db=legacy, build_atlas=False)
    ctx = CallContext(idx, tmp_path / "vault", tmp_path / "tags", tmp_path / "vectors", legacy, device="hub")
    app = create_app(index_path=idx, vault_dir=ctx.vault_dir, accounts_dir=tmp_path / "accounts", legacy_db=legacy)
    with TestClient(app=app) as client:
        assert client.get("/api/v1/me").json() == {"name": None, "may": {"tag": True, "erase": "any", "project": "any"}}
        told = client.post(f"/api/v1/conversations/{meta['codex_legacy_id']}/erase", json={"agents": False})
        assert (told.status_code, told.json()["kind"]) == (409, "old_database")
        met = client.get(f"/api/v1/conversations/{meta['codex_legacy_id']}/erase").json()
        assert met == {"agents": 0, "also_kept_by": [], "refused": told.json()}
        codex = idx_query.resolve_session_id(idx, meta["codex_legacy_id"])
        assert codex and "`siftd db import`" in told.json()["error"]

        # Imported, it can be erased; siftd.db has the text until it is put away, and that is said
        import_old_database(ctx)
        done = client.post(f"/api/v1/conversations/{meta['codex_legacy_id']}/erase", json={})
        assert (done.status_code, done.json()["erased"], done.json()["in_old_database"]) == (200, [codex], [codex])
        idx_rebuild.rebuild_index(index_path=idx, vault_dir=ctx.vault_dir, legacy_db=legacy, build_atlas=False)
        assert idx_query.resolve_session_id(idx, meta["codex_legacy_id"]) is None
        legacy.unlink()
        done = client.post(f"/api/v1/conversations/{meta['unpriced_legacy_id']}/erase", json={}).json()
        assert (len(done["erased"]), done["in_old_database"]) == (1, [])
    shutil.rmtree(ctx.vault_dir)

    # Aider keeps every conversation of a folder in one file
    log = tmp_path / "repo" / ".aider.chat.history.md"
    log.parent.mkdir()
    vault = Vault(tmp_path / "vault", "laptop")
    here = replace(aider.HARNESS, discover=lambda _roots: iter([log]))
    chats = [f"\n# aider chat started at 2026-12-20 1{n}:00:00\n\n#### ask {n}\n\nanswer {n}\n" for n in range(3)]
    for there, captured in ((1, True), (3, False), (3, True)):  # also what no ingest has met yet
        log.write_text("".join(chats[:there]))
        if captured:
            capture_source(vault, aider.HARNESS, log, force=True)
            idx_rebuild.rebuild_index(index_path=idx, vault_dir=vault.root, build_atlas=False)
        rows = idx_query.list_conversations(idx, n=0)["conversations"]
        assert len(rows) == (there if captured else 1)
        if there == 1:
            continue
        before = _files(vault.root)
        with pytest.raises(CannotErase) as refused:
            erase_conversation(
                rows[0]["id"],
                index_path=idx,
                vault_dir=vault.root,
                accounts_dir=None,
                device="laptop",
                own_harnesses=lambda: [here],
            )
        assert (refused.value.kind, refused.value.total) == ("shared_log", 2) and _files(vault.root) == before


def test_what_was_said_just_now_is_erased_by_a_server_on_that_machine_too(tmp_path: Path) -> None:
    laptop, idx, config = _machine(tmp_path, "laptop", "one"), tmp_path / "index.db", tmp_path / "config.toml"
    config.write_text(f'[adapters.claude_code]\nlocations = ["{tmp_path / "logs"}"]\n')
    idx_rebuild.rebuild_index(index_path=idx, vault_dir=laptop.vault, build_atlas=False)
    with (tmp_path / "logs" / "both.jsonl").open("a") as log:
        log.write('{"type": "user", "uuid": "now", "message": {"content": "just now"}}\n')
    app = create_app(
        index_path=idx,
        vault_dir=laptop.vault,
        accounts_dir=tmp_path / "accounts",
        device="laptop",
        config_path=config,
    )
    with TestClient(app=app) as client:
        (row,) = idx_query.list_conversations(idx, n=0)["conversations"]
        done = client.post(f"/api/v1/conversations/{row['id']}/erase", json={}).json()
        assert (done["erased"], done["not_captured"]) == ([row["id"]], [])
    capture_source(Vault(laptop.vault, "laptop"), claude_code.HARNESS, tmp_path / "logs" / "both.jsonl", force=True)
    assert [line.data for line in Reader(laptop.vault).lines(Address("laptop", "claude_code/both"))] == [None, None]


def test_nobody_waits_for_a_survey_after_an_update(tmp_path: Path) -> None:
    """It is made beside whatever comes next, one at a time, and once more for what was updated meanwhile; after an
    update that failed there is none. It ends with the server, and by itself after so long."""
    said, go, pid = tmp_path / "said", tmp_path / "go", tmp_path / "pid"
    survey = (
        "import os, pathlib, time\n"
        f"said, go, pid = map(pathlib.Path, {[str(said), str(go), str(pid)]!r})\n"
        "pid.write_text(str(os.getpid()))\n"
        "said.open('a').write('<')\n"
        "while not go.exists(): time.sleep(0.01)\n"
        "said.open('a').write('>')"
    )

    def refresher(update: str = "", **how: Any) -> Refresher:
        commands = [[sys.executable, "-c", code] for code in (update, survey)]
        return Refresher(commands[0], rest=commands[1], quiet=0.01, **how)

    async def until(what: str) -> None:
        with anyio.fail_after(20):
            while not said.exists() or said.read_text() != what:
                await anyio.sleep(0.02)

    def ended() -> bool:
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(pid.read_text()), 0)
            return False
        return True

    async def scenario() -> None:
        async with (one := refresher()).running(None):
            assert await one.updated()
            await until("<")
            for _ in range(3):
                assert await one.updated()
            assert said.read_text() == "<" and not ended()
            go.touch()
            await until("<><>")
            await anyio.sleep(0.5)
            assert said.read_text() == "<><>"

            go.unlink()
            assert await one.updated()
            await until("<><><")
        assert ended()

        said.unlink()
        async with (failing := refresher("raise SystemExit(1)")).running(None):
            assert not await failing.updated()
            await anyio.sleep(0.3)
        assert not said.exists()

        async with (one := refresher(limit=4.0)).running(None):  # and an update goes well after it all the same
            assert await one.updated()
            await until("<")
            with anyio.fail_after(20):
                while not ended():
                    await anyio.sleep(0.05)
            assert await one.updated() and not one.failed
            await until("<<")

    with anyio.from_thread.start_blocking_portal() as portal:
        portal.call(_within, 60, scenario)


def test_a_server_ends_for_another_siftd_once_that_one_stands_there_and_starts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """And for nothing less: not while it is still being put there, nor for one that does not know the command, which
    the log says once. Where only the old one is gone, the new one may stand somewhere else."""
    fine, not_so = ([sys.executable, "-c", f"import sys; sys.exit({rc})"] for rc in (0, 2))

    async def ends(command: list[str], *looks: str | None) -> bool:
        """Whether the server is ended when it finds this at its ``looks``, and the last of it from then on."""
        over, looked = anyio.Event(), 0

        def look() -> str | None:
            nonlocal looked
            looked += 1
            if looked == len(looks) + 20:
                over.set()
            return looks[min(looked, len(looks)) - 1]

        async with (replaced := Replaced(command, every=0.001, look=look, end=over.set)).running(None):
            await over.wait()
        assert replaced.by_another is (looked < len(looks) + 20)
        return replaced.by_another

    async def scenario() -> None:
        for looks in (["old"], ["old", None, "ne", None, "old"], [None]):
            assert not await ends(fine, *looks)
        assert not caplog.records
        for looks in (["old", None, "ne", "new"], ["old", None]):
            assert await ends(fine, *looks)
            assert "starts anew" in caplog.records.pop().getMessage()
            for command in (not_so, ["/nowhere/siftd"]):
                assert not await ends(command, *looks)
                assert "restart siftd serve" in caplog.records.pop().getMessage() and not caplog.records

    with anyio.from_thread.start_blocking_portal() as portal:
        portal.call(_within, 60, scenario)


def test_what_cannot_say_itself_that_it_failed_the_server_says_in_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once, however often it is tried. One that fails by itself has its own line, which the server does not add to."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))

    async def scenario() -> None:
        killed = [sys.executable, "-c", "import os; os.kill(os.getpid(), 9)"]
        for command in (killed, ["/nowhere/siftd"], [sys.executable, "-c", "raise SystemExit(3)"]):
            async with (refresher := Refresher(command, quiet=0.001)).running(None):
                for _ in range(3):
                    assert not await refresher.updated()

    with journal.kept(), anyio.from_thread.start_blocking_portal() as portal:
        portal.call(_within, 60, scenario)
    runs = [journal.Ran.read(line) for line in log_file().read_text().splitlines()]
    assert [(run.what, run.ended, run.said) for run in runs if run] == [
        ("ingest", "failed", "it was ended by SIGKILL"),
        ("ingest", "failed", "it did not start: No such file or directory"),
    ]


def test_a_clock_takes_in_the_logs_of_this_machine_and_nobody_waits_for_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """They are captured first of all, so that the first index is made once, and each time an update follows. A push and
    an erasure go before a capture that takes long. What fails is said once, whichever file it met with this time."""
    ran, held, broken = tmp_path / "ran", tmp_path / "held", tmp_path / "broken"
    update = f"open({str(ran)!r}, 'a').write('u')"
    capture = (
        "import os, sys, time\n"
        f"open({str(ran)!r}, 'a').write('c')\n"
        f"while os.path.exists({str(held)!r}): time.sleep(0.01)\n"
        f"if os.path.exists({str(broken)!r}): sys.exit(f'may not open /vault/.tmp-{{os.getpid()}} (Read-only)')"
    )

    def refresher(every: float) -> Refresher:
        commands = [[sys.executable, "-c", code] for code in (update, capture)]
        return Refresher(commands[0], capture=commands[1], every=every, at_start=True, quiet=0.01)

    async def until(done: Callable[[], bool]) -> None:
        with anyio.fail_after(20):
            while not done():
                await anyio.sleep(0.02)

    def says(what: str) -> bool:
        return ran.exists() and ran.read_text() == what

    def told() -> list[str]:
        return [record.getMessage() for record in caplog.records if record.name == "siftd.serve"]

    async def scenario() -> None:
        async with refresher(0.05).running(None):
            await until(lambda: ran.exists() and len(ran.read_text()) >= 6)
        assert ran.read_text().startswith("cucucu") and not told()

        ran.unlink()
        async with (one := refresher(3600)).running(None):
            await until(lambda: says("cu"))
            one.pushed()
            await until(lambda: says("cuu"))

        ran.unlink()
        held.touch()
        async with (one := refresher(3600)).running(None):
            await until(lambda: says("c"))
            assert await one.updated() and says("cu")
            held.unlink()
            await until(lambda: says("cuu"))

        ran.unlink()
        broken.touch()
        async with (one := refresher(0.05)).running(None):
            await until(lambda: ran.exists() and len(ran.read_text()) >= 6)
            assert one.failed and len(told()) == 1 and "/vault/.tmp-" in told()[0]
            broken.unlink()
            await until(lambda: not one.failed)
            assert len(told()) == 2 and "again" in told()[1]

        ran.unlink()
        async with (one := refresher(0)).running(None):
            await until(lambda: says("u"))
            assert await one.updated() and says("uu")

    with anyio.from_thread.start_blocking_portal() as portal:
        portal.call(_within, 60, scenario)


def test_the_index_is_updated_once_for_pushes_that_come_together(tmp_path: Path) -> None:
    ran = tmp_path / "ran"
    write = f"import time; open({str(ran)!r}, 'a').write('x'); time.sleep(0.3)"

    async def until(runs: int) -> None:
        with anyio.fail_after(20):
            while not ran.exists() or len(ran.read_text()) < runs:
                await anyio.sleep(0.02)

    async def scenario() -> None:
        refresher = Refresher([sys.executable, "-c", write], quiet=0.15)
        async with refresher.running(None):
            for _ in range(5):
                refresher.pushed()
                await anyio.sleep(0.03)
            await until(1)
            refresher.pushed()  # while the first one runs
            await until(2)
            await anyio.sleep(0.8)
        assert ran.read_text() == "xx"

        # Pushes that never pause are not waited for for ever
        ran.unlink()
        refresher = Refresher([sys.executable, "-c", write], quiet=5, patience=0.1)
        async with refresher.running(None):
            refresher.pushed()
            await until(1)

        # One that failed is tried again by itself, and later each time
        ran.unlink()
        mended = tmp_path / "mended"
        failing = [sys.executable, "-c", f"{write}; import os; raise SystemExit(not os.path.exists({str(mended)!r}))"]
        refresher = Refresher(failing, at_start=True, quiet=0.01, again=(0.05, 0.1))
        app = create_app(index_path=tmp_path / "index.db", refresher=refresher)
        health = functools.partial(TestClient(app=app).get, "/api/v1/health")

        def listed() -> tuple[int, str | None]:  # there is no index, and it says what becomes of that
            answer = TestClient(app=app).get("/api/v1/conversations")
            return answer.status_code, answer.json().get("kind")

        assert "update_failed" not in health().json() and listed() == (503, "making_index")
        async with refresher.running(None):
            await until(3)
            assert (told := health().json())["update_failed"] is True and told["status"] == "ok"
            assert listed() == (503, "index_not_made")
            mended.touch()
            while refresher.failed:
                await anyio.sleep(0.02)
        assert "update_failed" not in health().json() and listed() == (503, None)

        # Whoever asks to be told waits for an update that began after they asked, however long pushes are waited for
        ran.unlink()
        async with (refresher := Refresher([sys.executable, "-c", write], quiet=60, patience=60)).running(None):
            refresher.pushed()
            await until_asleep()
            assert await refresher.updated() and ran.read_text() == "x"
            assert await refresher.updated() and ran.read_text() == "xx"
        async with (refresher := Refresher(["/nowhere/siftd"])).running(None):
            assert not await refresher.updated()

        # A server that stops does not leave them waiting, nor an update running that will not hear of it
        ran.unlink()
        deaf = "import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN)"
        slow = Refresher(
            [sys.executable, "-c", f"{deaf}; open({str(ran)!r}, 'w').write(str(os.getpid())); time.sleep(60)"],
            to_stop=0.2,
        )
        async with anyio.create_task_group() as asking:
            async with slow.running(None):
                asking.start_soon(slow.updated)
                await until(1)
        with pytest.raises(ProcessLookupError):
            os.kill(int(ran.read_text()), 0)

        # One that does not end is ended, and has failed
        ran.unlink()
        endless = f"import os, time; open({str(ran)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
        async with (refresher := Refresher([sys.executable, "-c", endless], limit=4.0)).running(None):
            assert not await refresher.updated()
            with pytest.raises(ProcessLookupError):
                os.kill(int(ran.read_text()), 0)

    async def until_asleep() -> None:
        await anyio.sleep(0.05)

    with anyio.from_thread.start_blocking_portal() as portal:
        portal.call(_within, 30, scenario)
