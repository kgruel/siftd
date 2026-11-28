"""Explicit export recognition, provider dispatch, and CLI-to-database import."""

from __future__ import annotations

import copy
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
    envelope = json.loads((FIXTURE_ROOT / "api/input.json").read_text())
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

    wrong_name = tmp_path / "other.json"
    wrong_name.write_text(json.dumps([_raw_export()]))
    assert not chatgpt_web.sniff(wrong_name)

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
    claude = json.loads(Path("tests/fixtures/adapters/claude_web/api/input.json").read_text())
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
@pytest.mark.parametrize("damage", ["json", "timestamp", "id"])
def test_explode_reports_bad_split_member_and_yields_valid_sibling(tmp_path, provider, damage):
    envelope = json.loads(Path(f"tests/fixtures/adapters/{provider.NAME}/minimal/input.json").read_text())
    row = {**envelope["conversation"], "id": envelope["id"]} if provider is chatgpt_web else envelope["conversation"]
    id_key, time_key = ("id", "update_time") if provider is chatgpt_web else ("uuid", "updated_at")
    broken = dict(row)
    if damage == "timestamp":
        broken[time_key] = "invalid-timestamp"
    else:
        broken[id_key] = "../unsafe"
    archive_path = tmp_path / "split.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("conversations-000.json", '[{"truncated"' if damage == "json" else json.dumps([broken]))
        archive.writestr("conversations-001.json", json.dumps([row]))
    assert provider.sniff(archive_path)
    entries = []
    with pytest.raises(UserInputError, match="conversations-000.json"):
        for entry in provider.explode(archive_path):
            entries.append(entry)
    assert [entry.id for entry in entries] == [row[id_key]]


def test_cli_partial_archive_imports_valid_sibling_and_accepts_corrected_member(tmp_path, monkeypatch, capsys):
    from siftd.cli import main

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    row = _raw_export()
    broken = {**row, "id": "correctable", "update_time": "invalid-timestamp"}
    archive_path = tmp_path / "split.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("conversations-000.json", json.dumps([broken]))
        archive.writestr("conversations-001.json", json.dumps([row]))
    args = ["ingest", "--import", str(archive_path), "-a", "chatgpt_web", "-v"]
    assert main(args) == 0
    assert "conversations-000.json: conversation 0" in capsys.readouterr().err
    mirror = tmp_path / "data/siftd/mirror/chatgpt_web"
    assert not (mirror / "correctable.json").exists()
    assert (mirror / f"{row['id']}.json").is_file()
    with sqlite3.connect(tmp_path / "data/siftd/siftd.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone() == (1,)

    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("conversations-000.json", json.dumps([{**row, "id": "correctable"}]))
    assert main(args) == 0
    capsys.readouterr()
    assert (mirror / "correctable.json").is_file()
    with sqlite3.connect(tmp_path / "data/siftd/siftd.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone() == (2,)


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

    def write(entry, _kind, **_kwargs):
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
    monkeypatch.setattr("siftd.api.fetch.write_entry", lambda entry, kind, **_kwargs: writes.append((entry.adapter, kind)) or True)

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
    monkeypatch.setattr("siftd.api.fetch.write_entry", lambda _entry, _kind, **_kwargs: True)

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


def test_mixed_provider_zip_routes_members_and_rows_once(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    chatgpt = _raw_export()
    claude = json.loads(Path("tests/fixtures/adapters/claude_web/minimal/input.json").read_text())["conversation"]
    archive = tmp_path / "combined.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("one/conversations.json", json.dumps([chatgpt]))
        output.writestr("two/conversations.json", json.dumps([claude]))
        output.writestr("conversations-003.json", json.dumps([{**chatgpt, "id": "third"}, {**claude, "uuid": "fourth"}]))
    assert import_path(archive) == 4
    mirror = tmp_path / "data/siftd/mirror"
    assert {p.stem for p in (mirror / "chatgpt_web").glob("*.json")} == {chatgpt["id"], "third"}
    assert {p.stem for p in (mirror / "claude_web").glob("*.json")} == {claude["uuid"], "fourth"}

    with zipfile.ZipFile(archive, "a") as output:
        output.writestr("broken/conversations.json", "{")
    with pytest.raises(UserInputError) as failure:
        import_path(archive)
    assert str(failure.value).count("broken/conversations.json") == 1


_ABSENT = object()


@pytest.mark.parametrize(("provider", "field", "invalid_value"), [
    ("chatgpt_web", ("mapping",), {}),
    ("chatgpt_web", ("current_node",), None),
    ("chatgpt_web", ("mapping", "a-answer", "parent"), "absent"),
    ("chatgpt_web", ("mapping", "a-answer", "parent"), None),
    ("chatgpt_web", ("mapping", "a-answer", "parent"), _ABSENT),
    ("chatgpt_web", ("mapping", "a-answer", "message", "metadata", "model_slug"), ["bad"]),
    ("chatgpt_web", ("mapping", "m-prompt", "message", "content", "parts"), {}),
    ("claude_web", ("chat_messages", -1, "content"), {}),
    ("claude_web", ("chat_messages", 0, "content", 0, "text"), {"bad": 1}),
    ("claude_web", ("chat_messages", -1, "parent_message_uuid"), "absent"),
    ("claude_web", ("chat_messages", -1, "parent_message_uuid"), None),
    ("claude_web", ("chat_messages", -1, "parent_message_uuid"), _ABSENT),
    ("claude_web", ("chat_messages", 0, "content"), _ABSENT),
    ("claude_web", ("chat_messages", 0, "content"), []),
    ("chatgpt_web", ("mapping", "m-prompt", "message", "content", "parts"), []),
])
def test_unreadable_update_preserves_snapshot_and_accepts_corrected_retry(
    tmp_path, monkeypatch, capsys, provider, field, invalid_value,
):
    from siftd.cli import main

    data = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    fixture = json.loads(Path(f"tests/fixtures/adapters/{provider}/minimal/input.json").read_text())
    row = fixture["conversation"]
    if provider == "chatgpt_web":
        row["id"] = fixture["id"]
    export = tmp_path / "conversations.json"
    args = ["ingest", "--import", str(export), "-a", provider]
    export.write_text(json.dumps([row]))
    assert main(args) == 0
    mirror = data / "siftd/mirror" / provider / f"{fixture['id']}.json"
    previous = mirror.read_bytes()

    if provider == "chatgpt_web":
        row["update_time"] += 60
        row["mapping"]["m-prompt"]["message"]["content"]["parts"] = ["Corrected question."]
    else:
        row["updated_at"] = "2026-10-25T00:00:00Z"
        row["chat_messages"][0]["content"][0]["text"] = "Corrected question."
    broken = copy.deepcopy(row)
    container = broken
    for key in field[:-1]:
        container = container[key]
    if invalid_value is _ABSENT:
        del container[field[-1]]
    else:
        container[field[-1]] = invalid_value
    with sqlite3.connect(data / "siftd/siftd.db") as db:
        before = db.execute("SELECT id, kind FROM events ORDER BY sequence").fetchall()
        assert before
        export.write_text(json.dumps([broken]))
        assert main(args) == 0  # acquisition failures are reported as notices
        assert "snapshot" in capsys.readouterr().err
        assert mirror.read_bytes() == previous
        assert db.execute("SELECT id, kind FROM events ORDER BY sequence").fetchall() == before

        export.write_text(json.dumps([row]))
        assert main(args) == 0
        assert json.loads(mirror.read_bytes())["conversation"] == row
        assert db.execute("SELECT 1 FROM event_content WHERE json_extract(content, '$.text') = 'Corrected question.'").fetchone()


def test_corrected_export_repairs_legacy_empty_snapshot_at_equal_timestamp(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    row = _raw_export()
    source = tmp_path / "conversations.json"
    source.write_text(json.dumps([row]))
    assert import_path(source) == 1
    mirror = data / "siftd/mirror/chatgpt_web" / f"{row['id']}.json"
    envelope = json.loads(mirror.read_bytes())
    envelope["conversation"]["mapping"] = {}
    mirror.write_text(json.dumps(envelope))  # produced by the older importer
    assert import_path(source) == 1
    assert json.loads(mirror.read_bytes())["conversation"] == row
    assert import_path(source) == 0
