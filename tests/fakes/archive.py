"""A tiny archive with an embeddings index: four places, a swarm, a fork, two owners, file calls of four harnesses.

Built by :func:`build_archive` for the atlas, related and files tests. Every
vector is drawn from a seeded generator around one of four topic centres, so
the conversations really do fall into four places, and every chunk's text
carries its topic's words plus a tool name (``send_message``) that no
place-name may use.
"""

from __future__ import annotations

import json
import zlib
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from siftd.domain import Lineage
from siftd.storage.embeddings import open_embeddings_db, set_meta, store_chunk, upsert_indexed_state
from siftd.storage.links import insert_conversation_link
from siftd.storage.sqlite import (
    create_database,
    get_or_create_harness,
    get_or_create_tool,
    get_or_create_workspace,
    insert_conversation,
    insert_prompt,
    insert_prompt_content,
    insert_response,
    insert_tool_call,
)

DIM = 16
BUILT_AT = "2026-11-29T18:01:34Z"
MODEL = "BAAI/bge-small-en-v1.5"

# topic -> (workspace, harness, words that are really in its conversations)
TOPICS = {
    "lighthouse": ("/home/u/alpha", "claude_code", ["lighthouse", "lamp", "keeper", "wick"]),
    "orchard": ("/home/u/beta", "codex_cli", ["orchard", "apple", "graft", "pruning"]),
    "compiler": ("/home/u/gamma", "pi_agent", ["compiler", "parser", "lexer", "grammar"]),
    "glacier": ("/home/u/alpha", "antigravity_cli", ["glacier", "moraine", "crevasse", "firn"]),
}
PER_TOPIC = 9


@dataclass
class Archive:
    """What a test needs to find its way around the built archive."""

    db: Path
    embed_db: Path
    ids: dict[str, str] = field(default_factory=dict)  # name -> conversation id
    topic_of: dict[str, str] = field(default_factory=dict)  # conversation id -> topic


def _topic_centres() -> dict[str, np.ndarray]:
    rng = np.random.default_rng(7)
    return {name: 3.0 * rng.normal(size=DIM) for name in TOPICS}


def chunk_vector(centre: np.ndarray, rng: np.random.Generator) -> list[float]:
    """One chunk near ``centre``."""
    v = centre + rng.normal(scale=1.2, size=DIM)
    return (v / np.linalg.norm(v)).astype(np.float32).tolist()


def build_archive(
    root: Path, *, embed_db: Path | None = None, owners: bool = False, indexed: list[str] | None = None,
) -> Archive:
    """Write the main database and its index under ``root`` (the index at ``embed_db`` if given).

    Names: ``<topic><n>`` for n in 0..8. ``lighthouse0`` is a swarm parent with
    sub-agents ``lighthouse1``..``lighthouse3`` and a fork ``lighthouse4``. With
    ``owners``, the glacier conversations belong to ``bob`` and the rest to ``alice``.
    ``indexed`` names the conversations the index holds (all of them by default).
    """
    db = root / "siftd.db"
    embed_path = embed_db or (root / "embeddings.db")
    conn = create_database(db)
    harnesses = {
        "claude_code": get_or_create_harness(conn, "claude_code", source="anthropic", log_format="jsonl"),
        "codex_cli": get_or_create_harness(conn, "codex_cli", source="openai", log_format="jsonl"),
        "pi_agent": get_or_create_harness(conn, "pi_agent", source="multi", log_format="jsonl"),
        "antigravity_cli": get_or_create_harness(conn, "antigravity_cli", source="google", log_format="jsonl"),
    }
    tools = {name: get_or_create_tool(conn, name) for name in (
        "file.read", "file.edit", "file.write", "read_file", "send_message", "shell.execute",
    )}
    archive = Archive(db=db, embed_db=embed_path)
    workspaces: dict[str, str] = {}
    calls: dict[str, list[tuple[str, dict]]] = {}
    for topic, (ws_path, harness, words) in TOPICS.items():
        ws = workspaces.setdefault(ws_path, get_or_create_workspace(conn, ws_path, "2026-01-01T00:00:00Z"))
        for n in range(PER_TOPIC):
            name = f"{topic}{n}"
            started = f"2026-11-{1 + n:02d}T{10 + list(TOPICS).index(topic):02d}:00:00Z"
            ext = f"{harness}::{name}" if not (topic == "lighthouse" and n in (1, 2, 3)) else (
                f"{harness}::lighthouse0::agent::{name}"
            )
            cid = insert_conversation(conn, ext, harnesses[harness], ws, started)
            archive.ids[name] = cid
            archive.topic_of[cid] = topic
            pid = insert_prompt(conn, cid, f"p-{name}", started)
            insert_prompt_content(conn, pid, 0, "text", json.dumps(
                {"text": f"Look after the {words[0]} {words[n % 3 + 1]} please, item {n}"},
            ))
            rid = insert_response(conn, cid, pid, None, None, f"r-{name}", started.replace(":00:00Z", ":00:05Z"))
            calls[name] = []
            for k, (tool, payload) in enumerate(calls_for(topic, n, ws_path)):
                tc = insert_tool_call(
                    conn, rid, cid, tools[tool], f"t-{name}-{k}", json.dumps(payload), None, "success",
                    started.replace(":00:00Z", f":00:0{6 + k}Z"),
                )
                calls[name].append((tc, payload))
            # A second turn, so a file can be touched at two ordinals.
            pid2 = insert_prompt(conn, cid, f"p2-{name}", started.replace(":00:00Z", ":10:00Z"))
            insert_prompt_content(conn, pid2, 0, "text", json.dumps({"text": "and again"}))
            rid2 = insert_response(conn, cid, pid2, None, None, f"r2-{name}", started.replace(":00:00Z", ":10:05Z"))
            if topic == "lighthouse" and n == 0:
                tc = insert_tool_call(
                    conn, rid2, cid, tools["file.edit"], f"t2-{name}", json.dumps({"file_path": f"{ws_path}/lamp.py"}),
                    None, "success", started.replace(":00:00Z", ":10:06Z"),
                )
    ids = archive.ids
    for n in (1, 2, 3):
        insert_conversation_link(conn, ids[f"lighthouse{n}"], Lineage(kind="subagent", parent="claude_code::lighthouse0"))
    insert_conversation_link(conn, ids["lighthouse4"], Lineage(kind="fork", parent="claude_code::lighthouse0"))
    if owners:
        for name, cid in ids.items():
            owner = "bob" if name.startswith("glacier") else "alice"
            conn.execute("INSERT INTO conversation_owners VALUES (?,?,?,?)", (cid, owner, None, "2026-11-01T00:00:00Z"))
    conn.commit()
    conn.close()
    write_index(embed_path, archive, list(ids) if indexed is None else indexed)
    return archive


def calls_for(topic: str, n: int, ws_path: str) -> list[tuple[str, dict]]:
    """The tool calls a conversation of ``topic`` makes in its first turn, by harness spelling."""
    lamp = f"{ws_path}/lamp.py"
    if topic == "lighthouse":
        out = [("file.read", {"file_path": lamp}), ("send_message", {"text": "hi"})]
        if n == 0:
            out.append(("file.write", {"file_path": f"{ws_path}/wick.md"}))
        return out
    if topic == "compiler":  # pi_agent spells the path ``path``; compiler0 reads alpha's lamp too
        return [("file.read", {"path": "/home/u/alpha/lamp.py" if n == 0 else f"{ws_path}/parser.py"})]
    if topic == "glacier":  # antigravity_cli: its own tool name and ``Path``
        return [("read_file", {"Path": lamp if n == 0 else f"{ws_path}/firn.txt"})]
    return [("shell.execute", {"raw": "cat orchard.py"})]  # codex_cli: files only through the shell


def write_index(path: Path, archive: Archive, names_or_ids: list[str], *, built_at: str = BUILT_AT) -> None:
    """Index the given conversations (names from ``archive.ids``, or ids) with seeded vectors."""
    centres = _topic_centres()
    name_of = {cid: name for name, cid in archive.ids.items()}
    conn = open_embeddings_db(path)
    try:
        for key in names_or_ids:
            cid = archive.ids.get(key, key)
            topic = archive.topic_of[cid]
            words = TOPICS[topic][2]
            rng = np.random.default_rng(zlib.crc32(name_of[cid].encode()))
            for k in range(3):
                text = f"{' '.join(words)} {words[k + 1]} send_message update_goal the work"
                store_chunk(conn, cid, "exchange", text, chunk_vector(centres[topic], rng))
            store_chunk(conn, cid, "tool_summary", "send_message file.read", chunk_vector(centres[topic], rng))
            upsert_indexed_state(conn, cid, f"fp-{cid}", 4)
        conn.commit()
        for key, value in (("backend", "fastembed"), ("model", MODEL), ("dimension", str(DIM)),
                           ("schema_version", "3"), ("built_at", built_at)):
            set_meta(conn, key, value)
    finally:
        conn.close()
