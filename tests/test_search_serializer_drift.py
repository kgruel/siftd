"""Anti-drift tests for search dataclass serialization."""

from dataclasses import fields
from types import SimpleNamespace as NS

import pytest

from siftd.domain.search_types import ConversationSearchSummary, ScoreBreakdown, SearchChunk
from siftd.serialization.serve_fmt import render_search


def test_serve_search_chunk_serialization_default_includes_internal_ids():
    """Phase 2: render_search() default mode includes chunk_id and source_ids."""
    chunk = SearchChunk(
        conversation_id="c1",
        score=0.9,
        text="hello",
        chunk_type="exchange",
        workspace_path="/repo",
        started_at="2024-01-01T00:00:00Z",
        chunk_id="k1",
        source_ids=["p1"],
        breakdown=ScoreBreakdown(embedding_sim=0.9),
        file_refs=[],
        exchanges=[("p1", "q", "a")],
        context_window=[("p1", "q", "a", True)],
    )
    out = render_search([chunk], NS(depth=1))
    result = out["results"][0]

    assert result["chunk_id"] == "k1"
    assert result["source_ids"] == ["p1"]
    assert "conversation_id" in result


def test_serve_search_curated_shape_and_roundtrip():
    """Slice 4: serve_fmt emits the curated wire chunk shape (mirroring
    output/json_fmt — a ``conversation`` sub-object, not raw dataclass fields),
    and carries the fields the deserializer needs to rebuild a render-identical
    SearchView (display_label, exchanges)."""
    from siftd.api.deserialize import deserialize_search_view
    from siftd.domain.search_types import SearchView

    chunk = SearchChunk(
        conversation_id="c1",
        score=0.9,
        text="hello",
        chunk_type="exchange",
        workspace_path="/repo",
        started_at="2024-01-01T00:00:00Z",
        chunk_id="k1",
        source_ids=["p1"],
        breakdown=ScoreBreakdown(embedding_sim=0.9),
        file_refs=[],
        exchanges=[("p1", "q", "a")],
        context_window=[("p1", "q", "a", True)],
    )
    sv = SearchView(results=[chunk.to_render_dict()], view="chunks")
    out = render_search(sv, NS(depth=1), mode="hybrid")
    result = out["results"][0]

    # Curated public shape (matches output/json_fmt), NOT the raw dataclass fields.
    assert result["conversation_id"] == "c1"
    assert result["chunk_id"] == "k1"
    assert result["source_ids"] == ["p1"]
    assert result["conversation"] == {"started_at": "2024-01-01", "workspace": "/repo"}
    assert result["display_label"] == "EXCHANGE"
    assert result["exchanges"] == [["p1", "q", "a"]]
    assert "breakdown" in result
    assert out["view"] == "chunks" and out["mode"] == "hybrid"

    # Round-trips back to a render-dict the formatters consume.
    back = deserialize_search_view(out)
    assert back.view == "chunks"
    r0 = back.results[0]
    assert r0["_workspace"] == "/repo" and r0["_started_at"] == "2024-01-01"
    assert r0["_exchanges"] == [("p1", "q", "a")]
    assert r0["chunk_id"] == "k1" and r0["source_ids"] == ["p1"]


def test_scorebreakdown_rrf_fields_survive_wire_roundtrip():
    """Slice 4: vector_rank / keyword_rank / fused_score must survive render_search
    (into the wire dict) AND deserialize_search_view (back onto ScoreBreakdown).

    The prior round-trip test only asserted ``"breakdown" in result`` — vacuous for
    the new fields; a serializer that dropped them would still pass. This pins the
    exact keys/values on both wire crossings."""
    from siftd.api.deserialize import deserialize_search_view
    from siftd.domain.search_types import SearchView

    chunk = SearchChunk(
        conversation_id="c1",
        score=0.031513,  # the fused score in hybrid mode
        text="hello",
        chunk_type="exchange",
        chunk_id="k1",
        source_ids=["p1"],
        breakdown=ScoreBreakdown(
            embedding_sim=0.42, vector_rank=2, keyword_rank=5, fused_score=0.031513
        ),
    )
    out = render_search(SearchView(results=[chunk.to_render_dict()], view="chunks"), NS(depth=1), mode="hybrid")
    wire_bd = out["results"][0]["breakdown"]
    assert wire_bd["vector_rank"] == 2
    assert wire_bd["keyword_rank"] == 5
    assert wire_bd["fused_score"] == pytest.approx(0.031513)  # to_dict rounds to 6dp

    back_bd = deserialize_search_view(out).results[0]["breakdown"]
    assert isinstance(back_bd, ScoreBreakdown)
    assert back_bd.vector_rank == 2
    assert back_bd.keyword_rank == 5
    assert back_bd.fused_score == pytest.approx(0.031513)


def test_conversation_summary_render_mapping_is_explicit():
    """Conversation summary renderer must map all dataclass fields intentionally."""
    summary = ConversationSearchSummary(
        conversation_id="c1",
        max_score=0.9,
        mean_score=0.8,
        chunk_count=3,
        best_excerpt="x",
        workspace_path="repo",
        started_at="2024-01-01",
        file_refs=[],
    )
    rendered = summary.to_render_dict()

    mapped = {
        "conversation_id": rendered["conversation_id"],
        "max_score": rendered["max_score"],
        "mean_score": rendered["mean_score"],
        "chunk_count": rendered["chunk_count"],
        "best_excerpt": rendered["best_excerpt"],
        "workspace_path": rendered["_workspace"],
        "started_at": rendered["_started_at"],
        "file_refs": rendered["file_refs"],
    }
    expected_keys = {f.name for f in fields(ConversationSearchSummary)}
    assert set(mapped.keys()) == expected_keys


@pytest.mark.parametrize(("view", "key"), [("chunks", "results"), ("thread", "tier2")])
def test_local_and_delegated_chunk_projections(view, key):
    from siftd.domain.search_types import SearchView
    from siftd.output.json_fmt import render_search as render_local

    row = {
        "conversation_id": "session",
        "score": 0.123456,
        "event_id": "event",
        "display_label": "PROMPT",
        "tags": ["work"],
        "_exchanges": [("event", "prompt", "response")],
        "_context": [("event", "prompt", "response", True)],
        "file_refs": [NS(basename="f", path="/f", op="r", content="abc")],
    }
    sv = SearchView(results=[row] if view == "chunks" else [], view=view, tier2=[row])
    local = render_local(sv, NS(depth=1))
    wire = render_search(sv, NS(depth=1))
    assert local["result_count"] == wire["result_count"] == 1
    common = local[key][0]
    assert common["score"] == 0.1235 and common["event_id"] == "event"
    assert common["file_refs"] == [{"basename": "f", "path": "/f", "op": "r", "content_length": 3}]
    extras = {
        "display_label": "PROMPT", "tags": ["work"],
        "exchanges": [["event", "prompt", "response"]],
        "context": [["event", "prompt", "response", True]],
    }
    assert common.keys().isdisjoint(extras)
    assert wire[key][0] == common | extras


def test_compact_projection_preserves_addressability_and_handles_none():
    from siftd.domain.search_types import SearchView

    chunk_row = {
        "conversation_id": "c1",
        "event_id": "e1",
        "turn_index": 3,
        "score": 0.87654,
        "text": None,
        "_exchanges": [("e1", "huge " * 500, "huge " * 500)],
        "file_refs": [NS(basename="f", path="/f", op="r", content="abc")],
    }
    sv_chunks = SearchView(results=[chunk_row], view="chunks")
    compact_chunks = render_search(sv_chunks, NS(depth=1), mode="fts", compact=True)
    assert compact_chunks["truncated"] is True
    assert compact_chunks["results"] == [{
        "conversation_id": "c1",
        "score": 0.8765,
        "turn_index": 3,
        "text": "",
        "event_id": "e1",
    }]

    conv_row = {
        "conversation_id": "c2",
        "max_score": 0.5,
        "mean_score": 0.4,
        "chunk_count": 2,
        "best_excerpt": None,
    }
    sv_convs = SearchView(results=[conv_row], view="conversations")
    compact_convs = render_search(sv_convs, NS(depth=1), mode="fts", compact=True)
    assert compact_convs["truncated"] is True
    assert compact_convs["results"] == [{
        "conversation_id": "c2",
        "max_score": 0.5,
        "best_excerpt": "",
    }]
