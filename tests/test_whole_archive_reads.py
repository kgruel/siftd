"""A whole-archive ask reads each table once, and gives the answer the per-row reads give."""

from __future__ import annotations

import pytest

from siftd.api.conversations import _HAS_PREAMBLE_SET_SQL, _HAS_PREAMBLE_SQL
from siftd.storage.economy import WHOLE_ARCHIVE_AT
from siftd.storage.queries import (
    _keep_opening,
    fetch_opening_prompt_texts,
    fetch_tool_call_tag_counts,
)
from siftd.storage.sql_helpers import batched_in_query, event_order
from siftd.storage.sqlite import (
    create_database,
    get_models_without_pricing,
    get_or_create_harness,
    get_or_create_model,
    get_or_create_provider,
    get_or_create_tool,
    insert_conversation,
    insert_prompt,
    insert_prompt_content,
    insert_response,
    insert_tool_call,
)
from siftd.storage.tags import apply_tag, get_or_create_tag
from siftd.storage.unpriced import unpriced_model_names
from siftd.storage.usage_rollup import rebuild_rollups


# The opening as it was read before the two-step form: one pick per conversation, over every prompt.
_OPENING_PICK = (
    "SELECT c.id AS conversation_id,"
    " (SELECT substr(json_extract(x.content, '$.text'), 1, ?) FROM event_content x"
    "   WHERE x.id = (SELECT ec.id FROM events f"
    "     JOIN event_content ec ON ec.event_id = f.id"
    "     WHERE f.conversation_id = c.id AND f.kind = 'prompt' AND ec.block_type = 'text'"
    f"     ORDER BY {event_order('f')}, ec.block_index LIMIT 1)) AS text"
    " FROM conversations c WHERE c.id IN ({placeholders})"
)


def _text(s):
    return f'{{"text": "{s}"}}'


class _Archive:
    """A connection and the ids of the conversations built on it, by name."""

    def __init__(self, conn, ids):
        self.conn, self.ids = conn, ids

    def __getattr__(self, name):
        return getattr(self.conn, name)


@pytest.fixture
def conn(tmp_path):
    c = create_database(tmp_path / "w.db")
    harness = get_or_create_harness(c, "h", source="test", log_format="jsonl")
    provider = get_or_create_provider(c, "prov")
    priced = get_or_create_model(c, "priced-model")
    unpriced = get_or_create_model(c, "unpriced-model")
    c.execute(
        "INSERT INTO pricing (id, model_id, provider_id, input_per_mtok, output_per_mtok)"
        " VALUES ('px', ?, ?, 1.0, 1.0)", (priced, provider),
    )
    tool = get_or_create_tool(c, "shell.execute")
    ids = {}

    def conv(name, ts):
        ids[name] = insert_conversation(c, name, harness, None, ts)
        return ids[name]

    # plain: a first prompt with text, a tagged tool call, a priced response
    cid = conv("plain", "2024-01-01T10:00:00Z")
    p = insert_prompt(c, cid, "p", "2024-01-01T10:00:00Z", sequence=0)
    insert_prompt_content(c, p, 0, "text", _text("  hello   there "))
    r = insert_response(c, cid, p, priced, provider, "r", "2024-01-01T10:00:01Z", input_tokens=10, output_tokens=5)
    insert_tool_call(c, r, cid, tool, "tc1", "{}", "{}", "success", "2024-01-01T10:00:02Z")
    insert_tool_call(c, r, cid, tool, "tc2", "{}", "{}", "error", "2024-01-01T10:00:03Z")
    tag = get_or_create_tag(c, "shell:test")
    for (eid,) in c.execute("SELECT id FROM events WHERE kind = 'tool_call' AND conversation_id = ?", (cid,)).fetchall():
        apply_tag(c, "tool_call", eid, tag)
    # a tag on the conversation itself must not count as a tool-call tag
    apply_tag(c, "conversation", cid, get_or_create_tag(c, "plain-tag"))

    # imagefirst: the first prompt has no text block, the second does (fallback path)
    cid = conv("imagefirst", "2024-01-02T10:00:00Z")
    p1 = insert_prompt(c, cid, "p1", "2024-01-02T10:00:00Z", sequence=0)
    insert_prompt_content(c, p1, 0, "image", '{"media": "x"}')
    p2 = insert_prompt(c, cid, "p2", "2024-01-02T10:00:05Z", sequence=1)
    insert_prompt_content(c, p2, 0, "text", _text("second prompt"))
    insert_response(c, cid, p2, unpriced, provider, "r2", "2024-01-02T10:00:06Z", input_tokens=3, output_tokens=1)

    # empty: the first prompt's text is blank, a later prompt has words (old pick takes the blank one)
    cid = conv("empty", "2024-01-03T10:00:00Z")
    p1 = insert_prompt(c, cid, "p1", "2024-01-03T10:00:00Z", sequence=0)
    insert_prompt_content(c, p1, 0, "text", _text("   "))
    p2 = insert_prompt(c, cid, "p2", "2024-01-03T10:00:05Z", sequence=1)
    insert_prompt_content(c, p2, 0, "text", _text("later words"))

    # noprompt: a response with no parent prompt (a preamble) and nothing else
    cid = conv("noprompt", "2024-01-04T10:00:00Z")
    insert_response(c, cid, None, priced, provider, "r3", "2024-01-04T10:00:00Z", input_tokens=2, output_tokens=2)

    # bare: a conversation with no events at all
    conv("bare", "2024-01-05T10:00:00Z")

    # long: a first prompt past the cut
    cid = conv("long", "2024-01-06T10:00:00Z")
    p = insert_prompt(c, cid, "p", "2024-01-06T10:00:00Z", sequence=0)
    insert_prompt_content(c, p, 0, "text", _text("word " * 200))
    insert_prompt_content(c, p, 1, "text", _text("second block"))

    rebuild_rollups(c)
    c.commit()
    yield _Archive(c, ids)
    c.close()


def _padded(ids, total):
    """The ids plus enough absent ones to reach ``total``."""
    return list(ids) + [f"absent-{i}" for i in range(total - len(ids))]


@pytest.mark.parametrize("count", [0, WHOLE_ARCHIVE_AT - 1, WHOLE_ARCHIVE_AT, WHOLE_ARCHIVE_AT + 50])
def test_tag_counts_agree_below_and_above_the_whole_archive_threshold(conn, count):
    ids = list(conn.ids.values())
    small = fetch_tool_call_tag_counts(conn, ids)
    big = fetch_tool_call_tag_counts(conn, _padded(ids, max(count, len(ids))))
    assert big == small
    assert small == {conn.ids["plain"]: {"shell:test": 2}}  # tool-call tags only


def test_tag_counts_drop_conversations_outside_the_ask(conn):
    only = [conn.ids["imagefirst"]]
    assert fetch_tool_call_tag_counts(conn, _padded(only, WHOLE_ARCHIVE_AT)) == {}


@pytest.mark.parametrize("max_chars,read_chars", [(240, None), (None, 4000), (10, 8), (240, 5)])
def test_openings_two_step_equals_the_per_conversation_pick(conn, max_chars, read_chars):
    ids = list(conn.ids.values())
    window = read_chars if read_chars is not None else (max_chars or 240) * 4
    oracle: dict[str, str] = {}
    for row in batched_in_query(conn, _OPENING_PICK, ids, prefix_params=(window,)):
        _keep_opening(oracle, row["conversation_id"], row["text"], max_chars)
    got = fetch_opening_prompt_texts(conn, ids, max_chars=max_chars, read_chars=read_chars)
    assert got == oracle


def test_openings_awkward_cases(conn):
    got = fetch_opening_prompt_texts(conn, list(conn.ids.values()))
    assert got[conn.ids["plain"]] == "hello there"
    assert got[conn.ids["imagefirst"]] == "second prompt"  # looks past a prompt with no text
    assert conn.ids["empty"] not in got  # a blank first block is the opening; blank is absent
    assert conn.ids["noprompt"] not in got
    assert conn.ids["bare"] not in got
    assert got[conn.ids["long"]].endswith("…") and len(got[conn.ids["long"]]) == 240


def test_preamble_set_form_equals_the_per_row_form(conn):
    def flags(predicate):
        return dict(conn.execute(f"SELECT c.id, {predicate} FROM conversations c").fetchall())

    assert flags(_HAS_PREAMBLE_SET_SQL) == flags(_HAS_PREAMBLE_SQL)
    assert flags(_HAS_PREAMBLE_SQL)[conn.ids["noprompt"]] == 1


def test_unpriced_models_from_the_rollup_equal_the_response_scan(conn):
    scanned = {r["model_name"] for r in get_models_without_pricing(conn)}
    assert scanned == {"unpriced-model"}
    assert unpriced_model_names(conn) == scanned


def test_unpriced_models_without_a_rollup_take_the_scan(conn):
    conn.execute("DROP TABLE usage_by_conv_model")
    assert unpriced_model_names(conn) == {"unpriced-model"}
