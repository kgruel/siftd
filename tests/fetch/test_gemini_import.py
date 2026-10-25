"""Synthetic Gemini import, prompt normalization, HTML responses, and log ordering."""

from __future__ import annotations

import json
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
