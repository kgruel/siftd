"""Gemini mirror decoding preserves searchable text and counts unlinked activity."""

from __future__ import annotations

import json
from pathlib import Path

from siftd.adapters import gemini_web
from siftd.adapters.contract import adapt
from siftd.adapters.records import Disposition
from siftd.domain import Source
from siftd.fetch import gemini_web as gemini_fetch
from siftd.fetch.mirror import write_entry

FIXTURE = Path("tests/fixtures/adapters/gemini_web/synthetic_takeout/MyActivity.json")


def _mirror(tmp_path):
    root = tmp_path / "mirror"
    entries = list(gemini_fetch.explode(FIXTURE))
    for entry in entries:
        assert write_entry(entry, gemini_fetch.KIND, root)
    return root, entries


def test_decoder_orders_append_unioned_mirror_records_by_time(tmp_path):
    entry = next(entry for entry in gemini_fetch.explode(FIXTURE) if entry.id == "synthetic-thread-1")
    path = tmp_path / "mirror" / "not-a-gemini-directory" / "conversation.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "siftd_mirror": 1,
                "adapter": "gemini_web",
                "id": entry.id,
                "updated_at": entry.updated_at,
                "origin": "takeout",
                "conversation": list(reversed(entry.conversation)),
            }
        ),
        encoding="utf-8",
    )

    assembly = adapt(gemini_web).assemble(Source("file", path))
    prompts = assembly.conversations[0].prompts
    assert [prompt.content[0].content["text"] for prompt in prompts] == [
        "Synthetic question one?",
        "Synthetic question two?",
    ]


def test_unlinked_activity_enters_the_ledger_as_a_named_ignore(tmp_path):
    root, entries = _mirror(tmp_path)
    unlinked = next(entry for entry in entries if entry.id == "activity-no-thread")
    path = root / "gemini_web/activity-no-thread.json"
    assembly = adapt(gemini_web).assemble(Source("file", path))

    assert len(unlinked.conversation) == 1
    assert assembly.ledger.reasons[(Disposition.IGNORED, "activity:no-thread")] == 1
    assert assembly.ledger.count(Disposition.UNKNOWN) == 0


def test_api_origin_is_not_misread_as_an_empty_takeout_log(tmp_path):
    path = tmp_path / "gemini-api.json"
    path.write_text(
        json.dumps(
            {
                "siftd_mirror": 1,
                "adapter": "gemini_web",
                "id": "synthetic-api-thread",
                "origin": "api",
                "conversation": {"synthetic_api_envelope": True},
            }
        ),
        encoding="utf-8",
    )
    assembly = adapt(gemini_web).assemble(Source("file", path))
    assert assembly.conversations == []
    assert assembly.ledger.reasons[(Disposition.IGNORED, gemini_web.API_ORIGIN_DECODER_REASON)] == 1
    assert assembly.ledger.count(Disposition.UNKNOWN) == 0


def test_can_handle_uses_mirror_envelope_not_directory_name(tmp_path):
    path = tmp_path / "arbitrary-directory" / "conversation.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            {
                "siftd_mirror": 1,
                "adapter": "gemini_web",
                "id": "synthetic-thread",
                "origin": "takeout",
                "conversation": [],
            }
        ),
        encoding="utf-8",
    )
    assert gemini_web.can_handle(Source("file", path))

    wrong_adapter = tmp_path / "other.json"
    wrong_adapter.write_text(json.dumps({"siftd_mirror": 1, "adapter": "other"}), encoding="utf-8")
    assert not gemini_web.can_handle(Source("file", wrong_adapter))
