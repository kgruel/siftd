"""Which conversations touched a file: what a written name means, and what is read of ``session_files`` by it.

The table holds the paths that file tools named. A conversation that worked on a file through the shell alone names
none (``sessions.files_recorded`` is 0), so an answer here is of recorded paths and never of all that was touched.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection
from typing import Any

from siftd.index._db import owner_sql
from siftd.index._rules import FILE_TOOLS, extract_file_path, reading_place

type Clause = tuple[str, tuple[Any, ...]]


def _escaped(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _in_folder(folder: str) -> Clause:
    """The files that stand right in ``folder``, itself the end of a path in whole segments ('' for any)."""
    if not folder:
        return "1", ()
    return "substr(path, 1, length(path) - length(basename)) LIKE ? ESCAPE '\\'", (f"%/{_escaped(folder)}/",)


def files_sql(name: str, *, wrote: bool = False) -> Clause:
    """The rows of ``session_files`` whose path ends in ``name``, in whole segments and whatever the case.

    ``corpus.ts`` and ``lib/corpus.ts`` both mean ``/any/where/lib/corpus.ts``, on any machine and in any worktree.
    A trailing ``/`` means a folder and everything under it, and ``*`` in the last segment any run of characters of
    that segment. ``wrote`` leaves out the files that were only read.
    """
    parts = [p for p in name.strip().split("/") if p not in ("", ".")]
    under = name.strip().endswith("/") and bool(parts)
    folder, _, last = "/".join(parts).rpartition("/")
    if "*" in (name if under else folder):
        raise ValueError(f"* stands only in the last part of a file name, got {name!r}")
    if not parts:
        raise ValueError(f"a file name names something, got {name!r}")
    changed = " AND edits + writes > 0" if wrote else ""
    if "*" in last:
        inside, params = _in_folder(folder)
        return f"basename LIKE ? ESCAPE '\\' AND {inside}{changed}", (_escaped(last).replace("*", "%"), *params)
    ending = f"%/{_escaped('/'.join(parts))}{'/%' if under else ''}"
    return f"path LIKE ? ESCAPE '\\'{changed}", (ending,)


def touched_by(
    conn: sqlite3.Connection, ids: Collection[str], name: str, *, wrote: bool = False
) -> dict[str, dict[str, Any]]:
    """What each of these conversations did to the files ``name`` means: how many times by operation, to how many
    files, and which one when it was one."""
    clause, params = files_sql(name, wrote=wrote)
    return {
        str(r["session_id"]): {
            "r": int(r["r"]),
            "e": int(r["e"]),
            "w": int(r["w"]),
            "files": int(r["files"]),
            **({"path": r["path"]} if int(r["files"]) == 1 else {}),
        }
        for r in conn.execute(
            "SELECT session_id, SUM(reads) AS r, SUM(edits) AS e, SUM(writes) AS w, COUNT(*) AS files, "
            f"MIN(path) AS path FROM session_files WHERE session_id IN (SELECT value FROM json_each(?)) AND {clause} "
            "GROUP BY session_id",
            (json.dumps(sorted(ids)), *params),
        )
    }


def names_like(
    conn: sqlite3.Connection, part: str, *, wrote: bool = False, owner: str | None = None, n: int = 20
) -> list[dict[str, Any]]:
    """The ``n`` file names that hold ``part``, those that begin with it first and then by how many conversations
    touched them, each with those conversations.

    ``part`` may name folders before it (``lib/corp``), whole; the names then start with them, so each is one that
    :func:`files_sql` takes as it stands.
    """
    folder, _, last = "/".join(p for p in part.strip().split("/") if p != ".").strip("/").rpartition("/")
    if part.strip().endswith("/"):
        folder, last = "/".join(p for p in (folder, last) if p), ""
    inside, in_params = _in_folder(folder)
    own, own_params = owner_sql("+session_id", owner)  # "+": read the table once, not an owner's sessions one by one
    where = f"basename LIKE ? ESCAPE '\\' AND {inside}{' AND edits + writes > 0' if wrote else ''}"
    where += f" AND {own}" if own else ""
    params = (f"%{_escaped(last)}%", *in_params, *own_params)
    named = {
        str(r["low"]): str(r["name"])
        for r in conn.execute(
            f"SELECT lower(basename) AS low, MIN(basename) AS name FROM session_files WHERE {where} "
            "GROUP BY low ORDER BY low LIKE ? ESCAPE '\\' DESC, COUNT(DISTINCT session_id) DESC, low LIMIT ?",
            (*params, f"{_escaped(last)}%", n),
        )
    }
    ids: dict[str, set[str]] = {low: set() for low in named}
    if named:
        for r in conn.execute(
            f"SELECT lower(basename) AS low, session_id FROM session_files WHERE {where} "
            "AND lower(basename) IN (SELECT value FROM json_each(?))",
            (*params, json.dumps(list(named))),
        ):
            ids[str(r["low"])].add(str(r["session_id"]))
    return [{"name": f"{folder}/{name}" if folder else name, "ids": sorted(ids[low])} for low, name in named.items()]


def calls_on(
    conn: sqlite3.Connection, session_row: sqlite3.Row, paths: Collection[str], *, wrote: bool = False
) -> dict[str, list[dict[str, Any]]]:
    """For each of these paths, the calls of one conversation that named it, in reading order."""
    calls: dict[str, list[dict[str, Any]]] = {path: [] for path in paths}
    tools = [tool for tool, op in FILE_TOOLS.items() if op != "r" or not wrote]
    for ev in conn.execute(
        "SELECT id, turn, seq, tool_name, tool_input FROM events WHERE session_id = ? AND kind = 'tool_call' "
        "AND tool_name IN (SELECT value FROM json_each(?)) ORDER BY turn, seq",
        (session_row["id"], json.dumps(tools)),
    ):
        path = extract_file_path(json.loads(ev["tool_input"] or "null"), workspace_path=session_row["workspace_path"])
        if path in calls:
            calls[path].append(
                {
                    "event_id": ev["id"],
                    "turn": int(ev["turn"]),
                    "ordinal": reading_place(int(ev["seq"])),
                    "op": FILE_TOOLS[ev["tool_name"]],
                }
            )
    return calls
