"""Routes the web UI's atlas and X-Ray read: per-turn metrics, the atlas, related, files and an unlogged search.

Each is read-only and owner-scoped, and none changes a default payload: the
detail without ``visible=metrics`` and the search without ``log`` answer exactly
as they did.
"""

import pytest

pytest.importorskip("litestar")

pytestmark = pytest.mark.serve

from fakes.archive import build_archive
from litestar.testing import TestClient

from siftd.serve.app import create_app
from siftd.storage.sqlite import open_database
from siftd.storage.tags import apply_tag, get_or_create_tag


@pytest.fixture
def archive():
    """The tiny archive as the configured database, with its paired index where the server looks for one."""
    from siftd.paths import db_path, embeddings_db_path

    embed = embeddings_db_path()
    for directory in (db_path().parent, embed.parent):
        directory.mkdir(parents=True, exist_ok=True)
    arch = build_archive(db_path().parent, embed_db=embed)
    assert arch.db == db_path()
    return arch


@pytest.fixture
def client(archive):
    with TestClient(create_app(db_path=archive.db, auth_config=None), raise_server_exceptions=False) as c:
        yield c


def _strip_metrics(conversation: dict) -> dict:
    out = {k: v for k, v in conversation.items() if k != "turn_metrics"}
    out["turns"] = [
        {**t, "narrative": [{k: v for k, v in b.items() if k != "tags"} for b in t["narrative"]]}
        for t in conversation["turns"]
    ]
    return out


class TestMetrics:
    def test_the_default_detail_is_unchanged_and_metrics_only_adds(self, archive, client):
        cid = archive.ids["lighthouse0"]
        conn = open_database(archive.db)
        call = conn.execute("SELECT id FROM events WHERE conversation_id = ? AND kind = 'tool_call'", (cid,)).fetchone()[0]
        apply_tag(conn, "tool_call", call, get_or_create_tag(conn, "shell:file"))
        conn.commit()
        conn.close()

        plain = client.get(f"/api/v1/conversations/{cid}")
        metrics = client.get(f"/api/v1/conversations/{cid}", params={"visible": "metrics"})
        assert plain.status_code == metrics.status_code == 200
        assert b'"turn_metrics"' not in plain.content and b'"tags":["shell' not in plain.content
        body = metrics.json()["conversation"]
        assert set(body) - set(plain.json()["conversation"]) == {"turn_metrics"}
        assert _strip_metrics(body) == plain.json()["conversation"]
        rows = body["turn_metrics"]["rows"]
        assert [r["turn"] for r in rows] == [0, 1]
        tagged = [b["tags"] for t in body["turns"] for b in t["narrative"] if b["type"] == "tool_call"]
        assert ["shell:file"] in tagged and all(isinstance(t, list) for t in tagged)

    def test_lineage_and_metrics_are_honoured_together(self, archive, client):
        cid = archive.ids["lighthouse1"]
        body = client.get(f"/api/v1/conversations/{cid}", params={"visible": "lineage,metrics"}).json()["conversation"]
        assert body["parent_id"] == archive.ids["lighthouse0"]
        assert "turn_metrics" in body

    def test_metrics_cover_every_turn_of_a_window(self, archive, client):
        cid = archive.ids["orchard3"]
        r = client.get(f"/api/v1/conversations/{cid}", params={
            "visible": "metrics", "anchor": "at_turn", "anchor_value": "1",
        })
        body = r.json()["conversation"]
        assert len(body["turns"]) == 1
        assert len(body["turn_metrics"]["rows"]) == 2


@pytest.fixture(autouse=True)
def _fresh_atlas_memory():
    from siftd.api.atlas import clear_atlas_cache

    clear_atlas_cache()
    yield
    clear_atlas_cache()


@pytest.fixture
def backend():
    """A usable embedding backend, which the atlas and related need as search does; ``backend.undo()`` takes it away."""
    from fakes.embedding_corpus import use_backend
    from fakes.embeddings import FakeBackend

    with pytest.MonkeyPatch.context() as mp:
        use_backend(mp, FakeBackend())
        yield mp


@pytest.mark.usefixtures("backend")
class TestAtlas:
    def test_the_sheet_has_the_wires_shape(self, archive, client):
        r = client.get("/api/v1/atlas")
        assert r.status_code == 200
        body = r.json()
        assert list(body) == ["status", "index", "layout", "points", "clusters", "unplaced"]
        assert body["status"] == "ready"
        assert set(body["index"]) == {"built_at", "model", "dimension", "conversations_indexed",
                                      "conversations_empty", "conversations_total", "chunks"}
        index = body["index"]
        assert index["conversations_indexed"] + index["conversations_empty"] <= index["conversations_total"]
        assert set(body["layout"]) == {"method", "version", "k", "epochs", "seed", "survey", "surveyed_at",
                                       "placed_later", "neighbours_kept"}
        points = body["points"]
        assert list(points) == ["ids", "x", "y", "cluster", "nn"]
        n = len(archive.ids)
        assert [len(points[k]) for k in ("ids", "x", "y", "cluster")] == [n] * 4 and len(points["nn"]) == 3 * n
        assert all(-1 <= v <= 1 for v in points["x"] + points["y"])
        place = body["clusters"][0]
        assert list(place) == ["id", "size", "name", "terms", "workspace", "harness", "centre", "exemplars"]
        assert set(place["workspace"]) == {"name", "path", "share"} and set(place["harness"]) == {"name", "share"}
        assert body["unplaced"] == {"count": 0, "ids": []}
        assert client.get("/api/v1/atlas").content == r.content

    def test_no_index_is_a_200_with_a_hint(self, archive, client):
        archive.embed_db.unlink()
        r = client.get("/api/v1/atlas")
        assert r.status_code == 200
        body = r.json()
        assert (body["status"], body["hint"], body["index"], body["layout"]) == ("no_index", "siftd embed", None, None)
        assert body["points"] == {"ids": [], "x": [], "y": [], "cluster": [], "nn": []}
        assert body["clusters"] == [] and body["unplaced"]["count"] == len(archive.ids)

    def test_the_index_lists_the_new_routes(self, client):
        paths = {e["path"] for e in client.get("/api/v1").json()["endpoints"]}
        assert {"/api/v1/atlas", "/api/v1/conversations/{id}/related"} <= paths

    def test_an_alternate_database_never_opens_the_configured_index(self, tmp_path):
        from siftd.paths import embeddings_db_path

        configured = embeddings_db_path()
        configured.parent.mkdir(parents=True, exist_ok=True)
        configured.write_bytes(b"unrelated index")
        alternate = build_archive(tmp_path, embed_db=tmp_path / "alternate-embeddings.db")
        with TestClient(create_app(db_path=alternate.db, auth_config=None), raise_server_exceptions=False) as c:
            atlas = c.get("/api/v1/atlas")
            related = c.get(f"/api/v1/conversations/{alternate.ids['orchard0']}/related")
        assert atlas.status_code == related.status_code == 200
        body = atlas.json()
        hint = "configure db.path and embed.db_path for this corpus"
        assert (body["status"], body["hint"], body["index"]) == ("no_index", hint, None)
        assert body["unplaced"]["count"] == len(alternate.ids)
        assert (related.json()["status"], related.json()["related"]) == ("no_index", [])

    def test_with_embeddings_off_there_is_no_atlas_and_no_related(self, archive, client, backend):
        from siftd.config import set_config

        backend.undo()
        set_config("embed.backend", "off")
        body = client.get("/api/v1/atlas").json()
        hint = "configure embed.backend and run 'siftd embed'"
        assert (body["status"], body["hint"], body["index"], body["layout"]) == ("no_index", hint, None, None)
        assert body["points"]["ids"] == [] and body["unplaced"]["count"] == len(archive.ids)
        related = client.get(f"/api/v1/conversations/{archive.ids['orchard0']}/related").json()
        assert (related["status"], related["related"]) == ("no_index", [])


@pytest.mark.usefixtures("backend")
class TestRelated:
    def test_neighbours_with_kin_flagged_or_left_out(self, archive, client):
        cid = archive.ids["lighthouse1"]
        body = client.get(f"/api/v1/conversations/{cid}/related").json()
        assert list(body) == ["id", "status", "basis", "index", "related", "dropped"]
        assert body["id"] == cid and body["status"] == "ready" and len(body["related"]) == 12
        assert body["basis"] == "conversation-mean-centred" and body["dropped"] == {"duplicate": 0}
        assert all(list(row) == ["id", "score", "kin"] for row in body["related"])
        assert {row["id"]: row["kin"] for row in body["related"] if row["kin"]} == {
            archive.ids["lighthouse0"]: "parent",
            archive.ids["lighthouse2"]: "sibling",
            archive.ids["lighthouse3"]: "sibling",
        }
        short = client.get(f"/api/v1/conversations/{cid}/related", params={"n": 3, "kin": "exclude"}).json()
        assert len(short["related"]) == 3 and all(row["kin"] is None for row in short["related"])

    def test_an_unknown_id_is_404_and_bad_knobs_400(self, archive, client):
        assert client.get("/api/v1/conversations/NOPE/related").status_code == 404
        cid = archive.ids["orchard0"]
        assert client.get(f"/api/v1/conversations/{cid}/related", params={"n": 51}).status_code == 400
        assert client.get(f"/api/v1/conversations/{cid}/related", params={"kin": "only"}).status_code == 400

    def test_no_vectors_is_a_200_with_a_status(self, archive, client):
        archive.embed_db.unlink()
        body = client.get(f"/api/v1/conversations/{archive.ids['orchard0']}/related").json()
        assert (body["status"], body["related"]) == ("no_index", [])


class TestFiles:
    def test_a_conversations_files_have_the_wires_shape(self, archive, client, monkeypatch):
        from siftd.api import files

        files.clear_files_cache()
        monkeypatch.setattr(files, "WAIT_SECONDS", 30)
        cid = archive.ids["lighthouse0"]
        body = client.get(f"/api/v1/conversations/{cid}/files").json()
        assert list(body) == ["id", "files", "shared", "shared_status", "coverage"]
        assert body["id"] == cid and body["shared_status"] == "ready"
        lamp = next(f for f in body["files"] if f["basename"] == "lamp.py")
        assert list(lamp) == ["path", "basename", "ops", "turns", "first_at", "last_at"]
        assert lamp["ops"] == {"r": 1, "e": 1, "w": 0} and lamp["turns"] == [0, 1]
        assert all(list(s) == ["id", "files", "paths", "last_at"] for s in body["shared"])
        assert body["coverage"] == {"harness": "claude_code", "recorded": True, "note": None}
        codex = client.get(f"/api/v1/conversations/{archive.ids['orchard0']}/files").json()
        assert codex["files"] == [] and codex["coverage"]["recorded"] is False
        assert codex["coverage"]["shell_commands"] == 1
        assert codex["coverage"]["unnamed_file_calls"] == 0

    def test_an_unknown_id_is_404(self, client):
        assert client.get("/api/v1/conversations/NOPE/files").status_code == 404


def _rows(db, table: str) -> int:
    import sqlite3

    conn = sqlite3.connect(db)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


class TestSearchLog:
    @pytest.fixture(autouse=True)
    def _log_on(self, monkeypatch):
        """Capture is opt-in (``search.log``, default false since 0.15.0); ``log=false`` matters when it is on."""
        monkeypatch.setattr("siftd.config.get_search_log_enabled", lambda: True)

    def test_log_false_runs_the_search_and_records_nothing(self, archive, client):
        from contextlib import closing

        from siftd.storage.fts import rebuild_fts_index

        before = _rows(archive.db, "search_events")
        unindexed = client.get("/api/v1/search", params={"q": "lamp", "mode": "fts"})
        assert unindexed.status_code == 200 and unindexed.json()["results"] == []
        assert _rows(archive.db, "search_events") == before + 1

        with closing(open_database(archive.db)) as conn:
            rebuild_fts_index(conn)
            conn.commit()
        r = client.get("/api/v1/search", params={"q": "lamp", "mode": "fts", "log": "false"})
        assert r.status_code == 200
        result_ids = {row["conversation_id"] for row in r.json()["results"]}
        assert archive.ids["lighthouse0"] in result_ids
        assert _rows(archive.db, "search_events") == before + 1
        assert client.get("/api/v1/search", params={"q": "lamp", "mode": "fts"}).status_code == 200
        assert _rows(archive.db, "search_events") == before + 2

    def test_a_windowed_refetch_is_not_another_open(self, archive, client):
        from siftd.storage.search_log import SearchEventFingerprint, record_search

        cid = archive.ids["orchard1"]
        conn = open_database(archive.db)
        record_search(conn, query="orchard", issuer="web", fingerprint=SearchEventFingerprint(fp_mode="fts"),
                      executed_mode="fts", result_ids=[cid], result_count=1, commit=True)
        conn.close()
        before = _rows(archive.db, "search_opens")
        windowed = client.get(f"/api/v1/conversations/{cid}", params={"anchor": "at_turn", "anchor_value": "1"})
        assert windowed.status_code == 200
        assert _rows(archive.db, "search_opens") == before
        assert client.get(f"/api/v1/conversations/{cid}").status_code == 200
        assert _rows(archive.db, "search_opens") == before + 1
