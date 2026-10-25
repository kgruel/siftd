"""Explicit export recognition, provider dispatch, and CLI-to-database import."""

from __future__ import annotations

import json
import sqlite3
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from siftd.api.fetch import import_path
from siftd.errors import UserInputError
from siftd.fetch import chatgpt_web, claude_web
from siftd.fetch.mirror import MirrorEntry

FIXTURE_ROOT = Path("tests/fixtures/adapters/chatgpt_web")


def _raw_export() -> dict:
    envelope = json.loads((FIXTURE_ROOT / "synthetic_export/input.json").read_text())
    # The fixture stores the provider row inside the mirror envelope; official
    # exports carry that identity on the row itself.
    return {**envelope["conversation"], "id": envelope["id"]}


def test_chatgpt_sniff_requires_member_name_and_expected_payload(tmp_path):
    unrelated = tmp_path / "unrelated.zip"
    with zipfile.ZipFile(unrelated, "w") as archive:
        archive.writestr("readme.txt", "not a conversation export")
        archive.writestr("conversations.json", "{\"not\": \"a conversation\"}")
    assert not chatgpt_web.sniff(unrelated)

    wrong_shape = tmp_path / "conversations-001.json"
    wrong_shape.write_text(json.dumps([{"id": "fixture", "mapping": []}]))
    assert not chatgpt_web.sniff(wrong_shape)

    valid_zip = tmp_path / "archive.zip"
    with zipfile.ZipFile(valid_zip, "w") as archive:
        archive.writestr("nested/conversations-001.json", json.dumps([_raw_export()]))
    assert chatgpt_web.sniff(valid_zip)
    assert len(list(chatgpt_web.explode(valid_zip))) == 1


def test_import_rejects_unrecognized_files_with_user_input_error(tmp_path):
    archive = tmp_path / "unrelated.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("unrelated.txt", "fixture")

    with pytest.raises(UserInputError, match="Unrecognized import"):
        import_path(archive)


def test_directory_import_walks_all_providers_and_reports_one_summary(tmp_path, monkeypatch):
    from siftd.cli import main

    root = tmp_path / "exports"
    nested = root / "Takeout/My Activity/Gemini Apps"
    nested.mkdir(parents=True)
    (root / "conversations.json").write_text(json.dumps([_raw_export()]))
    takeout = Path("tests/fixtures/adapters/gemini_web/synthetic_takeout/MyActivity.json")
    (nested / "MyActivity.json").write_bytes(takeout.read_bytes())
    claude = json.loads(Path("tests/fixtures/adapters/claude_web/synthetic_export/input.json").read_text())
    with zipfile.ZipFile(root / "claude.ZIP", "w") as archive:
        archive.writestr("conversations.json", json.dumps(claude["conversation"]))
    (nested / "unrelated.JSON").write_text("{}")
    (root / "unrelated.zip").write_bytes(b"not an archive")
    (root / "ignored.txt").write_text("not a candidate")
    (root / "directory.json").mkdir()
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))

    notices = []
    assert import_path(root, on_notice=notices.append) == 4
    assert notices == [f"Import {root}: imported 3, skipped 2 unrecognised files"]
    mirror = tmp_path / "data/siftd/mirror"
    assert {p.name for p in mirror.iterdir()} == {"chatgpt_web", "claude_web", "gemini_web"}

    # Repeated flags accept both the folder and a file through argparse.
    assert main(["ingest", "--import", str(root), "--import", str(root / "conversations.json")]) == 0


@pytest.mark.parametrize("provider", [chatgpt_web, claude_web], ids=lambda provider: provider.NAME)
def test_split_archive_keeps_valid_members_and_notices_malformed_member(
    tmp_path, monkeypatch, capsys, provider
):
    from siftd.cli import main

    data_home = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    envelope = json.loads(
        Path(f"tests/fixtures/adapters/{provider.NAME}/synthetic_export/input.json").read_text()
    )
    row = _raw_export() if provider is chatgpt_web else envelope["conversation"]
    identity = row["id"] if provider is chatgpt_web else row["uuid"]
    archive_path = tmp_path / "split-export.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("conversations-000.json", '[{"truncated"')
        archive.writestr("nested/conversations-001.json", json.dumps([row]))

    assert provider.sniff(archive_path), "a damaged member must not hide a later valid one"
    assert main(["ingest", "--import", str(archive_path), "-a", provider.NAME, "-v"]) == 0
    assert "conversations-000.json" in capsys.readouterr().err

    mirror_path = data_home / f"siftd/mirror/{provider.NAME}/{identity}.json"
    assert mirror_path.is_file(), "a malformed split member must not discard valid entries"
    conn = sqlite3.connect(data_home / "siftd/siftd.db")
    row = conn.execute(
        "SELECT c.id FROM conversations c JOIN harnesses h ON h.id=c.harness_id "
        "WHERE h.name=? AND c.external_id=?",
        (provider.NAME, f"{provider.NAME}::{identity}"),
    ).fetchone()
    conn.close()
    assert row is not None, "the valid split member must still reach the database"


def test_invalid_chatgpt_timestamp_is_not_mirrored_and_corrected_import_succeeds(
    tmp_path, monkeypatch, capsys
):
    from siftd.cli import main

    data_home = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    malformed = _raw_export()
    malformed["id"] = "correctable-conversation"
    malformed["update_time"] = "invalid-timestamp"
    sibling = _raw_export()
    sibling["id"] = "valid-sibling"
    export_path = tmp_path / "conversations.json"
    export_path.write_text(json.dumps([malformed, sibling]))

    assert main(["ingest", "--import", str(export_path), "-a", "chatgpt_web", "-v"]) == 0
    notice = capsys.readouterr().err
    assert "conversations.json: conversation 0" in notice
    mirror_root = data_home / "siftd/mirror/chatgpt_web"
    assert not (mirror_root / "correctable-conversation.json").exists()
    assert (mirror_root / "valid-sibling.json").is_file()

    corrected = _raw_export()
    corrected["id"] = "correctable-conversation"
    corrected["update_time"] = 1_792_824_500
    export_path.write_text(json.dumps([corrected]))
    assert main(["ingest", "--import", str(export_path), "-a", "chatgpt_web", "-v"]) == 0
    capsys.readouterr()
    envelope = json.loads((mirror_root / "correctable-conversation.json").read_text())
    assert envelope["updated_at"] == "2026-10-24T06:48:20+00:00"


def test_invalid_identifier_does_not_block_later_split_member(tmp_path, monkeypatch, capsys):
    from siftd.cli import main

    data_home = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    invalid = _raw_export()
    invalid["id"] = "../unsafe"
    valid = _raw_export()
    archive_path = tmp_path / "malformed-first.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("conversations-000.json", json.dumps([invalid]))
        archive.writestr("conversations-001.json", json.dumps([valid]))

    assert main(["ingest", "--import", str(archive_path), "-a", "chatgpt_web", "-v"]) == 0
    assert "conversations-000.json" in capsys.readouterr().err
    assert (data_home / "siftd/mirror/chatgpt_web/synthetic-chat-1.json").is_file()
    conn = sqlite3.connect(data_home / "siftd/siftd.db")
    row = conn.execute(
        "SELECT c.id FROM conversations c JOIN harnesses h ON h.id=c.harness_id "
        "WHERE h.name='chatgpt_web' AND c.external_id='chatgpt_web::synthetic-chat-1'"
    ).fetchone()
    conn.close()
    assert row is not None


def test_import_continues_writes_after_an_entry_failure(tmp_path, monkeypatch):
    entries = [
        MirrorEntry("provider", "bad", "2026-10-24T15:00:00Z", "export", {}),
        MirrorEntry("provider", "good", "2026-10-24T15:00:00Z", "export", {}),
    ]
    provider = SimpleNamespace(
        NAME="provider", KIND="snapshot", sniff=lambda _path: True, explode=lambda _path: entries
    )
    monkeypatch.setattr("siftd.api.fetch.REGISTRY", {"provider": provider})
    monkeypatch.setattr("siftd.api.fetch.AdapterLock", lambda _name: _NullLock())
    attempted = []

    def write(entry, _kind):
        attempted.append(entry.id)
        if entry.id == "bad":
            raise ValueError("invalid fixture entry")
        return True

    monkeypatch.setattr("siftd.api.fetch.write_entry", write)
    with pytest.raises(UserInputError, match="entry 'bad'"):
        import_path(tmp_path / "fixture.zip")
    assert attempted == ["bad", "good"]


def test_import_checks_every_provider_and_dispatches_by_kind(tmp_path, monkeypatch):
    archive = tmp_path / "multi-provider.zip"
    archive.write_bytes(b"test archive")
    calls = []

    def provider(name, kind):
        def explode(_path):
            calls.append(f"explode:{name}")
            return [MirrorEntry(name, "fixture-id", "2026-10-24T15:00:00Z", "export", {"id": "fixture"})]

        return SimpleNamespace(
            NAME=name,
            KIND=kind,
            sniff=lambda _path: calls.append(f"sniff:{name}") or True,
            explode=explode,
        )

    providers = {"first": provider("first", "snapshot"), "second": provider("second", "log")}
    monkeypatch.setattr("siftd.api.fetch.REGISTRY", providers)
    monkeypatch.setattr("siftd.api.fetch.AdapterLock", lambda _name: _NullLock())
    writes = []
    monkeypatch.setattr("siftd.api.fetch.write_entry", lambda entry, kind: writes.append((entry.adapter, kind)) or True)

    assert import_path(archive) == 2
    assert calls == ["sniff:first", "sniff:second", "explode:first", "explode:second"]
    assert writes == [("first", "snapshot"), ("second", "log")]


class _NullLock:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


def test_registry_falls_through_when_chatgpt_does_not_claim_unrelated_zip(tmp_path, monkeypatch):
    archive = tmp_path / "unrelated.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("other.txt", "fixture")
    calls = []
    fallback = SimpleNamespace(
        NAME="other_web",
        KIND="snapshot",
        sniff=lambda _path: calls.append("fallback:sniff") or True,
        explode=lambda _path: [
            MirrorEntry("other_web", "fixture", "2026-10-24T15:00:00Z", "export", {})
        ],
    )
    monkeypatch.setattr("siftd.api.fetch.REGISTRY", {"chatgpt_web": chatgpt_web, "other_web": fallback})
    monkeypatch.setattr("siftd.api.fetch.AdapterLock", lambda _name: _NullLock())
    monkeypatch.setattr("siftd.api.fetch.write_entry", lambda _entry, _kind: True)

    assert import_path(archive) == 1
    assert calls == ["fallback:sniff"]


def test_unrecognized_cli_import_is_a_notice_not_an_empty_success(tmp_path, monkeypatch, capsys):
    from siftd.cli import main

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    unknown = tmp_path / "unrelated.zip"
    with zipfile.ZipFile(unknown, "w") as output:
        output.writestr("readme.txt", "not an export")

    assert main(["ingest", "--import", str(unknown), "-a", "chatgpt_web", "-v"]) == 0
    assert "Unrecognized import" in capsys.readouterr().err


def test_no_fetch_skips_acquisition_and_an_explicit_import(tmp_path, monkeypatch):
    from siftd.cli import main

    data_home = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    conversation = _raw_export()
    conversation["id"] = "no-fetch-conversation"
    export_path = tmp_path / "conversations.json"
    export_path.write_text(json.dumps([conversation]))
    monkeypatch.setattr(
        "siftd.api.fetch.import_path",
        lambda *_args, **_kwargs: pytest.fail("--no-fetch called the import acquisition path"),
    )

    assert main(
        ["ingest", "--import", str(export_path), "--no-fetch", "-a", "chatgpt_web", "-v"]
    ) == 0
    assert not (data_home / "siftd/mirror/chatgpt_web/no-fetch-conversation.json").exists()
    conn = sqlite3.connect(data_home / "siftd/siftd.db")
    row = conn.execute(
        "SELECT COUNT(*) FROM conversations WHERE external_id=?",
        ("chatgpt_web::no-fetch-conversation",),
    ).fetchone()
    conn.close()
    assert row == (0,)


def test_cli_import_mirror_ingest_and_replacement_are_idempotent(tmp_path, monkeypatch):
    from siftd.cli import main
    from siftd.fetch.mirror import MirrorEntry, write_entry
    from siftd.storage.tags import apply_tag, get_or_create_tag, get_tags_for

    data_home = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    export_path = tmp_path / "conversations.json"
    export_path.write_text(json.dumps([_raw_export()]))

    assert main(["ingest", "--import", str(export_path), "-a", "chatgpt_web", "-v"]) == 0
    mirror_path = data_home / "siftd/mirror/chatgpt_web/synthetic-chat-1.json"
    assert mirror_path.is_file()
    db_path = data_home / "siftd/siftd.db"

    def inspect():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT c.id FROM conversations c JOIN harnesses h ON h.id=c.harness_id "
            "WHERE h.name='chatgpt_web' AND c.external_id='chatgpt_web::synthetic-chat-1'"
        ).fetchone()
        assert row is not None
        conversation_id = row["id"]
        counts = {
            kind: conn.execute(
                "SELECT COUNT(*) FROM events WHERE conversation_id=? AND kind=?",
                (conversation_id, kind),
            ).fetchone()[0]
            for kind in ("prompt", "response", "tool_call")
        }
        model_count = conn.execute(
            "SELECT COUNT(*) FROM event_response er "
            "JOIN events e ON e.id=er.event_id JOIN models m ON m.id=er.model_id "
            "WHERE e.conversation_id=? AND m.raw_name='gpt-test-model'",
            (conversation_id,),
        ).fetchone()[0]
        paired_calls = conn.execute(
            "SELECT COUNT(*) FROM event_tool_call tc JOIN events e ON e.id=tc.event_id "
            "WHERE e.conversation_id=? AND tc.result_hash IS NOT NULL",
            (conversation_id,),
        ).fetchone()[0]
        conn.close()
        return conversation_id, counts, model_count, paired_calls

    original_id, counts, model_count, paired_calls = inspect()
    assert counts["prompt"] == 3
    assert counts["response"] > 0
    assert counts["tool_call"] == 5
    assert model_count == 13  # two provider responses intentionally have no model slug
    assert paired_calls == 3

    # Identical export input is not a file change or a conversation replacement.
    mirror_bytes = mirror_path.read_bytes()
    conn = sqlite3.connect(db_path)
    prior_file = conn.execute(
        "SELECT file_hash, ingested_at FROM ingested_files WHERE path=?", (str(mirror_path),)
    ).fetchone()
    conn.close()
    assert main(["ingest", "--import", str(export_path), "-a", "chatgpt_web", "-v"]) == 0
    assert inspect() == (original_id, counts, model_count, paired_calls)
    assert mirror_path.read_bytes() == mirror_bytes
    conn = sqlite3.connect(db_path)
    assert conn.execute(
        "SELECT file_hash, ingested_at FROM ingested_files WHERE path=?", (str(mirror_path),)
    ).fetchone() == prior_file
    conn.close()

    api = json.loads((FIXTURE_ROOT / "api/input.json").read_text())
    api_conversation = api["conversation"]
    api_conversation["update_time"] += 60
    from datetime import UTC, datetime

    updated_at = datetime.fromtimestamp(api_conversation["update_time"], UTC).isoformat()
    assert write_entry(
        MirrorEntry(
            "chatgpt_web",
            api["id"],
            updated_at,
            "api",
            api_conversation,
            acquired_at="fixed",
        ),
        "snapshot",
    )

    # Put a user tag on the export copy, then ingest the newer API-origin copy.
    conn = sqlite3.connect(db_path)
    tag_id = get_or_create_tag(conn, "test:web-import-retained")
    apply_tag(conn, "conversation", original_id, tag_id, commit=True)
    conn.close()
    assert main(["ingest", "--no-fetch", "-a", "chatgpt_web", "-v"]) == 0
    replacement_id, replacement_counts, replacement_models, replacement_calls = inspect()
    assert (replacement_counts, replacement_models, replacement_calls) == (counts, model_count, paired_calls)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    assert [tag["name"] for tag in get_tags_for(conn, "conversation", replacement_id)] == ["test:web-import-retained"]
    conn.close()

    # The stale, byte-identical export cannot replace the API snapshot; re-ingest is a no-op.
    assert main(["ingest", "--import", str(export_path), "-a", "chatgpt_web", "-v"]) == 0
    assert inspect() == (replacement_id, replacement_counts, replacement_models, replacement_calls)


def test_configured_location_with_arbitrary_basename_ingests(tmp_path, monkeypatch):
    """A mirror is claimed by its envelope, not by the directory being named chatgpt_web."""
    from siftd.cli import main

    data_home = tmp_path / "data"
    config_home = tmp_path / "config"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    export_path = tmp_path / "conversations.json"
    export_path.write_text(json.dumps([_raw_export()]))

    # Acquire into the default mirror, then move the envelope to an arbitrarily named dir.
    assert main(["ingest", "--import", str(export_path), "-a", "chatgpt_web"]) == 0
    default_mirror = data_home / "siftd/mirror/chatgpt_web"
    custom = tmp_path / "my-mirror"
    custom.mkdir()
    moved = list(default_mirror.glob("*.json"))
    assert moved
    for path in moved:
        path.rename(custom / path.name)
    (data_home / "siftd/siftd.db").unlink()
    (config_home / "siftd").mkdir(parents=True, exist_ok=True)
    (config_home / "siftd/config.toml").write_text(
        f'[adapters.chatgpt_web]\nlocations = ["{custom}"]\n'
    )

    assert main(["ingest", "-a", "chatgpt_web", "--no-fetch"]) == 0
    conn = sqlite3.connect(data_home / "siftd/siftd.db")
    found = conn.execute(
        "SELECT COUNT(*) FROM conversations WHERE external_id='chatgpt_web::synthetic-chat-1'"
    ).fetchone()[0]
    conn.close()
    assert found == 1
