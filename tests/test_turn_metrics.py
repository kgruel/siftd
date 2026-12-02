"""Per-turn metrics on the conversation detail (``visible=metrics``): time, context, cost and calls per turn."""

import json

import pytest
from painted import Fidelity

from siftd.api.conversations import get_conversation
from siftd.serialization.conversations import serialize_conversation_detail
from siftd.storage.attributes import set_attribute
from siftd.storage.sqlite import (
    create_database,
    get_or_create_harness,
    get_or_create_model,
    get_or_create_provider,
    get_or_create_tool,
    get_or_create_workspace,
    insert_conversation,
    insert_prompt,
    insert_prompt_content,
    insert_response,
    insert_tool_call,
)
from siftd.storage.tags import apply_tag, get_or_create_tag
from siftd.storage.usage_rollup import rebuild_rollups

METRICS = Fidelity(depth=3, visible=frozenset({"text", "metrics"}))
PLAIN = Fidelity(depth=3, visible=frozenset({"text"}))


@pytest.fixture
def metrics_db(tmp_path):
    """Three conversations: a priced claude one with an unpriced turn and an empty one,
    a session-billed one, and a codex one whose input already includes its cache."""
    path = tmp_path / "m.db"
    conn = create_database(path)
    claude_h = get_or_create_harness(conn, "claude_code", source="anthropic", log_format="jsonl")
    codex_h = get_or_create_harness(conn, "codex_cli", source="openai", log_format="jsonl")
    ws = get_or_create_workspace(conn, "/proj", "2024-01-01T00:00:00Z")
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
    vcs = get_or_create_tag(conn, "shell:vcs")
    test_tag = get_or_create_tag(conn, "shell:test")

    def prompt(cid, ext, ts):
        pid = insert_prompt(conn, cid, ext, ts)
        insert_prompt_content(conn, pid, 0, "text", json.dumps({"text": "go"}))
        return pid

    def response(cid, pid, ext, model, provider, ts, inp, out, cache_read=0, cache_creation=0):
        rid = insert_response(conn, cid, pid, model, provider, ext, ts, input_tokens=inp, output_tokens=out)
        if cache_read:
            set_attribute(conn, "response", rid, "cache_read_input_tokens", str(cache_read), scope="provider")
        if cache_creation:
            set_attribute(conn, "response", rid, "cache_creation_input_tokens", str(cache_creation), scope="provider")
        return rid

    ids = {}
    cid = ids["claude"] = insert_conversation(conn, "claude_code::a", claude_h, ws, "2024-02-01T10:00:00Z")
    p0 = prompt(cid, "a-p0", "2024-02-01T10:00:00Z")
    r1 = response(cid, p0, "a-r1", claude, anthropic, "2024-02-01T10:00:05Z", 1_000, 2_000, 50_000, 4_000)
    # The turn's last stamp is this response's, at 09.900; the call's result came back at
    # "10:00:09Z", which sorts after it as a string but is earlier as an instant.
    response(cid, p0, "a-r2", claude, anthropic, "2024-02-01T10:00:09.900Z", 500, 1_000, 60_000)
    c1 = insert_tool_call(conn, r1, cid, shell, "a-t1", "{}", None, "success", "2024-02-01T10:00:06Z")
    set_attribute(conn, "tool_call", c1, "completed_at", "2024-02-01T10:00:09Z")
    apply_tag(conn, "tool_call", c1, vcs)
    c2 = insert_tool_call(conn, r1, cid, shell, "a-t2", "{}", None, "error", "2024-02-01T10:00:07Z")
    apply_tag(conn, "tool_call", c2, test_tag)
    p1 = prompt(cid, "a-p1", "2024-02-01T10:05:00Z")
    response(cid, p1, "a-r3", local, None, "2024-02-01T10:05:04Z", 700, 70)
    response(cid, p1, "a-r4", local, None, "2024-02-01T10:05:06Z", None, None)  # recorded no usage
    prompt(cid, "a-p2", "2024-02-01T10:10:00Z")  # never answered

    cid = ids["session"] = insert_conversation(conn, "claude_code::s", claude_h, ws, "2024-02-02T10:00:00Z")
    p = prompt(cid, "s-p0", "2024-02-02T10:00:00Z")
    response(cid, p, "s-r1", claude, anthropic, "2024-02-02T10:00:05Z", 100, 100)
    conn.execute("INSERT INTO conversation_model_usage VALUES (?, ?, 5000, 900, NULL, NULL)", (cid, claude))

    cid = ids["codex"] = insert_conversation(conn, "codex_cli::c", codex_h, ws, "2024-02-03T10:00:00Z")
    p = prompt(cid, "c-p0", "2024-02-03T10:00:00Z")
    # codex input is cache-inclusive: 9,000 of these 10,000 were read from cache.
    response(cid, p, "c-r1", gpt, openai, "2024-02-03T10:00:05Z", 10_000, 600, 9_000)

    cid = ids["collapsed"] = insert_conversation(conn, "claude_code::run", claude_h, ws, "2024-02-04T10:00:00Z")
    p = prompt(cid, "run-p", "2024-02-04T10:00:00Z")
    r = response(cid, p, "run-r", claude, anthropic, "2024-02-04T10:00:05Z", 10, 5)
    for i, tag in enumerate((vcs, test_tag), start=6):
        call = insert_tool_call(conn, r, cid, shell, f"run-t{i}", "{}", None, "success", f"2024-02-04T10:00:{i:02d}Z")
        apply_tag(conn, "tool_call", call, tag)

    rebuild_rollups(conn)
    conn.commit()
    conn.close()
    return path, ids


def _metrics(path, cid, **kwargs):
    detail = get_conversation(cid, fidelity=METRICS, db_path=path, **kwargs)
    return serialize_conversation_detail(detail)


def test_one_row_per_turn_with_its_span_measured_as_instants(metrics_db):
    path, ids = metrics_db
    rows = _metrics(path, ids["claude"])["turn_metrics"]["rows"]
    assert [r["turn"] for r in rows] == [0, 1, 2]
    first = rows[0]
    assert first["started_at"] == "2024-02-01T10:00:00Z"
    assert first["ended_at"] == "2024-02-01T10:00:09.900Z"
    assert first["duration_ms"] == 9_900
    assert first["responses"] == 2
    assert first["tool_calls"] == 2 and first["tool_errors"] == 1
    assert first["tool_tags"] == {"shell:test": 1, "shell:vcs": 1}
    assert first["models"] == ["claude-x"]
    # A prompt nobody answered has a start and nothing else measured.
    last = rows[2]
    assert last["started_at"] == "2024-02-01T10:10:00Z"
    assert (last["ended_at"], last["duration_ms"], last["context_tokens"], last["cost"]) == (None, None, None, None)


def test_a_prompt_nobody_answered_is_a_turn_that_carries_the_running_cost(metrics_db):
    path, ids = metrics_db
    rows = _metrics(path, ids["claude"])["turn_metrics"]["rows"]
    last = rows[2]
    assert (last["responses"], last["input_tokens"], last["output_tokens"], last["models"], last["tool_calls"]) == (
        0, 0, 0, [], 0,
    )
    assert last["cumulative_cost"] == rows[1]["cumulative_cost"] and last["cumulative_tokens"] == rows[1]["cumulative_tokens"]


@pytest.mark.parametrize(("stored", "sent"), [
    ("2024-02-03T10:00:07.250000+00:00", "2024-02-03T10:00:07.250Z"),
    ("2024-02-03T12:00:07+02:00", "2024-02-03T10:00:07Z"),
])
def test_every_stamp_is_sent_utc_with_z_whatever_form_it_was_stored_in(metrics_db, stored, sent):
    """A call's ``completed_at`` is the turn's end when it came back last; some adapters store it with an offset."""
    from siftd.storage.sqlite import open_database

    path, ids = metrics_db
    conn = open_database(path)
    rid = conn.execute("SELECT id FROM events WHERE external_id = 'c-r1'").fetchone()[0]
    call = insert_tool_call(conn, rid, ids["codex"], get_or_create_tool(conn, "shell.execute"), "c-t1", "{}", None,
                            "success", "2024-02-03T10:00:06Z")
    set_attribute(conn, "tool_call", call, "completed_at", stored)
    conn.commit()
    conn.close()
    row = _metrics(path, ids["codex"])["turn_metrics"]["rows"][0]
    assert (row["started_at"], row["ended_at"], row["duration_ms"]) == ("2024-02-03T10:00:00Z", sent, 7_250 if "." in sent else 7_000)


def test_context_is_the_true_input_of_the_turns_last_response(metrics_db):
    path, ids = metrics_db
    rows = _metrics(path, ids["claude"])["turn_metrics"]["rows"]
    # Not the turn's sum (1,000 + 50,000 + 4,000 + 500 + 60,000): the last response's input.
    assert rows[0]["input_tokens"] == 115_500
    assert rows[0]["context_tokens"] == 60_500
    # The turn's last response recorded no usage, so the context is the one before it.
    assert rows[1]["context_tokens"] == 700
    # codex reports input inclusive of its cache: the context is 10,000, not 19,000.
    codex = _metrics(path, ids["codex"])["turn_metrics"]["rows"][0]
    assert codex["context_tokens"] == 10_000
    assert codex["cache_read_tokens"] == 9_000


def test_an_unpriced_turn_costs_null_and_the_running_cost_ends_at_the_conversations(metrics_db):
    path, ids = metrics_db
    payload = _metrics(path, ids["claude"])
    tm = payload["turn_metrics"]
    rows = tm["rows"]
    assert tm["cost_basis"] == "responses"
    # 1,000×3 + 4,000×3.75 + 50,000×0.3 + 2,000×15 and 500×3 + 60,000×0.3 + 1,000×15, per million.
    assert rows[0]["cost"] == pytest.approx(0.0975)
    assert rows[1]["cost"] is None  # local-x has no price: null, never 0
    assert rows[1]["cumulative_cost"] == rows[0]["cumulative_cost"] == pytest.approx(0.0975)
    assert rows[-1]["cumulative_cost"] == pytest.approx(payload["cost"], abs=1e-4)
    assert rows[-1]["cumulative_tokens"] == 115_500 + 3_000 + 700 + 70


def test_a_session_billed_conversation_has_no_per_turn_cost(metrics_db):
    path, ids = metrics_db
    tm = _metrics(path, ids["session"])["turn_metrics"]
    assert tm["cost_basis"] == "session"
    assert all(r["cost"] is None and r["cumulative_cost"] is None for r in tm["rows"])


def test_every_turn_is_measured_whatever_window_is_asked_for(metrics_db):
    path, ids = metrics_db
    payload = _metrics(path, ids["claude"], anchor="at_turn", anchor_value=1)
    assert len(payload["turns"]) == 1
    assert [r["turn"] for r in payload["turn_metrics"]["rows"]] == [0, 1, 2]


def test_tool_call_blocks_carry_their_element_tags_only_on_request(metrics_db):
    path, ids = metrics_db
    blocks = [b for t in _metrics(path, ids["claude"])["turns"] for b in t["narrative"] if b["type"] == "tool_call"]
    assert [b["tags"] for b in blocks] == [["shell:vcs"], ["shell:test"]]
    plain = serialize_conversation_detail(get_conversation(ids["claude"], fidelity=PLAIN, db_path=path))
    assert "turn_metrics" not in plain
    assert all("tags" not in b for t in plain["turns"] for b in t["narrative"])


def test_a_collapsed_run_carries_the_union_of_its_calls_tags(metrics_db):
    path, ids = metrics_db
    [turn] = _metrics(path, ids["collapsed"])["turns"]
    [run] = [block for block in turn["narrative"] if block["type"] == "tool_call"]
    assert run["count"] == 2
    assert run["tags"] == ["shell:test", "shell:vcs"]
