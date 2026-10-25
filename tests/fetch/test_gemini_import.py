"""Synthetic Gemini import, prompt normalization, HTML responses, and log ordering."""

from __future__ import annotations

import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

from siftd.api.fetch import import_path
from siftd.errors import UserInputError
from siftd.fetch import gemini_web
from siftd.fetch.mirror import MirrorEntry, write_entry

FIXTURE = Path("tests/fixtures/adapters/gemini_web/synthetic_takeout/MyActivity.json")
ARRAY_FIXTURE = Path("tests/fixtures/adapters/gemini_web/synthetic_takeout_array/MyActivity.json")


def _payload() -> list[dict]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_sniff_takeout_json_in_directory_and_zip(tmp_path):
    directory = tmp_path / "Takeout" / "My Activity" / "Gemini Apps"
    directory.mkdir(parents=True)
    source = directory / "MyActivity.json"
    source.write_text(json.dumps(_payload()), encoding="utf-8")
    assert gemini_web.sniff(tmp_path / "Takeout")

    archive = tmp_path / "takeout.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.write(source, "Takeout/My Activity/Gemini Apps/MyActivity.json")
    assert gemini_web.sniff(archive)
    assert len(list(gemini_web.explode(archive))) == 2

    wrong_name = tmp_path / "other.json"
    wrong_name.write_text(json.dumps(_payload()), encoding="utf-8")
    assert not gemini_web.sniff(wrong_name)
    wrong_shape = tmp_path / "MyActivity.json"
    wrong_shape.write_text('[{"header":"Other","title":"not Gemini","time":"2026-10-24T00:00:00Z"}]')
    assert not gemini_web.sniff(wrong_shape)


def test_explode_groups_by_gemini_thread_and_keeps_unlinked_activity(tmp_path):
    takeout = tmp_path / "MyActivity.json"
    takeout.write_text(json.dumps(_payload()), encoding="utf-8")

    entries = list(gemini_web.explode(takeout))
    assert [(entry.id, entry.origin, entry.updated_at) for entry in entries] == [
        ("synthetic-thread-1", "takeout", "2026-10-24T10:02:00+00:00"),
        ("activity-no-thread", "takeout", "2026-10-24T10:03:00+00:00"),
    ]
    threaded, unlinked = entries
    assert [(record["time"], record["prompt"]) for record in threaded.conversation] == [
        ("2026-10-24T10:00:00+00:00", "Synthetic question one?"),
        ("2026-10-24T10:02:00+00:00", "Synthetic question two?"),
    ]
    assert threaded.conversation[0]["safeHtmlItem"] == "<p>Synthetic <b>answer</b> one &amp; only.</p>"
    assert threaded.conversation[0]["response_text"] == "Synthetic\nanswer\none & only."
    assert unlinked.conversation[0]["thread_id"] is None


def test_takeout_records_are_sorted_by_time_not_export_array_order(tmp_path):
    source = tmp_path / "MyActivity.json"
    source.write_text(json.dumps(list(reversed(_payload()))), encoding="utf-8")

    entry = next(entry for entry in gemini_web.explode(source) if entry.id == "synthetic-thread-1")
    assert [record["time"] for record in entry.conversation] == [
        "2026-10-24T10:00:00+00:00",
        "2026-10-24T10:02:00+00:00",
    ]


def test_safe_html_block_array_is_retained_and_text_is_extracted():
    entry = list(gemini_web.explode(ARRAY_FIXTURE))[0]
    record = entry.conversation[0]
    assert record["safeHtmlItem"] == [
        {"html": "<p>Synthetic first array line.</p>"},
        {"html": "<div>Second array block &amp; words.</div>"},
    ]
    assert record["response_text"] == "Synthetic first array line.\nSecond array block & words."


def test_prompt_removes_only_recognized_verbs_and_preserves_user_colons(tmp_path):
    cases = [
        ("Prompted Compare Gemini: pros and cons", "Compare Gemini: pros and cons"),
        ("Отправлен запрос Compare Gemini: pros and cons", "Compare Gemini: pros and cons"),
        ("My note: Compare Gemini: pros and cons", "My note: Compare Gemini: pros and cons"),
        ("Prompted", "Prompted"),
    ]
    for title, prompt in cases:
        row = _payload()[0]
        row["title"] = title
        source = tmp_path / "MyActivity.json"
        source.write_text(json.dumps([row]), encoding="utf-8")
        entries = list(gemini_web.explode(source))
        assert entries[0].conversation[0]["prompt"] == prompt


def test_log_union_accepts_exploded_shape_and_never_shrinks(tmp_path):
    initial_path = tmp_path / "initial" / "MyActivity.json"
    initial_path.parent.mkdir()
    initial_path.write_text(json.dumps(_payload()), encoding="utf-8")
    initial = list(gemini_web.explode(initial_path))[0]
    assert write_entry(initial, gemini_web.KIND, tmp_path / "mirror")

    later_row = _payload()[1]
    later_row["time"] = "2026-10-24T10:04:00.000Z"
    later_row["title"] = "Asked Gemini: Synthetic late arrival"
    later_payload = [later_row]
    later_path = tmp_path / "later" / "MyActivity.json"
    later_path.parent.mkdir()
    later_path.write_text(json.dumps(later_payload), encoding="utf-8")
    later = list(gemini_web.explode(later_path))[0]
    assert set(("time", "prompt")) <= later.conversation[0].keys()
    assert write_entry(later, gemini_web.KIND, tmp_path / "mirror")

    mirror_path = tmp_path / "mirror/gemini_web/synthetic-thread-1.json"
    stored = json.loads(mirror_path.read_text(encoding="utf-8"))
    assert [record["prompt"] for record in stored["conversation"]] == [
        "Synthetic question one?",
        "Synthetic question two?",
        "Synthetic late arrival",
    ]
    assert stored["updated_at"] == "2026-10-24T10:04:00+00:00"
    before = mirror_path.read_bytes()
    assert not write_entry(later, gemini_web.KIND, tmp_path / "mirror")
    assert mirror_path.read_bytes() == before


def test_html_takeout_is_rejected_with_json_reexport_guidance(tmp_path):
    unrelated_html = tmp_path / "OtherActivity.html"
    unrelated_html.write_text("<html>Other product</html>", encoding="utf-8")
    assert not gemini_web.sniff(unrelated_html)

    html = tmp_path / "MyActivity.html"
    html.write_text("<html><title>Gemini Apps</title></html>", encoding="utf-8")
    with pytest.raises(UserInputError, match="re-export.*JSON"):
        import_path(html)

    archive = tmp_path / "html-takeout.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("Takeout/My Activity/Gemini Apps/MyActivity.html", "<html></html>")
    with pytest.raises(UserInputError, match="re-export.*JSON"):
        import_path(archive)


@pytest.mark.parametrize("container", ["directory", "zip"])
def test_valid_json_is_kept_but_every_html_member_is_reported(
    tmp_path, monkeypatch, container
):
    data_home = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "Takeout"
    json_path = root / "older/Gemini Apps/MyActivity.json"
    json_path.parent.mkdir(parents=True)
    json_path.write_text(json.dumps(_payload()), encoding="utf-8")
    html_paths = [
        root / "old/Gemini Apps/MyActivity.html",
        root / "new/Gemini Apps/MyActivity.html",
    ]
    for html_path in html_paths:
        html_path.parent.mkdir(parents=True)
        html_path.write_text("<html>synthetic Gemini Apps activity</html>", encoding="utf-8")

    source = root
    if container == "zip":
        source = tmp_path / "Takeout.zip"
        with zipfile.ZipFile(source, "w") as archive:
            for member in [json_path, *html_paths]:
                archive.write(member, member.relative_to(tmp_path).as_posix())

    with pytest.raises(UserInputError, match="re-export.*JSON") as error:
        import_path(source)
    assert "old/Gemini Apps/MyActivity.html" in str(error.value)
    assert "new/Gemini Apps/MyActivity.html" in str(error.value)
    assert (data_home / "siftd/mirror/gemini_web/synthetic-thread-1.json").is_file()


def test_sniff_identifies_gemini_rows_before_field_validation(tmp_path):
    rows = _payload()
    malformed = [{**rows[0], "title": None}, {**rows[1], "time": 123}]
    source = tmp_path / "MyActivity.json"
    source.write_text(json.dumps(malformed), encoding="utf-8")

    assert gemini_web.sniff(source)
    with pytest.raises(ValueError) as error:
        list(gemini_web.explode(source))
    assert "MyActivity.json: activity 0: activity title must be a string" in str(error.value)
    assert "MyActivity.json: activity 1: activity time must be a string" in str(error.value)


@pytest.mark.parametrize("container", ["file", "zip"])
def test_cli_reports_malformed_activity_rows_and_keeps_valid_sibling(
    tmp_path, monkeypatch, capsys, container
):
    """Provider recognition reaches validation and reports each bad row by source index."""
    from siftd.cli import main

    data_home = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    rows = _payload()
    rows = [rows[0], {**rows[1], "title": None}, {**rows[2], "time": 123}]
    if container == "zip":
        source = tmp_path / "Takeout.zip"
        member = "Takeout/My Activity/Gemini Apps/MyActivity.json"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr(member, json.dumps(rows))
    else:
        source = tmp_path / "MyActivity.json"
        member = source.name
        source.write_text(json.dumps(rows), encoding="utf-8")

    assert main(["ingest", "--import", str(source), "-a", "gemini_web", "-v"]) == 0
    notice = capsys.readouterr().err
    assert f"{member}: activity 1: activity title must be a string" in notice
    assert f"{member}: activity 2: activity time must be a string" in notice

    mirror_path = data_home / "siftd/mirror/gemini_web/synthetic-thread-1.json"
    envelope = json.loads(mirror_path.read_text(encoding="utf-8"))
    assert len(envelope["conversation"]) == 1
    conn = sqlite3.connect(data_home / "siftd/siftd.db")
    prompt_count = conn.execute(
        "SELECT COUNT(*) FROM events e JOIN conversations c ON c.id=e.conversation_id "
        "JOIN harnesses h ON h.id=c.harness_id WHERE h.name='gemini_web' AND e.kind='prompt'"
    ).fetchone()[0]
    conn.close()
    assert prompt_count == 1


def test_cli_import_keeps_aged_out_records_in_mirror_and_database(tmp_path, monkeypatch):
    from siftd.cli import main

    data_home = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    initial_path = tmp_path / "initial" / "MyActivity.json"
    initial_path.parent.mkdir()
    initial_path.write_text(json.dumps(_payload()), encoding="utf-8")
    args = ["ingest", "--import", str(initial_path), "-a", "gemini_web", "-v"]
    assert main(args) == 0

    # A later export window contains only a new activity; the old rows have aged out.
    later_row = _payload()[1]
    later_row["time"] = "2026-10-24T10:04:00Z"
    later_row["title"] = "Prompted Synthetic late arrival"
    later_row["safeHtmlItem"] = "<p>Synthetic late response.</p>"
    later_path = tmp_path / "later" / "MyActivity.json"
    later_path.parent.mkdir()
    later_path.write_text(json.dumps([later_row]), encoding="utf-8")
    assert main(["ingest", "--import", str(later_path), "-a", "gemini_web", "-v"]) == 0

    mirror_path = data_home / "siftd/mirror/gemini_web/synthetic-thread-1.json"
    envelope = json.loads(mirror_path.read_text(encoding="utf-8"))
    assert [record["prompt"] for record in envelope["conversation"]] == [
        "Synthetic question one?",
        "Synthetic question two?",
        "Synthetic late arrival",
    ]

    conn = sqlite3.connect(data_home / "siftd/siftd.db")
    conn.row_factory = sqlite3.Row
    conversation = conn.execute(
        "SELECT c.id, h.source, h.display_name FROM conversations c "
        "JOIN harnesses h ON h.id=c.harness_id WHERE h.name='gemini_web' "
        "AND c.external_id='gemini_web::synthetic-thread-1'"
    ).fetchone()
    assert conversation is not None
    assert (conversation["source"], conversation["display_name"]) == ("google", "Gemini Web")
    events = conn.execute(
        "SELECT e.kind, ec.content FROM events e JOIN event_content ec ON ec.event_id=e.id "
        "WHERE e.conversation_id=? ORDER BY e.sequence, ec.block_index",
        (conversation["id"],),
    ).fetchall()
    prompts = [json.loads(row["content"])["text"] for row in events if row["kind"] == "prompt"]
    assert prompts == [
        "Synthetic question one?",
        "Synthetic question two?",
        "Synthetic late arrival",
    ]
    response_usage = conn.execute(
        "SELECT er.model_id, er.input_tokens, er.output_tokens FROM event_response er "
        "JOIN events e ON e.id=er.event_id WHERE e.conversation_id=?",
        (conversation["id"],),
    ).fetchall()
    assert len(response_usage) == 3
    assert all(tuple(row) == (None, None, None) for row in response_usage)
    conn.close()


def test_api_origin_snapshot_replaces_takeout_and_later_windows_cannot_overwrite(tmp_path):
    takeout = list(gemini_web.explode(FIXTURE))[0]
    root = tmp_path / "mirror"
    assert write_entry(takeout, gemini_web.KIND, root)

    api = MirrorEntry(
        adapter=gemini_web.NAME,
        id=takeout.id,
        updated_at=takeout.updated_at,
        origin="api",
        conversation={"synthetic_api_envelope": True, "turns": [{"id": "synthetic-api-turn"}]},
        acquired_at="fixed-api-time",
    )
    assert write_entry(api, gemini_web.KIND, root)
    path = root / "gemini_web/synthetic-thread-1.json"
    api_bytes = path.read_bytes()
    api_envelope = json.loads(api_bytes)
    assert api_envelope["origin"] == "api"
    assert api_envelope["conversation"] == api.conversation

    later_takeout = MirrorEntry(
        adapter=gemini_web.NAME,
        id=takeout.id,
        updated_at="2026-10-25T10:00:00+00:00",
        origin="takeout",
        conversation=[{"time": "2026-10-25T10:00:00+00:00", "prompt": "synthetic later window"}],
        acquired_at="fixed-takeout-time",
    )
    assert not write_entry(later_takeout, gemini_web.KIND, root)
    assert path.read_bytes() == api_bytes
