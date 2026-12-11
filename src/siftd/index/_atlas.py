"""Atlas survey & semantic neighbours backed by ``platmap`` + ``ftsvec``."""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import zlib
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any

import numpy as np
import platmap
from ftsvec import Index as SearchIndex
from ftsvec import VectorStore, doc_vectors
from harnesslog.tree import CONTAINMENT_KINDS

from siftd.index._db import owner_sql
from siftd.index._rules import dump_json, person_opening

ATLAS_BASIS = "conversation-mean-centred"
ATLAS_HINT = "siftd config embed.backend --value fastembed && siftd rebuild"
ATLAS_NN = 3
DUPLICATE_AT = 0.99
_KIN_RANK = {"parent": 0, "child": 1, "fork": 2, "sibling": 3}


def _top_item(counter: Counter[str | None]) -> tuple[str | None, int]:
    cleaned = sorted(((k, v) for k, v in counter.items() if k), key=lambda kv: (-kv[1], kv[0] or ""))
    return cleaned[0] if cleaned else (None, 0)


def _words(items: Iterable[str], *, drop_leaf: bool = False) -> set[str]:
    out: set[str] = set()
    for it in items:
        for p in it.strip("/").split("/")[:-1] if drop_leaf else [it]:
            out.update(platmap.WORD.findall(p.lower()))
    return out


def kin_exclude_map(
    conn: sqlite3.Connection, session_ids: Sequence[str], *, owner: str | None = None
) -> dict[str, set[str]]:
    """Build symmetric kin exclusions (parent, child, sibling, fork) among ``session_ids``."""
    wanted = set(session_ids)
    if not wanted:
        return {}
    c1, p1 = owner_sql("l.session_id", owner)
    c2, p2 = owner_sql("l.parent_session_id", owner)
    own_and = f" AND {c1} AND {c2}" if owner is not None else ""
    excl: dict[str, set[str]] = {}
    broods: dict[str, list[str]] = {}
    for child, kind, parent in conn.execute(
        (
            "SELECT l.session_id, l.kind, l.parent_session_id FROM session_links l WHERE l.parent_session_id IS NOT "
            f"NULL{own_and}"
        ),
        (*p1, *p2),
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


def kin_of_session(conn: sqlite3.Connection, session_id: str, *, owner: str | None = None) -> dict[str, str]:
    """Map visible kin session IDs of ``session_id`` to relation (parent/child/fork/sibling)."""
    out: dict[str, str] = {}
    vis = set(_visible_ids(conn, owner)) if owner is not None else None

    def note(other: str | None, rel: str) -> None:
        if not other or other == session_id or (vis is not None and other not in vis):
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
            if is_sub and (vis is None or parent in vis):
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
    drawn: Sequence[platmap.DrawnCluster] | None = None,
) -> list[dict[str, Any]]:
    pos = {cid: i for i, cid in enumerate(ids)}
    grounds = {
        r["id"]: (r["workspace_path"], r["harness"])
        for r in conn.execute(
            "SELECT id, workspace_path, harness FROM sessions WHERE id IN (SELECT value FROM json_each(?))",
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
        ws, ws_n = _top_item(Counter(grounds.get(ids[i], (None, None))[0] for i in m_idx))
        hs, hs_n = _top_item(Counter(grounds.get(ids[i], (None, None))[1] for i in m_idx))
        leaf = (ws.rstrip("/").rsplit("/", 1)[-1].lower() or None) if ws else None
        ws_info[c.id] = (
            {"name": leaf or "unknown", "path": ws, "share": max(0.01, round(ws_n / size, 2))} if ws else None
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


def _load_doc_vectors(conn: sqlite3.Connection) -> tuple[dict[str, Any], platmap.Vectors, dict[str, int]] | None:
    row = conn.execute(
        "SELECT model, dimension, built_at, surveyed_at, sheet_blob, meta_json FROM atlas_cache WHERE key = "
        "'doc_vectors'"
    ).fetchone()
    if (
        row is None
        or (dim := int(row["dimension"])) <= 0
        or not (ids := (meta := json.loads(row["meta_json"])).get("ids"))
    ):
        return None
    mat = np.frombuffer(zlib.decompress(bytes(row["sheet_blob"])), dtype="<f4").reshape((len(ids), dim)).copy()
    return (
        {"model": row["model"], "dimension": dim, "built_at": row["built_at"], "surveyed_at": row["surveyed_at"]},
        platmap.Vectors(space=f"{row['model']}@{dim}", ids=ids, matrix=mat),
        dict(zip(ids, meta.get("chunks") or [], strict=True)),
    )


def load_prior_atlas(conn: sqlite3.Connection) -> tuple[platmap.Sheet | None, platmap.Neighbours | None, str | None]:
    row = conn.execute(
        "SELECT status, surveyed_at, sheet_blob, neighbours_blob FROM atlas_cache WHERE key = 'default'"
    ).fetchone()
    if row is None or row["status"] != "ready":
        return None, None, None
    sheet: platmap.Sheet | None = None
    nb: platmap.Neighbours | None = None
    with contextlib.suppress(TypeError, ValueError):
        sheet = platmap.loads(bytes(row["sheet_blob"]))
        if row["neighbours_blob"]:
            nb = platmap.loads_neighbours(bytes(row["neighbours_blob"]))
    return (sheet, nb, str(row["surveyed_at"])) if sheet is not None else (None, None, None)


def build_atlas_cache(
    conn: sqlite3.Connection,
    search_idx: SearchIndex,
    store: VectorStore,
    *,
    built_at: str,
    prior_sheet: platmap.Sheet | None = None,
    prior_neighbours: platmap.Neighbours | None = None,
    prior_surveyed_at: str | None = None,
) -> str:
    """Compute and store ``atlas_cache`` rows from ``ftsvec.doc_vectors`` + ``platmap``."""
    dv = doc_vectors(search_idx, store, kinds=("exchange",))
    model, gen = store.identity, search_idx.generation
    conn.execute("DELETE FROM atlas_cache WHERE key IN ('default', 'doc_vectors')")
    if not dv.ids or dv.vectors.size == 0:
        _put_atlas_row(conn, "default", "empty", gen, model, 0, built_at, built_at, b"", {})
        return "empty"
    dim = int(dv.vectors.shape[1])
    space = f"{model}@{dim}"
    vecs = platmap.Vectors(space=space, ids=dv.ids, matrix=dv.vectors)

    placed: platmap.Placement | None = None
    if prior_sheet is not None and prior_sheet.space == space and prior_sheet.dim == dim:
        with contextlib.suppress(ValueError):
            cand = platmap.place(prior_sheet, vecs)
            if cand.resurvey is None and len(cand.x):
                mx, my = float(np.abs(cand.x).max()), float(np.abs(cand.y).max())
                if mx >= my and (len(cand.ids) == 1 or max(mx, my) >= 0.9999):
                    placed = cand
    if placed is not None:
        sheet, surveyed_at, ids_out, x_out, y_out, cl_out = (
            placed.sheet,
            prior_surveyed_at or built_at,
            placed.ids,
            placed.x,
            placed.y,
            placed.cluster,
        )
        placed_later = sum(1 for d in placed.disposition if d == "later")
        clusters = _describe_clusters(conn, sheet, ids_out, x_out, y_out, cl_out, drawn=placed.clusters)
    else:
        sheet, surveyed_at, placed_later = platmap.survey(vecs), built_at, 0
        ids_out, x_out, y_out, cl_out = sheet.ids, sheet.x, sheet.y, sheet.cluster
        clusters = _describe_clusters(conn, sheet, ids_out, x_out, y_out, cl_out)

    nb = platmap.nearest(
        vecs, ATLAS_NN, mean=sheet.mean, exclude=kin_exclude_map(conn, vecs.ids), prior=prior_neighbours
    )
    chunk_counts = dict(zip(dv.ids, dv.chunks.tolist(), strict=True))
    meta: dict[str, Any] = {
        "placed_later": placed_later,
        "chunks_total": int(sum(chunk_counts.values())),
        "clusters": clusters,
    }
    if placed_later > 0 or list(ids_out) != list(sheet.ids):
        meta["placement"] = {
            "ids": list(ids_out),
            "x": [round(float(v), 4) for v in x_out.tolist()],
            "y": [round(float(v), 4) for v in y_out.tolist()],
            "cluster": [int(v) for v in cl_out.tolist()],
        }
    _put_atlas_row(
        conn,
        "default",
        "ready",
        gen,
        model,
        dim,
        built_at,
        surveyed_at,
        platmap.dumps(sheet),
        meta,
        platmap.dumps_neighbours(nb),
    )
    _put_atlas_row(
        conn,
        "doc_vectors",
        "internal",
        gen,
        model,
        dim,
        built_at,
        surveyed_at,
        zlib.compress(np.ascontiguousarray(vecs.matrix, dtype="<f4").tobytes(), level=3),
        {"ids": list(vecs.ids), "chunks": [int(chunk_counts[i]) for i in vecs.ids], "dim": dim},
    )
    return "ready"


def _visible_ids(conn: sqlite3.Connection, owner: str | None) -> list[str]:
    if owner is None:
        return [r[0] for r in conn.execute("SELECT id FROM sessions ORDER BY id")]
    return [
        r[0]
        for r in conn.execute(
            "SELECT s.id FROM sessions s JOIN session_owners o ON o.session_id = s.id WHERE o.owner = ? ORDER BY s.id",
            (owner,),
        )
    ]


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


def _sheet_pts(sheet: platmap.Sheet) -> tuple[list[str], list[float], list[float], list[int]]:
    return (
        list(sheet.ids),
        [round(float(v), 4) for v in sheet.x.tolist()],
        [round(float(v), 4) for v in sheet.y.tolist()],
        [int(v) for v in sheet.cluster.tolist()],
    )


def _ready_atlas(
    conn: sqlite3.Connection,
    sheet: platmap.Sheet,
    nb: platmap.Neighbours,
    pts: tuple[list[str], list[float], list[float], list[int]],
    clusters: list[dict[str, Any]],
    visible: list[str],
    info: dict[str, Any],
) -> dict[str, Any]:
    ids, xs, ys, cls = pts
    unplaced = [cid for cid in visible if cid not in set(ids)]
    return {
        "status": "ready",
        "index": {
            "built_at": info["built_at"],
            "model": info["model"],
            "dimension": info["dimension"],
            "conversations_indexed": len(ids),
            "conversations_empty": _empty_exchanges(conn, unplaced),
            "conversations_total": len(visible),
            "chunks": info["chunks"],
        },
        "layout": {
            "method": platmap.METHOD,
            "version": platmap.METHOD_VERSION,
            "k": sheet.params.neighbours,
            "epochs": sheet.params.epochs,
            "seed": sheet.params.seed,
            "survey": sheet.id,
            "surveyed_at": info["surveyed_at"],
            "placed_later": info["placed_later"],
            "neighbours_kept": round(float(sheet.neighbours_kept), 2),
        },
        "points": {"ids": ids, "x": xs, "y": ys, "cluster": cls, "nn": [int(v) for r in nb.index.tolist() for v in r]},
        "clusters": clusters,
        "unplaced": {"count": len(unplaced), "ids": unplaced},
    }


def _slice_vecs(all_v: platmap.Vectors, keep: list[int]) -> platmap.Vectors:
    return platmap.Vectors(space=all_v.space, ids=[all_v.ids[i] for i in keep], matrix=all_v.matrix[keep])


def read_atlas(conn: sqlite3.Connection, *, owner: str | None = None) -> dict[str, Any]:
    """Read the Sieve ``GET /api/v1/atlas`` payload (owner-scoped when ``owner`` is set)."""
    visible = _visible_ids(conn, owner)

    def _empty(status: str, index: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "status": status,
            "hint": ATLAS_HINT,
            "index": index,
            "layout": None,
            "points": {"ids": [], "x": [], "y": [], "cluster": [], "nn": []},
            "clusters": [],
            "unplaced": {"count": len(visible), "ids": visible},
        }

    def _zero_idx(built_at: str, model: str, dim: int) -> dict[str, Any]:
        return {
            "built_at": built_at,
            "model": model,
            "dimension": dim,
            "conversations_indexed": 0,
            "conversations_empty": _empty_exchanges(conn, visible),
            "conversations_total": len(visible),
            "chunks": 0,
        }

    row = conn.execute(
        "SELECT status, model, dimension, built_at, surveyed_at, sheet_blob, neighbours_blob, meta_json FROM "
        "atlas_cache WHERE key = 'default'"
    ).fetchone()
    if row is None or row["status"] == "no_index":
        return _empty("no_index")
    if str(row["status"]) != "ready":
        return _empty(str(row["status"]), _zero_idx(row["built_at"], row["model"], int(row["dimension"])))
    if owner is None:
        sheet, nb, meta = (
            platmap.loads(bytes(row["sheet_blob"])),
            platmap.loads_neighbours(bytes(row["neighbours_blob"])),
            json.loads(row["meta_json"]),
        )
        pl = meta.get("placement")
        pts = (list(pl["ids"]), list(pl["x"]), list(pl["y"]), list(pl["cluster"])) if pl else _sheet_pts(sheet)
        return _ready_atlas(
            conn,
            sheet,
            nb,
            pts,
            list(meta.get("clusters", [])),
            visible,
            {
                "built_at": row["built_at"],
                "surveyed_at": row["surveyed_at"],
                "model": row["model"],
                "dimension": int(row["dimension"]),
                "chunks": int(meta.get("chunks_total", 0)),
                "placed_later": int(meta.get("placed_later", 0)),
            },
        )
    if (cached := _load_doc_vectors(conn)) is None:
        return _empty("no_index")
    info, all_vecs, chunk_counts = cached
    keep = [i for i, cid in enumerate(all_vecs.ids) if cid in set(visible)]
    if not keep:
        return _empty("empty", _zero_idx(info["built_at"], info["model"], info["dimension"]))
    sub_vecs = _slice_vecs(all_vecs, keep)
    sheet = platmap.survey(sub_vecs)
    nb = platmap.nearest(sub_vecs, ATLAS_NN, mean=sheet.mean, exclude=kin_exclude_map(conn, sub_vecs.ids, owner=owner))
    return _ready_atlas(
        conn,
        sheet,
        nb,
        _sheet_pts(sheet),
        _describe_clusters(conn, sheet, sheet.ids, sheet.x, sheet.y, sheet.cluster),
        visible,
        {**info, "chunks": int(sum(chunk_counts.get(c, 0) for c in sheet.ids)), "placed_later": 0},
    )


def read_related(
    conn: sqlite3.Connection, session_id: str, *, owner: str | None = None, n: int = 12, kin: str = "include"
) -> dict[str, Any]:
    """Compute Sieve ``GET /api/v1/conversations/{id}/related`` for a resolved session."""
    if kin not in ("include", "flag", "exclude"):
        raise ValueError(f"kin must be 'include', 'flag', or 'exclude', got {kin!r}")
    if not 1 <= n <= 50:
        raise ValueError(f"n must be between 1 and 50, got {n}")
    if (cached := _load_doc_vectors(conn)) is None:
        return {
            "id": session_id,
            "status": "no_index",
            "basis": ATLAS_BASIS,
            "index": None,
            "related": [],
            "dropped": {"duplicate": 0},
        }
    info, all_vecs, _ = cached
    idx_blk = {"built_at": info["built_at"], "model": info["model"]}
    vecs: platmap.Vectors | None = all_vecs
    if owner is not None:
        vis = set(_visible_ids(conn, owner))
        keep = [i for i, cid in enumerate(all_vecs.ids) if cid in vis]
        vecs = _slice_vecs(all_vecs, keep) if keep else None
    if vecs is None or session_id not in vecs.row:
        return {
            "id": session_id,
            "status": "not_indexed",
            "basis": ATLAS_BASIS,
            "index": idx_blk,
            "related": [],
            "dropped": {"duplicate": 0},
        }
    relations = kin_of_session(conn, session_id, owner=owner)
    rel = platmap.related(
        vecs, session_id, n, exclude=tuple(relations) if kin == "exclude" else (), collapse_at=DUPLICATE_AT
    )
    return {
        "id": session_id,
        "status": "ready",
        "basis": ATLAS_BASIS,
        "index": idx_blk,
        "related": [
            {"id": oid, "score": round(float(sc), 3), "kin": None if kin == "exclude" else relations.get(oid)}
            for oid, sc in rel.neighbours
        ],
        "dropped": {"duplicate": rel.dropped},
    }
