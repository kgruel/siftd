import asyncio
import builtins
import json
from datetime import date
from types import SimpleNamespace

import pytest

pytest.importorskip("litestar")

pytestmark = pytest.mark.serve

from litestar.response import Response

from siftd.dateparse import parse_date
from siftd.serve import routes


def _unwrap(out):
    """Unwrap a route return value: dicts pass through, Response content is returned."""
    if isinstance(out, Response):
        content = out.content
        if isinstance(content, (bytes, bytearray)):
            return json.loads(content)
        return content
    return out


def _run(result):
    # Most routes are sync now (threadpool via sync_to_thread); body-reading
    # handlers (tag_write/session_queue/push) stay async and return coroutines.
    if asyncio.iscoroutine(result):
        return asyncio.run(result)
    return result


def test_index_lists_core_endpoints():
    out = _run(routes.index.fn())
    assert out["service"] == "siftd"
    assert any(e["path"] == "/api/v1/health" for e in out["endpoints"])


def test_dispatch_wrappers_forward_params(monkeypatch, tmp_path):
    seen = []

    def fake_dispatch(path, method, fn, params, render_method, db, render_context=None, *, fidelity=None):
        seen.append((path, method, render_method, params, db))
        return {"ok": True}

    monkeypatch.setattr(routes, "_dispatch", fake_dispatch)
    db = tmp_path / "team.db"
    req = SimpleNamespace()  # no auth middleware installed

    _run(routes.stats_route.fn(req, db))
    _run(routes.workspaces_route.fn(req, db, n=7))
    _run(routes.tags_route.fn(req, db, since="7d", before="today", visible=None))
    _run(routes.export_route.fn(req, db, n=1))
    _run(routes.conversation_detail.fn(req, db, id="abc", include_thinking=True, include_tool_content=True, tool_filter="shell"))
    _run(routes.conversation_list.fn(req, db, n=5, oldest=True))
    assert seen[0][0] == "/api/v1/stats"
    # conversation_detail now passes the detail template path so _dispatch's
    # OpSpec lookup resolves the conversations-detail spec.
    assert any(p == "/api/v1/conversations/{id}" and prm["id"] == "abc" for p, _, _, prm, _ in seen)
    # Date params reach the API layer resolved, not as the caller typed them —
    # serve parses at its boundary the way argparse does for the CLI (#32).
    tags_params = next(prm for p, _, _, prm, _ in seen if p == "/api/v1/tags")
    assert tags_params["since"] == parse_date("7d")
    assert tags_params["before"] == date.today().isoformat()


_UNSET = object()


class _Req:
    def __init__(self, body: bytes, headers=None, user=_UNSET, client=None):
        self._body = body
        self.headers = headers or {}
        if user is not _UNSET:
            self.user = user
        self.client = client
        # The push route serializes writers with a per-app lock; a fresh state
        # per request keeps each asyncio.run() in this module to its own loop.
        self.app = SimpleNamespace(state={})

    async def body(self):
        return self._body

    async def stream(self):
        yield self._body


def test_tag_write_route_error_paths(monkeypatch, tmp_path):
    conn = SimpleNamespace(commit=lambda: None, close=lambda: None)
    monkeypatch.setattr("siftd.storage.sqlite.open_database", lambda _p: conn)

    # Missing entity_id/last
    req = _Req(json.dumps({"action": "apply", "tags": ["t"]}).encode())
    out = _unwrap(_run(routes.tag_write_route.fn(req, tmp_path / "db.db")))
    assert out["error"] == "entity_id or last required"

    # No matching entities
    monkeypatch.setattr("siftd.api.conversations.resolve_entity_id", lambda *a, **k: None)
    req2 = _Req(json.dumps({"action": "apply", "tags": ["t"], "entity_id": "x"}).encode())
    out2 = _unwrap(_run(routes.tag_write_route.fn(req2, tmp_path / "db.db")))
    assert out2["error"] == "no matching entities found"


def test_push_and_pull_light_paths(monkeypatch, tmp_path):
    db = tmp_path / "team.db"

    # push invalid tiny body
    tiny = _Req(b"short")
    bad = _run(routes.push.fn(tiny, db))
    assert bad.status_code == 400

    # push success path with mocks
    received_kwargs: dict = {}

    def _fake_receive(*a, **k):
        # The push no longer passes rebuild_fts: merged content is indexed by the merge.
        received_kwargs.update(k)
        return {"status": "created", "conversations": 2}

    monkeypatch.setattr("siftd.api.receive.receive_database", _fake_receive)
    monkeypatch.setattr(routes, "_get_push_identity", lambda _r: "u")
    monkeypatch.setattr(routes, "_record_push_log", lambda *a, **k: None)
    # The stats cache is refreshed off the response path: the push schedules it
    # rather than paying an O(corpus) sweep inline.
    scheduled = []
    monkeypatch.setattr("siftd.api.stats.schedule_stats_refresh", scheduled.append)
    ok_req = _Req(b"x" * 32, client=SimpleNamespace(host="127.0.0.1"))
    ok = _run(routes.push.fn(ok_req, db))
    assert ok.status_code == 201
    assert "rebuild_fts" not in received_kwargs
    assert scheduled == [db]

    # pull empty slice path
    monkeypatch.setattr("siftd.api.slice.slice_database", lambda **k: {"conversations": 0})
    pull = _run(routes.pull.fn(SimpleNamespace(), db, dry_run=0))
    assert pull.status_code == 200
    assert pull.headers["X-Siftd-Conversations"] == "0"


def test_search_route_importerror_and_dispatch_error(monkeypatch, tmp_path):
    db = tmp_path / "db.db"

    real_import = builtins.__import__

    def fake_import(name, *a, **k):
        if name.startswith("siftd.api.search"):
            raise ImportError("no embed")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    r1 = _run(routes.search_route.fn(SimpleNamespace(), db, q="hi", mode="fts"))
    assert r1.status_code == 501

    monkeypatch.setattr(builtins, "__import__", real_import)
    monkeypatch.setattr(routes, "_dispatch", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r2 = _run(routes.search_route.fn(SimpleNamespace(), db, q="hi", mode="fts"))
    assert r2.status_code == 500


def test_health_existing_db_and_pull_nonempty(monkeypatch, tmp_path):
    db = tmp_path / "team.db"
    db.write_bytes(b"x")

    class _Conn:
        def execute(self, _sql):
            return SimpleNamespace(fetchone=lambda: [3])

        def close(self):
            return None

    monkeypatch.setattr("siftd.api.serve_status.open_database", lambda *_a, **_k: _Conn())
    h = _run(routes.health.fn(db))
    assert h["conversations"] == 3 and h["db_size_bytes"] > 0

    def fake_slice(**kwargs):
        kwargs["target_path"].write_bytes(b"abc")
        return {"conversations": 2}

    monkeypatch.setattr("siftd.api.slice.slice_database", fake_slice)
    resp = _run(routes.pull.fn(SimpleNamespace(), db, dry_run=0))
    # File response: status_code is None until ASGI dispatch; check the header
    assert resp.headers["X-Siftd-Conversations"] == "2"


def test_tag_write_rename_delete_remove_apply_paths(monkeypatch, tmp_path):
    from siftd.api.tags import ApplyResult, ApplyTagOutcome, DeleteResult, RenameResult

    # rename and delete — patch the new safe wrappers called by tag_write_route
    monkeypatch.setattr(
        "siftd.api.tags.rename_tag_safe",
        lambda *, db_path, old_name, new_name, owner=None: RenameResult(status="renamed", old_name=old_name, new_name=new_name),
    )
    monkeypatch.setattr(
        "siftd.api.tags.delete_tag_safe",
        lambda *, db_path, tag_name, owner=None: DeleteResult(status="deleted", tag_name=tag_name),
    )
    monkeypatch.setattr("siftd.api.stats.get_stats", lambda **k: (_ for _ in ()).throw(RuntimeError("cache")))

    assert _run(routes.tag_write_route.fn(_Req(json.dumps({"action": "rename", "old_name": "a", "new_name": "b"}).encode()), tmp_path / "db.db"))["status"] == "renamed"
    assert _run(routes.tag_write_route.fn(_Req(json.dumps({"action": "delete", "tag_name": "x"}).encode()), tmp_path / "db.db"))["status"] == "deleted"

    # remove path — patch apply_tags directly (owns DB lifecycle + all remove logic)
    monkeypatch.setattr(
        "siftd.api.tags.apply_tags",
        lambda *, db_path, tags, entity_type, entity_id=None, last=None, owner=None, remove=False: ApplyResult(
            action="remove",
            results=[
                ApplyTagOutcome(tag="t1", status="not_found", count=0),
                ApplyTagOutcome(tag="t2", status="removed", count=1),
            ],
            target_count=1,
            entity_type=entity_type,
            resolved_entity_id=entity_id,
        ),
    )
    out_r = _run(routes.tag_write_route.fn(_Req(json.dumps({"action": "remove", "tags": ["t1", "t2"], "entity_id": "cid"}).encode()), tmp_path / "db.db"))
    assert out_r["action"] == "remove" and len(out_r["results"]) == 2

    # apply path via last_n — patch apply_tags for apply action
    monkeypatch.setattr(
        "siftd.api.tags.apply_tags",
        lambda *, db_path, tags, entity_type, entity_id=None, last=None, owner=None, remove=False: ApplyResult(
            action="apply",
            results=[ApplyTagOutcome(tag="t", status="applied", count=1)],
            target_count=2,
            entity_type=entity_type,
            resolved_entity_id=None,
        ),
    )
    out_a = _run(routes.tag_write_route.fn(_Req(json.dumps({"action": "apply", "tags": ["t"], "last": 2}).encode()), tmp_path / "db.db"))
    assert out_a["results"][0]["count"] == 1


def test_search_success_and_identity_exception_paths(monkeypatch, tmp_path):
    db = tmp_path / "db.db"
    monkeypatch.setattr(routes, "_dispatch", lambda *a, **k: {"ok": True})
    out = _run(routes.search_route.fn(SimpleNamespace(), db, q="hi", mode="fts"))
    assert out == {"ok": True}

    class _BadUser:
        @property
        def user(self):
            raise RuntimeError("no user")

    req2 = _BadUser()
    req2.headers = {}
    assert routes._get_push_identity(req2) == "anonymous"
    assert routes._get_push_identity(SimpleNamespace(user=SimpleNamespace(sub="anonymous"), headers={})) == "anonymous"
