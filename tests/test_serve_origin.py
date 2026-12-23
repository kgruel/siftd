"""A server without sign-in answers its own pages and programs, not the page of another site.

The rule itself (``siftd.serve.origin``) is checked over every combination of
who asks, by which name and how. That it stands in front of every route is
checked on the routes the app serves, not on a list of them, so a new one is
covered when it is added.
"""

import itertools
import re
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from siftd.serve.origin import configured_hosts, refusal

OURS = ["localhost", "LocalHost.", "siftd.localhost", "127.0.0.1", "192.168.1.5", "[::1]", "[fe80::1]", "siftd.lan"]
THEIRS = ["evil.example", "evillocalhost", "localhost.evil.example", "127.0.0.1.evil.example"]
THEIRS += ["siftd.lan.evil.example", "lan", "1", "", "[::1", "::1", "[::1]evil.example", "me@localhost", "evil.example/localhost"]
THEIRS += ["localhost evil.example", "127.0.0.1:80:80", "localhost,evil.example"]
READS, CHANGES = ["GET", "HEAD", "OPTIONS"], ["POST", "PUT", "DELETE", "PATCH"]


@pytest.mark.parametrize("at", OURS + THEIRS)
def test_a_page_of_another_site_neither_reads_nor_changes_anything(at):
    """``at`` is the name a request goes to, which whoever owns it may have pointed at this server.

    ``page`` is where the browser has the page open that sends it, and None a
    program. The headers are as browsers send them, those that name the site
    and those that do not. A page is kept from reading another origin's
    answers by the browser itself, so there a read may come in.
    """
    ports = ["", ":80", ":8484"]
    for page, port, page_port, method, says_site in itertools.product(
        [None, *OURS, *THEIRS], ports, ports, READS + CHANGES, [True, False],
    ):
        here, there = f"{at}{port}", f"{page}{page_port}"
        own = page is not None and here.lower() == there.lower()
        headers = {"host": here}
        if page is not None:
            if method in CHANGES:
                headers["origin"] = f"http://{there}"
            if says_site:
                headers["sec-fetch-site"] = "same-origin" if own else "cross-site"
        comes_in = refusal(method, headers, {"SIFTD.lan"}) is None
        assert comes_in is (at in OURS and (page is None or own or method in READS)), (method, headers)
        if at in OURS:
            assert refusal(method, headers, None) == refusal(method, headers, {"siftd.lan"})


@pytest.mark.parametrize(
    ("said", "comes_in"),
    [
        ({"sec-fetch-site": "none"}, True),  # typed by the person, or a bookmark
        ({"sec-fetch-site": "same-site"}, False),  # another port of localhost is the same site
        ({"origin": "null"}, False),  # a page in a sandbox, or one that says it wants to be nobody
        ({"sec-fetch-site": "cross-site", "origin": "http://siftd.lan"}, False),
        ({"sec-fetch-site": "same-origin", "origin": "http://dev.lan:3000"}, True),  # through a proxy
    ],
)
def test_the_site_is_what_the_browser_says(said, comes_in):
    assert (refusal("POST", {"host": "siftd.lan", **said}, {"siftd.lan"}) is None) is comes_in


def test_the_refusal_of_a_name_says_what_to_write_and_that_then_answers():
    """The name it says to write is one ``serve.hosts`` takes, and is enough, whatever port and case it was asked by."""
    why = refusal("GET", {"host": "Box.Lan:8484"}, ("127.0.0.1",))
    assert refusal("GET", {"host": "Box.Lan:8484"}, ()) == why
    said = re.search(r'hosts = \["(.+?)"\]', why or "")
    assert said, why
    assert refusal("GET", {"host": "Box.Lan:8484"}, configured_hosts([said[1]])) is None


@pytest.mark.parametrize("value", [None, [], ["siftd.lan"], ["box", "Siftd.Lan.", "10.0.0.5", "::1", "a_b"]])
def test_hosts_that_are_names_are_taken_as_they_are(value):
    assert configured_hosts(value) == tuple(value or ())


@pytest.mark.parametrize(
    "value",
    ["siftd.lan", True, {"siftd.lan": 1}, [1], [""], ["http://siftd.lan"], ["siftd.lan:8484"], ["*.lan"], ["a b"]],
)
def test_hosts_that_could_match_no_request_are_refused(value):
    with pytest.raises(ValueError, match=r"hosts must be a list of the names"):
        configured_hosts(value)


# --- over HTTP ---------------------------------------------------------------

OTHER_SITE = [
    {"Origin": "http://evil.example"},
    {"Origin": "http://localhost:3000"},
    {"Origin": "null"},
    {"Sec-Fetch-Site": "cross-site", "Origin": "http://evil.example"},
    {"Sec-Fetch-Site": "same-site"},
]


@pytest.fixture
def served(tmp_path):
    """``served(**kwargs)``: a client of an app with a database, and every (method, path) it serves."""
    pytest.importorskip("litestar")
    from litestar.testing import TestClient

    from siftd.serve.app import create_app
    from siftd.storage.sqlite import create_database

    db = tmp_path / "team.db"
    create_database(db).close()
    (tmp_path / "shell.html").write_text("<!doctype html>")

    def serve(**kwargs):
        app = create_app(db_path=db, ui_dir=tmp_path, hosts=("box.local",), rate_limit_per_minute=0, **kwargs)
        routes = {
            (method, re.sub(r"\{.*?\}", "x1", route.path))
            for route in app.routes
            for method in getattr(route, "methods", ())
        }
        return SimpleNamespace(
            db=db, client=TestClient(app, base_url="http://box.local:8484", raise_server_exceptions=False),
            changing=sorted(r for r in routes if r[0] in CHANGES), reading=sorted(r for r in routes if r[0] == "GET"),
        )

    return serve


def _stored(db: Path) -> str:
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(db)) as conn:
        return "\n".join(conn.iterdump())


@pytest.mark.serve
def test_no_route_changes_anything_for_a_page_of_another_site(served):
    site = served()
    assert {("POST", "/api/v1/push"), ("POST", "/tag")} <= set(site.changing)
    # What the routes take, so that only the refusal keeps it out: a tag queued for a session needs no conversation.
    queue, asks = "/api/v1/sessions/s1/tags", {"tags": ["later"]}
    with site.client as client:
        before = _stored(site.db)
        for (method, path), said in itertools.product([*site.changing, ("POST", queue)], OTHER_SITE):
            sent = client.request(method, path, headers=said, json=asks)
            assert (sent.status_code, "another site" in sent.json()["error"]) == (403, True), (method, path, said)
        assert _stored(site.db) == before

        for said in ({}, {"Origin": "http://box.local:8484"}, {"Sec-Fetch-Site": "same-origin"}):
            for method, path in site.changing:
                assert client.request(method, path, headers=said, content=b"{}").status_code != 403, (path, said)
        assert client.post(queue, json=asks, headers={"Origin": "http://box.local:8484"}).status_code == 200
        assert _stored(site.db) != before


@pytest.mark.serve
def test_no_route_answers_under_a_name_that_is_not_the_servers(served):
    site = served()
    with site.client as client:
        for method, path in site.changing + site.reading:
            sent = client.request(method, path, headers={"Host": "evil.example:8484"})
            assert (sent.status_code, 'hosts = ["evil.example"]' in sent.json()["error"]) == (403, True), (method, path)
        assert client.get("/api/v1/conversations").status_code == 200


@pytest.mark.serve
def test_with_sign_in_a_token_decides_and_nothing_else(served):
    """Nothing that changes something is served without one, so a page that has none is refused already."""
    site = served(auth_config={"static_token": "t0k"})
    strange = {"Host": "evil.example", "Origin": "http://elsewhere.example", "Sec-Fetch-Site": "cross-site"}
    with site.client as client:
        for method, path in site.changing:
            assert client.request(method, path, headers=strange, content=b"{}").status_code == 401, path
            signed_in = client.request(method, path, headers={**strange, "Authorization": "Bearer t0k"}, content=b"{}")
            assert signed_in.status_code not in (401, 403), path
        assert client.get("/api/v1/health", headers=strange).status_code == 200


@pytest.mark.serve
@pytest.mark.parametrize("which", ["push", "pull"])
def test_a_client_that_is_refused_is_told_why(which, served, test_db, monkeypatch):
    from siftd.api.sync import SyncError, sync_pull, sync_push
    from siftd.domain.sync import SyncRemote

    remote = SyncRemote(name="hub", path="http://siftd.lan:8484", host=None)
    with served().client as client:
        monkeypatch.setattr("httpx.Client", lambda **_kwargs: _Kept(client))
        with pytest.raises(SyncError, match=re.escape('hosts = ["siftd.lan"]')):
            sync_push(test_db, remote, push_all=True) if which == "push" else sync_pull(test_db, remote)


class _Kept:
    """The app's client where the sync code opens one of its own; it stays open when that is done with it."""

    def __init__(self, client):
        self.client = client

    def __enter__(self):
        return self.client

    def __exit__(self, *_exc):
        return None


# --- what `siftd serve` gives the rule -----------------------------------------


@pytest.mark.serve
@pytest.mark.parametrize("bound", [None, "siftd.internal"])
def test_siftd_serve_answers_to_the_machine_what_it_is_bound_to_and_what_is_configured(bound, monkeypatch, tmp_path):
    pytest.importorskip("litestar")
    uvicorn = pytest.importorskip("uvicorn")
    from litestar.testing import TestClient

    from siftd.cli import main

    config = tmp_path / "config.toml"
    config.write_text('[serve]\nhosts = ["siftd.lan"]\n')
    monkeypatch.setattr("siftd.config.config_file", lambda: config)
    answered = {}

    def serve_once(app, **_kwargs):
        with TestClient(app) as client:
            for host in ("localhost", socket.gethostname(), "siftd.lan", "siftd.internal", "evil.example"):
                answered[host] = client.get("/api/v1/health", headers={"Host": f"{host}:8484"}).status_code == 200

    monkeypatch.setattr(uvicorn, "run", serve_once)
    args = ["--db", str(tmp_path / "team.db"), "serve"]
    assert main([*args, "--host", bound, "--unsafe-public-no-auth"] if bound else args) == 0
    assert answered == {
        "localhost": True, socket.gethostname(): True, "siftd.lan": True,
        "siftd.internal": bound is not None, "evil.example": False,
    }

    config.write_text('[serve]\nhosts = "siftd.lan"\n')
    monkeypatch.setattr(uvicorn, "run", lambda *_a, **_k: pytest.fail("started with hosts it cannot use"))
    assert main(args) == 1
