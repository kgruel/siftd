"""The pricing caveat asks about the page, not the corpus.

`get_models_without_pricing` scans `event_response` (1.8M rows on the production
anchor) and builds a temp B-tree for its inner `DISTINCT`: 6.2-10.4 s warm and 9.1-13.1 s
cold, on *every* list page that has an unpriced row — steady state on a server, not just
after an upgrade. `unpriced_models_for_conversations` asks the same question with the
same price rule, restricted to the conversations on the page: 70 ms warm / 196 ms cold
for a 20-conversation page.

Three things this file guards:

* the answer still agrees with the cost rule (`cost IS NULL`), because a caveat that
  disagrees with the column it explains is worse than no caveat;
* the global form stays the oracle — the scoped form is a *narrowing* (a model unpriced
  only in other conversations no longer flags these rows), so scoped ⊆ global;
* the plan: no scan of `event_response` or `events` for a list page.
"""

from __future__ import annotations

import sqlite3

import pytest

from siftd.storage.sqlite import (
    get_models_without_pricing,
    open_database,
    unpriced_models_for_conversations,
)

CORPUS = [
    {
        "external_id": "c1",
        "prompt_text": "one",
        "response_text": "two",
        "model": "priced-model",
        "provider": "anthropic",
    },
    {
        "external_id": "c2",
        "prompt_text": "three",
        "response_text": "four",
        "model": "unpriced-model",
        "provider": "anthropic",
    },
]


def _db(tmp_path, models_by_external_id=None):
    """A database whose conversations use the named models, with prices set up.

    `make_db` gives every conversation one model, so the per-conversation model is
    rewritten here through `event_response` — the table the caveat actually reads.
    """
    from conftest import make_db

    from siftd.storage.sqlite import get_or_create_model, get_or_create_provider

    models = models_by_external_id or {c["external_id"]: c["model"] for c in CORPUS}
    path = tmp_path / "pricing.db"
    make_db(path, conversations=[
        {"external_id": external_id, "prompt_text": f"q-{external_id}", "response_text": f"a-{external_id}"}
        for external_id in models
    ])
    conn = open_database(path)
    try:
        for external_id, model_name in models.items():
            model_id = get_or_create_model(conn, model_name)
            conn.execute(
                "UPDATE event_response SET model_id = ? WHERE event_id IN"
                " (SELECT id FROM events WHERE conversation_id IN"
                "  (SELECT id FROM conversations WHERE external_id = ?))",
                (model_id, external_id),
            )
        for name in models.values():
            model_id = get_or_create_model(conn, name)
            conn.execute("DELETE FROM pricing WHERE model_id = ?", (model_id,))
            if name == "priced-model":
                provider_id = get_or_create_provider(conn, "test_provider")
                conn.execute(
                    "INSERT INTO pricing (model_id, provider_id, input_per_mtok,"
                    " output_per_mtok, source) VALUES (?, ?, 1.0, 2.0, 'test')",
                    (model_id, provider_id),
                )
        conn.commit()
    finally:
        conn.close()
    return path


def _ids(db):
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return {
            row[0]: row[1]
            for row in conn.execute("SELECT external_id, id FROM conversations")
        }
    finally:
        conn.close()


@pytest.fixture
def db(tmp_path):
    return _db(tmp_path)


class TestScopedAnswers:
    def test_only_the_models_of_these_conversations(self, db):
        conv = _ids(db)
        conn = open_database(db, read_only=True)
        try:
            scoped = unpriced_models_for_conversations(conn, [conv["c2"]])
            assert [r["model_name"] for r in scoped] == ["unpriced-model"], scoped
            priced_only = unpriced_models_for_conversations(conn, [conv["c1"]])
            assert priced_only == [], "a priced page must not flag anything"
        finally:
            conn.close()

    def test_no_ids_is_no_work(self, db):
        conn = open_database(db, read_only=True)
        try:
            assert unpriced_models_for_conversations(conn, []) == []
        finally:
            conn.close()

    def test_missing_pricing_table_answers_empty(self, tmp_path):
        path = tmp_path / "nopricing.db"
        conn = open_database(path)
        try:
            conn.execute("DROP TABLE pricing")
            conn.commit()
            assert unpriced_models_for_conversations(conn, ["whatever"]) == []
        finally:
            conn.close()

    def test_an_incomplete_price_row_is_unpriced_in_both_forms(self, db):
        """The cost rule: both rates or it prices nothing (so cost is NULL too)."""
        conv = _ids(db)
        conn = open_database(db)
        try:
            conn.execute("UPDATE pricing SET output_per_mtok = NULL"
                         " WHERE model_id = (SELECT id FROM models WHERE name = 'priced-model')")
            conn.commit()
            scoped = {r["model_name"] for r in unpriced_models_for_conversations(conn, [conv["c1"]])}
            global_ = {r["model_name"] for r in get_models_without_pricing(conn)}
            assert "priced-model" in scoped
            assert scoped <= global_
        finally:
            conn.close()


class TestTheGlobalFormIsTheOracle:
    """Narrowing only: the scoped answer is always a subset of the global one."""

    def test_scoped_is_a_subset_of_global_for_every_conversation(self, db):
        conv = _ids(db)
        global_ = None
        conn = open_database(db, read_only=True)
        try:
            global_ = {r["model_name"] for r in get_models_without_pricing(conn)}
            for conversation_id in conv.values():
                scoped = {r["model_name"]
                          for r in unpriced_models_for_conversations(conn, [conversation_id])}
                assert scoped <= global_, (conversation_id, scoped, global_)
        finally:
            conn.close()

    def test_the_page_form_flags_only_pages_that_have_the_model(self, tmp_path):
        path = _db(tmp_path, {"a": "priced-model", "b": "rare"})
        conn = open_database(path)
        try:
            conn.execute("DELETE FROM pricing WHERE model_id IN"
                         " (SELECT id FROM models WHERE name = 'rare')")
            conn.commit()
            conv = _ids(path)
            only_common = unpriced_models_for_conversations(conn, [conv["a"]])
            assert only_common == [], "unpriced elsewhere is not unpriced here"
            global_ = {r["model_name"] for r in get_models_without_pricing(conn)}
            assert global_ == {"rare"}, global_
        finally:
            conn.close()


class TestThePlan:
    def _sql(self, db, ids):
        captured: list[str] = []
        conn = open_database(db, read_only=True)
        try:
            conn.set_trace_callback(captured.append)
            unpriced_models_for_conversations(conn, ids)
            conn.set_trace_callback(None)
        finally:
            conn.close()
        main = [s for s in captured if s.strip().upper().startswith("SELECT DISTINCT M.NAME")]
        assert main, captured[-3:]
        return main[-1]

    def test_the_facet_does_not_scan_the_corpus_tables(self, db):
        ids = list(_ids(db).values())
        conn = open_database(db, read_only=True)
        try:
            plan = conn.execute("EXPLAIN QUERY PLAN " + self._sql(db, ids)).fetchall()
        finally:
            conn.close()
        renders = [row[-1] for row in plan]
        assert not any("SCAN event_response" in r for r in renders), renders
        assert not any(r.startswith("SCAN events") or " SCAN events" in r for r in renders), renders

    def test_a_page_costs_a_bounded_number_of_statements(self, db):
        statements: list[str] = []
        conn = open_database(db, read_only=True)
        try:
            conn.set_trace_callback(statements.append)
            unpriced_models_for_conversations(conn, list(_ids(db).values()))
            conn.set_trace_callback(None)
        finally:
            conn.close()
        assert len(statements) <= 6, statements
