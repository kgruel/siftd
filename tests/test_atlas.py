"""The atlas survey and related conversations over a tiny embeddings index: statuses, shape, kin, names, caches, owners."""

import json
import time

import pytest
from fakes.archive import TOPICS, build_archive, write_index
from fakes.embedding_corpus import use_backend
from fakes.embeddings import FakeBackend

from siftd.api import atlas as atlas_api
from siftd.storage.embeddings import open_embeddings_db, set_meta


@pytest.fixture(autouse=True)
def _fresh_memory():
    atlas_api.clear_atlas_cache()
    yield
    atlas_api.clear_atlas_cache()


@pytest.fixture(autouse=True)
def backend():
    """A usable embedding backend, which the atlas needs as search does; ``backend.undo()`` takes it away."""
    with pytest.MonkeyPatch.context() as mp:
        use_backend(mp, FakeBackend())
        yield mp


@pytest.fixture
def archive(tmp_path):
    return build_archive(tmp_path)


def _atlas(arch, **kwargs):
    return atlas_api.get_atlas(db_path=arch.db, embed_db=arch.embed_db, **kwargs)


class TestStatus:
    def test_no_index_is_a_status_with_what_to_run(self, tmp_path):
        arch = build_archive(tmp_path)
        arch.embed_db.unlink()
        a = _atlas(arch)
        assert (a.status, a.hint, a.ids, a.places) == ("no_index", "siftd embed", [], [])
        assert len(a.unplaced) == len(arch.ids)

    def test_an_index_with_no_chunks_is_empty(self, tmp_path):
        arch = build_archive(tmp_path, indexed=[])
        a = _atlas(arch)
        assert (a.status, a.hint, a.ids) == ("empty", "siftd embed", [])

    def test_an_index_whose_chunks_cannot_be_read_needs_rebuilding(self, archive):
        conn = open_embeddings_db(archive.embed_db)
        conn.execute("ALTER TABLE chunks RENAME COLUMN embedding TO vector")
        conn.commit()
        conn.close()
        a = _atlas(archive)
        assert (a.status, a.hint) == ("needs_rebuild", "siftd embed --rebuild")

    @pytest.mark.parametrize("version", ["2", "4"])
    def test_any_schema_version_whose_chunks_read_is_ready(self, archive, version):
        """A v2 index ``siftd embed`` has not yet upgraded (or a newer one) still gives the sheet."""
        conn = open_embeddings_db(archive.embed_db)
        set_meta(conn, "schema_version", version)
        conn.close()
        assert _atlas(archive).status == "ready"
        r = atlas_api.related_conversations(archive.ids["orchard0"], db_path=archive.db, embed_db=archive.embed_db)
        assert r.status == "ready" and r.related

    def test_a_missing_database_is_an_error_not_a_status(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            atlas_api.get_atlas(db_path=tmp_path / "nope.db", embed_db=tmp_path / "e.db")

    def test_the_configured_database_reads_its_paired_index(self):
        from siftd.paths import db_path, embeddings_db_path

        for directory in (db_path().parent, embeddings_db_path().parent):
            directory.mkdir(parents=True, exist_ok=True)
        arch = build_archive(db_path().parent, embed_db=embeddings_db_path())
        assert atlas_api.get_atlas().status == "ready"
        assert atlas_api.related_conversations(arch.ids["orchard0"]).status == "ready"

    def test_an_alternate_database_never_opens_the_configured_index(self, archive):
        """Main's pairing rule: an alternate ``db_path`` with no ``embed_db`` has no index."""
        from siftd.paths import embeddings_db_path

        configured = embeddings_db_path()
        configured.parent.mkdir(parents=True, exist_ok=True)
        configured.write_bytes(b"unrelated index")
        a = atlas_api.get_atlas(db_path=archive.db)
        hint = "configure db.path and embed.db_path for this corpus"
        assert (a.status, a.hint, a.index, a.ids) == ("no_index", hint, None, [])
        assert len(a.unplaced) == len(archive.ids)
        r = atlas_api.related_conversations(archive.ids["orchard0"], db_path=archive.db)
        assert (r.status, r.related) == ("no_index", [])

    @pytest.mark.parametrize("setting", ["off", None], ids=["off", "unset"])
    def test_without_an_embedding_backend_there_is_no_atlas(self, archive, backend, setting):
        """As search falls back to keywords, the atlas and related answer ``no_index`` over a good index."""
        from siftd.config import set_config

        backend.undo()
        if setting:
            set_config("embed.backend", setting)
        a = _atlas(archive)
        hint = "configure embed.backend and run 'siftd embed'"
        assert (a.status, a.hint, a.index, a.ids, a.places) == ("no_index", hint, None, [], [])
        assert len(a.unplaced) == len(archive.ids)
        r = atlas_api.related_conversations(archive.ids["orchard0"], db_path=archive.db, embed_db=archive.embed_db)
        assert (r.status, r.related) == ("no_index", [])


class TestSurvey:
    def test_the_sheet_is_columnar_normalised_and_long_along_x(self, archive):
        a = _atlas(archive)
        n = len(archive.ids)
        assert a.status == "ready"
        assert len(a.ids) == len(a.x) == len(a.y) == len(a.cluster) == n
        assert len(a.nn) == 3 * n
        assert a.ids == sorted(a.ids)
        assert max(max(map(abs, a.x)), max(map(abs, a.y))) == pytest.approx(1.0)
        assert all(round(v, 4) == v for v in a.x + a.y)
        mean_x, mean_y = sum(a.x) / n, sum(a.y) / n
        assert sum((v - mean_x) ** 2 for v in a.x) >= sum((v - mean_y) ** 2 for v in a.y)
        assert a.index == {"built_at": "2026-11-29T18:01:34Z", "model": "BAAI/bge-small-en-v1.5", "dimension": 16,
                           "conversations_indexed": n, "conversations_empty": 0, "conversations_total": n,
                           "chunks": 4 * n}
        assert a.layout["method"] == "knn-force" and a.layout["placed_later"] == 0
        assert 0 <= a.layout["neighbours_kept"] <= 1 and len(a.layout["survey"]) == 8

    def test_each_place_is_one_topic_named_on_its_own_grains(self, archive):
        a = _atlas(archive)
        assert len(a.places) == 4
        position = {cid: (x, y) for cid, x, y in zip(a.ids, a.x, a.y, strict=True)}
        for place in a.places:
            members = [cid for cid, c in zip(a.ids, a.cluster, strict=True) if c == place.id]
            topics = {archive.topic_of[m] for m in members}
            assert len(topics) == 1 and place.size == len(members) == 9
            (topic,) = topics
            assert tuple(place.centre) in {position[m] for m in members}
            assert set(place.exemplars) <= set(members) and len(place.exemplars) == 3
            leaf = TOPICS[topic][0].rsplit("/", 1)[-1]
            assert place.name.split(" / ")[0] == leaf
            assert set(place.terms) & set(TOPICS[topic][2])
            assert place.workspace == {"name": leaf, "path": TOPICS[topic][0], "share": 1.0}
            assert place.harness == {"name": TOPICS[topic][1], "share": 1.0}
        assert len({p.name for p in a.places}) == 4

    def test_names_never_contain_a_tool_name(self, archive):
        forbidden = {"file.read", "file.edit", "file.write", "read_file", "send_message", "shell.execute", "update_goal"}
        places = _atlas(archive).places
        assert places
        for place in places:
            words = set(place.name.split(" / ")) | set(place.terms)
            assert words.isdisjoint(forbidden), place.name

    def test_neighbours_are_never_kin(self, archive):
        a = _atlas(archive)
        index = {cid: i for i, cid in enumerate(a.ids)}
        ids = archive.ids
        swarm = {ids[f"lighthouse{n}"] for n in range(5)}
        for member in swarm:
            neighbours = {a.ids[j] for j in a.nn[3 * index[member]: 3 * index[member] + 3] if j >= 0}
            assert len(neighbours) == 3
            brood = {ids[f"lighthouse{n}"] for n in (1, 2, 3)}
            kin = {
                ids["lighthouse0"]: swarm - {member},
                ids["lighthouse4"]: {ids["lighthouse0"]},
            }.get(member, (brood | {ids["lighthouse0"]}) - {member})
            assert not neighbours & kin, member

    def test_the_same_index_gives_the_same_survey(self, archive, tmp_path):
        first = _atlas(archive)
        atlas_api.clear_atlas_cache()
        for f in (tmp_path / "_xdg_cache" / "siftd").glob("atlas-*"):
            f.unlink()
        second = _atlas(archive)
        for a in (first, second):
            a.layout.pop("surveyed_at")
        assert json.dumps(first.__dict__, default=lambda o: o.__dict__) == json.dumps(
            second.__dict__, default=lambda o: o.__dict__,
        )


class TestCache:
    def test_a_survey_is_reused_from_memory_and_then_from_its_file(self, archive, monkeypatch, tmp_path):
        import sqlite3

        _add_unplaceable(archive)
        first = _atlas(archive)
        cache = tmp_path / "_xdg_cache" / "siftd"
        [survey] = cache.glob("atlas-survey-*.json")
        saved_at = survey.stat().st_mtime_ns
        connect = sqlite3.connect
        reads = []

        def trace_database_reads(database, *args, **kwargs):
            conn = connect(database, *args, **kwargs)
            if str(archive.db) in str(database):
                conn.set_trace_callback(reads.append)
            return conn

        monkeypatch.setattr(sqlite3, "connect", trace_database_reads)
        assert _atlas(archive).layout == first.layout
        assert not any("event_content" in statement.lower() for statement in reads)

        atlas_api.clear_atlas_cache()
        reads.clear()
        again = _atlas(archive)
        assert again.x == first.x and again.layout == first.layout
        assert any("event_content" in statement.lower() for statement in reads)
        assert survey.stat().st_mtime_ns == saved_at
        assert list(cache.glob("atlas-vectors-*.npz"))

    def test_a_new_model_is_a_new_survey(self, archive):
        first = _atlas(archive)
        conn = open_embeddings_db(archive.embed_db)
        set_meta(conn, "model", "another/model")
        conn.close()
        second = _atlas(archive)
        assert second.index["model"] == "another/model"
        assert second.layout["survey"] != first.layout["survey"]

    def test_a_large_cold_survey_is_built_off_the_request(self, archive, monkeypatch):
        """First the vectors, then the survey, each in the background; every answer meanwhile is ``building``."""
        monkeypatch.setattr(atlas_api, "SYNC_LIMIT", 0)
        first = _atlas(archive)
        assert first.status == "building" and first.ids == [] and first.places == []
        assert first.index["conversations_indexed"] is None and first.index["chunks"] is None
        assert first.index["conversations_empty"] is None
        answers = [first.status]
        deadline = time.monotonic() + 30
        while answers[-1] == "building" and time.monotonic() < deadline:
            time.sleep(0.05)
            answers.append(_atlas(archive).status)
        assert answers[-1] == "ready" and set(answers) == {"building", "ready"}


class TestOwner:
    def test_each_owner_surveys_only_what_they_may_see(self, tmp_path):
        arch = build_archive(tmp_path, owners=True)
        alice = _atlas(arch, owner="alice")
        bob = _atlas(arch, owner="bob")
        glacier = {cid for cid, t in arch.topic_of.items() if t == "glacier"}
        assert set(bob.ids) == glacier and not set(alice.ids) & glacier
        assert alice.index["conversations_total"] == 27 and bob.index["conversations_total"] == 9
        assert not any("glacier" in p.name or set(p.terms) & set(TOPICS["glacier"][2]) for p in alice.places)
        assert alice.layout["survey"] != bob.layout["survey"]

    def test_an_owner_who_sees_nothing_has_an_empty_sheet(self, tmp_path):
        arch = build_archive(tmp_path, owners=True)
        a = _atlas(arch, owner="carol")
        assert (a.status, a.ids, a.unplaced) == ("empty", [], [])


class TestRelated:
    def _related(self, arch, name, **kwargs):
        return atlas_api.related_conversations(arch.ids[name], db_path=arch.db, embed_db=arch.embed_db, **kwargs)

    def test_neighbours_by_meaning_with_their_kin_named(self, archive):
        ids = archive.ids
        r = self._related(archive, "lighthouse1", n=35)
        assert r.status == "ready" and r.basis == "conversation-mean-centred"
        assert r.index == {"built_at": "2026-11-29T18:01:34Z", "model": "BAAI/bge-small-en-v1.5"}
        assert len(r.related) == 35 and ids["lighthouse1"] not in {x.id for x in r.related}
        scores = [x.score for x in r.related]
        assert scores == sorted(scores, reverse=True)
        kin = {x.id: x.kin for x in r.related if x.kin}
        assert kin == {ids["lighthouse0"]: "parent", ids["lighthouse2"]: "sibling", ids["lighthouse3"]: "sibling"}
        top = {archive.topic_of[x.id] for x in r.related[:8]}
        assert top == {"lighthouse"}
        parent = {x.id: x.kin for x in self._related(archive, "lighthouse0", n=35).related if x.kin}
        assert parent == {ids[f"lighthouse{n}"]: ("child" if n < 4 else "fork") for n in range(1, 5)}

    def test_kin_can_be_left_out(self, archive):
        r = self._related(archive, "lighthouse1", n=12, kin="exclude")
        assert len(r.related) == 12 and all(x.kin is None for x in r.related)
        assert {archive.ids[f"lighthouse{n}"] for n in (0, 2, 3)}.isdisjoint({x.id for x in r.related})

    def test_an_unknown_id_is_none_and_bad_knobs_are_value_errors(self, archive):
        assert atlas_api.related_conversations("NOPE", db_path=archive.db, embed_db=archive.embed_db) is None
        with pytest.raises(ValueError):
            self._related(archive, "orchard0", n=0)
        with pytest.raises(ValueError):
            self._related(archive, "orchard0", kin="maybe")

    def test_without_vectors_the_status_says_why(self, tmp_path):
        arch = build_archive(tmp_path, indexed=[f"orchard{n}" for n in range(9)])
        assert self._related(arch, "glacier0").status == "not_indexed"
        assert self._related(arch, "glacier0").related == []
        arch.embed_db.unlink()
        assert self._related(arch, "orchard0").status == "no_index"

    def test_a_copy_of_a_neighbour_is_collapsed(self, archive):
        """orchard2 re-indexed with exactly orchard1's chunks, as the indexer would store a session stored twice."""
        import numpy as np

        from siftd.storage.embeddings import store_chunk, upsert_indexed_state

        conn = open_embeddings_db(archive.embed_db)
        rows = conn.execute("SELECT chunk_type, text, embedding FROM chunks WHERE conversation_id = ?",
                            (archive.ids["orchard1"],)).fetchall()
        conn.execute("DELETE FROM chunks WHERE conversation_id = ?", (archive.ids["orchard2"],))
        for kind, text, blob in rows:
            store_chunk(conn, archive.ids["orchard2"], kind, text, np.frombuffer(blob, dtype=np.float32).tolist())
        upsert_indexed_state(conn, archive.ids["orchard2"], "fp-copy", len(rows))
        conn.commit()
        conn.close()
        r = self._related(archive, "orchard0", n=20)
        ids = [x.id for x in r.related]
        assert r.duplicates == 1 and len(ids) == 20
        assert (archive.ids["orchard1"] in ids) != (archive.ids["orchard2"] in ids)


def _add_unplaceable(arch) -> dict[str, str]:
    """Conversations the index does not hold: four with no exchange to embed, one waiting for ``siftd embed``."""
    from siftd.storage.sqlite import (
        get_or_create_harness,
        get_or_create_tool,
        insert_conversation,
        insert_prompt,
        insert_prompt_content,
        insert_response,
        insert_tool_call,
        open_database,
    )

    conn = open_database(arch.db)
    harness = get_or_create_harness(conn, "claude_code", source="anthropic", log_format="jsonl")
    at = "2026-11-20T09:00:00Z"
    made = {name: insert_conversation(conn, f"claude_code::{name}", harness, None, at)
            for name in ("bare", "mute", "blank", "tools", "waiting")}
    insert_prompt_content(conn, insert_prompt(conn, made["mute"], "p-mute", at), 0, "image", json.dumps({"data": "x"}))
    insert_prompt_content(conn, insert_prompt(conn, made["blank"], "p-blank", at), 0, "text",
                          json.dumps({"text": "  \n\t"}))
    rid = insert_response(conn, made["tools"], None, None, None, "r-tools", at)
    insert_tool_call(conn, rid, made["tools"], get_or_create_tool(conn, "shell.execute"), "t-tools", "{}", None,
                     "success", at)
    insert_prompt_content(conn, insert_prompt(conn, made["waiting"], "p-waiting", at), 0, "text",
                          json.dumps({"text": "Look after the lamp"}))
    conn.commit()
    conn.close()
    return made


class TestEmpty:
    """``conversations_empty``: what the index does not hold and ``siftd embed`` never will."""

    def test_empty_conversations_are_counted_apart_from_the_waiting(self, archive):
        made = _add_unplaceable(archive)
        index = _atlas(archive).index
        assert (index["conversations_indexed"], index["conversations_empty"], index["conversations_total"]) == (
            36, 4, 41,
        )
        waiting = index["conversations_total"] - index["conversations_indexed"] - index["conversations_empty"]
        assert waiting == 1 and made["waiting"] in _atlas(archive).unplaced

    def test_a_conversation_answered_since_is_no_longer_empty(self, archive):
        """A write that gives one an exchange moves it to the waiting, though neither the index nor the conversation table changed."""
        from siftd.storage.sqlite import insert_response, insert_response_content, open_database

        made = _add_unplaceable(archive)
        assert _atlas(archive).index["conversations_empty"] == 4
        conn = open_database(archive.db)
        prompt = conn.execute("SELECT id FROM events WHERE conversation_id = ?", (made["mute"],)).fetchone()[0]
        rid = insert_response(conn, made["mute"], prompt, None, None, "r-mute", "2026-11-20T09:00:05Z")
        insert_response_content(conn, rid, 0, "text", json.dumps({"text": "A picture of a lighthouse."}))
        conn.commit()
        conn.close()
        assert _atlas(archive).index["conversations_empty"] == 3

    def test_with_no_chunks_every_empty_one_is_still_counted(self, tmp_path):
        arch = build_archive(tmp_path, indexed=[])
        _add_unplaceable(arch)
        a = _atlas(arch)
        assert a.status == "empty"
        assert (a.index["conversations_indexed"], a.index["conversations_empty"], a.index["conversations_total"]) == (
            0, 4, 41,
        )

    def test_empty_is_exactly_what_the_chunker_makes_no_exchange_from(self, archive):
        from siftd.embeddings.chunker import extract_exchange_window_chunks
        from siftd.storage.queries import conversations_without_exchange
        from siftd.storage.sqlite import open_database

        made = _add_unplaceable(archive)
        conn = open_database(archive.db, read_only=True)
        try:
            every = [row[0] for row in conn.execute("SELECT id FROM conversations")]
            chunked = {c["conversation_id"] for c in extract_exchange_window_chunks(conn)}
            assert conversations_without_exchange(conn, every) == set(every) - chunked
            assert conversations_without_exchange(conn, every) == {made[n] for n in ("bare", "mute", "blank", "tools")}
        finally:
            conn.close()


def test_write_index_helper_indexes_a_subset(tmp_path):
    arch = build_archive(tmp_path, indexed=["orchard0"])
    write_index(arch.embed_db, arch, ["orchard1"])
    assert _atlas(arch).index["conversations_indexed"] == 2


class TestStandingSurvey:
    """Grains added to the index are set down on the kept survey; nothing surveyed moves."""

    LATER = [f"{t}{n}" for t in ("orchard", "compiler") for n in (6, 7, 8)]

    def _first(self, tmp_path):
        arch = build_archive(tmp_path, indexed=[n for n in _names() if n not in self.LATER])
        return arch, _atlas(arch)

    def test_new_grains_join_their_place_and_old_ones_stay_put(self, tmp_path):
        arch, before = self._first(tmp_path)
        write_index(arch.embed_db, arch, self.LATER)
        after = _atlas(arch)
        assert after.layout["survey"] == before.layout["survey"]
        assert after.layout["placed_later"] == 6 and after.layout["surveyed_at"] == before.layout["surveyed_at"]
        was = {cid: (x, y, c) for cid, x, y, c in zip(before.ids, before.x, before.y, before.cluster, strict=True)}
        now = {cid: (x, y, c) for cid, x, y, c in zip(after.ids, after.x, after.y, after.cluster, strict=True)}
        assert all(now[cid] == spot for cid, spot in was.items())
        place_of_topic = {arch.topic_of[cid]: c for cid, (_, _, c) in was.items()}
        for name in self.LATER:
            cid = arch.ids[name]
            assert now[cid][2] == place_of_topic[arch.topic_of[cid]]
            assert now[cid][:2] not in {spot[:2] for spot in was.values()}
        sizes = {p.id: p.size for p in after.places}
        assert sizes[place_of_topic["orchard"]] == 9 and sizes[place_of_topic["compiler"]] == 9
        n = len(after.ids)
        assert len(after.nn) == 3 * n and all(-1 <= j < n for j in after.nn)

    def test_the_standing_survey_is_kept_on_disk(self, tmp_path):
        arch, _ = self._first(tmp_path)
        write_index(arch.embed_db, arch, self.LATER)
        extended = _atlas(arch)
        atlas_api.clear_atlas_cache()
        again = _atlas(arch)
        assert again.x == extended.x and again.layout["placed_later"] == 6

    def test_a_removed_grain_leaves_and_moves_nothing(self, tmp_path):
        arch = build_archive(tmp_path)
        before = _atlas(arch)
        gone = arch.ids["glacier3"]
        conn = open_embeddings_db(arch.embed_db)
        conn.execute("DELETE FROM chunks WHERE conversation_id = ?", (gone,))
        conn.execute("DELETE FROM indexed_state WHERE conversation_id = ?", (gone,))
        conn.commit()
        conn.close()
        after = _atlas(arch)
        assert gone not in after.ids and gone in after.unplaced
        was = dict(zip(before.ids, zip(before.x, before.y, strict=True), strict=True))
        assert all(was[cid] == spot for cid, spot in zip(after.ids, zip(after.x, after.y, strict=True), strict=True))
        assert after.layout["survey"] == before.layout["survey"]
        assert all(after.ids[j] != gone for j in after.nn if j >= 0)

    def test_more_than_a_quarter_placed_later_is_surveyed_afresh(self, tmp_path):
        later = [f"{t}{n}" for t in ("orchard", "compiler") for n in range(3, 9)]
        arch = build_archive(tmp_path, indexed=[n for n in _names() if n not in later])
        before = _atlas(arch)
        write_index(arch.embed_db, arch, later)
        after = _atlas(arch)
        assert after.layout["survey"] != before.layout["survey"] and after.layout["placed_later"] == 0

    def test_at_scale_the_old_sheet_stands_while_the_new_one_is_built(self, tmp_path, monkeypatch):
        later = [f"{t}{n}" for t in ("orchard", "compiler") for n in range(3, 9)]
        arch = build_archive(tmp_path, indexed=[n for n in _names() if n not in later])
        before = _atlas(arch)
        monkeypatch.setattr(atlas_api, "SYNC_LIMIT", 0)
        write_index(arch.embed_db, arch, later)
        standing = _atlas(arch)
        assert standing.status == "ready" and standing.layout["survey"] == before.layout["survey"]
        assert standing.layout["placed_later"] == 12
        deadline = time.monotonic() + 30
        while atlas_api.survey_building() and time.monotonic() < deadline:
            time.sleep(0.05)
        fresh = _atlas(arch)
        assert fresh.layout["survey"] != before.layout["survey"] and fresh.layout["placed_later"] == 0


def _names() -> list[str]:
    return [f"{topic}{n}" for topic in TOPICS for n in range(9)]


def _blob_means(embed_db) -> dict[str, "object"]:
    """The oracle: each conversation's mean decoded straight from its blobs (exchange rows, else all)."""
    import numpy as np

    conn = open_embeddings_db(embed_db, read_only=True)
    try:
        rows = conn.execute("SELECT conversation_id, chunk_type, embedding FROM chunks").fetchall()
    finally:
        conn.close()
    grouped: dict[str, list] = {}
    for cid, kind, blob in rows:
        v = np.frombuffer(blob, dtype="<f4").astype(np.float64)
        grouped.setdefault(cid, []).append((kind, v / np.linalg.norm(v)))
    out = {}
    for cid, vs in grouped.items():
        pick = [v for k, v in vs if k == "exchange"] or [v for _, v in vs]
        total = np.sum(pick, axis=0)
        out[cid] = (total / np.linalg.norm(total), len(vs))
    return out


@pytest.mark.parametrize("sidecar", [False, True])
def test_the_vectors_are_the_means_of_the_matrix_search_scores(archive, sidecar):
    """Read from the loaded matrix (the sidecar's memory map when there is one), equal to the blobs' own means."""
    import numpy as np

    from siftd.storage import embeddings as estore
    from siftd.storage.vector_sidecar import refresh

    if sidecar:
        conn = open_embeddings_db(archive.embed_db)
        assert refresh(conn, archive.embed_db) == "rewritten"
        conn.close()
    estore._embedding_cache.invalidate()
    conn = open_embeddings_db(archive.embed_db, read_only=True)
    try:
        got = {cid: (vec, n) for cid, vec, n in estore.conversation_vectors(conn)}
        some = sorted(got)[:5]
        assert {cid: n for cid, _, n in estore.conversation_vectors(conn, [*some, "absent"])} == {
            cid: got[cid][1] for cid in some
        }
        snap = estore._ensure_cache_loaded(conn)
        assert isinstance(snap.matrix, np.memmap) == sidecar
    finally:
        conn.close()
        estore._embedding_cache.invalidate()
    oracle = _blob_means(archive.embed_db)
    assert set(got) == set(oracle)
    for cid, (vec, n) in got.items():
        assert vec.dtype == np.float32 and n == oracle[cid][1]
        assert np.allclose(vec, oracle[cid][0], atol=1e-6)


def test_a_conversations_first_chunks_are_found_through_its_own_index(archive):
    """Through ``idx_chunks_type`` each lookup walks every chunk of the type (minutes at 20,000 conversations)."""
    from siftd.storage.atlas_vectors import CHUNK_HEADS_SQL

    conn = open_embeddings_db(archive.embed_db, read_only=True)
    try:
        plan = " ".join(row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + CHUNK_HEADS_SQL, ("x", "exchange", 3)))
    finally:
        conn.close()
    assert "idx_chunks_conversation" in plan and "idx_chunks_type" not in plan


def test_a_workspace_named_like_an_id_never_leads_a_name():
    from siftd.api.atlas import _place_name
    from siftd.embeddings.atlas import reads_as_name

    assert not reads_as_name("agent-ae4c166f39f9c6792") and reads_as_name("web3-app") and reads_as_name("siftd")
    name = _place_name(None, ["vectors", "index"], {"name": "agent-ae4c166f39f9c6792"}, {"name": "claude_code"}, set())
    assert name == "vectors / index"
    taken = {"vectors / index"}
    assert _place_name(None, ["vectors", "index"], {"name": "agent-ae4c166f39f9c6792"}, {"name": "claude_code"}, taken) \
        == "vectors / index / claude_code"
