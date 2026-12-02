"""Tests for the prebuilt web UI: its static host and the row data it asks for.

``siftd serve --ui DIR`` serves an Exact build at ``/`` (``serve/ui_static.py``);
the UI's list of conversations asks for ``?visible=opening,harness`` so each row
has a human handle and the tool that produced it, and ``lineage``, ``timing`` and
``economy`` for its swarms, durations and the stats page, whose totals
(``/api/v1/stats/economy``) the rows must sum to. All are opt-in: the default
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

    @pytest.mark.parametrize("path", ["/api/v1/nowhere", "/api/nowhere"])
    def test_an_unknown_api_path_never_answers_with_the_shell(self, client, path):
        r = client.get(path, headers={"accept": "text/html"})
        assert r.status_code == 404
        assert r.headers["content-type"].startswith("application/json")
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


# ---------------------------------------------------------------------------
# visible=lineage|timing|economy, /api/v1/stats/economy, and the search filter.
# ---------------------------------------------------------------------------

# Rates the fixture files by hand, so the expected dollars are arithmetic here.
CLAUDE_RATES = {"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_creation": 3.75}
# No cache rates filed: the pricing code derives read = input x 0.1, creation = input x 1.25.
GPT_RATES = {"input": 2.0, "output": 8.0, "cache_read": 0.2, "cache_creation": 2.5}
VISIBLE_ALL = "opening,harness,lineage,timing,economy"
LONG_DESCRIPTION = "Survey the adapters and report " * 10


@pytest.fixture
def archive_db(tmp_path):
    """A small archive with every shape the enrichments distinguish.

    root (claude_code, priced, cached, tiered writes, tool calls with an error and a
    tag) with a typed sub-agent; an orphan sub-agent whose parent was never stored; a
    codex parent with a forked sub-agent (two edges) and reasoning tokens; an unpriced
    model; a conversation with no responses at all.
    """
    from siftd.domain import Lineage
    from siftd.storage.attributes import set_attribute
    from siftd.storage.links import insert_conversation_link
    from siftd.storage.sqlite import get_or_create_tool, insert_tool_call
    from siftd.storage.tags import apply_tag, get_or_create_tag
    from siftd.storage.usage_rollup import rebuild_rollups

    path = tmp_path / "archive.db"
    conn = create_database(path)
    claude_h = get_or_create_harness(conn, "claude_code", source="anthropic", log_format="jsonl")
    codex_h = get_or_create_harness(conn, "codex_cli", source="openai", log_format="jsonl")
    ws = get_or_create_workspace(conn, "/proj", "2024-01-01T00:00:00Z")
    other_ws = get_or_create_workspace(conn, "/other", "2024-01-01T00:00:00Z")
    anthropic = get_or_create_provider(conn, "anthropic")
    openai = get_or_create_provider(conn, "openai")
    claude = get_or_create_model(conn, "claude-x")
    gpt = get_or_create_model(conn, "gpt-x")
    local = get_or_create_model(conn, "local-x")
    conn.execute(
        "INSERT INTO pricing (id, model_id, provider_id, input_per_mtok, output_per_mtok,"
        " cache_read_per_mtok, cache_creation_per_mtok) VALUES ('p1', ?, ?, 3.0, 15.0, 0.3, 3.75)",
        (claude, anthropic),
    )
    conn.execute(
        "INSERT INTO pricing (id, model_id, provider_id, input_per_mtok, output_per_mtok)"
        " VALUES ('p2', ?, ?, 2.0, 8.0)",
        (gpt, openai),
    )
    shell = get_or_create_tool(conn, "shell.execute")
    read = get_or_create_tool(conn, "file.read")
    vcs = get_or_create_tag(conn, "shell:vcs")

    def conv(ext, harness, started, *, workspace=ws, branch=None, ended=None, text="Do the thing."):
        cid = insert_conversation(conn, ext, harness, workspace, started, branch=branch, ended_at=ended)
        pid = insert_prompt(conn, cid, f"p-{ext}", started)
        insert_prompt_content(conn, pid, 0, "text", json.dumps({"text": text}))
        return cid, pid

    def response(cid, pid, n, model, provider, ts, *, inp, out, attrs=()):
        rid = insert_response(conn, cid, pid, model, provider, f"r-{cid}-{n}", ts, input_tokens=inp, output_tokens=out)
        for key, value in attrs:
            set_attribute(conn, "response", rid, key, str(value), scope="provider")
        return rid

    ids = {}
    ids["root"], pid = conv("claude_code::root", claude_h, "2024-02-01T10:00:00Z",
                            branch="main", ended="2024-02-01T11:30:00Z")
    r1 = response(ids["root"], pid, 1, claude, anthropic, "2024-02-01T10:00:05Z", inp=1_000, out=2_000, attrs=[
        ("cache_read_input_tokens", 50_000), ("cache_creation_input_tokens", 4_000),
        ("cache_creation_ephemeral_5m_input_tokens", 3_000), ("cache_creation_ephemeral_1h_input_tokens", 1_000),
    ])
    response(ids["root"], pid, 2, claude, anthropic, "2024-02-01T10:00:09Z", inp=500, out=1_000, attrs=[
        ("cache_read_input_tokens", 60_000),
    ])
    for n, (tool, status) in enumerate([(shell, "success"), (shell, "error"), (shell, "success"), (read, "success")]):
        tc = insert_tool_call(conn, r1, ids["root"], tool, f"t{n}", "{}", None, status, "2024-02-01T10:00:06Z")
        if n == 0:
            apply_tag(conn, "tool_call", tc, vcs)

    ids["child"], pid = conv("claude_code::root::agent::a1", claude_h, "2024-02-01T10:01:00Z")
    insert_conversation_link(conn, ids["child"], Lineage(kind="subagent", parent="claude_code::root"))
    set_attribute(conn, "conversation", ids["child"], "subagent_type", "Explore", scope="analyzer")
    set_attribute(conn, "conversation", ids["child"], "agent_description", LONG_DESCRIPTION, scope="analyzer")
    response(ids["child"], pid, 1, claude, anthropic, "2024-02-01T10:01:05Z", inp=200, out=300,
             attrs=[("cache_read_input_tokens", 10_000)])

    ids["orphan"], pid = conv("claude_code::gone::agent::a2", claude_h, "2024-02-02T10:00:00Z")
    insert_conversation_link(conn, ids["orphan"], Lineage(kind="subagent", parent="claude_code::gone"))
    response(ids["orphan"], pid, 1, claude, anthropic, "2024-02-02T10:00:05Z", inp=100, out=100)

    ids["codex"], pid = conv("codex_cli::p", codex_h, "2024-02-03T10:00:00Z", workspace=other_ws)
    # codex input is cache-inclusive: 9,000 of these 10,000 were read from cache.
    response(ids["codex"], pid, 1, gpt, openai, "2024-02-03T10:00:05Z", inp=10_000, out=600, attrs=[
        ("cache_read_input_tokens", 9_000), ("reasoning_output_tokens", 400),
    ])
    ids["fork"], pid = conv("codex_cli::c", codex_h, "2024-02-03T10:05:00Z", workspace=other_ws)
    insert_conversation_link(conn, ids["fork"], Lineage(kind="subagent", parent="codex_cli::p"))
    insert_conversation_link(conn, ids["fork"], Lineage(kind="fork", parent="codex_cli::p"))
    response(ids["fork"], pid, 1, gpt, openai, "2024-02-03T10:05:05Z", inp=1_000, out=100)

    ids["local"], pid = conv("claude_code::local", claude_h, "2024-02-04T10:00:00Z")
    response(ids["local"], pid, 1, local, None, "2024-02-04T10:00:05Z", inp=700, out=70)

    ids["quiet"], _ = conv("claude_code::quiet", claude_h, "2024-02-05T10:00:00Z")

    owners = {"root": "bob", "child": "alice", "orphan": "alice", "codex": "alice", "fork": "alice",
              "local": "alice", "quiet": "alice"}
    for key, owner in owners.items():
        conn.execute("INSERT INTO conversation_owners VALUES (?,?,?,?)", (ids[key], owner, None, "2024-02-01T00:00:00Z"))
    rebuild_rollups(conn)
    conn.commit()
    conn.close()
    return path, ids, {"ws": ws, "other_ws": other_ws}


def _list(c, **params):
    r = c.get("/api/v1/conversations", params={"n": 0, **params})
    assert r.status_code == 200, r.text
    return {row["id"]: row for row in r.json()["conversations"]}


_LINEAGE_KEYS = ("parent_id", "agent_type", "agent_description", "links")
_TIMING_KEYS = ("ended_at", "branch", "error_count", "tool_calls", "tool_errors", "tool_tags")
_ECONOMY_KEYS = (
    "input_tokens", "cache_read_tokens", "cache_creation_tokens", "cache_creation_5m_tokens",
    "cache_creation_1h_tokens", "output_tokens", "reasoning_tokens", "cost_uncached_input",
    "cost_cache_read", "cost_cache_write", "cost_output", "cache_dividend",
)


class TestLineage:
    def test_a_sub_agent_names_its_parent_type_and_description(self, archive_db):
        path, ids, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            rows = _list(c, visible="lineage")
        child = rows[ids["child"]]
        assert child["parent_id"] == ids["root"]
        assert child["agent_type"] == "Explore"
        assert len(child["agent_description"]) == 200 and child["agent_description"].endswith("…")
        assert child["links"] == [{"kind": "subagent", "parent_id": ids["root"]}]
        # A top-level conversation carries none of the lineage keys.
        assert not set(_LINEAGE_KEYS) & set(rows[ids["root"]])

    def test_an_orphan_keeps_its_edge_with_no_parent_id(self, archive_db):
        path, ids, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            orphan = _list(c, visible="lineage")[ids["orphan"]]
        assert "parent_id" not in orphan
        assert orphan["links"] == [{"kind": "subagent", "parent_id": None}]

    def test_a_forked_sub_agent_has_both_edges_containment_first(self, archive_db):
        path, ids, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            fork = _list(c, visible="lineage")[ids["fork"]]
        assert fork["parent_id"] == ids["codex"]
        assert fork["links"] == [
            {"kind": "subagent", "parent_id": ids["codex"]},
            {"kind": "fork", "parent_id": ids["codex"]},
        ]
        assert "agent_type" not in fork  # no adapter records a type for codex sub-agents

    def test_another_owners_parent_is_never_named(self, archive_db):
        path, ids, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            child = _list(c, visible="lineage", owner="alice")[ids["child"]]
        assert "parent_id" not in child
        assert child["links"] == [{"kind": "subagent", "parent_id": None}]

    def test_the_detail_route_carries_it_only_when_asked(self, archive_db):
        path, ids, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            plain = c.get(f"/api/v1/conversations/{ids['child']}").json()["conversation"]
            asked = c.get(f"/api/v1/conversations/{ids['child']}", params={"visible": "lineage"}).json()["conversation"]
        assert not set(_LINEAGE_KEYS) & set(plain)
        assert asked["parent_id"] == ids["root"]
        assert asked["agent_type"] == "Explore"
        assert asked["links"] == [{"kind": "subagent", "parent_id": ids["root"]}]
        assert {k: v for k, v in asked.items() if k not in _LINEAGE_KEYS} == plain


class TestTiming:
    def test_end_branch_and_tool_call_counts(self, archive_db):
        path, ids, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            rows = _list(c, visible="timing")
        root = rows[ids["root"]]
        assert root["ended_at"] == "2024-02-01T11:30:00Z"
        assert root["branch"] == "main"
        assert root["error_count"] == 1
        assert root["tool_calls"] == {"shell.execute": 3, "file.read": 1}
        assert list(root["tool_calls"]) == ["shell.execute", "file.read"]  # most calls first
        assert root["tool_errors"] == {"shell.execute": 1}
        assert root["tool_tags"] == {"shell:vcs": 1}

    def test_counts_are_always_present_and_unknown_facts_absent(self, archive_db):
        path, ids, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            quiet = _list(c, visible="timing")[ids["quiet"]]
        assert quiet["error_count"] == 0
        assert quiet["tool_calls"] == {} and quiet["tool_errors"] == {} and quiet["tool_tags"] == {}
        assert "branch" not in quiet and "ended_at" not in quiet


def _dividend(rates, cache_read, cache_creation):
    return (cache_read * (rates["input"] - rates["cache_read"])
            - cache_creation * (rates["cache_creation"] - rates["input"])) / 1e6


class TestEconomy:
    def test_tokens_by_class_and_cost_by_class(self, archive_db):
        path, ids, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            rows = _list(c, visible="economy")
        root = rows[ids["root"]]
        # anthropic input is exclusive of cache: true total = uncached + read + creation.
        assert root["input_tokens"] == 1_500 + 110_000 + 4_000
        assert root["cache_read_tokens"] == 110_000
        assert root["cache_creation_tokens"] == 4_000
        assert (root["cache_creation_5m_tokens"], root["cache_creation_1h_tokens"]) == (3_000, 1_000)
        assert root["output_tokens"] == 3_000
        assert root["reasoning_tokens"] is None  # not recorded, which is not zero
        r = CLAUDE_RATES
        assert root["cost_uncached_input"] == pytest.approx(1_500 * r["input"] / 1e6)
        assert root["cost_cache_read"] == pytest.approx(110_000 * r["cache_read"] / 1e6)
        assert root["cost_cache_write"] == pytest.approx(4_000 * r["cache_creation"] / 1e6)
        assert root["cost_output"] == pytest.approx(3_000 * r["output"] / 1e6)
        assert root["cache_dividend"] == pytest.approx(_dividend(r, 110_000, 4_000))

    def test_the_parts_add_up_to_each_conversations_cost(self, archive_db):
        path, ids, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            rows = _list(c, visible="economy")
        parts = ("cost_uncached_input", "cost_cache_read", "cost_cache_write", "cost_output")
        priced = [row for row in rows.values() if row["cost"] is not None]
        assert len(priced) == 5
        for row in priced:
            assert sum(row[p] for p in parts) == pytest.approx(row["cost"], abs=1e-4)
        # An inclusive-input model with derived cache rates splits the same way.
        codex = rows[ids["codex"]]
        assert codex["cost_uncached_input"] == pytest.approx(1_000 * GPT_RATES["input"] / 1e6)
        assert codex["cost_cache_read"] == pytest.approx(9_000 * GPT_RATES["cache_read"] / 1e6)
        assert codex["reasoning_tokens"] == 400

    def test_unpriced_is_null_never_zero(self, archive_db):
        path, ids, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            rows = _list(c, visible="economy")
        local = rows[ids["local"]]
        assert local["cost"] is None
        assert all(local[p] is None for p in ("cost_uncached_input", "cost_cache_read", "cost_cache_write",
                                               "cost_output", "cache_dividend"))
        assert local["input_tokens"] == 700 and local["output_tokens"] == 70
        quiet = rows[ids["quiet"]]
        assert {k: quiet[k] for k in _ECONOMY_KEYS} == {
            **dict.fromkeys(_ECONOMY_KEYS), "input_tokens": 0, "cache_read_tokens": 0,
            "cache_creation_tokens": 0, "output_tokens": 0,
        }

    def test_summing_the_rows_reproduces_the_economy_totals(self, archive_db):
        """The stats page re-weighs whatever the client's sift kept: the per-row fields
        must sum to /stats/economy over everything, through a separate aggregate."""
        from collections import Counter

        path, _, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            rows = list(_list(c, visible="economy,timing").values())
            eco = c.get("/api/v1/stats/economy").json()

        def total(key):
            values = [row[key] for row in rows if row[key] is not None]
            return sum(values) if values else None

        assert eco["conversations"] == len(rows)
        assert eco["tokens"]["input"] == total("input_tokens")
        assert eco["tokens"]["cache_read"] == total("cache_read_tokens")
        assert eco["tokens"]["cache_creation"] == total("cache_creation_tokens")
        assert eco["tokens"]["output"] == total("output_tokens")
        assert eco["tokens"]["uncached_input"] == total("input_tokens") - total("cache_read_tokens") - total(
            "cache_creation_tokens")
        assert eco["cost"]["total"] == pytest.approx(total("cost"), abs=1e-9)
        for wire, key in [("uncached_input", "cost_uncached_input"), ("cache_read", "cost_cache_read"),
                          ("cache_write", "cost_cache_write"), ("output", "cost_output"),
                          ("cache_dividend", "cache_dividend")]:
            assert eco["cost"][wire] == pytest.approx(total(key), abs=1e-5)
        details = eco["detail_tokens"]
        assert details["reasoning"] == {"tokens": total("reasoning_tokens"), "conversations": 1}
        assert details["cache_creation_5m"]["tokens"] == total("cache_creation_5m_tokens")
        assert details["cache_creation_1h"]["tokens"] == total("cache_creation_1h_tokens")
        assert eco["tool_calls"]["calls"] == sum(sum(row["tool_calls"].values()) for row in rows)
        assert eco["tool_calls"]["errors"] == sum(row["error_count"] for row in rows)
        tags = Counter()
        for row in rows:
            tags.update(row["tool_tags"])
        assert {t["tag"]: t["calls"] for t in eco["tool_tags"]} == dict(tags)

    def test_a_whole_archive_read_of_the_detail_tokens_matches_the_batched_one(self, archive_db, monkeypatch):
        import sqlite3

        from siftd.storage import economy

        path, ids, _ = archive_db
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            some = [ids["root"], ids["codex"], ids["quiet"]]
            batched = economy.fetch_detail_tokens(conn, some)
            monkeypatch.setattr(economy, "WHOLE_ARCHIVE_AT", 1)
            whole = economy.fetch_detail_tokens(conn, some)
        finally:
            conn.close()
        assert whole == batched == {
            ids["root"]: {"cache_creation_5m": 3_000, "cache_creation_1h": 1_000},
            ids["codex"]: {"reasoning": 400},
        }

    def test_the_economy_route_states_priced_share_and_per_model_dividend(self, archive_db):
        path, _, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            eco = c.get("/api/v1/stats/economy").json()
        by_model = {m["model"]: m for m in eco["by_model"]}
        assert list(by_model) == ["claude-x", "gpt-x", "local-x"]  # most tokens first
        assert by_model["local-x"]["cost"] is None and by_model["local-x"]["cache_dividend"] is None
        assert by_model["claude-x"]["cache_dividend"] == pytest.approx(_dividend(CLAUDE_RATES, 120_000, 4_000))
        assert by_model["gpt-x"]["cache_dividend"] == pytest.approx(_dividend(GPT_RATES, 9_000, 0))
        assert eco["cost"]["cache_dividend"] == pytest.approx(
            sum(m["cache_dividend"] for m in eco["by_model"] if m["cache_dividend"] is not None))
        unpriced = by_model["local-x"]["input_tokens"] + by_model["local-x"]["output_tokens"]
        everything = eco["tokens"]["input"] + eco["tokens"]["output"]
        assert eco["cost"]["priced_token_pct"] == pytest.approx((everything - unpriced) / everything * 100, abs=0.01)
        assert eco["cost_coverage"]["with_null_cost"] == 1
        assert eco["cache"]["hit_pct"] == pytest.approx(eco["tokens"]["cache_read"] / eco["tokens"]["input"] * 100, abs=0.01)
        assert eco["tool_calls"]["by_tool"][0] == {"tool": "shell.execute", "calls": 3, "errors": 1, "error_pct": 33.33}
        assert eco["scope"] == {"model": None, "workspace_id": None}

    def test_the_economy_route_reads_through_the_stats_cache(self, archive_db, monkeypatch):
        """Computed once per owner and scope until the database is written (``get_cached_economy``)."""
        from siftd.api import stats as stats_api

        path, _, _ = archive_db
        stats_api.invalidate_stats_cache(path)
        calls: list[tuple] = []
        real = stats_api.get_economy
        monkeypatch.setattr("siftd.api.stats.get_economy",
                            lambda **kw: calls.append((kw["model_name"], kw["workspace_id"])) or real(**kw))
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            bodies = [c.get("/api/v1/stats/economy").json() for _ in range(3)]
            c.get("/api/v1/stats/economy?model=claude-x")
            c.get("/api/v1/stats/economy?model=claude-x")
        assert calls == [(None, None), ("claude-x", None)]
        assert bodies[0] == bodies[1] == bodies[2]

    def test_model_and_workspace_scopes(self, archive_db):
        path, ids, workspaces = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            gpt = c.get("/api/v1/stats/economy", params={"model": "gpt-x"}).json()
            other = c.get("/api/v1/stats/economy", params={"workspace_id": workspaces["other_ws"]}).json()
            nothing = c.get("/api/v1/stats/economy", params={"model": "no-such-model"}).json()
        assert [m["model"] for m in gpt["by_model"]] == ["gpt-x"]
        assert gpt["conversations"] == 2 and gpt["tokens"]["input"] == 11_000
        assert gpt["detail_tokens"]["reasoning"]["tokens"] == 400
        assert gpt["detail_tokens"]["cache_creation_5m"] is None
        assert gpt["tool_calls"]["calls"] == 0
        assert other["conversations"] == 2 and other["tokens"]["input"] == 11_000
        assert nothing["conversations"] == 0 and nothing["cost"]["total"] is None
        assert nothing["cost"]["cache_dividend"] is None and nothing["by_model"] == []


class TestDefaultsHold:
    def test_the_default_list_payload_is_unchanged(self, archive_db):
        """No ``visible`` stays the payload it was; each enrichment, removed, leaves exactly it."""
        path, _, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            plain, lineage, timing, economy, everything = (
                c.get("/api/v1/conversations", params={"n": 50, **extra})
                for extra in ({}, {"visible": "lineage"}, {"visible": "timing"}, {"visible": "economy"},
                              {"visible": VISIBLE_ALL})
            )
        for key in (*_LINEAGE_KEYS, *_TIMING_KEYS, *_ECONOMY_KEYS):
            assert f'"{key}"'.encode() not in plain.content
        assert {tuple(k for k, _ in row) for row in _rows(plain)} <= {
            ("id", "workspace", "model", "started_at", "prompts", "responses", "tokens", "cost", "tags",
             "token_coverage", "owner"),
        }
        assert _without(_rows(lineage), *_LINEAGE_KEYS) == _rows(plain)
        assert _without(_rows(timing), *_TIMING_KEYS) == _rows(plain)
        assert _without(_rows(economy), *_ECONOMY_KEYS) == _rows(plain)
        assert _without(_rows(everything), "opening", "harness", *_LINEAGE_KEYS, *_TIMING_KEYS,
                        *_ECONOMY_KEYS) == _rows(plain)


class TestSearchFilter:
    @pytest.mark.parametrize("query", ["foo(", '"unterminated', "nosuchcolumn:word", "AND"])
    def test_a_malformed_fts_expression_is_a_400_not_a_500(self, archive_db, query):
        path, _, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            r = c.get("/api/v1/conversations", params={"search": query})
        assert r.status_code == 400
        body = r.json()
        assert list(body) == ["error"] and "invalid search" in body["error"]

    def test_a_valid_expression_still_filters(self, archive_db):
        path, _, _ = archive_db
        with TestClient(create_app(db_path=path, auth_config=None)) as c:
            r = c.get("/api/v1/conversations", params={"search": '"do the thing"', "n": 50})
        assert r.status_code == 200
