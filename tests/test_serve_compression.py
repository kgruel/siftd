"""The server gzips a large JSON body for a client that accepts it, and says so."""

from __future__ import annotations

import gzip

import pytest

pytest.importorskip("litestar")

pytestmark = pytest.mark.serve

from litestar.testing import TestClient

from siftd.serve.app import create_app
from conftest import make_db


@pytest.fixture
def client(tmp_path):
    convs = [{"external_id": f"c{i}", "prompt_text": "hello " * 20} for i in range(60)]
    db = make_db(tmp_path / "z.db", conversations=convs)
    with TestClient(create_app(db_path=db, auth_config=None)) as c:
        yield c


URL = "/api/v1/conversations?n=100&visible=opening,harness"


def test_a_client_that_accepts_gzip_gets_the_same_body_smaller(client):
    plain = client.get(URL, headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers
    zipped = client.get(URL, headers={"Accept-Encoding": "gzip"})
    assert zipped.headers["content-encoding"] == "gzip"
    assert zipped.headers["vary"].lower().find("accept-encoding") >= 0
    assert zipped.content == plain.content  # httpx undoes the encoding
    raw = client.build_request("GET", URL, headers={"Accept-Encoding": "gzip"})
    sent = client.send(raw, stream=True)
    packed = b"".join(sent.iter_raw())
    assert len(packed) < len(plain.content) / 2
    assert gzip.decompress(packed) == plain.content

