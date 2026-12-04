"""Tests for MCP result size budgeting in siftd.mcp."""

import pytest

from siftd.mcp import _MAX_RESULT_BYTES, bounded_result, fits_result_budget


def test_fits_result_budget_accepts_payload_within_limit():
    assert fits_result_budget({"ok": True, "items": ["a", "b"]})


def test_fits_result_budget_rejects_payload_over_limit():
    oversized = {"text": "x" * _MAX_RESULT_BYTES}
    assert not fits_result_budget(oversized)


def test_fits_result_budget_counts_utf8_bytes_not_characters():
    # Each 'é' is 2 bytes in UTF-8; _MAX_RESULT_BYTES // 2 + 100 chars exceeds budget.
    multibyte = {"text": "é" * (_MAX_RESULT_BYTES // 2 + 100)}
    assert len(multibyte["text"]) < _MAX_RESULT_BYTES
    assert not fits_result_budget(multibyte)


def test_bounded_result_returns_payload_when_within_budget():
    payload = {"results": [1, 2, 3]}
    assert bounded_result(payload) is payload


def test_bounded_result_raises_value_error_when_over_budget():
    with pytest.raises(ValueError, match="64 KiB"):
        bounded_result({"text": "x" * _MAX_RESULT_BYTES})
