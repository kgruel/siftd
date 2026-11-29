"""Routes the web UI's atlas and X-Ray read: per-turn metrics, the atlas, related, files and an unlogged search.

Each is read-only and owner-scoped, and none changes a default payload: the
detail without ``visible=metrics`` and the search without ``log`` answer exactly
as they did.
"""

import json

import pytest

pytest.importorskip("litestar")

pytestmark = pytest.mark.serve

from fakes.archive import build_archive
from litestar.testing import TestClient

from siftd.serve.app import create_app
from siftd.storage.sqlite import open_database
from siftd.storage.tags import apply_tag, get_or_create_tag


@pytest.fixture
def archive(tmp_path):
    """The tiny archive, its index where the server looks for one."""
    from siftd.paths import embeddings_db_path

    embed = embeddings_db_path()
    embed.parent.mkdir(parents=True, exist_ok=True)
    return build_archive(tmp_path, embed_db=embed)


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


def _dump(payload) -> str:
    return json.dumps(payload, sort_keys=True)
