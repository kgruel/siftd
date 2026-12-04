"""Tests for MCP result size budgeting, error translation, and envelope serialization."""

import json
from types import SimpleNamespace as NS

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from painted import Fidelity

from siftd.api.caveats import Finding
from siftd.api.conversations import AmbiguousPrefix
from siftd.mcp import translate_mcp_errors
from siftd.serialization.mcp import (
    MAX_RESULT_BYTES,
    bounded_result,
    fits_result_budget,
    serialize_mcp_result,
)
from siftd.storage.embeddings import IndexCompatError


def test_fits_result_budget_accepts_payload_within_limit():
    assert fits_result_budget({"ok": True, "items": ["a", "b"]})


def test_fits_result_budget_rejects_payload_over_limit():
    oversized = {"text": "x" * MAX_RESULT_BYTES}
    assert not fits_result_budget(oversized)


def test_fits_result_budget_counts_utf8_bytes_not_characters():
    # Each 'é' is 2 bytes in UTF-8; MAX_RESULT_BYTES // 2 + 100 chars exceeds budget.
    multibyte = {"text": "é" * (MAX_RESULT_BYTES // 2 + 100)}
    assert len(multibyte["text"]) < MAX_RESULT_BYTES
    assert not fits_result_budget(multibyte)


def test_bounded_result_returns_payload_when_within_budget():
    payload = {"results": [1, 2, 3]}
    assert bounded_result(payload) is payload


def test_bounded_result_raises_value_error_when_over_budget():
    with pytest.raises(ValueError, match="64 KiB"):
        bounded_result({"text": "x" * MAX_RESULT_BYTES})


def test_translate_mcp_errors_preserves_wire_message_and_structured_discriminants():
    with pytest.raises(ToolError, match="bad date"):
        with translate_mcp_errors():
            raise ValueError("bad date")

    compat = IndexCompatError(kind="schema_skew", message="index outdated", hint="Run siftd embed --rebuild.")
    with pytest.raises(ToolError, match="Run siftd embed --rebuild") as exc_info:
        with translate_mcp_errors():
            raise compat
    assert "index outdated" in str(exc_info.value)

    ambiguous = AmbiguousPrefix(prefix="01ABC", matched_ids=["01ABC1", "01ABC2"], total=2, noun="events")
    with pytest.raises(ToolError) as amb_exc:
        with translate_mcp_errors():
            raise ambiguous
    payload = json.loads(str(amb_exc.value))
    assert payload["kind"] == "ambiguous_prefix"
    assert payload["matched_ids"] == ["01ABC1", "01ABC2"]


def test_serialize_mcp_result_attaches_non_text_caveats_across_compact_fallback():
    findings = [
        Finding(check="text-only", severity="info", message="skip me", fix_available=False, channel="text"),
        Finding(check="degraded", severity="warning", message="Fell back to FTS.", fix_available=False, channel="both"),
    ]
    rows = [
        {
            "conversation_id": "c1",
            "score": 0.9,
            "chunk_type": "exchange",
            "text": "long " * 200,
            "turn_index": 0,
            "event_id": "e1",
        }
    ]
    sv = NS(results=rows, view="chunks", n_skipped=0, empty_reason=None, tier1=None, tier2=None)
    compact = serialize_mcp_result(
        "search", sv, findings=findings, fidelity=Fidelity(), mode="fts", max_bytes=700,
    )
    assert compact["truncated"] is True
    assert [c["check"] for c in compact["caveats"]] == ["degraded"]
    assert len(compact["results"][0]["text"]) <= 200
