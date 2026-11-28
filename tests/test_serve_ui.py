"""Tests for the prebuilt web UI: its static host and the row data it asks for.

``siftd serve --ui DIR`` serves an Exact build at ``/`` (``serve/ui_static.py``);
the UI's list of conversations asks for ``?visible=opening,harness`` so each row
has a human handle and the tool that produced it. Both are opt-in: the default
server and the default list payload must stay exactly as they were.
"""

import json

import pytest

pytest.importorskip("litestar")

pytestmark = pytest.mark.serve

from litestar.testing import TestClient

from siftd.serve.app import create_app
from siftd.storage.queries import fetch_harness_names, fetch_opening_prompt_texts
from siftd.storage.sqlite import (
    create_database,
    get_or_create_harness,
    get_or_create_model,
    get_or_create_provider,
    get_or_create_workspace,
    insert_conversation,
    insert_prompt,
    insert_prompt_content,
    insert_response,
    insert_response_content,
)

SHELL = "<!doctype html><title>ui</title><div id=exact-root></div>"


@pytest.fixture
def ui_dir(tmp_path):
    """A minimal stand-in for an Exact build: the files the static rule reads."""
    root = tmp_path / "dist"
    (root / "assets" / "fonts").mkdir(parents=True)
    (root / "shell.html").write_text(SHELL)
    (root / "index.html").write_text(SHELL)
    (root / "app.js").write_text("export {};")
    (root / "style.css").write_text("body{}")
    (root / "fragment-CCJ2nEXq.js").write_text("export {};")
    (root / "markdown.wasm").write_bytes(b"\0asm\1\0\0\0")
    (root / "assets" / "fonts" / "Mono.ttf").write_bytes(b"\0\1\0\0")
    (root / ".exact-build.json").write_text("{}")
    (root / "routes.json").write_text(json.dumps({"routes": [
        {"name": "home", "pattern": "/", "render": "client", "notfound": False},
        {"name": "conv", "pattern": "/c/:id", "render": "client", "notfound": False},
        {"name": "notfound", "pattern": "", "render": "client", "notfound": True},
    ]}))
    return root


@pytest.fixture
def team_db(tmp_path):
    path = tmp_path / "team.db"
    create_database(path).close()
    return path


@pytest.fixture
def client(team_db, ui_dir):
    app = create_app(db_path=team_db, auth_config=None, ui_dir=ui_dir)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


class TestStaticHost:
    def test_root_and_route_paths_serve_the_shell(self, client):
        for path in ("/", "/c/01ABC", "/c/01ABC/"):
            r = client.get(path)
            assert r.status_code == 200, path
            assert r.text == SHELL
            assert r.headers["content-type"].startswith("text/html")

    def test_files_are_served_with_types_a_browser_accepts(self, client):
        # A module script or a wasm module served as the wrong type is refused.
        expected = {
            "/app.js": "text/javascript",
            "/style.css": "text/css",
            "/routes.json": "application/json",
            "/markdown.wasm": "application/wasm",
            "/assets/fonts/Mono.ttf": "font/ttf",
        }
        for path, media_type in expected.items():
            r = client.get(path)
            assert r.status_code == 200, path
            assert r.headers["content-type"].startswith(media_type), path

    def test_fingerprinted_chunks_cache_forever_and_the_rest_revalidate(self, client):
        assert "immutable" in client.get("/fragment-CCJ2nEXq.js").headers["cache-control"]
        assert client.get("/app.js").headers["cache-control"] == "no-cache"
        assert client.get("/").headers["cache-control"] == "no-cache"

    def test_an_unknown_page_is_404_with_the_shell_for_a_browser(self, client):
        r = client.get("/nowhere", headers={"accept": "text/html"})
        assert r.status_code == 404
        assert r.text == SHELL  # the client draws its own not-found page

    def test_an_unknown_path_is_plain_404_for_a_program(self, client):
        r = client.get("/nowhere.js")
        assert r.status_code == 404
        assert r.json() == {"error": "not found"}

    def test_an_unknown_api_path_never_answers_with_the_shell(self, client):
        r = client.get("/api/v1/nowhere", headers={"accept": "text/html"})
        assert r.status_code == 404
        assert SHELL not in r.text

    @pytest.mark.parametrize("path", [
        "/.exact-build.json",       # the build's own bookkeeping
        "/assets/../../team.db",    # out of the directory
        "/%2e%2e/team.db",
        "/assets/fonts",            # a directory, not a file
    ])
    def test_only_files_inside_the_build_are_served(self, client, path):
        assert client.get(path).status_code == 404

    def test_the_api_and_the_builtin_static_files_are_unaffected(self, client):
        assert client.get("/api/v1/health").json()["status"] == "ok"
        assert client.get("/static/siftd.css").status_code == 200

    def test_a_directory_that_is_not_a_build_fails_at_startup(self, team_db, tmp_path):
        with pytest.raises(ValueError, match="not a built web UI"):
            create_app(db_path=team_db, auth_config=None, ui_dir=tmp_path / "missing")

    def test_a_rebuilt_routes_file_is_picked_up_without_a_restart(self, client, ui_dir):
        assert client.get("/later", headers={"accept": "text/html"}).status_code == 404
        (ui_dir / "routes.json").write_text(json.dumps({"routes": [
            {"name": "later", "pattern": "/later", "render": "client", "notfound": False},
        ]}))
        assert client.get("/later").status_code == 200


class TestContentSecurityPolicy:
    def test_wasm_is_admitted_only_when_the_ui_is_served(self, team_db, ui_dir):
        """The UI's Markdown engine is a same-origin wasm module; nothing else needs it."""
        with TestClient(create_app(db_path=team_db, auth_config=None, ui_dir=ui_dir)) as c:
            csp = c.get("/").headers["content-security-policy"]
            assert "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval';" in csp
            assert "'unsafe-eval'" not in csp.replace("'wasm-unsafe-eval'", "")
        with TestClient(create_app(db_path=team_db, auth_config=None)) as c:
            assert "wasm-unsafe-eval" not in c.get("/").headers["content-security-policy"]

    def test_without_a_ui_dir_the_builtin_shell_still_owns_the_root(self, team_db):
        with TestClient(create_app(db_path=team_db, auth_config=None)) as c:
            assert "htmx" in c.get("/").text


def _conversation(conn, external_id, started, prompts, harness="h"):
    """One conversation whose prompts are lists of (block_type, text) blocks."""
    h = get_or_create_harness(conn, harness, source="t", log_format="jsonl")
    w = get_or_create_workspace(conn, "/proj", "2024-01-01T00:00:00Z")
    m = get_or_create_model(conn, "gpt-4")
    p = get_or_create_provider(conn, "openai")
    cid = insert_conversation(conn, external_id=external_id, harness_id=h, workspace_id=w, started_at=started)
    for i, blocks in enumerate(prompts):
        ts = f"{started[:17]}{i:02d}Z"
        pid = insert_prompt(conn, cid, f"p-{external_id}-{i}", ts)
        for j, (block_type, text) in enumerate(blocks):
            key = "text" if block_type == "text" else block_type
            insert_prompt_content(conn, pid, j, block_type, json.dumps({key: text}))
        rid = insert_response(conn, cid, pid, m, p, f"r-{external_id}-{i}", ts, input_tokens=10, output_tokens=5)
        insert_response_content(conn, rid, 0, "text", '{"text": "ok"}')
    return cid


@pytest.fixture
def openings_db(tmp_path):
    path = tmp_path / "openings.db"
    conn = create_database(path)
    ids = {
        "plain": _conversation(conn, "plain", "2024-01-15T10:00:00Z", [
            [("text", "Fix the   flaky\n\ntest in ingest.")], [("text", "Now the docs.")],
        ]),
        # Injected instructions are not what the person asked: skip to the first text.
        "meta_first": _conversation(conn, "meta_first", "2024-01-16T10:00:00Z", [
            [("meta_text", "# AGENTS.md instructions")], [("text", "Why is search slow?")],
        ]),
        "meta_only": _conversation(conn, "meta_only", "2024-01-17T10:00:00Z", [
            [("meta_text", "<environment_context>")],
        ]),
        "long": _conversation(conn, "long", "2024-01-18T10:00:00Z", [[("text", "word " * 200)]]),
    }
    conn.commit()
    conn.close()
    return path, ids


class TestOpening:
    def test_the_opening_is_the_first_prompt_text_on_one_line(self, openings_db):
        import sqlite3

        path, ids = openings_db
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            openings = fetch_opening_prompt_texts(conn, list(ids.values()))
        finally:
            conn.close()
        assert openings[ids["plain"]] == "Fix the flaky test in ingest."
        assert openings[ids["meta_first"]] == "Why is search slow?"
        assert ids["meta_only"] not in openings
        assert len(openings[ids["long"]]) == 240
        assert openings[ids["long"]].endswith("…")
        assert fetch_opening_prompt_texts(conn, []) == {}

    def test_the_list_carries_it_only_when_asked(self, openings_db):
        path, ids = openings_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            plain = c.get("/api/v1/conversations", params={"n": 50}).json()["conversations"]
            assert plain and all("opening" not in conv for conv in plain)

            asked = c.get("/api/v1/conversations", params={"n": 50, "visible": "opening"}).json()["conversations"]
            by_id = {conv["id"]: conv for conv in asked}
            assert by_id[ids["plain"]]["opening"] == "Fix the flaky test in ingest."
            assert "opening" not in by_id[ids["meta_only"]]
            # Asking changes nothing else about a row.
            for conv in asked:
                conv.pop("opening", None)
            assert asked == plain


@pytest.fixture
def harnesses_db(tmp_path):
    path = tmp_path / "harnesses.db"
    conn = create_database(path)
    ids = {
        "claude": _conversation(conn, "claude", "2024-01-15T10:00:00Z", [[("text", "Fix it.")]], harness="claude_code"),
        "codex": _conversation(conn, "codex", "2024-01-16T10:00:00Z", [[("text", "Why?")]], harness="codex_cli"),
        # No prompt text: has a harness but no opening.
        "quiet": _conversation(conn, "quiet", "2024-01-17T10:00:00Z", [[("meta_text", "<ctx>")]], harness="pi_agent"),
        # Its harness row is gone (the FK is off for the edit below): no harness.
        "orphan": _conversation(conn, "orphan", "2024-01-18T10:00:00Z", [[("text", "Hello.")]], harness="gone"),
    }
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("UPDATE conversations SET harness_id = 'missing' WHERE id = ?", (ids["orphan"],))
    conn.commit()
    conn.close()
    return path, ids


def _rows(response):
    """The listing's rows as ordered (key, value) pairs: key order is payload."""
    return [list(row.items()) for row in json.loads(response.content)["conversations"]]


def _without(rows, *keys):
    return [[(k, v) for k, v in row if k not in keys] for row in rows]


class TestHarness:
    def test_the_harness_is_the_stats_harness_name(self, harnesses_db):
        import sqlite3

        path, ids = harnesses_db
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            names = fetch_harness_names(conn, list(ids.values()))
            stats_names = {row["name"] for row in conn.execute("SELECT name FROM harnesses")}
        finally:
            conn.close()
        assert names == {ids["claude"]: "claude_code", ids["codex"]: "codex_cli", ids["quiet"]: "pi_agent"}
        assert set(names.values()) <= stats_names
        assert fetch_harness_names(conn, []) == {}

    def test_the_list_carries_it_only_when_asked(self, harnesses_db):
        path, ids = harnesses_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            plain = c.get("/api/v1/conversations", params={"n": 50}).json()["conversations"]
            assert plain and all("harness" not in conv for conv in plain)

            asked = c.get("/api/v1/conversations", params={"n": 50, "visible": "harness"}).json()["conversations"]
            by_id = {conv["id"]: conv for conv in asked}
            assert by_id[ids["claude"]]["harness"] == "claude_code"
            assert by_id[ids["codex"]]["harness"] == "codex_cli"
            # Unknown harness: the field is absent, as ``opening`` is without prompt text.
            assert "harness" not in by_id[ids["orphan"]]

    def test_opening_and_harness_combine_comma_separated(self, harnesses_db):
        path, ids = harnesses_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            both = c.get("/api/v1/conversations", params={"n": 50, "visible": "opening,harness"}).json()
        by_id = {conv["id"]: conv for conv in both["conversations"]}
        assert by_id[ids["claude"]]["opening"] == "Fix it."
        assert by_id[ids["claude"]]["harness"] == "claude_code"
        assert by_id[ids["quiet"]]["harness"] == "pi_agent" and "opening" not in by_id[ids["quiet"]]
        assert by_id[ids["orphan"]]["opening"] == "Hello." and "harness" not in by_id[ids["orphan"]]

    def test_the_default_and_opening_payloads_are_unchanged(self, harnesses_db):
        """No ``visible`` and ``visible=opening`` alone stay byte-for-byte what they were.

        The default row's keys, in order, are pinned; ``"harness"`` never appears
        in either payload's bytes; and every enrichment, removed, leaves exactly
        the payload without it, key order included.
        """
        path, _ = harnesses_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            plain, opening, harness, both = (
                c.get("/api/v1/conversations", params={"n": 50, **extra})
                for extra in ({}, {"visible": "opening"}, {"visible": "harness"}, {"visible": "opening,harness"})
            )

        assert b'"harness"' not in plain.content
        assert b'"harness"' not in opening.content
        assert {tuple(k for k, _ in row) for row in _rows(plain)} == {
            ("id", "workspace", "model", "started_at", "prompts", "responses", "tokens", "cost", "tags", "token_coverage"),
        }
        assert _without(_rows(opening), "opening") == _rows(plain)
        assert _without(_rows(harness), "harness") == _rows(plain)
        assert _without(_rows(both), "harness") == _rows(opening)
        assert _without(_rows(both), "opening", "harness") == _rows(plain)
