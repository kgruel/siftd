"""Atlas survey & semantic neighbours backed by ``platmap`` + ``ftsvec``.

The index's writer draws the survey (:func:`build_atlas_cache`) and a request reads it. ``atlas_cache`` holds:

- ``default``: the survey of every conversation with a vector, as an atlas answer shows it.
- ``doc_vectors``: the vectors themselves, for ``related``.

A survey compares every pair of its vectors (about a minute at 21,000), so no request ever makes one.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import platmap
from ftsvec import Index as SearchIndex
from ftsvec import VectorStore, doc_vectors
from harnesslog.tree import CONTAINMENT_KINDS

from siftd.index._db import Kept
from siftd.index._rules import dump_json, person_opening

ATLAS_BASIS = "conversation-mean-centred"
ATLAS_HINT = "siftd config embed.backend --value fastembed && siftd rebuild"
ATLAS_NN = 3
DUPLICATE_AT = 0.99
_KIN_RANK = {"parent": 0, "child": 1, "fork": 2, "sibling": 3}

_SURVEY = "default"
_VECTORS = "doc_vectors"
# The answer's fields, in the order they are sent.
_LAYOUT = ("method", "version", "k", "epochs", "seed", "survey", "surveyed_at", "placed_later", "neighbours_kept")
_POINTS = ("ids", "x", "y", "cluster", "nn")

# The stored vectors, decoded and centred: about 3 KB a conversation, so 62 MB for 20,000.
_DECODED: Kept[platmap.Vectors] = Kept(1)


def _top_item(counter: Counter[str | None]) -> tuple[str | None, int]:
    cleaned = sorted(((k, v) for k, v in counter.items() if k), key=lambda kv: (-kv[1], kv[0] or ""))
    return cleaned[0] if cleaned else (None, 0)


def _words(items: Iterable[str], *, drop_leaf: bool = False) -> set[str]:
    out: set[str] = set()
    for it in items:
        for p in it.strip("/").split("/")[:-1] if drop_leaf else [it]:
            out.update(platmap.WORD.findall(p.lower()))
    return out


def kin_exclude_map(conn: sqlite3.Connection, session_ids: Sequence[str]) -> dict[str, set[str]]:
    """Build symmetric kin exclusions (parent, child, sibling, fork) among ``session_ids``."""
    wanted = set(session_ids)
    if not wanted:
        return {}
    excl: dict[str, set[str]] = {}
    broods: dict[str, list[str]] = {}
    for child, kind, parent in conn.execute(
        "SELECT session_id, kind, parent_session_id FROM session_links WHERE parent_session_id IS NOT NULL"
    ):
        if child in wanted and parent in wanted and child != parent:
            excl.setdefault(child, set()).add(parent)
            excl.setdefault(parent, set()).add(child)
            if kind in CONTAINMENT_KINDS:
                broods.setdefault(parent, []).append(child)
    for brood in broods.values():
        for c in brood:
            excl.setdefault(c, set()).update(b for b in brood if b != c)
    return excl


def kin_of_session(conn: sqlite3.Connection, session_id: str) -> dict[str, str]:
    """Map ``session_id``'s kin to relation (parent/child/fork/sibling)."""
    out: dict[str, str] = {}

    def note(other: str | None, rel: str) -> None:
        if not other or other == session_id:
            return
        if _KIN_RANK[rel] < _KIN_RANK.get(out.get(other, ""), 9):
            out[other] = rel

    sub_parents: list[str] = []
    for child, kind, parent in conn.execute(
        (
            "SELECT session_id, kind, parent_session_id FROM session_links WHERE (session_id = ? OR parent_session_id "
            "= ?) AND parent_session_id IS NOT NULL"
        ),
        (session_id, session_id),
    ):
        is_sub = kind in CONTAINMENT_KINDS
        if child == session_id:
            note(parent, "parent" if is_sub else "fork")
            if is_sub:
                sub_parents.append(parent)
        else:
            note(child, "child" if is_sub else "fork")
    for pid in sub_parents:
        for child, kind in conn.execute(
            "SELECT session_id, kind FROM session_links WHERE parent_session_id = ?", (pid,)
        ):
            if kind in CONTAINMENT_KINDS:
                note(child, "sibling")
    return out


def _describe_clusters(
    conn: sqlite3.Connection,
    sheet: platmap.Sheet,
    ids: Sequence[str],
    x: np.ndarray,
    y: np.ndarray,
    labels: np.ndarray,
    *,
    drawn: Sequence[platmap.DrawnCluster] | None = None,
) -> list[dict[str, Any]]:
    """Name and describe the clusters of a survey. A word common in the archive's tools and folders names no place."""
    pos = {cid: i for i, cid in enumerate(ids)}
    grounds = {
        r["id"]: ((r["name"], r["workspace_path"]), r["harness"])
        for r in conn.execute(
            "SELECT s.id, w.name, s.workspace_path, s.harness FROM sessions s LEFT JOIN workspaces w ON "
            "w.id = s.workspace_id WHERE s.id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(ids)),),
        )
    }
    common = (
        _words(r[0] for r in conn.execute("SELECT DISTINCT tool_name FROM session_tools") if r[0])
        | {str(r[0]).lower() for r in conn.execute("SELECT DISTINCT harness FROM sessions") if r[0]}
        | _words((r[0] for r in conn.execute("SELECT path FROM workspaces") if r[0]), drop_leaf=True)
    )
    docs: dict[str, list[str]] = {}
    if sample := sorted({cid for c in sheet.clusters for cid in c.central}):
        for doc_id, text in conn.execute(
            (
                "SELECT d.doc, c.text FROM searchidx_docs d JOIN searchidx_chunks c ON c.doc = d.ord WHERE d.doc IN "
                "(SELECT value FROM json_each(?)) ORDER BY d.doc, c.ord"
            ),
            (json.dumps(sample),),
        ):
            if len(b := docs.setdefault(doc_id, [])) < 3 and (cl := person_opening(text[:1200])):
                b.append(cl)

    leads, spares, strike, ws_info, hs_info = {}, {}, {}, {}, {}
    for c in sheet.clusters:
        if not len(m_idx := np.flatnonzero(labels == c.id)):
            continue
        size = int(len(m_idx))
        folders = [grounds.get(ids[i], ((None, None), None))[0] for i in m_idx]
        ws, ws_n = _top_item(Counter(project for project, _ in folders))
        # The project's folder that most of the place is in, of all the folders and worktrees the project has.
        path, _ = _top_item(Counter(path for project, path in folders if project == ws))
        hs, hs_n = _top_item(Counter(grounds.get(ids[i], ((None, None), None))[1] for i in m_idx))
        leaf = ws.strip("/").lower() or None if ws else None
        ws_info[c.id] = (
            {"name": leaf or "unknown", "path": path, "share": max(0.01, round(ws_n / size, 2))} if ws else None
        )
        hs_info[c.id] = {"name": hs, "share": max(0.01, round(hs_n / size, 2))} if hs else None
        leads[c.id] = leaf if ws and (ws_n / size) >= 0.6 and platmap.reads_as_name(leaf or "") else None
        spares[c.id], strike[c.id] = [leaf, hs], set(platmap.WORD.findall(leaf or "")) | ({leaf} if leaf else set())

    c_terms = platmap.terms(sheet, docs, common=common, strike=strike, per=3)
    c_names = platmap.names(c_terms, lead=leads, spare=spares)
    drawn_by_id = {d.id: d for d in drawn} if drawn is not None else {}
    out: list[dict[str, Any]] = []
    for c in sheet.clusters:
        d = drawn_by_id.get(c.id)
        size = d.size if d is not None else int(np.count_nonzero(labels == c.id))
        if size <= 0:
            continue
        cid = d.centre if d is not None else c.centre
        cid = cid if (cid is not None and cid in pos) else ids[int(np.flatnonzero(labels == c.id)[0])]
        ci = pos[cid]
        exemplars = (list(d.exemplars) if d is not None else [m for m in c.central[:3] if m in pos]) or [cid]
        out.append(
            {
                "id": int(c.id),
                "size": size,
                "name": c_names.get(c.id) or "unnamed",
                "terms": list(c_terms.get(c.id, []))[:2],
                "workspace": ws_info.get(c.id) or {"name": "unknown", "path": "", "share": 1.0},
                "harness": hs_info.get(c.id) or {"name": "unknown", "share": 1.0},
                "centre": [round(float(x[ci]), 4), round(float(y[ci]), 4)],
                "exemplars": exemplars[:3],
            }
        )
    return out


def _put_atlas_row(
    conn: sqlite3.Connection,
    key: str,
    status: str,
    gen: int,
    model: str,
    dim: int,
    built_at: str,
    surveyed_at: str,
    blob: bytes,
    meta: Any,
    nb_blob: bytes | None = None,
) -> None:
    s_dig = f"sha256:{hashlib.sha256(blob).hexdigest()}" if blob else ""
    n_dig = f"sha256:{hashlib.sha256(nb_blob).hexdigest()}" if nb_blob else None
    conn.execute(
        (
            "INSERT INTO atlas_cache (key, status, index_generation, model, dimension, built_at, surveyed_at, "
            "sheet_digest, sheet_blob, neighbours_digest, neighbours_blob, meta_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, "
            "?, ?, ?, ?)"
        ),
        (key, status, gen, model, dim, built_at, surveyed_at, s_dig, blob, n_dig, nb_blob, dump_json(meta)),
    )


@dataclass(frozen=True)
class PriorAtlas:
    """The stored survey, as the next build starts from it."""

    sheet: platmap.Sheet
    neighbours: platmap.Neighbours | None
    surveyed_at: str


def load_prior_atlas(conn: sqlite3.Connection) -> PriorAtlas | None:
    """The stored survey. None when there is none, or none that can be read: the next build then surveys afresh."""
    row = conn.execute(
        "SELECT surveyed_at, sheet_blob, neighbours_blob FROM atlas_cache WHERE key = ? AND status = 'ready'",
        (_SURVEY,),
    ).fetchone()
    if row is None:
        return None
    with contextlib.suppress(TypeError, ValueError):
        sheet = platmap.loads(bytes(row["sheet_blob"]))
        nb: platmap.Neighbours | None = None
        with contextlib.suppress(TypeError, ValueError):
            nb = platmap.loads_neighbours(bytes(row["neighbours_blob"])) if row["neighbours_blob"] else None
        return PriorAtlas(sheet, nb, str(row["surveyed_at"]))
    return None


def _drawn_meta(
    sheet: platmap.Sheet,
    nb: platmap.Neighbours,
    points: tuple[Sequence[str], Sequence[float], Sequence[float], Sequence[int]],
    clusters: list[dict[str, Any]],
    *,
    chunks: int,
    surveyed_at: str,
    placed_later: int,
) -> dict[str, Any]:
    """The part of an atlas answer a survey decides: what ``meta_json`` stores, so that a request reads it whole
    instead of checking and unpacking the sheet and its neighbours."""
    ids, x, y, cluster = points
    return {
        "chunks_total": chunks,
        "clusters": clusters,
        "layout": {
            "method": platmap.METHOD,
            "version": platmap.METHOD_VERSION,
            "k": sheet.params.neighbours,
            "epochs": sheet.params.epochs,
            "seed": sheet.params.seed,
            "survey": sheet.id,
            "surveyed_at": surveyed_at,
            "placed_later": placed_later,
            "neighbours_kept": round(float(sheet.neighbours_kept), 2),
        },
        "points": {
            "ids": list(ids),
            "x": [round(float(v), 4) for v in x],
            "y": [round(float(v), 4) for v in y],
            "cluster": [int(v) for v in cluster],
            "nn": [int(v) for r in nb.index.tolist() for v in r],
        },
    }


def _survey(
    conn: sqlite3.Connection,
    vecs: platmap.Vectors,
    *,
    chunks: int,
    built_at: str,
    prior: PriorAtlas | None,
) -> tuple[platmap.Sheet, platmap.Neighbours, str, dict[str, Any]]:
    """Survey ``vecs``, or set them down on the prior sheet while it still fits them.
    Returns the sheet, the neighbours, when the sheet was surveyed, and what an answer shows of them."""
    placed: platmap.Placement | None = None
    if prior is not None and prior.sheet.space == vecs.space and prior.sheet.dim == vecs.matrix.shape[1]:
        with contextlib.suppress(ValueError):
            cand = platmap.place(prior.sheet, vecs)
            if cand.resurvey is None and len(cand.x):
                mx, my = float(np.abs(cand.x).max()), float(np.abs(cand.y).max())
                if mx >= my and (len(cand.ids) == 1 or max(mx, my) >= 0.9999):
                    placed = cand
    if placed is not None and prior is not None:
        sheet, surveyed_at = placed.sheet, prior.surveyed_at
        ids, x, y, labels, drawn = placed.ids, placed.x, placed.y, placed.cluster, placed.clusters
        placed_later = sum(1 for d in placed.disposition if d == "later")
    else:
        sheet, surveyed_at = platmap.survey(vecs), built_at
        ids, x, y, labels, drawn = sheet.ids, sheet.x, sheet.y, sheet.cluster, None
        placed_later = 0
    nb = platmap.nearest(
        vecs,
        ATLAS_NN,
        mean=sheet.mean,
        exclude=kin_exclude_map(conn, vecs.ids),
        prior=prior.neighbours if prior is not None else None,
    )
    meta = _drawn_meta(
        sheet,
        nb,
        (ids, x.tolist(), y.tolist(), labels.tolist()),
        _describe_clusters(conn, sheet, ids, x, y, labels, drawn=drawn),
        chunks=chunks,
        surveyed_at=surveyed_at,
        placed_later=placed_later,
    )
    return sheet, nb, surveyed_at, meta


def build_atlas_cache(
    conn: sqlite3.Connection,
    search_idx: SearchIndex,
    store: VectorStore,
    *,
    built_at: str,
    prior: PriorAtlas | None,
) -> str:
    """Compute and store ``atlas_cache`` from ``ftsvec.doc_vectors`` + ``platmap``. A survey costs the square of what it
    holds; setting a few new conversations down on the ``prior`` sheet while that stands takes seconds."""
    dv = doc_vectors(search_idx, store, kinds=("exchange",))
    model, gen = store.identity, search_idx.generation
    if not dv.ids or dv.vectors.size == 0:
        conn.execute("DELETE FROM atlas_cache")
        _put_atlas_row(conn, _SURVEY, "empty", gen, model, 0, built_at, built_at, b"", {})
        return "empty"
    dim = int(dv.vectors.shape[1])
    vecs = platmap.Vectors(space=f"{model}@{dim}", ids=dv.ids, matrix=dv.vectors)
    sheet, nb, surveyed_at, meta = _survey(conn, vecs, chunks=int(dv.chunks.sum()), built_at=built_at, prior=prior)
    drawn, neighbours = platmap.dumps(sheet), platmap.dumps_neighbours(nb)
    matrix = np.ascontiguousarray(vecs.matrix, dtype="<f4").tobytes()

    # Written last and together: these rows outgrow SQLite's page cache, and from the first page it spills until the
    # commit an in-place update shuts every reader out.
    conn.execute("DELETE FROM atlas_cache")
    _put_atlas_row(conn, _SURVEY, "ready", gen, model, dim, built_at, surveyed_at, drawn, meta, neighbours)
    _put_atlas_row(conn, _VECTORS, "internal", gen, model, dim, built_at, built_at, matrix, {"ids": list(vecs.ids)})
    return "ready"


def _empty_exchanges(conn: sqlite3.Connection, unplaced: Sequence[str]) -> int:
    if not unplaced:
        return 0
    return len(unplaced) - int(
        conn.execute(
            (
                "SELECT COUNT(*) FROM searchidx_docs d WHERE d.doc IN (SELECT value FROM json_each(?)) AND EXISTS "
                "(SELECT 1 FROM searchidx_chunks c WHERE c.doc = d.ord)"
            ),
            (json.dumps(list(unplaced)),),
        ).fetchone()[0]
    )


def _stored_vectors(conn: sqlite3.Connection, head: sqlite3.Row) -> platmap.Vectors:
    """Every conversation's vector, decoded once and kept while the stored ones stand (a tag does not change them)."""

    def decode() -> platmap.Vectors:
        row = conn.execute("SELECT sheet_blob, meta_json FROM atlas_cache WHERE key = ?", (_VECTORS,)).fetchone()
        ids, dim = json.loads(row["meta_json"])["ids"], int(head["dimension"])
        matrix = np.frombuffer(bytes(row["sheet_blob"]), dtype="<f4").reshape((len(ids), dim))
        return platmap.Vectors(space=f"{head['model']}@{dim}", ids=ids, matrix=matrix)

    # The neighbours name every id and its vector's hash, where ``doc_vectors``'s own digest leaves out the ids.
    return _DECODED.ask(_VECTORS, head["neighbours_digest"], decode)


def read_atlas(conn: sqlite3.Connection) -> dict[str, Any]:
    """Read the Sieve ``GET /api/v1/atlas`` payload."""
    everything = [r[0] for r in conn.execute("SELECT id FROM sessions ORDER BY id")]
    row = conn.execute(
        "SELECT status, model, dimension, built_at, meta_json FROM atlas_cache WHERE key = ?", (_SURVEY,)
    ).fetchone()
    status = "no_index" if row is None else str(row["status"])
    if status != "ready":
        return {
            "status": status,
            "hint": ATLAS_HINT,
            "index": None
            if status == "no_index"
            else {
                "built_at": row["built_at"],
                "model": row["model"],
                "dimension": int(row["dimension"]),
                "conversations_indexed": 0,
                "conversations_empty": _empty_exchanges(conn, everything),
                "conversations_total": len(everything),
                "chunks": 0,
            },
            "layout": None,
            "points": {"ids": [], "x": [], "y": [], "cluster": [], "nn": []},
            "clusters": [],
            "unplaced": {"count": len(everything), "ids": everything},
        }
    drawn = json.loads(row["meta_json"])
    points, layout = drawn["points"], drawn["layout"]
    placed = set(points["ids"])
    unplaced = [cid for cid in everything if cid not in placed]
    return {
        "status": "ready",
        "index": {
            "built_at": row["built_at"],
            "model": row["model"],
            "dimension": int(row["dimension"]),
            "conversations_indexed": len(placed),
            "conversations_empty": _empty_exchanges(conn, unplaced),
            "conversations_total": len(everything),
            "chunks": drawn["chunks_total"],
        },
        "layout": {name: layout[name] for name in _LAYOUT},
        "points": {name: points[name] for name in _POINTS},
        "clusters": drawn["clusters"],
        "unplaced": {"count": len(unplaced), "ids": unplaced},
    }


def read_related(conn: sqlite3.Connection, session_id: str, *, n: int = 12, kin: str = "include") -> dict[str, Any]:
    """Compute Sieve ``GET /api/v1/conversations/{id}/related`` for a resolved session."""
    if kin not in ("include", "flag", "exclude"):
        raise ValueError(f"kin must be 'include', 'flag', or 'exclude', got {kin!r}")
    if not 1 <= n <= 50:
        raise ValueError(f"n must be between 1 and 50, got {n}")
    head = conn.execute(
        "SELECT built_at, model, dimension, neighbours_digest FROM atlas_cache WHERE key = ? AND status = 'ready'",
        (_SURVEY,),
    ).fetchone()

    def answer(status: str, related: list[dict[str, Any]], duplicate: int = 0) -> dict[str, Any]:
        return {
            "id": session_id,
            "status": status,
            "basis": ATLAS_BASIS,
            "index": None if head is None else {"built_at": head["built_at"], "model": head["model"]},
            "related": related,
            "dropped": {"duplicate": duplicate},
        }

    if head is None:
        return answer("no_index", [])
    vecs = _stored_vectors(conn, head)
    if session_id not in vecs.row:
        return answer("not_indexed", [])
    relations = kin_of_session(conn, session_id)
    rel = platmap.related(
        vecs, session_id, n, exclude=tuple(relations) if kin == "exclude" else (), collapse_at=DUPLICATE_AT
    )
    near = [
        {"id": oid, "score": round(float(sc), 3), "kin": None if kin == "exclude" else relations.get(oid)}
        for oid, sc in rel.neighbours
    ]
    return answer("ready", near, rel.dropped)
