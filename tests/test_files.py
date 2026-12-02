"""A conversation's files: the three path spellings, turns, coverage per harness, the shared list and its path index."""

import json
import time

import pytest
from fakes.archive import build_archive

from siftd.api import files as files_api
from siftd.api.atlas import clear_atlas_cache
from siftd.storage.sqlite import (
    get_or_create_tool,
    insert_conversation,
    insert_prompt,
    insert_response,
    insert_tool_call,
    open_database,
)


@pytest.fixture(autouse=True)
def _fresh_memory(monkeypatch):
    monkeypatch.setattr(files_api, "WAIT_SECONDS", 30)
    files_api.clear_files_cache()
    clear_atlas_cache()
    yield
    files_api.clear_files_cache()
    clear_atlas_cache()


@pytest.fixture
def archive(tmp_path):
    return build_archive(tmp_path)


def _files(arch, name, **kwargs):
    return files_api.conversation_files(arch.ids[name], db_path=arch.db, **kwargs)


LAMP = "/home/u/alpha/lamp.py"


def test_own_files_with_ops_turns_and_times(archive):
    r = _files(archive, "lighthouse0")
    by_path = {f.path: f for f in r.files}
    assert set(by_path) == {LAMP, "/home/u/alpha/wick.md"}
    lamp = by_path[LAMP]
    assert (lamp.basename, lamp.ops, lamp.turns) == ("lamp.py", {"r": 1, "e": 1, "w": 0}, [0, 1])
    assert lamp.first_at == "2026-11-01T10:00:06Z" and lamp.last_at == "2026-11-01T10:10:06Z"
    wick = by_path["/home/u/alpha/wick.md"]
    assert (wick.ops, wick.turns) == ({"r": 0, "e": 0, "w": 1}, [0])
    assert r.coverage.harness == "claude_code" and r.coverage.recorded and r.coverage.note is None


@pytest.mark.parametrize(("name", "harness"), [("compiler0", "pi_agent"), ("glacier0", "antigravity_cli")])
def test_every_harness_spelling_of_a_path_is_read(archive, name, harness):
    """pi_agent keys the path ``path``; antigravity_cli calls ``read_file`` with ``Path``."""
    r = _files(archive, name)
    assert [(f.path, f.ops["r"]) for f in r.files] == [(LAMP, 1)]
    assert r.coverage.harness == harness and r.coverage.recorded


def test_a_conversation_that_worked_through_the_shell_says_its_files_are_not_known(archive):
    r = _files(archive, "orchard0")
    assert r.files == []
    assert r.coverage.harness == "codex_cli" and r.coverage.recorded is False
    assert r.coverage.note == "which files it touched is not recorded: codex_cli worked through 1 shell command"


def _conversation(
    arch, name: str, harness_of: str, calls: list[tuple[str, dict]], *, day: str = "2026-11-21",
) -> str:
    """A new conversation of ``harness_of``'s harness: one prompt, one response making ``calls``."""
    conn = open_database(arch.db)
    harness, ws = conn.execute(
        "SELECT harness_id, workspace_id FROM conversations WHERE id = ?", (arch.ids[harness_of],),
    ).fetchone()
    cid = insert_conversation(conn, f"x::{name}", harness, ws, f"{day}T10:00:00Z")
    pid = insert_prompt(conn, cid, f"p-{name}", f"{day}T10:00:00Z")
    rid = insert_response(conn, cid, pid, None, None, f"r-{name}", f"{day}T10:00:05Z")
    for k, (tool, payload) in enumerate(calls):
        insert_tool_call(conn, rid, cid, get_or_create_tool(conn, tool), f"t-{name}-{k}", json.dumps(payload), None,
                         "success", f"{day}T10:00:{6 + k:02d}Z")
    conn.commit()
    conn.close()
    return cid


def test_coverage_is_the_conversations_own_not_its_harnesses(archive):
    """F14: once one Codex conversation names a file (``view_image``), the rest that worked through the shell still say not recorded."""
    viewed = _conversation(archive, "viewer", "orchard0", [("file.read", {"path": "/home/u/beta/plot.png"}),
                                                          ("shell.execute", {"command": "ls"})])
    r = files_api.conversation_files(viewed, db_path=archive.db)
    assert [f.path for f in r.files] == ["/home/u/beta/plot.png"]
    assert r.coverage.recorded is True and r.coverage.note is None
    for n in range(9):
        assert _files(archive, f"orchard{n}").coverage.recorded is False


def test_any_harness_that_only_ran_the_shell_is_not_recorded(archive):
    cid = _conversation(archive, "bash", "lighthouse0", [("shell.execute", {"command": "pytest"})] * 3)
    r = files_api.conversation_files(cid, db_path=archive.db)
    assert r.files == [] and r.coverage.recorded is False
    assert r.coverage.note == "which files it touched is not recorded: claude_code worked through 3 shell commands"


def test_a_file_call_that_names_no_path_is_not_a_record(archive):
    """Codex's ``apply_patch`` is a ``file.edit`` whose paths are inside the patch."""
    cid = _conversation(archive, "patch", "orchard0", [("file.edit", {"input": "*** Begin Patch\n"})])
    r = files_api.conversation_files(cid, db_path=archive.db)
    assert r.files == [] and r.coverage.recorded is False
    assert r.coverage.note.endswith("codex_cli worked through 1 file call that names no path")


def test_a_conversation_that_called_nothing_touched_nothing(archive):
    cid = _conversation(archive, "chat", "orchard0", [])
    r = files_api.conversation_files(cid, db_path=archive.db)
    assert r.files == [] and r.coverage.recorded is True and r.coverage.note is None


def test_the_shared_list_ranks_by_files_shared_then_recency(archive):
    wick = "/home/u/alpha/wick.md"
    overlap = _conversation(
        archive, "overlap", "lighthouse0",
        [("file.read", {"file_path": LAMP}), ("file.read", {"file_path": wick})],
        day="2026-10-01",
    )
    r = _files(archive, "lighthouse0")
    assert r.shared_status == "ready"
    shared = {s.id: s for s in r.shared}
    ids = archive.ids
    expected = {ids[f"lighthouse{n}"] for n in range(1, 9)} | {ids["compiler0"], ids["glacier0"]}
    assert set(shared) == expected | {overlap}
    first, *others = r.shared
    assert (first.id, first.files, set(first.paths)) == (overlap, 2, {LAMP, wick})
    assert all(s.files == 1 and s.paths == [LAMP] for s in others)
    stamps = [s.last_at for s in others]
    assert stamps == sorted(stamps, reverse=True)


def test_shared_respects_the_owner(tmp_path):
    arch = build_archive(tmp_path, owners=True)
    r = files_api.conversation_files(arch.ids["lighthouse0"], db_path=arch.db, owner="alice")
    assert arch.ids["glacier0"] not in {s.id for s in r.shared}
    assert files_api.conversation_files(arch.ids["glacier0"], db_path=arch.db, owner="alice") is None


def test_an_unknown_id_is_none(archive):
    assert files_api.conversation_files("NOPE", db_path=archive.db) is None


def test_the_path_index_is_built_off_the_request(archive, monkeypatch):
    import threading

    release = threading.Event()
    real = files_api._build
    monkeypatch.setattr(files_api, "_build", lambda db: release.wait(30) and real(db))
    monkeypatch.setattr(files_api, "WAIT_SECONDS", 0)
    first = _files(archive, "lighthouse0")
    assert first.shared_status == "building" and first.shared == []
    assert {f.path for f in first.files} == {LAMP, "/home/u/alpha/wick.md"}
    release.set()
    deadline = time.monotonic() + 30
    while files_api.index_building() and time.monotonic() < deadline:
        time.sleep(0.05)
    second = _files(archive, "lighthouse0")
    assert second.shared_status == "ready" and len(second.shared) == 10


def test_index_drops_removed_touches_when_events_are_also_appended(archive):
    viewer = archive.ids["lighthouse1"]
    assert viewer in {row.id for row in _files(archive, "lighthouse0").shared}
    conn = open_database(archive.db)
    try:
        conn.execute("DELETE FROM events WHERE conversation_id = ? AND kind = 'tool_call'", (viewer,))
        conn.commit()
    finally:
        conn.close()
    added = _conversation(archive, "added", "lighthouse0", [("file.edit", {"file_path": LAMP})])

    shared = {row.id for row in _files(archive, "lighthouse0").shared}
    assert viewer not in shared
    assert added in shared


def test_the_index_takes_in_new_touches_without_a_rebuild(archive, monkeypatch):
    _files(archive, "lighthouse0")
    builds = []
    real = files_api._build
    monkeypatch.setattr(files_api, "_build", lambda db: builds.append(db) or real(db))
    conn = open_database(archive.db)
    harness, ws = conn.execute(
        "SELECT harness_id, workspace_id FROM conversations WHERE id = ?", (archive.ids["lighthouse1"],),
    ).fetchone()
    cid = insert_conversation(conn, "claude_code::late", harness, ws, "2026-11-20T10:00:00Z")
    pid = insert_prompt(conn, cid, "p-late", "2026-11-20T10:00:00Z")
    rid = insert_response(conn, cid, pid, None, None, "r-late", "2026-11-20T10:00:05Z")
    insert_tool_call(conn, rid, cid, get_or_create_tool(conn, "file.edit"), "t-late",
                     json.dumps({"file_path": LAMP}), None, "success", "2026-11-20T10:00:06Z")
    conn.commit()
    conn.close()
    r = _files(archive, "lighthouse0")
    assert builds == []
    assert r.shared[0].id == cid and r.shared[0].last_at == "2026-11-20T10:00:06Z"


def test_search_file_refs_read_every_spelling_too(archive):
    from siftd.api.file_refs import fetch_turn_file_refs

    conn = open_database(archive.db, read_only=True)
    try:
        for name in ("lighthouse0", "compiler0", "glacier0"):
            refs = fetch_turn_file_refs(conn, archive.ids[name], [0])[0]
            assert LAMP in {ref.path for ref in refs}, name
    finally:
        conn.close()
