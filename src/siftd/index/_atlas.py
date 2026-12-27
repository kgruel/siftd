"""Atlas survey & semantic neighbours backed by ``platmap`` + ``ftsvec``.

The index's writer draws the survey (:func:`build_atlas_cache`) and a request reads it. ``atlas_cache`` holds:

- ``default``: the survey of every conversation with a vector, as an atlas answer shows it.
- ``stop:<pull>``: the same survey at another stop of the dial (:data:`DIAL`), stamped with the ``default`` it is of.
- ``doc_vectors``: the vectors themselves, for ``related``.
- ``due``: only while the survey is owed a new one, and why.

A survey compares every pair of its vectors (over a minute at 20,000), so no request ever makes one, and neither does
an update while it holds the index: it sets what is new down on the standing survey, says that a new one is due, and
makes it once it has let go (:func:`make_due_survey`).
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import sqlite3
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import platmap
from ftsvec import Index as SearchIndex
from ftsvec import VectorStore, doc_vectors
from harnesslog.tree import CONTAINMENT_KINDS

from siftd.index._db import IndexBusyError, IndexUnavailableError, Kept, index_to_change, ro_connection
from siftd.index._rules import dump_json, person_opening
from siftd.index.schema import survey_turn

#: The row of ``index_meta`` that says by which projects the atlas was drawn (:func:`projects_digest`).
ATLAS_PROJECTS = "atlas_projects"
ATLAS_BASIS = "conversation-mean-centred"
ATLAS_HINT = (
    "set embed.backend to fastembed, ollama or a provider (`siftd config keys` says more), then run `siftd rebuild`"
)
ATLAS_NN = 3
DUPLICATE_AT = 0.99
_KIN_RANK = {"parent": 0, "child": 1, "fork": 2, "sibling": 3}

# The pulls a survey is made at beside platmap's own, which is the one the atlas opens on: how hard a conversation is
# drawn to those nearest it, against being kept apart from all the others. Low is one even land, high is tight knots.
DIAL = (0.4, 1.0, 8.0)

_SURVEY = "default"
_STOPS = tuple(f"stop:{pull:g}" for pull in DIAL)
_VECTORS = "doc_vectors"
_DUE = "due"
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


def _of_each(conn: sqlite3.Connection, statement: str, ids: Sequence[str]) -> Iterator[Any]:
    """The rows of ``statement`` for ``ids``, a few at a time: read from the disk they take half a minute at 20,000
    conversations, and a tag is committed only between two statements (:func:`make_due_survey`)."""
    for some in itertools.batched(ids, 50):
        yield from conn.execute(statement, (json.dumps(some),)).fetchall()


def _describe_clusters(
    conn: sqlite3.Connection,
    sheet: platmap.Sheet,
    ids: Sequence[str],
    x: np.ndarray,
    y: np.ndarray,
    labels: np.ndarray,
    drawn: Sequence[platmap.DrawnCluster],
) -> list[dict[str, Any]]:
    """Name and describe the clusters of a survey. A word common in the archive's tools and folders names no place."""
    pos = {cid: i for i, cid in enumerate(ids)}
    grounds = {
        r["id"]: ((r["project"], r["workspace_path"]), r["harness"])
        for r in _of_each(
            conn,
            "SELECT id, project, workspace_path, harness FROM sessions WHERE id IN (SELECT value FROM json_each(?))",
            ids,
        )
    }
    common = (
        _words(r[0] for r in conn.execute("SELECT DISTINCT tool_name FROM session_tools") if r[0])
        | {str(r[0]).lower() for r in conn.execute("SELECT DISTINCT harness FROM sessions") if r[0]}
        | _words((r[0] for r in conn.execute("SELECT path FROM workspaces") if r[0]), drop_leaf=True)
    )
    docs: dict[str, list[str]] = {}
    for doc_id, text in _of_each(
        conn,
        "SELECT d.doc, substr(c.text, 1, 1200) FROM searchidx_docs d JOIN searchidx_chunks c ON c.doc = d.ord "
        "WHERE d.doc IN (SELECT value FROM json_each(?)) ORDER BY d.doc, c.ord",
        sorted({cid for c in sheet.clusters for cid in c.central}),
    ):
        if len(b := docs.setdefault(doc_id, [])) < 3 and (cl := person_opening(text)):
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
        ws_info[c.id] = {"name": leaf or ws, "path": path, "share": max(0.01, round(ws_n / size, 2))} if ws else None
        hs_info[c.id] = {"name": hs, "share": max(0.01, round(hs_n / size, 2))} if hs else None
        leads[c.id] = leaf if ws and (ws_n / size) >= 0.6 and platmap.reads_as_name(leaf or "") else None
        spares[c.id], strike[c.id] = [leaf, hs], set(platmap.WORD.findall(leaf or "")) | ({leaf} if leaf else set())

    c_terms = platmap.terms(sheet, docs, common=common, strike=strike, per=3)
    c_names = platmap.names(c_terms, lead=leads, spare=spares)
    out: list[dict[str, Any]] = []
    for c in drawn:
        if c.centre is None:  # nobody of it is left
            continue
        ci = pos[c.centre]
        out.append(
            {
                "id": int(c.id),
                "size": c.size,
                "name": c_names.get(c.id) or "unnamed",
                "terms": list(c_terms.get(c.id, []))[:2],
                "workspace": ws_info.get(c.id),  # None where not one of them is in a project.
                "harness": hs_info.get(c.id) or {"name": "unknown", "share": 1.0},
                "centre": [round(float(x[ci]), 4), round(float(y[ci]), 4)],
                "exemplars": list(c.exemplars),
            }
        )
    return out


def _digest(blob: bytes) -> str:
    return f"sha256:{hashlib.sha256(blob).hexdigest()}"


@dataclass(frozen=True)
class _Source:
    """What an atlas is drawn of: every conversation's vector, as the index had them."""

    vectors: platmap.Vectors
    chunks: int
    generation: int
    model: str
    built_at: str


@dataclass(frozen=True)
class _Row:
    key: str
    status: str
    surveyed_at: str
    meta: Mapping[str, Any]
    sheet: bytes = b""
    neighbours: bytes | None = None


def projects_digest(conn: sqlite3.Connection) -> str:
    """Which project each conversation is in, as one name: an atlas whose places are called by others is drawn anew."""
    digest = hashlib.sha256()
    for sid, project in conn.execute("SELECT id, project FROM sessions ORDER BY id"):
        digest.update(f"{sid} {project or ''}\n".encode())
    return digest.hexdigest()


def _store_rows(
    conn: sqlite3.Connection, rows: Iterable[_Row], *, generation: int, model: str, dimension: int, built_at: str
) -> None:
    """The atlas as ``rows`` and nothing else, drawn by the projects there are. They are made before the first is
    written: together they outgrow SQLite's page cache, and from the first page it spills until the commit an in-place
    update shuts every reader out.
    """
    conn.execute("DELETE FROM atlas_cache")
    named = ATLAS_PROJECTS, projects_digest(conn)
    conn.execute("INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)", named)
    conn.executemany(
        "INSERT INTO atlas_cache (key, status, index_generation, model, dimension, built_at, surveyed_at, "
        "sheet_digest, sheet_blob, neighbours_digest, neighbours_blob, meta_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                row.key,
                row.status,
                generation,
                model,
                dimension,
                built_at,
                row.surveyed_at,
                _digest(row.sheet) if row.sheet else "",
                row.sheet,
                _digest(row.neighbours) if row.neighbours else None,
                row.neighbours,
                dump_json(row.meta),
            )
            for row in rows
        ],
    )


@dataclass(frozen=True)
class PriorAtlas:
    """A survey as the next build starts from it. ``stops`` are its others on the dial, a sheet for each of
    :data:`DIAL`; or none at all, where they are not stored or are not of ``sheet``."""

    sheet: platmap.Sheet
    stops: tuple[platmap.Sheet, ...]
    neighbours: platmap.Neighbours | None
    surveyed_at: str


def _stored_stops(conn: sqlite3.Connection, of: str, what: str) -> list[Any]:
    """``what`` of each stop's row, in the order of :data:`DIAL`: all of them, and of the survey whose sheet has the
    digest ``of``, or none. A dial never mixes two surveys."""
    rows = {
        str(r["key"]): r[1]
        for r in conn.execute(
            f"SELECT key, {what} FROM atlas_cache WHERE key IN (SELECT value FROM json_each(?)) "
            "AND json_extract(meta_json, '$.of') = ?",
            (json.dumps(_STOPS), of),
        )
    }
    return [rows[key] for key in _STOPS] if len(rows) == len(_STOPS) else []


def load_prior_atlas(conn: sqlite3.Connection) -> PriorAtlas | None:
    """The stored survey. None when there is none, or none that can be read: a new one is due then."""
    row = conn.execute(
        "SELECT surveyed_at, sheet_digest, sheet_blob, neighbours_blob FROM atlas_cache "
        "WHERE key = ? AND status = 'ready'",
        (_SURVEY,),
    ).fetchone()
    if row is None:
        return None
    with contextlib.suppress(TypeError, ValueError):
        sheet = platmap.loads(bytes(row["sheet_blob"]))
        nb: platmap.Neighbours | None = None
        with contextlib.suppress(TypeError, ValueError):
            nb = platmap.loads_neighbours(bytes(row["neighbours_blob"])) if row["neighbours_blob"] else None
        stops: tuple[platmap.Sheet, ...] = ()
        with contextlib.suppress(TypeError, ValueError):
            stops = tuple(platmap.loads(bytes(b)) for b in _stored_stops(conn, row["sheet_digest"], "sheet_blob"))
        return PriorAtlas(sheet, stops, nb, str(row["surveyed_at"]))
    return None


def _survey(
    vecs: platmap.Vectors,
    kin: Mapping[str, Iterable[str]],
    *,
    surveyed_at: str,
) -> PriorAtlas:
    """Survey ``vecs`` at every stop of the dial. It costs the square of what it is given."""
    params = platmap.Params()
    sheet, *stops = platmap.surveys(vecs, params, (params.pull, *DIAL))
    nb = platmap.nearest(vecs, ATLAS_NN, mean=sheet.mean, exclude=kin)
    return PriorAtlas(sheet, tuple(stops), nb, surveyed_at)


def _set_down(prior: PriorAtlas | None, vecs: platmap.Vectors) -> platmap.Placement | None:
    """``vecs`` on the prior sheet, or None where it holds none of them, or was made of vectors of another kind."""
    if prior is None or prior.sheet.space != vecs.space or prior.sheet.dim != vecs.matrix.shape[1]:
        return None
    placed = platmap.place(prior.sheet, vecs)
    return placed if "surveyed" in placed.disposition else None


def _coordinates(values: np.ndarray) -> list[float]:
    return [round(float(v), 4) for v in values]


def _survey_meta(
    conn: sqlite3.Connection, prior: PriorAtlas, placed: platmap.Placement, nb: platmap.Neighbours, *, chunks: int
) -> dict[str, Any]:
    """The part of an atlas answer a survey decides: what ``meta_json`` stores, so that a request reads it whole
    instead of checking and unpacking the sheet and its neighbours."""
    sheet = placed.sheet
    return {
        "chunks_total": chunks,
        "dial": {"at": sheet.params.pull, "stops": [_stop_said(stop) for stop in prior.stops]} if prior.stops else None,
        "clusters": _describe_clusters(
            conn, sheet, placed.ids, placed.x, placed.y, placed.cluster, drawn=placed.clusters
        ),
        "layout": {
            "method": platmap.METHOD,
            "version": platmap.METHOD_VERSION,
            "k": sheet.params.neighbours,
            "epochs": sheet.params.epochs,
            "seed": sheet.params.seed,
            "survey": sheet.id,
            "surveyed_at": prior.surveyed_at,
            "placed_later": placed.disposition.count("later"),
            "neighbours_kept": round(float(sheet.neighbours_kept), 2),
        },
        "points": {
            "ids": list(placed.ids),
            "x": _coordinates(placed.x),
            "y": _coordinates(placed.y),
            "cluster": [int(v) for v in placed.cluster],
            "nn": [int(v) for r in nb.index.tolist() for v in r],
        },
    }


def _stop_said(stop: platmap.Sheet) -> dict[str, Any]:
    return {"pull": stop.params.pull, "neighbours_kept": round(float(stop.neighbours_kept), 2)}


def _stop_meta(stop: platmap.Sheet, vecs: platmap.Vectors, *, of: str) -> dict[str, Any]:
    """Another stop of the dial, for the same conversations and places in the same order as the survey it is ``of``."""
    placed = platmap.place(stop, vecs)
    x, y = _coordinates(placed.x), _coordinates(placed.y)
    stands = [vecs.row[c.centre] for c in placed.clusters if c.centre is not None]
    return {"of": of, "stop": {**_stop_said(stop), "x": x, "y": y, "centres": [[x[i], y[i]] for i in stands]}}


def _draw(conn: sqlite3.Connection, source: _Source, prior: PriorAtlas | None, *, survey: bool) -> list[_Row]:
    """The atlas of ``source`` on the ``prior`` survey, which costs seconds.

    When that no longer fits what there is, a new one is made here if ``survey``. Otherwise the prior one is drawn all
    the same, or nothing yet where there is none, and a new one is marked as due for :func:`make_due_survey`.
    """
    vecs, built_at = source.vectors, source.built_at
    kin = kin_exclude_map(conn, vecs.ids)
    placed = _set_down(prior, vecs)
    if survey and (placed is None or placed.resurvey is not None):
        prior = _survey(vecs, kin, surveyed_at=built_at)
        placed = _set_down(prior, vecs)
    if prior is None or placed is None:
        rows, due = [_Row(_SURVEY, "building", built_at, {})], "no survey of these conversations"
    else:
        nb = platmap.nearest(vecs, ATLAS_NN, mean=prior.sheet.mean, exclude=kin, prior=prior.neighbours)
        meta = _survey_meta(conn, prior, placed, nb, chunks=source.chunks)
        sheet, due = platmap.dumps(prior.sheet), placed.resurvey
        rows = [_Row(_SURVEY, "ready", prior.surveyed_at, meta, sheet, platmap.dumps_neighbours(nb))]
        for key, stop in zip(_STOPS, prior.stops, strict=False):
            shown = _stop_meta(stop, vecs, of=_digest(sheet))
            rows.append(_Row(key, "internal", prior.surveyed_at, shown, platmap.dumps(stop)))
    matrix = np.ascontiguousarray(vecs.matrix, dtype="<f4").tobytes()
    rows.append(_Row(_VECTORS, "internal", built_at, {"ids": list(vecs.ids), "chunks": source.chunks}, matrix))
    if due is not None:
        rows.append(_Row(_DUE, "internal", built_at, {"why": due, "updates": (_due_for(conn) or 0) + 1}))
    return rows


def build_atlas_cache(
    conn: sqlite3.Connection,
    search_idx: SearchIndex,
    store: VectorStore,
    *,
    built_at: str,
    prior: PriorAtlas | None,
    survey: bool,
) -> str:
    """Compute and store ``atlas_cache`` from ``ftsvec.doc_vectors`` + ``platmap`` (:func:`_draw`). Its status."""
    dv = doc_vectors(search_idx, store, kinds=("exchange",))
    model, generation, dimension = store.identity, search_idx.generation, dv.vectors.shape[1] if dv.ids else 0
    if dv.ids:
        vecs = platmap.Vectors(space=f"{model}@{dimension}", ids=dv.ids, matrix=dv.vectors)
        rows = _draw(conn, _Source(vecs, int(dv.chunks.sum()), generation, model, built_at), prior, survey=survey)
    else:
        rows = [_Row(_SURVEY, "empty", built_at, {})]
    _store_rows(conn, rows, generation=generation, model=model, dimension=dimension, built_at=built_at)
    return rows[0].status


def drawn_of_all(conn: sqlite3.Connection, space: str) -> bool:
    """Whether each conversation with vectors in ``space`` had them when the atlas was drawn."""
    drawn = conn.execute(
        "SELECT json_array_length(meta_json, '$.ids') FROM atlas_cache WHERE key = ?", (_VECTORS,)
    ).fetchone()
    (there,) = conn.execute("SELECT COUNT(*) FROM searchidx_vrows WHERE space = ?", (space,)).fetchone()
    return there == (0 if drawn is None else drawn[0])


def _due_for(conn: sqlite3.Connection) -> int | None:
    """How many updates have found a new survey due and not yet made; None when none is due."""
    row = conn.execute("SELECT meta_json FROM atlas_cache WHERE key = ?", (_DUE,)).fetchone()
    return None if row is None else int(json.loads(row[0])["updates"])


def make_due_survey(index_path: Path) -> str | None:
    """Make the survey an update found due, if there is one, and return the atlas's status after it.

    Nobody waits for it: the index is held only to store the survey, drawn for what the index has by then. Where updates
    keep coming in while it is drawn, the last drawing holds the index too, as an update's own does. One process makes
    it. Where the index is busy when it is to be stored, it stays due, and is made after the next update.
    """
    with contextlib.suppress(IndexBusyError, IndexUnavailableError):
        with ro_connection(index_path) as conn:
            if _due_for(conn) is None:
                return None
        with survey_turn(index_path) as mine:
            if not mine:
                return None
            with ro_connection(index_path) as conn:
                if _due_for(conn) is None:  # made since we looked
                    return None
                source = _read_source(conn)
                kin = kin_exclude_map(conn, source.vectors.ids)
            fresh = _survey(source.vectors, kin, surveyed_at=source.built_at)
            for held in (False, False, True):
                if not held:
                    with ro_connection(index_path) as conn:
                        if (due := _due_for(conn)) is None:  # rebuilt meanwhile, with a survey of its own
                            return None
                        source, named = _read_source(conn), projects_digest(conn)
                        # Each statement by itself from here: a reader who stays keeps a tag from being committed. What
                        # an update changes between two of them, it also counts.
                        conn.rollback()
                        rows = _draw(conn, source, fresh, survey=False)
                with index_to_change(index_path, may_lack=True) as conn:
                    if conn is None or (found := _due_for(conn)) is None:
                        return None
                    if held:
                        source = _read_source(conn)
                        rows = _draw(conn, source, fresh, survey=False)
                    elif found != due or projects_digest(conn) != named:
                        continue
                    _store_rows(
                        conn,
                        rows,
                        generation=source.generation,
                        model=source.model,
                        dimension=source.vectors.matrix.shape[1],
                        built_at=source.built_at,
                    )
                    return rows[0].status
    return None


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


def _read_source(conn: sqlite3.Connection) -> _Source:
    """What the stored atlas was drawn of."""
    row = conn.execute(
        "SELECT index_generation, model, dimension, built_at, sheet_blob, meta_json FROM atlas_cache WHERE key = ?",
        (_VECTORS,),
    ).fetchone()
    meta, dim, model = json.loads(row["meta_json"]), int(row["dimension"]), str(row["model"])
    matrix = np.frombuffer(bytes(row["sheet_blob"]), dtype="<f4").reshape((len(meta["ids"]), dim))
    vecs = platmap.Vectors(space=f"{model}@{dim}", ids=meta["ids"], matrix=matrix)
    # A row from before there was a dial does not say how many chunks, and nothing is drawn of it: no survey is due.
    return _Source(vecs, int(meta.get("chunks", 0)), int(row["index_generation"]), model, str(row["built_at"]))


def _stored_vectors(conn: sqlite3.Connection, head: sqlite3.Row) -> platmap.Vectors:
    """Every conversation's vector, decoded once and kept while the stored ones stand (a tag does not change them)."""
    # The neighbours name every id and its vector's hash, where ``doc_vectors``'s own digest leaves out the ids.
    return _DECODED.ask(_VECTORS, head["neighbours_digest"], lambda: _read_source(conn).vectors)


def read_atlas(conn: sqlite3.Connection, *, dial: bool = False) -> dict[str, Any]:
    """Read the Sieve ``GET /api/v1/atlas`` payload; ``dial``: with where everything is at the survey's other stops,
    which it only names otherwise."""
    everything = [r[0] for r in conn.execute("SELECT id FROM sessions ORDER BY id")]
    row = conn.execute(
        "SELECT status, model, dimension, built_at, sheet_digest, meta_json FROM atlas_cache WHERE key = ?", (_SURVEY,)
    ).fetchone()
    status = "no_index" if row is None else str(row["status"])
    if status != "ready":
        # While the first survey is being made nothing is left out of it yet, and there is nothing to run.
        building = status == "building"
        unplaced = [] if building else everything
        return {
            "status": status,
            "hint": "" if building else ATLAS_HINT,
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
            "unplaced": {"count": len(unplaced), "ids": unplaced},
            "dial": None,
        }
    drawn = json.loads(row["meta_json"])
    stops = drawn.get("dial")  # a survey that siftd made before there was a dial says nothing of one
    if dial and stops is not None:
        whole = _stored_stops(conn, row["sheet_digest"], "meta_json")
        stops = {"at": stops["at"], "stops": [json.loads(raw)["stop"] for raw in whole]} if whole else None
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
        "dial": stops,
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
