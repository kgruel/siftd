"""The conversation detail reports tokens the way the listing (the usage rollup) does.

Since 0.9 every aggregate's ``input_tokens`` is the true total, cache included,
normalized across provider conventions. The detail summed raw
``event_response.input_tokens`` instead: uncached-only for Anthropic, so a cached
Claude session's ``siftd show`` reported a fraction of the ``siftd query`` row's
tokens (161 of 458 conversations over two weeks on a real server, up to 180x).
The listing's own live fallbacks (a row the rollup hasn't reached, a DB with no
derived tier) summed raw input too, so a row changed at the next rebuild.
"""

import sqlite3

import pytest
from painted import Fidelity

import siftd.storage.sqlite as sq
from siftd.api.conversations import get_conversation, list_conversations
from siftd.storage.attributes import set_attribute
from siftd.storage.usage_rollup import rebuild_rollups

# (source, raw input, cache_read, cache_creation) -> true total input
CASES = [
    ("anthropic", 1000, 5000, 2000, 8000),  # exclusive: input + read + creation
    ("openai", 8000, 5000, 0, 8000),  # inclusive: input already holds the read
    ("multi", 100, 5000, 0, 5100),  # per-row signature: input < read => exclusive
    ("anthropic", 1000, 0, 0, 1000),  # no cache: unchanged
]


def _conv(db, source, inp, cache_read, cache_creation, out=100):
    conn = sq.create_database(db)
    ws = sq.get_or_create_workspace(conn, "/proj", "2024-01-01T00:00:00Z")
    h = sq.get_or_create_harness(conn, "tool", source=source)
    m = sq.get_or_create_model(conn, "the-model")
    p = sq.get_or_create_provider(conn, source)
    cid = sq.insert_conversation(conn, "c1", h, ws, "2024-01-01T00:00:00Z")
    for i in range(2):  # two turns, so per-turn and per-conversation sums both count
        pid = sq.insert_prompt(conn, cid, f"p{i}", f"2024-01-01T00:0{i}:00Z")
        eid = sq.insert_response(conn, cid, pid, m, p, f"r{i}", f"2024-01-01T00:0{i}:01Z", inp, out)
        if cache_read:
            set_attribute(conn, "response", eid, "cache_read_input_tokens", str(cache_read), scope="provider")
        if cache_creation:
            set_attribute(conn, "response", eid, "cache_creation_input_tokens", str(cache_creation), scope="provider")
    rebuild_rollups(conn)
    conn.commit()
    conn.close()
    return cid


@pytest.mark.parametrize(("source", "inp", "cache_read", "cache_creation", "total"), CASES)
def test_detail_tokens_match_the_listing(tmp_path, source, inp, cache_read, cache_creation, total):
    db = tmp_path / "t.db"
    cid = _conv(db, source, inp, cache_read, cache_creation)

    [row] = list_conversations(fidelity=Fidelity(), db_path=db, n=0)
    detail = get_conversation(cid, fidelity=Fidelity(), db_path=db)

    assert row.total_tokens == 2 * (total + 100)
    assert detail.total_input_tokens == 2 * total
    assert detail.total_input_tokens + detail.total_output_tokens == row.total_tokens
    assert [t.total_input_tokens for t in detail.turns] == [total, total]


@pytest.mark.parametrize("tier", ["row-not-rolled-up", "no-derived-tier"])
@pytest.mark.parametrize(("source", "inp", "cache_read", "cache_creation", "total"), CASES)
def test_the_listing_reads_the_same_before_the_rollup(tmp_path, tier, source, inp, cache_read, cache_creation, total):
    db = tmp_path / "t.db"
    _conv(db, source, inp, cache_read, cache_creation)
    conn = sqlite3.connect(db)
    if tier == "row-not-rolled-up":
        conn.execute("DELETE FROM conversation_stats")  # the COALESCE's live subquery answers
    else:
        conn.execute("DROP TABLE conversation_stats")  # the no-stats fallback answers
    conn.commit()
    conn.close()

    [row] = list_conversations(fidelity=Fidelity(), db_path=db, n=0)

    assert row.total_tokens == 2 * (total + 100)


def test_live_tokens_are_each_conversations_own(tmp_path):
    """The live subquery is correlated: a flatten alias that captured ``c`` summed every conversation into every row."""
    db = tmp_path / "t.db"
    conn = sq.create_database(db)
    ws = sq.get_or_create_workspace(conn, "/proj", "2024-01-01T00:00:00Z")
    h = sq.get_or_create_harness(conn, "tool", source="anthropic")
    m = sq.get_or_create_model(conn, "the-model")
    p = sq.get_or_create_provider(conn, "anthropic")
    expected = {}
    for i, (inp, cached) in enumerate([(10, 1000), (20, 0), (30, 300)]):
        cid = sq.insert_conversation(conn, f"c{i}", h, ws, f"2024-01-0{i + 1}T00:00:00Z")
        pid = sq.insert_prompt(conn, cid, f"p{i}", f"2024-01-0{i + 1}T00:00:00Z")
        eid = sq.insert_response(conn, cid, pid, m, p, f"r{i}", f"2024-01-0{i + 1}T00:00:01Z", inp, 5)
        if cached:
            set_attribute(conn, "response", eid, "cache_read_input_tokens", str(cached), scope="provider")
        expected[cid] = inp + cached + 5
    rebuild_rollups(conn)
    conn.execute("DELETE FROM conversation_stats")
    conn.commit()
    conn.close()

    rows = list_conversations(fidelity=Fidelity(), db_path=db, n=0)

    assert {r.id: r.total_tokens for r in rows} == expected


@pytest.mark.parametrize(("inp", "out"), [(None, 0), (0, None), (None, None)])
def test_model_usage_report_preserves_missing_directions(tmp_path, inp, out):
    from siftd.api.conversations import run_query_file

    db = tmp_path / "report.db"
    _conv(db, "openai", inp, 0, 0, out=out)
    report = run_query_file("model-usage", {"limit": "1"}, db_path=db)
    assert report.columns == ["model", "responses", "input_mtok", "output_mtok", "total_mtok"]
    assert report.rows == [["the-model", 2, inp, out, 0.0]]


@pytest.mark.parametrize(("inp", "out"), [(None, None), (None, 0), (0, None), (0, 0)])
def test_conversation_coverage_counts_reported_zero_in_each_direction(tmp_path, inp, out):
    from siftd.api.deserialize import deserialize_conversation_detail, deserialize_conversation_summary
    from siftd.serialization.conversations import serialize_conversation_detail, serialize_conversation_summary

    db = tmp_path / "coverage.db"
    cid = _conv(db, "openai", inp, 0, 0, out=out)
    coverage = {
        "responses": 2, "with_input": 2 if inp is not None else 0,
        "with_output": 2 if out is not None else 0, "with_tokens": 0 if inp is None and out is None else 2,
    }
    [row] = list_conversations(fidelity=Fidelity(), db_path=db)
    detail = get_conversation(cid, fidelity=Fidelity(), db_path=db)
    summary_json = serialize_conversation_summary(row)
    detail_json = serialize_conversation_detail(detail)
    assert summary_json["token_coverage"] == detail_json["token_coverage"] == coverage
    assert deserialize_conversation_summary(summary_json).token_coverage == row.token_coverage
    assert deserialize_conversation_detail({"conversation": detail_json}).token_coverage == detail.token_coverage
    del summary_json["token_coverage"]
    del detail_json["token_coverage"]
    assert deserialize_conversation_summary(summary_json).token_coverage is None
    assert deserialize_conversation_detail({"conversation": detail_json}).token_coverage is None


def test_session_usage_overlays_only_known_directions_and_preserves_response_coverage(tmp_path):
    from siftd.api.stats import get_usage_by_model
    from siftd.domain.stats import ConversationTokenCoverage

    db = tmp_path / "attributed.db"
    cid = _conv(db, "multi", 10, 2, 1, out=6)
    conn = sq.open_database(db)
    original = sq.get_or_create_model(conn, "the-model")
    extra = sq.get_or_create_model(conn, "another-model")
    provider = sq.get_or_create_provider(conn, "multi")
    # The two responses contain 11 inclusive input and 6 output each.
    # The model summary replaces their input, inherits their output and 2 cache writes.
    conn.executemany("INSERT INTO conversation_model_usage VALUES (?, ?, ?, ?, ?, ?)", [
        (cid, original, 35, None, 7, None), (cid, extra, 11, 0, 3, 1),
    ])
    for model in (original, extra):
        conn.execute(
            "INSERT INTO pricing (id, model_id, provider_id, input_per_mtok, output_per_mtok, "
            "cache_read_per_mtok, cache_creation_per_mtok) VALUES (?, ?, ?, 2, 7, 1, 4)",
            (model, model, provider),
        )
    rebuild_rollups(conn, commit=True)
    conn.close()
    stats = {r.name: r for r in get_usage_by_model(db_path=db)}
    # Main model: 26*2 + 12*7 + 7*1 + 2*4. Other model: 7*2 + 3*1 + 1*4.
    assert (stats["the-model"].input_tokens, stats["the-model"].output_tokens) == (35, 12)
    assert stats["the-model"].cost == pytest.approx(151e-6)
    assert (stats["another-model"].input_tokens, stats["another-model"].output_tokens) == (11, 0)
    assert stats["another-model"].cost == pytest.approx(21e-6)
    for derived in (True, False):
        if not derived:
            with sqlite3.connect(db) as raw:
                raw.execute("DELETE FROM conversation_stats")
                raw.execute("DELETE FROM usage_by_conv_model")
        [row] = list_conversations(fidelity=Fidelity(), model="another-model", db_path=db)
        detail = get_conversation(cid, fidelity=Fidelity(), db_path=db)
        assert row.model == detail.model == "the-model"
        assert row.total_tokens == 58 and (detail.total_input_tokens, detail.total_output_tokens) == (46, 12)
        assert row.token_coverage == detail.token_coverage == ConversationTokenCoverage(2, 2, 2, 2)
        assert [(t.total_input_tokens, t.total_output_tokens) for t in detail.turns] == [(11, 6), (11, 6)]


def test_session_only_model_appears_without_responses_or_a_rollup(tmp_path):
    from siftd.api.conversations import run_query_file
    from siftd.api.deserialize import deserialize_conversation_detail
    from siftd.domain.stats import ConversationTokenCoverage
    from siftd.serialization.conversations import serialize_conversation_detail

    db = tmp_path / "session-only.db"
    conn = sq.create_database(db)
    harness = sq.get_or_create_harness(conn, "copilot_cli", source="multi")
    model = sq.get_or_create_model(conn, "summary-model")
    cid = sq.insert_conversation(conn, "summary", harness, None, "2024-01-01T00:00:00Z")
    conn.execute("INSERT INTO conversation_model_usage VALUES (?, ?, NULL, 0, 120000, NULL)", (cid, model))
    conn.commit()
    conn.close()
    for derived in (False, True):
        if derived:
            conn = sq.open_database(db)
            rebuild_rollups(conn, commit=True)
            conn.close()
        [row] = list_conversations(fidelity=Fidelity(), model="summary-model", db_path=db)
        detail = get_conversation(cid, fidelity=Fidelity(), db_path=db)
        wire = serialize_conversation_detail(detail)
        assert wire["session_usage"] == [
            {"model": "summary-model", "input_tokens": None, "output_tokens": 0,
             "cache_read_tokens": 120000, "cache_creation_tokens": None}
        ]
        assert deserialize_conversation_detail({"conversation": wire}).session_usage == detail.session_usage
        assert detail.turns == [] and row.response_count == 0
        assert row.token_coverage == detail.token_coverage == ConversationTokenCoverage()
        assert row.model == detail.model == "summary-model"
        assert row.total_tokens == 120000 and (detail.total_input_tokens, detail.total_output_tokens) == (120000, 0)
        assert run_query_file("model-usage", {"limit": "1"}, db_path=db).rows == [
            ["summary-model", 0, 0.12, 0.0, 0.12]
        ]
