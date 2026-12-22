"""Atlas survey & semantic neighbours backed by ``platmap`` + ``ftsvec``.

The index's writer draws every survey (:func:`build_atlas_cache`) and a request reads one. ``atlas_cache`` holds:

- ``default``: the survey of every conversation with a vector.
- ``owner:<owner>``: for an owner who may see only some conversations, the survey of those. Its sheet, neighbours and
  place names are made from what that owner may see and nothing else, so it is, field for field, the atlas of an index
  that holds only their conversations. An owner who sees everything reads ``default``.
- ``doc_vectors``: the vectors themselves, for ``related``.

A survey compares every pair of its vectors (about a minute at 21,000), so no request makes one while a row holds it.
Only an index written before owners had rows of their own leaves an owner without one: the first ask then surveys what
they see, and :data:`_DRAWINGS` keeps it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import zlib
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

import numpy as np
import platmap
from ftsvec import Index as SearchIndex
from ftsvec import VectorStore, doc_vectors
from harnesslog.tree import CONTAINMENT_KINDS

from siftd.index._db import Kept, owner_sql
from siftd.index._rules import dump_json, person_opening

ATLAS_BASIS = "conversation-mean-centred"
ATLAS_HINT = "siftd config embed.backend --value fastembed && siftd rebuild"
ATLAS_NN = 3
DUPLICATE_AT = 0.99
_KIN_RANK = {"parent": 0, "child": 1, "fork": 2, "sibling": 3}

_EVERYONE = "default"  # the row of the survey of every conversation
_VECTORS = "doc_vectors"
# The answer's fields, in the order they are sent.
_LAYOUT = ("method", "version", "k", "epochs", "seed", "survey", "surveyed_at", "placed_later", "neighbours_kept")
_POINTS = ("ids", "x", "y", "cluster", "nn")


def _row_key(owner: str | None) -> str:
    return _EVERYONE if owner is None else f"owner:{owner}"


class _Drawing(NamedTuple):
    """What an atlas answer shows of one survey: a row's own columns, and its ``meta_json``."""

    model: str
    dimension: int
    built_at: str
    meta: dict[str, Any]


# Each reader's vectors, decoded and centred: about 3 KB a conversation, so 62 MB for a reader of 20,000.
_READER_VECTORS: Kept[platmap.Vectors] = Kept(3)
# Surveys an older index did not store as an answer reads them: about 0.2 KB a conversation.
_DRAWINGS: Kept[dict[str, Any]] = Kept(4)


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


def kin_of_session(conn: sqlite3.Connection, session_id: str, *, vis: Collection[str] | None = None) -> dict[str, str]:
    """Map ``session_id``'s kin among ``vis`` (None: every session) to relation (parent/child/fork/sibling)."""
    out: dict[str, str] = {}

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
    *,
    owner: str | None,
    drawn: Sequence[platmap.DrawnCluster] | None = None,
) -> list[dict[str, Any]]:
    """Name and describe the clusters of a survey ``owner`` reads, from the conversations ``owner`` may see alone: a
    word common in someone else's workspaces or tools must not decide what a place is called here."""
    pos = {cid: i for i, cid in enumerate(ids)}
    grounds = {
        r["id"]: ((r["name"], r["workspace_path"]), r["harness"])
        for r in conn.execute(
            "SELECT s.id, w.name, s.workspace_path, s.harness FROM sessions s LEFT JOIN workspaces w ON "
            "w.id = s.workspace_id WHERE s.id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(ids)),),
        )
    }
    own_t, own_p = owner_sql("session_id", owner)
    own_s, _ = owner_sql("s.id", owner)
    where_t, where_s = (f" WHERE {own_t}" if own_t else ""), (f" WHERE {own_s}" if own_s else "")
    where_w = f" WHERE id IN (SELECT s.workspace_id FROM sessions s{where_s})" if own_s else ""
    common = (
        _words(r[0] for r in conn.execute(f"SELECT DISTINCT tool_name FROM session_tools{where_t}", own_p) if r[0])
        | {str(r[0]).lower() for r in conn.execute(f"SELECT DISTINCT harness FROM sessions s{where_s}", own_p) if r[0]}
        | _words((r[0] for r in conn.execute(f"SELECT path FROM workspaces{where_w}", own_p) if r[0]), drop_leaf=True)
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
    """A stored survey, as the next build starts from it."""

    sheet: platmap.Sheet
    neighbours: platmap.Neighbours | None
    surveyed_at: str


def load_prior_atlas(conn: sqlite3.Connection) -> dict[str, PriorAtlas]:
    """Every stored survey by its row's key. One that cannot be read is left out, and is surveyed afresh."""
    prior: dict[str, PriorAtlas] = {}
    for row in conn.execute(
        "SELECT key, surveyed_at, sheet_blob, neighbours_blob FROM atlas_cache WHERE status = 'ready'"
    ):
        with contextlib.suppress(TypeError, ValueError):
            sheet = platmap.loads(bytes(row["sheet_blob"]))
            nb: platmap.Neighbours | None = None
            with contextlib.suppress(TypeError, ValueError):
                nb = platmap.loads_neighbours(bytes(row["neighbours_blob"])) if row["neighbours_blob"] else None
            prior[str(row["key"])] = PriorAtlas(sheet, nb, str(row["surveyed_at"]))
    return prior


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
    chunks: Mapping[str, int],
    *,
    owner: str | None,
    built_at: str,
    prior: PriorAtlas | None = None,
) -> tuple[platmap.Sheet, platmap.Neighbours, str, dict[str, Any]]:
    """Survey ``vecs``, the vectors ``owner`` may see, or set them down on the prior sheet while it still fits them.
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
        _describe_clusters(conn, sheet, ids, x, y, labels, owner=owner, drawn=drawn),
        chunks=sum(chunks[cid] for cid in vecs.ids),
        surveyed_at=surveyed_at,
        placed_later=placed_later,
    )
    return sheet, nb, surveyed_at, meta


def _only(vecs: platmap.Vectors, seen: Collection[str]) -> platmap.Vectors:
    keep = [i for i, cid in enumerate(vecs.ids) if cid in seen]
    return platmap.Vectors(space=vecs.space, ids=[vecs.ids[i] for i in keep], matrix=vecs.matrix[keep])


def _built_at(conn: sqlite3.Connection, owner: str | None) -> str:
    """The last instant in the conversations ``owner`` may see: ``index_meta.built_at``, in ``owner``'s index."""
    own, params = owner_sql("s.id", owner)
    row = conn.execute(
        "SELECT MAX(COALESCE(NULLIF(s.ended_at, ''), s.started_at)) FROM sessions s" + (f" WHERE {own}" if own else ""),
        params,
    ).fetchone()
    return str(row[0] or "1970-01-01T00:00:00Z")


def build_atlas_cache(
    conn: sqlite3.Connection,
    search_idx: SearchIndex,
    store: VectorStore,
    *,
    built_at: str,
    prior: Mapping[str, PriorAtlas],
) -> str:
    """Compute and store ``atlas_cache`` from ``ftsvec.doc_vectors`` + ``platmap``: one survey of everything, and one
    for each owner who sees only a part. A survey costs the square of what it holds, so owners who share nothing add at
    most one more between them; setting a few new conversations down on a sheet that stands takes seconds."""
    dv = doc_vectors(search_idx, store, kinds=("exchange",))
    model, gen = store.identity, search_idx.generation
    if not dv.ids or dv.vectors.size == 0:
        conn.execute("DELETE FROM atlas_cache")
        _put_atlas_row(conn, _EVERYONE, "empty", gen, model, 0, built_at, built_at, b"", {})
        return "empty"
    dim = int(dv.vectors.shape[1])
    vecs = platmap.Vectors(space=f"{model}@{dim}", ids=dv.ids, matrix=dv.vectors)
    chunks = dict(zip(dv.ids, dv.chunks.tolist(), strict=True))

    def drawn(owner: str | None, vecs: platmap.Vectors, built_at: str, start: PriorAtlas | None) -> tuple[Any, ...]:
        sheet, nb, surveyed_at, meta = _survey(conn, vecs, chunks, owner=owner, built_at=built_at, prior=start)
        return built_at, surveyed_at, platmap.dumps(sheet), meta, platmap.dumps_neighbours(nb)

    surveys = {_EVERYONE: drawn(None, vecs, built_at, prior.get(_EVERYONE))}
    everyone = set(_visible_ids(conn, None))
    for (owner,) in conn.execute("SELECT DISTINCT owner FROM session_owners ORDER BY owner").fetchall():
        seen = set(_visible_ids(conn, owner))
        hidden, key = everyone - seen, _row_key(owner)
        if not hidden and key not in prior:
            continue  # the survey of everything is theirs
        # Someone else's first conversation takes an owner off the survey of everything. Theirs then starts from that
        # sheet, which no hidden conversation shaped, and goes on after the other has left: their map does not move.
        start = next(
            (p for k in (key, _EVERYONE) if (p := prior.get(k)) is not None and hidden.isdisjoint(p.sheet.ids)), None
        )
        if (own := _only(vecs, seen)).ids:
            surveys[key] = drawn(owner, own, _built_at(conn, owner), start)

    # Written last and together: these rows outgrow SQLite's page cache, and from the first page it spills until the
    # commit an in-place update shuts every reader out.
    conn.execute("DELETE FROM atlas_cache")
    for key, row in surveys.items():
        _put_atlas_row(conn, key, "ready", gen, model, dim, *row)
    matrix = np.ascontiguousarray(vecs.matrix, dtype="<f4").tobytes()
    listed = {"ids": list(vecs.ids), "chunks": [int(chunks[i]) for i in vecs.ids]}
    _put_atlas_row(conn, _VECTORS, "internal", gen, model, dim, built_at, built_at, matrix, listed)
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


def _sees_everything(conn: sqlite3.Connection, visible: Sequence[str]) -> bool:
    return len(visible) == conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]


def _stored_vectors(conn: sqlite3.Connection) -> tuple[list[str], list[int], np.ndarray]:
    """Every conversation's id, chunk count and vector, as ``doc_vectors`` stores them."""
    row = conn.execute("SELECT dimension, sheet_blob, meta_json FROM atlas_cache WHERE key = ?", (_VECTORS,)).fetchone()
    meta, blob, dim = json.loads(row["meta_json"]), bytes(row["sheet_blob"]), int(row["dimension"])
    ids = meta["ids"]
    if len(blob) != len(ids) * dim * 4:  # an older index deflated them, which saves 8% and costs most of the read
        blob = zlib.decompress(blob)
    return ids, meta["chunks"], np.frombuffer(blob, dtype="<f4").reshape((len(ids), dim))


def _vectors_head(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """The stored vectors' model and dimension, and a digest of them and of whose they are: everyone's neighbours name
    every id and its vector's hash, where ``doc_vectors``'s own digest leaves out the ids. None without vectors."""
    return conn.execute(
        "SELECT v.model, v.dimension, d.neighbours_digest AS digest FROM atlas_cache v JOIN atlas_cache d ON d.key = ? "
        "WHERE v.key = ?",
        (_EVERYONE, _VECTORS),
    ).fetchone()


def _reader_vectors(conn: sqlite3.Connection, owner: str | None, visible: Sequence[str]) -> platmap.Vectors | None:
    """The vectors ``owner`` may see, decoded once for each reader and kept while neither the stored vectors nor what
    the reader may see changes (a tag changes neither). That first ask reads everyone's, whatever the reader may see.
    None when the index holds no vectors."""
    row = _vectors_head(conn)
    if row is None:
        return None
    whole = owner is None or _sees_everything(conn, visible)

    def make() -> platmap.Vectors:
        ids, _, matrix = _stored_vectors(conn)
        if not whole:
            seen = set(visible)
            keep = [i for i, cid in enumerate(ids) if cid in seen]
            ids, matrix = [ids[i] for i in keep], matrix[keep]
        return platmap.Vectors(space=f"{row['model']}@{row['dimension']}", ids=ids, matrix=matrix)

    version = (row["digest"], None if whole else tuple(visible))
    return _READER_VECTORS.ask(_row_key(None if whole else owner), version, make)


def _survey_key(conn: sqlite3.Connection, owner: str | None, visible: Sequence[str]) -> str | None:
    """The row that holds the survey ``owner`` reads: their own, or everyone's when they see everything. None when the
    index was written before owners had surveys of their own, or has none for this one."""
    key = _row_key(owner)
    if owner is None or conn.execute("SELECT 1 FROM atlas_cache WHERE key = ?", (key,)).fetchone() is not None:
        return key
    return _EVERYONE if _sees_everything(conn, visible) else None


def _stored_drawing(conn: sqlite3.Connection, key: str) -> _Drawing | None:
    row = conn.execute(
        "SELECT model, dimension, built_at, surveyed_at, sheet_digest, neighbours_digest, meta_json FROM atlas_cache "
        "WHERE key = ? AND status = 'ready'",
        (key,),
    ).fetchone()
    if row is None:
        return None
    meta = json.loads(row["meta_json"])

    def unpack() -> dict[str, Any]:
        blobs = conn.execute("SELECT sheet_blob, neighbours_blob FROM atlas_cache WHERE key = ?", (key,)).fetchone()
        sheet, nb = platmap.loads(bytes(blobs[0])), platmap.loads_neighbours(bytes(blobs[1]))
        later = meta.get("placement")
        return _drawn_meta(
            sheet,
            nb,
            (later["ids"], later["x"], later["y"], later["cluster"])
            if later
            else (sheet.ids, sheet.x.tolist(), sheet.y.tolist(), sheet.cluster.tolist()),
            meta["clusters"],
            chunks=meta["chunks_total"],
            surveyed_at=row["surveyed_at"],
            placed_later=meta["placed_later"],
        )

    if "points" not in meta:  # written before the answer was stored beside the survey
        made_from = (row["sheet_digest"], row["neighbours_digest"], row["surveyed_at"], row["meta_json"])
        meta = _DRAWINGS.ask(key, made_from, unpack)
    return _Drawing(row["model"], int(row["dimension"]), row["built_at"], meta)


def _drawing_for(conn: sqlite3.Connection, owner: str | None, visible: Sequence[str]) -> _Drawing | None:
    """The survey ``owner`` reads. None when nothing they may see has a vector."""
    key = _survey_key(conn, owner, visible)
    drawing = _stored_drawing(conn, key) if key is not None else None
    if owner is None or (drawing is not None and set(visible).issuperset(drawing.meta["points"]["ids"])):
        return drawing
    # Nothing stored is theirs to read: the first ask surveys what they see, and it is kept.
    head, vecs = _vectors_head(conn), _reader_vectors(conn, owner, visible)
    if head is None or vecs is None or not vecs.ids:
        return None
    built_at = _built_at(conn, owner)

    def draw() -> dict[str, Any]:
        ids, chunks, _ = _stored_vectors(conn)
        return _survey(conn, vecs, dict(zip(ids, chunks, strict=True)), owner=owner, built_at=built_at)[3]

    # The vectors, and what the index was built from (its tags aside): the names come from the sessions' own words,
    # tools and folders.
    built_from = conn.execute(
        "SELECT value FROM index_meta WHERE key IN ('build_stamp', 'inc_state') ORDER BY key"
    ).fetchall()
    made_from = (head["digest"], *(r[0] for r in built_from), tuple(visible))
    meta = _DRAWINGS.ask(_row_key(owner), made_from, draw)
    return _Drawing(head["model"], int(head["dimension"]), built_at, meta)


def read_atlas(conn: sqlite3.Connection, *, owner: str | None = None) -> dict[str, Any]:
    """Read the Sieve ``GET /api/v1/atlas`` payload (owner-scoped when ``owner`` is set)."""
    visible = _visible_ids(conn, owner)
    row = conn.execute(
        "SELECT status, model, dimension, built_at FROM atlas_cache WHERE key = ?", (_EVERYONE,)
    ).fetchone()
    status = "no_index" if row is None else str(row["status"])
    drawing = _drawing_for(conn, owner, visible) if status == "ready" else None
    if drawing is None:
        return {
            "status": "empty" if status == "ready" else status,
            "hint": ATLAS_HINT,
            "index": None
            if status == "no_index"
            else {
                "built_at": row["built_at"] if owner is None else _built_at(conn, owner),
                "model": row["model"],
                "dimension": int(row["dimension"]),
                "conversations_indexed": 0,
                "conversations_empty": _empty_exchanges(conn, visible),
                "conversations_total": len(visible),
                "chunks": 0,
            },
            "layout": None,
            "points": {"ids": [], "x": [], "y": [], "cluster": [], "nn": []},
            "clusters": [],
            "unplaced": {"count": len(visible), "ids": visible},
        }
    points, layout = drawing.meta["points"], drawing.meta["layout"]
    placed = set(points["ids"])
    unplaced = [cid for cid in visible if cid not in placed]
    return {
        "status": "ready",
        "index": {
            "built_at": drawing.built_at,
            "model": drawing.model,
            "dimension": drawing.dimension,
            "conversations_indexed": len(placed),
            "conversations_empty": _empty_exchanges(conn, unplaced),
            "conversations_total": len(visible),
            "chunks": drawing.meta["chunks_total"],
        },
        "layout": {name: layout[name] for name in _LAYOUT},
        "points": {name: points[name] for name in _POINTS},
        "clusters": drawing.meta["clusters"],
        "unplaced": {"count": len(unplaced), "ids": unplaced},
    }


def read_related(
    conn: sqlite3.Connection, session_id: str, *, owner: str | None = None, n: int = 12, kin: str = "include"
) -> dict[str, Any]:
    """Compute Sieve ``GET /api/v1/conversations/{id}/related`` for a resolved session."""
    if kin not in ("include", "flag", "exclude"):
        raise ValueError(f"kin must be 'include', 'flag', or 'exclude', got {kin!r}")
    if not 1 <= n <= 50:
        raise ValueError(f"n must be between 1 and 50, got {n}")
    visible = _visible_ids(conn, owner) if owner is not None else []
    vecs = _reader_vectors(conn, owner, visible)
    if vecs is None:
        return {
            "id": session_id,
            "status": "no_index",
            "basis": ATLAS_BASIS,
            "index": None,
            "related": [],
            "dropped": {"duplicate": 0},
        }
    key = _survey_key(conn, owner, visible)
    head = conn.execute("SELECT built_at, model FROM atlas_cache WHERE key = ?", (key or _VECTORS,)).fetchone()
    idx_blk = {"built_at": head["built_at"] if key is not None else _built_at(conn, owner), "model": head["model"]}
    if session_id not in vecs.row:
        return {
            "id": session_id,
            "status": "not_indexed",
            "basis": ATLAS_BASIS,
            "index": idx_blk,
            "related": [],
            "dropped": {"duplicate": 0},
        }
    relations = kin_of_session(conn, session_id, vis=set(visible) if owner is not None else None)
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
