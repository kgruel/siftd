"""``fields=id`` answers the conversation list with ids alone; ``omit=token_coverage`` drops that field and its read."""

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
def listing(tmp_path):
    convs = [
        {"external_id": f"c{i}", "prompt_text": "needle here" if i % 2 else "plain words",
         "started_at": f"2024-01-{10 + i:02d}T10:00:00Z", "tool_name": "shell.execute" if i == 3 else None}
        for i in range(6)
    ]
    db = make_db(tmp_path / "f.db", conversations=convs)
    with closing(create_database(db)) as conn:
        ids = {external: cid for cid, external in conn.execute("SELECT id, external_id FROM conversations")}
        rebuild_fts_index(conn)
        conn.commit()
    with TestClient(create_app(db_path=db, auth_config=None)) as c:
        yield c, [ids[f"c{i}"] for i in range(6)]


def _ids(body):
    return [row["id"] for row in body["conversations"]]


def test_ids_only_is_the_full_lists_ids_in_its_order(listing):
    client, _ = listing
    full = client.get(f"{LIST}?n=1000&{FULL}").json()
    ids = client.get(f"{LIST}?n=1000&fields=id").json()
    assert ids["conversations"] == [{"id": i} for i in _ids(full)]
    assert len(_ids(ids)) == 6


def test_ids_only_follows_search_oldest_and_n(listing):
    client, ids = listing
    cases = {
        "search=needle": [ids[5], ids[3], ids[1]],
        "oldest=true": ids,
        "n=2": [ids[5], ids[4]],
        "search=needle&oldest=true&n=2": [ids[1], ids[3]],
    }
    for query, expected in cases.items():
        result = client.get(f"{LIST}?{query}&fields=id")
        assert result.status_code == 200
        assert _ids(result.json()) == expected, query


def test_ids_only_carries_no_row_fields(listing):
    client, _ = listing
    body = client.get(f"{LIST}?fields=id&visible=economy").json()
    assert all(c["check"] != "pricing-missing" for c in body.get("caveats", []))
    assert all(set(row) == {"id"} for row in body["conversations"])


def test_an_unknown_field_is_a_400(listing):
    client, _ = listing
    r = client.get(f"{LIST}?fields=workspace")
    assert r.status_code == 400 and "fields" in r.json()["error"]


def test_the_default_payload_has_no_ids_only_shape(listing):
    client, _ = listing
    row = client.get(LIST).json()["conversations"][0]
    assert {"id", "workspace", "model", "started_at", "prompts"} <= set(row)


def test_omit_token_coverage_drops_only_that_field(listing):
    client, _ = listing
    base = client.get(f"{LIST}?n=1000&{FULL}").json()["conversations"]
    omitted = client.get(f"{LIST}?n=1000&{FULL}&omit=token_coverage").json()["conversations"]
    assert all("token_coverage" in row for row in base)
    assert all("token_coverage" not in row for row in omitted)
    assert [{k: v for k, v in row.items() if k != "token_coverage"} for row in base] == omitted


def test_omit_skips_the_coverage_read(listing, monkeypatch):
    client, _ = listing
    import siftd.api.conversations as api

    def boom(*_a, **_k):
        raise AssertionError("token coverage was read")

    monkeypatch.setattr(api, "fetch_conversation_token_coverage", boom)
    assert client.get(f"{LIST}?omit=token_coverage").status_code == 200


def test_an_unknown_omit_is_a_400(listing):
    client, _ = listing
    assert client.get(f"{LIST}?omit=tags").status_code == 400
