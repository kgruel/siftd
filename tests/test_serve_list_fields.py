"""``fields=id`` on the conversation list answers the ids alone, in the order the full list has."""

from __future__ import annotations

from contextlib import closing

import pytest

pytest.importorskip("litestar")

pytestmark = pytest.mark.serve

from conftest import make_db
from litestar.testing import TestClient

from siftd.serve.app import create_app
from siftd.storage.fts import rebuild_fts_index
from siftd.storage.sqlite import create_database

LIST = "/api/v1/conversations"
FULL = "visible=opening,harness,lineage,timing,economy"


@pytest.fixture
def client(tmp_path):
    convs = [
        {"external_id": f"c{i}", "prompt_text": "needle here" if i % 2 else "plain words",
         "started_at": f"2024-01-{10 + i:02d}T10:00:00Z", "tool_name": "shell.execute" if i == 3 else None}
        for i in range(6)
    ]
    db = make_db(tmp_path / "f.db", conversations=convs)
    with closing(create_database(db)) as conn:
        rebuild_fts_index(conn)
        conn.commit()
    with TestClient(create_app(db_path=db, auth_config=None)) as c:
        yield c


def _ids(body):
    return [row["id"] for row in body["conversations"]]


def test_ids_only_is_the_full_lists_ids_in_its_order(client):
    full = client.get(f"{LIST}?n=1000&{FULL}").json()
    ids = client.get(f"{LIST}?n=1000&fields=id").json()
    assert ids["conversations"] == [{"id": i} for i in _ids(full)]
    assert len(_ids(ids)) == 6


def test_ids_only_follows_search_oldest_and_n(client):
    for query in ("search=needle", "oldest=true", "n=2", "search=needle&oldest=true&n=2"):
        full = client.get(f"{LIST}?{query}&n=1000" if "n=" not in query else f"{LIST}?{query}").json()
        ids = client.get(f"{LIST}?{query}&fields=id" + ("" if "n=" in query else "&n=1000")).json()
        assert _ids(ids) == _ids(full), query
    assert 0 < len(_ids(client.get(f"{LIST}?search=needle&fields=id").json())) < 6


def test_ids_only_carries_no_row_fields(client):
    body = client.get(f"{LIST}?fields=id&visible=economy").json()
    assert all(c["check"] != "pricing-missing" for c in body.get("caveats", []))
    assert all(set(row) == {"id"} for row in body["conversations"])


def test_an_unknown_field_is_a_400(client):
    r = client.get(f"{LIST}?fields=workspace")
    assert r.status_code == 400 and "fields" in r.json()["error"]


def test_the_default_payload_has_no_ids_only_shape(client):
    row = client.get(LIST).json()["conversations"][0]
    assert {"id", "workspace", "model", "started_at", "prompts"} <= set(row)
