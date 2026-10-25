"""Mirror snapshot ordering, log union, path safety, and lazy paths."""

import json

import pytest

from siftd.fetch import mirror
from siftd.fetch.mirror import AdapterLock, MirrorEntry, should_replace, write_entry, write_log, write_snapshot


def entry(updated, origin="export", body="x", *, adapter="chatgpt_web", cid="fixture"):
    return MirrorEntry(adapter, cid, updated, origin, {"body": body}, acquired_at="fixed")


def test_snapshot_newer_and_ranked_tie_replace(tmp_path):
    assert write_snapshot(entry("2026-10-24T14:00:00Z"), tmp_path)
    assert write_snapshot(entry("2026-10-24T15:00:00Z"), tmp_path)
    assert write_snapshot(entry("2026-10-24T15:00:00Z", "api"), tmp_path)
    path = tmp_path / "chatgpt_web/fixture.json"
    old = path.read_bytes()
    assert not write_snapshot(entry("2026-10-24T14:00:00Z", "api"), tmp_path)
    assert path.read_bytes() == old


@pytest.mark.parametrize(
    ("incoming", "stored", "expected"),
    [
        ("2026-10-24T15:00:00Z", "2026-10-24T14:59:59Z", True),
        ("2026-10-24T14:00:00Z", "2026-10-24T15:00:00Z", False),
        ("2026-10-24T15:02:11+02:00", "2026-10-24T13:02:11Z", False),
        ("2026-10-24T15:02:11Z", "2026-10-24T16:02:11+02:00", True),
        ("2026-10-24T15:02:11.000002Z", "2026-10-24T15:02:11.000001+00:00", True),
        ("2026-10-24T15:02:11.000001+00:00", "2026-10-24T15:02:11.000002Z", False),
    ],
)
def test_snapshot_ordering_compares_instants(incoming, stored, expected):
    assert should_replace(entry(incoming).envelope(), entry(stored, "api").envelope()) is expected


@pytest.mark.parametrize(
    ("kind", "conversation"),
    [
        ("snapshot", {"body": "synthetic"}),
        ("log", [{"time": "2026-10-24T15:00:00Z", "prompt": "synthetic"}]),
    ],
)
def test_initial_mirror_writes_reject_invalid_update_timestamps(tmp_path, kind, conversation):
    value = MirrorEntry(
        "chatgpt_web" if kind == "snapshot" else "gemini_web",
        "invalid-time",
        "invalid-timestamp",
        "api" if kind == "snapshot" else "takeout",
        conversation,
        acquired_at="fixed",
    )
    with pytest.raises(ValueError, match="invalid timestamp"):
        write_entry(value, kind, tmp_path)
    assert not (tmp_path / value.adapter / "invalid-time.json").exists()


def test_valid_snapshot_repairs_a_stored_invalid_timestamp(tmp_path):
    path = tmp_path / "chatgpt_web/fixture.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            {
                "siftd_mirror": 1,
                "adapter": "chatgpt_web",
                "id": "fixture",
                "updated_at": "invalid-timestamp",
                "origin": "export",
                "conversation": {"body": "old"},
            }
        )
    )

    assert write_snapshot(entry("2026-10-24T15:00:00Z", body="corrected"), tmp_path)
    stored = json.loads(path.read_text())
    assert stored["updated_at"] == "2026-10-24T15:00:00Z"
    assert stored["conversation"] == {"body": "corrected"}


def test_snapshot_origin_rank_applies_only_on_equal_instants():
    api = entry("2026-10-24T15:02:11Z", "api").envelope()
    export = entry("2026-10-24T17:02:11+02:00", "export").envelope()
    takeout = entry("2026-10-24T15:02:11+00:00", "takeout").envelope()
    assert should_replace(api, export)
    assert not should_replace(export, api)
    assert not should_replace(takeout, export)


def test_snapshot_identical_payload_does_not_churn_bytes(tmp_path, monkeypatch):
    value = entry("2026-10-24T15:02:11Z", "api")
    assert write_snapshot(value, tmp_path)
    path = tmp_path / "chatgpt_web/fixture.json"
    before = path.read_bytes()
    monkeypatch.setattr(mirror, "_atomic_replace", lambda *args: pytest.fail("identical bytes were rewritten"))
    assert not write_snapshot(value, tmp_path)
    assert path.read_bytes() == before
    assert json.loads(before)["conversation"] == {"body": "x"}


def test_snapshot_serialization_preserves_provider_mapping_order(tmp_path):
    conversation = {"mapping": {"node-z": {"parent": "node-a"}, "node-a": {"parent": None}}}
    value = MirrorEntry("chatgpt_web", "ordered", "2026-10-24T15:00:00Z", "api", conversation, acquired_at="fixed")
    assert write_snapshot(value, tmp_path)
    encoded = (tmp_path / "chatgpt_web/ordered.json").read_text()
    assert encoded.index('"node-z"') < encoded.index('"node-a"')
    assert list(json.loads(encoded)["conversation"]["mapping"]) == ["node-z", "node-a"]


@pytest.mark.parametrize(
    "unsafe",
    ["", ".", "..", "../outside", "/absolute", "a/b", "a\\b", "C:\\outside"],
)
def test_unsafe_conversation_ids_are_rejected_before_filesystem_access(tmp_path, monkeypatch, unsafe):
    monkeypatch.setattr(mirror.Path, "exists", lambda self: pytest.fail("filesystem accessed before validation"))
    monkeypatch.setattr(mirror, "data_dir", lambda: pytest.fail("data directory resolved before validation"))
    with pytest.raises(ValueError, match="unsafe conversation id"):
        write_snapshot(entry("2026-10-24T15:00:00Z", cid=unsafe))


@pytest.mark.parametrize("unsafe", ["", "..", "../outside", "/absolute", "a/b", "a\\b"])
def test_unsafe_adapter_names_are_rejected_before_filesystem_access(unsafe, monkeypatch):
    monkeypatch.setattr(mirror, "data_dir", lambda: pytest.fail("data directory resolved before validation"))
    with pytest.raises(ValueError, match="unsafe adapter"):
        write_snapshot(entry("2026-10-24T15:00:00Z", adapter=unsafe))


def test_adapter_lock_validates_before_resolving_state_directory(monkeypatch):
    monkeypatch.setattr(mirror, "state_dir", lambda: pytest.fail("state directory resolved before validation"))
    with pytest.raises(ValueError, match="unsafe adapter"):
        AdapterLock("../outside")


def test_log_union_is_idempotent_and_later_windows_never_shrink(tmp_path):
    path = tmp_path / "gemini_web/thread.json"
    first = MirrorEntry(
        "gemini_web",
        "thread",
        "2026-10-24T15:00:00Z",
        "takeout",
        [
            {"time": "2026-10-24T14:00:00Z", "prompt": "first", "response": "one"},
            {"time": "2026-10-24T15:00:00Z", "prompt": "second", "response": "two"},
        ],
        acquired_at="fixed-1",
    )
    assert write_log(first, tmp_path)
    before = path.read_bytes()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mirror, "_atomic_replace", lambda *args: pytest.fail("duplicate log window was rewritten"))
        assert not write_log(first, tmp_path)
    assert path.read_bytes() == before

    later_window = MirrorEntry(
        "gemini_web",
        "thread",
        "2026-10-24T16:00:00Z",
        "takeout",
        [
            {"time": "2026-10-24T15:00:00+00:00", "prompt": "second", "response": "updated copy"},
            {"time": "2026-10-24T16:00:00Z", "prompt": "third", "response": "three"},
        ],
        acquired_at="fixed-2",
    )
    assert write_log(later_window, tmp_path)
    records = json.loads(path.read_bytes())["conversation"]
    assert [record["prompt"] for record in records] == ["first", "second", "third"]
    assert records[1]["response"] == "two"

    aged_window = MirrorEntry(
        "gemini_web",
        "thread",
        "2026-10-24T14:00:00Z",
        "takeout",
        [
            {"time": "2026-10-24T14:00:00Z", "prompt": "first", "response": "one"},
            {"time": "2026-10-24T14:30:00Z", "prompt": "late arrival", "response": "backfilled"},
        ],
        acquired_at="fixed-3",
    )
    assert write_log(aged_window, tmp_path)
    stored = json.loads(path.read_bytes())
    assert stored["updated_at"] == "2026-10-24T16:00:00Z"
    assert [record["prompt"] for record in stored["conversation"]] == [
        "first",
        "second",
        "third",
        "late arrival",
    ]
    kept = path.read_bytes()
    assert not write_log(aged_window, tmp_path)
    assert path.read_bytes() == kept


def test_log_union_identity_uses_time_and_prompt_digest_on_each_write(tmp_path):
    path = tmp_path / "gemini_web/thread.json"
    initial = MirrorEntry(
        "gemini_web",
        "thread",
        "2026-10-24T15:00:00Z",
        "takeout",
        [
            {"time": "2026-10-24T14:00:00Z", "prompt": "same-time first"},
            {"time": "2026-10-24T14:00:00Z", "prompt": "same-time second"},
            {"time": "2026-10-24T15:00:00Z", "prompt": "same-time first"},
        ],
        acquired_at="fixed-1",
    )
    assert write_log(initial, tmp_path)
    assert [
        (record["time"], record["prompt"])
        for record in json.loads(path.read_bytes())["conversation"]
    ] == [
        ("2026-10-24T14:00:00Z", "same-time first"),
        ("2026-10-24T14:00:00Z", "same-time second"),
        ("2026-10-24T15:00:00Z", "same-time first"),
    ]

    later = MirrorEntry(
        "gemini_web",
        "thread",
        "2026-10-24T16:00:00Z",
        "takeout",
        [
            {"time": "2026-10-24T14:00:00Z", "prompt": "same-time first"},
            {"time": "2026-10-24T14:00:00Z", "prompt": "same-time third"},
            {"time": "2026-10-24T16:00:00Z", "prompt": "same-time first"},
        ],
        acquired_at="fixed-2",
    )
    assert write_log(later, tmp_path)
    stored = json.loads(path.read_bytes())["conversation"]
    assert [(record["time"], record["prompt"]) for record in stored] == [
        ("2026-10-24T14:00:00Z", "same-time first"),
        ("2026-10-24T14:00:00Z", "same-time second"),
        ("2026-10-24T15:00:00Z", "same-time first"),
        ("2026-10-24T14:00:00Z", "same-time third"),
        ("2026-10-24T16:00:00Z", "same-time first"),
    ]


def test_log_union_key_distinguishes_prompts_at_the_same_time(tmp_path):
    first = MirrorEntry(
        "gemini_web",
        "same-time-prompts",
        "2026-10-24T15:00:00Z",
        "takeout",
        [{"time": "2026-10-24T15:00:00Z", "prompt": "synthetic prompt one"}],
        acquired_at="fixed-1",
    )
    second = MirrorEntry(
        "gemini_web",
        "same-time-prompts",
        "2026-10-24T15:00:00Z",
        "takeout",
        [{"time": "2026-10-24T15:00:00Z", "prompt": "synthetic prompt two"}],
        acquired_at="fixed-2",
    )

    assert write_log(first, tmp_path)
    assert write_log(second, tmp_path)
    prompts = [
        record["prompt"]
        for record in json.loads(
            (tmp_path / "gemini_web/same-time-prompts.json").read_text()
        )["conversation"]
    ]
    assert prompts == ["synthetic prompt one", "synthetic prompt two"]


def test_log_union_key_distinguishes_times_for_the_same_prompt(tmp_path):
    first = MirrorEntry(
        "gemini_web",
        "same-prompt-times",
        "2026-10-24T15:00:00Z",
        "takeout",
        [{"time": "2026-10-24T14:00:00Z", "prompt": "synthetic repeated prompt"}],
        acquired_at="fixed-1",
    )
    second = MirrorEntry(
        "gemini_web",
        "same-prompt-times",
        "2026-10-24T16:00:00Z",
        "takeout",
        [{"time": "2026-10-24T15:00:00Z", "prompt": "synthetic repeated prompt"}],
        acquired_at="fixed-2",
    )

    assert write_log(first, tmp_path)
    assert write_log(second, tmp_path)
    records = json.loads(
        (tmp_path / "gemini_web/same-prompt-times.json").read_text()
    )["conversation"]
    assert [(record["time"], record["prompt"]) for record in records] == [
        ("2026-10-24T14:00:00Z", "synthetic repeated prompt"),
        ("2026-10-24T15:00:00Z", "synthetic repeated prompt"),
    ]


def test_log_initial_write_unions_duplicate_keys_and_dispatches_by_kind(tmp_path):
    value = MirrorEntry(
        "gemini_web",
        "thread",
        "2026-10-24T15:00:00Z",
        "takeout",
        [
            {"time": "2026-10-24T15:00:00Z", "prompt": "same", "response": "first"},
            {"time": "2026-10-24T17:00:00+02:00", "prompt": "same", "response": "duplicate"},
        ],
        acquired_at="fixed",
    )
    assert write_entry(value, "log", tmp_path)
    stored = json.loads((tmp_path / "gemini_web/thread.json").read_bytes())
    assert len(stored["conversation"]) == 1
    assert stored["conversation"][0]["response"] == "first"
    snapshot = entry("2026-10-24T15:00:00Z")
    assert write_entry(snapshot, "snapshot", tmp_path)
    assert not write_entry(snapshot, "snapshot", tmp_path)
    with pytest.raises(ValueError, match="unknown mirror kind"):
        write_entry(value, "other", tmp_path)


def test_lazy_mirror_and_discovery_paths_follow_xdg_after_import(tmp_path, monkeypatch):
    from siftd.adapters import chatgpt_web

    data_home = tmp_path / "new-data-home"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    assert chatgpt_web.default_locations() == [str(data_home / "siftd/mirror/chatgpt_web")]
    assert write_snapshot(entry("2026-10-24T15:00:00Z", "api"))
    discovered = list(chatgpt_web.discover())
    assert [source.as_path for source in discovered] == [data_home / "siftd/mirror/chatgpt_web/fixture.json"]


def test_adapter_lock_resolves_state_directory_when_entered(tmp_path, monkeypatch):
    lock = AdapterLock("chatgpt_web")
    state_home = tmp_path / "new-state-home"
    monkeypatch.setenv("XDG_STATE_HOME", str(state_home))
    with lock:
        assert lock.path == state_home / "siftd/fetch/chatgpt_web.lock"



def test_import_sniff_accepts_named_files_with_export_payload_shape(tmp_path):
    import json

    from siftd.fetch.chatgpt_web import sniff

    payload = [{"id": "fixture", "mapping": {}, "current_node": None}]
    standard = tmp_path / "conversations.json"
    split = tmp_path / "conversations-001.json"
    unrelated = tmp_path / "other.json"
    for path in (standard, split, unrelated):
        path.write_text(json.dumps(payload))

    assert sniff(standard)
    assert sniff(split)
    assert not sniff(unrelated)
    assert not sniff(tmp_path / "conversations-002.json")
