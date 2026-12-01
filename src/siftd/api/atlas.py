"""The atlas: every indexed conversation set down on one survey sheet by meaning, its places named, its kin known.

``GET /api/v1/atlas`` reads :func:`get_atlas`; ``GET /api/v1/conversations/{id}/related``
reads :func:`related_conversations`. Both read the same per-conversation vectors,
averaged from the index's loaded matrix (the one search scores:
:func:`siftd.storage.embeddings.conversation_vectors`), which needs no embedding
backend: only a query needs one, and neither asks one. Nor do they need the
index's current schema: an index ``siftd embed`` has not yet upgraded is read as
it is (:mod:`siftd.storage.atlas_vectors`).

**Two cached layers, in memory and in** ``paths.cache_dir()``:

1. *Vectors*: each indexed conversation's mean exchange vector, keyed by the
   index's content fingerprint. When the index changes, only the conversations
   whose ``indexed_state`` changed are averaged again (the matrix itself is
   loaded once a process and kept for search; on an index with a trustworthy
   sidecar that load is a memory map).
2. *The survey*: positions, places, names and neighbours, per owner. It is
   computed cold once, from the vectors centred on their mean (the step that
   makes islands), with a kNN force layout and a spherical k-means
   (:mod:`siftd.embeddings.atlas`, fixed seeds, so the same index gives the same
   sheet). A survey of more than :data:`SYNC_LIMIT` grains is computed off the
   request, in a background thread, and the route answers ``building`` meanwhile.

**The ground does not move.** When the index grows, the standing survey is kept:
every surveyed grain stays exactly where it was, and each new grain is set down
at the mean position of its nearest surveyed grains (plus a small offset its id
decides) in the place most of them belong to, centred on the survey's own mean
so old neighbours' scores stay exact. ``placed_later`` counts them. A new survey
(a new ``survey`` id) is made only when there is none, when the index's model,
dimension or this layout's method changed, or when more than a quarter of the
grains were placed later; at scale the old sheet is served until the new one is
ready.

Owner scope: points, places, names and neighbours are computed only from the
conversations the owner may see; each owner's survey is its own.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np

_logger = logging.getLogger(__name__)

METHOD = "knn-force"
LAYOUT_VERSION = 1
NEIGHBOURS = 15  # the layout's kNN graph
EPOCHS = 200
SEED = 0
NN = 3  # non-kin neighbours sent per grain
SAMPLE_TERMS_FROM = 50  # members nearest each place's centroid whose first chunks name it
#: A cold survey of at most this many grains runs on the request (590 take about a second).
SYNC_LIMIT = 2000
#: More than this share of grains placed later, and the sheet is surveyed afresh.
RESURVEY_SHARE = 0.25
BASIS = "conversation-mean-centred"
#: A neighbour this close to the conversation, or to a nearer neighbour, is a copy of it
#: (measured: 2 pairs of 590 on a real archive, both the same session stored twice).
DUPLICATE_AT = 0.99
HINT_EMBED = "siftd embed"
HINT_REBUILD = "siftd embed --rebuild"
_FORMAT = 1  # of the cache files; a different value is ignored and recomputed


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


@dataclass
class AtlasPlace:
    """One place: a cluster of conversations, its name and where the name stands."""

    id: int
    size: int
    name: str
    terms: list[str]
    workspace: dict | None
    harness: dict | None
    centre: list[float]
    exemplars: list[str]


@dataclass
class Atlas:
    """The survey sheet as ``GET /api/v1/atlas`` sends it (columnar points)."""

    status: str
    hint: str | None = None
    index: dict | None = None
    layout: dict | None = None
    ids: list[str] = field(default_factory=list)
    x: list[float] = field(default_factory=list)
    y: list[float] = field(default_factory=list)
    cluster: list[int] = field(default_factory=list)
    nn: list[int] = field(default_factory=list)
    places: list[AtlasPlace] = field(default_factory=list)
    unplaced: list[str] = field(default_factory=list)


@dataclass
class RelatedConversation:
    """A neighbour by meaning: its id, cosine, and how it is kin (``parent``, ``child``, ``fork``, ``sibling``) or None."""

    id: str
    score: float
    kin: str | None


@dataclass
class Related:
    """A conversation's nearest neighbours by meaning, on the atlas's vectors."""

    id: str
    status: str
    basis: str = BASIS
    index: dict | None = None
    related: list[RelatedConversation] = field(default_factory=list)
    duplicates: int = 0


# ---------------------------------------------------------------------------
# Caches
# ---------------------------------------------------------------------------

_LOCK = threading.RLock()
_KEY_LOCKS: dict[str, threading.Lock] = {}
_GROUNDS: dict[tuple, _Ground] = {}
_VECTORS: dict[str, _Vectors] = {}
_VIEWS: dict[tuple, _View] = {}
_SURVEYS: dict[str, _Survey] = {}
_ANSWERS: dict[str, tuple[tuple, Atlas]] = {}
_BUILDS: dict[str, threading.Thread] = {}


def _key_lock(key: str) -> threading.Lock:
    with _LOCK:
        return _KEY_LOCKS.setdefault(key, threading.Lock())


def clear_atlas_cache() -> None:
    """Forget every in-memory layer (the files in the cache directory stay)."""
    with _LOCK:
        for store in (_GROUNDS, _VECTORS, _VIEWS, _SURVEYS, _ANSWERS):
            store.clear()


def _digest(*parts: Any) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def _cache_file(name: str) -> Path:
    from siftd.paths import cache_dir

    return cache_dir() / name


def _write_atomic(path: Path, write) -> None:
    """Write through a temporary file in the same directory, then rename: a reader never sees half a file."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        write(tmp)
        os.replace(tmp, path)
    except OSError:
        _logger.warning("could not write the atlas cache file %s", path, exc_info=True)


# ---------------------------------------------------------------------------
# Who may see what
# ---------------------------------------------------------------------------


@dataclass
class _Ground:
    fingerprint: tuple
    ids: list[str]
    digest: str
    visible: frozenset[str] | None = None


def visible_conversation_ids(db: Path, owner: str | None) -> frozenset[str]:
    """Every conversation ``owner`` may see (all with no owner), cached until the conversation table changes."""
    ground = _ground(db, owner)
    if ground.visible is None:
        ground.visible = frozenset(ground.ids)
    return ground.visible


def _ground(db: Path, owner: str | None) -> _Ground:
    """The conversations ``owner`` may see, re-read only when the conversation table changes."""
    from siftd.storage.sqlite import open_database
    from siftd.storage.survey import conversations_fingerprint, visible_conversation_ids

    conn = open_database(db, read_only=True)
    try:
        fp = conversations_fingerprint(conn)
        key = (str(db), owner)
        with _LOCK:
            hit = _GROUNDS.get(key)
        if hit is not None and hit.fingerprint == fp:
            return hit
        ids = visible_conversation_ids(conn, owner=owner)
    finally:
        conn.close()
    ground = _Ground(fp, ids, _digest(ids))
    with _LOCK:
        _GROUNDS[key] = ground
    return ground


# ---------------------------------------------------------------------------
# Layer 1: vectors
# ---------------------------------------------------------------------------


@dataclass
class _Vectors:
    key: str
    fingerprint: tuple
    ids: list[str]
    raw: np.ndarray
    chunks: np.ndarray
    states: dict[str, str] | None
    pos: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.pos = {cid: i for i, cid in enumerate(self.ids)}


@dataclass
class _IndexInfo:
    status: str  # ready | building | no_index | empty | needs_rebuild
    meta: dict[str, str] = field(default_factory=dict)
    vectors: _Vectors | None = None


def _vectors_key(embed: Path, meta: dict[str, str]) -> str:
    return _digest("vectors", str(embed.resolve()), meta.get("model"), meta.get("dimension"))[:16]


def _read_index(embed: Path, *, background: bool = False) -> _IndexInfo:
    """Open the index and bring layer 1 up to date with it.

    With ``background``, a large index with no vectors cached yet has them read
    off the request: the answer is ``building`` until they are.
    """
    if not embed.exists():
        return _IndexInfo("no_index")
    from siftd.storage.atlas_vectors import chunks_readable, has_chunks, index_fingerprint, index_meta
    from siftd.storage.embeddings import open_embeddings_db

    conn = open_embeddings_db(embed, read_only=True)
    try:
        meta = index_meta(conn)
        key = _vectors_key(embed, meta)
        with _LOCK:
            hit = _VECTORS.get(key)
        if hit is not None:
            try:
                if hit.fingerprint == index_fingerprint(conn):
                    return _IndexInfo("ready", meta, hit)  # read as it was when this fingerprint was last seen
            except sqlite3.OperationalError:
                pass  # the chunks table changed shape; the check below says how
        if not chunks_readable(conn):
            return _IndexInfo("needs_rebuild", meta)
        fp = index_fingerprint(conn)
        if not has_chunks(conn):
            return _IndexInfo("empty", meta)
        cached = hit is not None or _cache_file(f"atlas-vectors-{key}.npz").exists()
        if background and not cached and (fp[5] or 0) > SYNC_LIMIT:
            _start_vectors(embed, key, fp)
            return _IndexInfo("building", meta)
        with _key_lock(f"v:{key}"):
            with _LOCK:
                hit = _VECTORS.get(key)
            if hit is None or hit.fingerprint != fp:
                hit = _refresh_vectors(conn, key, fp, hit)
                with _LOCK:
                    _VECTORS[key] = hit
        return _IndexInfo("ready", meta, hit)
    finally:
        conn.close()


def _start_vectors(embed: Path, key: str, fp: tuple) -> None:
    """Read every conversation's vector in a background thread (layer 1 of a large index, first time)."""
    with _LOCK:
        running = _BUILDS.get(f"v:{key}")
        if running is not None and running.is_alive():
            return

        def build() -> None:
            from siftd.storage.embeddings import open_embeddings_db

            try:
                with _key_lock(f"v:{key}"):
                    conn = open_embeddings_db(embed, read_only=True)
                    try:
                        vectors = _refresh_vectors(conn, key, fp, None)
                    finally:
                        conn.close()
                    with _LOCK:
                        _VECTORS[key] = vectors
            except Exception:
                _logger.exception("atlas: reading the vectors failed")
            finally:
                with _LOCK:
                    _BUILDS.pop(f"v:{key}", None)

        thread = threading.Thread(target=build, name=f"siftd-atlas-v-{key[:6]}", daemon=True)
        _BUILDS[f"v:{key}"] = thread
        thread.start()


def _refresh_vectors(conn, key: str, fp: tuple, base: _Vectors | None) -> _Vectors:
    """Layer 1 for fingerprint ``fp``: from memory or the cache file, reading only what changed."""
    import numpy as np

    from siftd.storage.atlas_vectors import conversation_states
    from siftd.storage.embeddings import conversation_vectors

    path = _cache_file(f"atlas-vectors-{key}.npz")
    if base is None:
        base = _load_vectors_file(path, key)
    if base is not None and base.fingerprint == fp:
        return base
    states = conversation_states(conn)
    if base is not None and states is not None and base.states is not None:
        changed = sorted(cid for cid, state in states.items() if base.states.get(cid) != state)
        keep = [cid for cid in base.ids if cid in states and cid not in set(changed)]
        fresh = list(conversation_vectors(conn, changed)) if changed else []
        rows = {cid: (base.raw[base.pos[cid]], int(base.chunks[base.pos[cid]])) for cid in keep}
        rows.update({cid: (vec, n) for cid, vec, n in fresh})
    else:
        rows = {cid: (vec, n) for cid, vec, n in conversation_vectors(conn)}
    ids = sorted(rows)
    dim = len(next(iter(rows.values()))[0]) if rows else 0
    raw = np.array([rows[c][0] for c in ids], dtype=np.float32).reshape(len(ids), dim)
    chunks = np.array([rows[c][1] for c in ids], dtype=np.int64)
    vectors = _Vectors(key, fp, ids, raw, chunks, states)

    def write(tmp: Path) -> None:
        with tmp.open("wb") as fh:
            np.savez(fh, ids=np.array(ids), raw=raw, chunks=chunks,
                     meta=np.array(json.dumps({"format": _FORMAT, "fingerprint": fp, "states": states})))

    _write_atomic(path, write)
    return vectors


def _load_vectors_file(path: Path, key: str) -> _Vectors | None:
    import numpy as np

    if not path.exists():
        return None
    try:
        with np.load(path, allow_pickle=False) as data:
            meta = json.loads(str(data["meta"]))
            if meta.get("format") != _FORMAT:
                return None
            return _Vectors(key, tuple(meta["fingerprint"]), [str(i) for i in data["ids"]],
                            data["raw"].astype(np.float32), data["chunks"], meta.get("states"))
    except (OSError, ValueError, KeyError):
        _logger.warning("ignoring an unreadable atlas vectors file %s", path, exc_info=True)
        return None


# ---------------------------------------------------------------------------
# An owner's view of the vectors
# ---------------------------------------------------------------------------


@dataclass
class _View:
    ids: list[str]
    raw: np.ndarray
    centred: np.ndarray
    chunks: int
    pos: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.pos = {cid: i for i, cid in enumerate(self.ids)}


def _view(vectors: _Vectors, ground: _Ground) -> _View:
    """The vectors ``ground`` may see, centred on their own mean."""
    import numpy as np

    from siftd.embeddings.atlas import centre_rows

    key = (vectors.key, vectors.fingerprint, ground.digest)
    with _LOCK:
        hit = _VIEWS.get(key)
    if hit is not None:
        return hit
    ids = [cid for cid in ground.ids if cid in vectors.pos]
    rows = np.array([vectors.pos[c] for c in ids], dtype=np.int64)
    raw = vectors.raw[rows] if len(rows) else np.zeros((0, vectors.raw.shape[1]), dtype=np.float32)
    centred, _ = centre_rows(raw)
    view = _View(ids, raw, centred, int(vectors.chunks[rows].sum()) if len(rows) else 0)
    with _LOCK:
        if len(_VIEWS) > 8:
            _VIEWS.clear()
        _VIEWS[key] = view
    return view


# ---------------------------------------------------------------------------
# Layer 2: the survey
# ---------------------------------------------------------------------------


@dataclass
class _Survey:
    survey: str
    surveyed_at: str
    surveyed: int
    neighbours_kept: float
    mean: list[float]
    ids: list[str]
    x: list[float]
    y: list[float]
    cluster: list[int]
    later: list[bool]
    nn: list[list[int]]  # per grain, indices into ids
    nn_score: list[list[float]]
    places: list[dict]
    basis: list  # (vectors fingerprint, ground digest) the record was last brought up to
    format: int = _FORMAT

    @property
    def placed_later(self) -> int:
        return sum(self.later)


def _survey_key(vectors_key: str, owner: str | None) -> str:
    return _digest("survey", vectors_key, owner, METHOD, LAYOUT_VERSION, NEIGHBOURS, EPOCHS, SEED)[:16]


def _load_survey_file(key: str) -> _Survey | None:
    path = _cache_file(f"atlas-survey-{key}.json")
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        if data.get("format") != _FORMAT:
            return None
        return _Survey(**data)
    except (OSError, ValueError, TypeError):
        _logger.warning("ignoring an unreadable atlas survey file %s", path, exc_info=True)
        return None


def _save_survey(key: str, survey: _Survey) -> None:
    from dataclasses import asdict

    payload = json.dumps(asdict(survey), separators=(",", ":"))
    _write_atomic(_cache_file(f"atlas-survey-{key}.json"), lambda tmp: tmp.write_text(payload))


def _kin_rows(db: Path, ids: list[str], owner: str | None) -> dict[int, list[int]]:
    """Each grain's kin as row indices: parent, children, siblings, and fork partners."""
    from siftd.storage.sqlite import open_database
    from siftd.storage.survey import kin_edges

    pos = {cid: i for i, cid in enumerate(ids)}
    conn = open_database(db, read_only=True)
    try:
        edges = kin_edges(conn, ids, owner=owner)
    finally:
        conn.close()
    kin: dict[int, set[int]] = {}
    children: dict[int, list[int]] = {}
    for child, kind, parent in edges:
        c, p = pos[child], pos[parent]
        kin.setdefault(c, set()).add(p)
        kin.setdefault(p, set()).add(c)
        if kind == "subagent":
            children.setdefault(p, []).append(c)
    for brood in children.values():
        for c in brood:
            kin.setdefault(c, set()).update(b for b in brood if b != c)
    return {i: sorted(others) for i, others in kin.items()}


def _cold_survey(view: _View, db: Path, embed: Path, owner: str | None, key: str) -> _Survey:
    """Survey the sheet from nothing: layout, places, names, neighbours (deterministic)."""
    import numpy as np

    from siftd.embeddings import atlas as maths

    started = time.perf_counter()
    n = len(view.ids)
    M, mean = maths.centre_rows(view.raw)
    kin = _kin_rows(db, view.ids, owner)
    nb, sc, nn, nn_score = maths.neighbour_lists(M, NEIGHBOURS, NN, kin=kin)
    Y = maths.orient(maths.force_layout(maths.pca_2d(M), nb, sc, epochs=EPOCHS, seed=SEED))
    Y = np.round(Y, 4)
    labels = maths.kmeans(M, maths.place_count(n), seed=SEED)
    # The datum: measured on every grain up to 2,000, on 2,000 evenly spaced beyond.
    rows = maths.sample_rows(n)
    kept = round(maths.neighbours_kept(nb[rows, :10], maths.nearest_2d(Y, 10, rows)), 2)
    places = _survey_places(view, M, Y, labels, db, embed)
    survey = _Survey(
        survey=_digest("survey-id", key, view.ids, n,
                       hashlib.sha1(np.ascontiguousarray(view.raw).tobytes()).hexdigest())[:8],
        surveyed_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        surveyed=n,
        neighbours_kept=kept,
        mean=[float(v) for v in mean],
        ids=list(view.ids),
        x=[float(v) for v in Y[:, 0]],
        y=[float(v) for v in Y[:, 1]],
        cluster=[int(v) for v in labels],
        later=[False] * n,
        nn=[[int(v) for v in row] for row in nn],
        nn_score=[[round(float(v), 6) if np.isfinite(v) else -2.0 for v in row] for row in nn_score],
        places=places,
        basis=[],
    )
    _logger.info("atlas: surveyed %d grains in %.1f s", n, time.perf_counter() - started)
    return survey


def _survey_places(view: _View, M, Y, labels, db: Path, embed: Path) -> list[dict]:
    """Each place's name, terms, workspace and harness shares, where its name stands, and its exemplars."""
    import numpy as np

    from siftd.api.opening import person_opening
    from siftd.embeddings import atlas as maths
    from siftd.storage.atlas_vectors import fetch_chunk_heads
    from siftd.storage.embeddings import open_embeddings_db
    from siftd.storage.sqlite import open_database
    from siftd.storage.survey import conversation_grounds, harness_names, tool_names, workspace_paths

    ids = view.ids
    k = int(labels.max()) + 1 if len(labels) else 0
    members = {c: np.flatnonzero(labels == c) for c in range(k)}
    centroids = {}
    nearest: dict[int, list[int]] = {}
    for c, rows in members.items():
        centroid = M[rows].mean(axis=0)
        centroid /= np.linalg.norm(centroid) or 1.0
        centroids[c] = centroid
        order = rows[np.lexsort((rows, -(M[rows] @ centroid)))]
        nearest[c] = [int(r) for r in order]

    # Named from the members nearest each centroid, by their first exchange chunks
    # (the first holds the opening prompt; reading openings from the main database
    # instead costs seconds on a large archive and adds nothing).
    sample = [ids[r] for c in range(k) for r in nearest[c][:SAMPLE_TERMS_FROM]]
    conn = open_database(db, read_only=True)
    try:
        grounds = conversation_grounds(conn, ids)
        strike_all = (
            maths.tool_words(tool_names(conn))
            | {h.lower() for h in harness_names(conn)}
            | _path_prefix_words(workspace_paths(conn))
        )
    finally:
        conn.close()
    econn = open_embeddings_db(embed, read_only=True)
    try:
        heads = fetch_chunk_heads(econn, sample)
    finally:
        econn.close()

    leads: dict[int, str | None] = {}
    shares: dict[int, tuple[dict | None, dict | None]] = {}
    docs: dict[int, list[str]] = {}
    strike_own: dict[int, set[str]] = {}
    for c, rows in members.items():
        size = len(rows)
        wss = Counter(grounds.get(ids[r], (None, None))[0] for r in rows)
        hss = Counter(grounds.get(ids[r], (None, None))[1] for r in rows)
        (ws, ws_n), (hs, hs_n) = _top(wss), _top(hss)
        leaf = maths.ascii_leaf(ws)
        workspace = {"name": leaf, "path": ws, "share": round(ws_n / size, 2)} if ws else None
        harness = {"name": hs, "share": round(hs_n / size, 2)} if hs else None
        shares[c] = (workspace, harness)
        leads[c] = leaf if ws and ws_n / size >= 0.6 and maths.reads_as_name(leaf) else None
        strike_own[c] = set(maths.WORD.findall(leaf or "")) | ({leaf} if leaf else set())
        named_by = nearest[c][:SAMPLE_TERMS_FROM]
        docs[c] = [person_opening(text) for r in named_by for text in heads.get(ids[r], [])]
    terms = maths.place_terms(docs, strike=strike_own, common=frozenset(strike_all))

    stands = maths.summits(Y, labels)
    places = []
    names_taken: set[str] = set()
    for c in range(k):
        rows = members[c]
        workspace, harness = shares[c]
        name = _place_name(leads[c], terms.get(c, []), workspace, harness, names_taken)
        names_taken.add(name)
        words = terms.get(c, [])
        stand = stands[c]
        places.append({
            "id": c,
            "name": name,
            "terms": words[:2],
            "workspace": shares[c][0],
            "harness": shares[c][1],
            "centre": [float(Y[stand, 0]), float(Y[stand, 1])],
            "exemplars": [ids[r] for r in nearest[c][:3]],
        })
    return places


def _place_name(
    lead: str | None, words: list[str], workspace: dict | None, harness: dict | None, taken: set[str],
) -> str:
    """The workspace's leaf when it holds the place, then one or two of its terms; never one already taken.

    A place with neither falls back to its largest workspace's leaf, then its
    harness: words that are really in those conversations, never a number.
    """
    # Candidates in order: its terms, then its largest workspace's leaf, then its harness.
    # A word that holds, or is held in, one already chosen would say it twice.
    def same(a: str, b: str) -> bool:
        a, b = a.replace("_", "-"), b.replace("_", "-")
        return a in b or b in a

    candidates: list[str] = []
    from siftd.embeddings.atlas import reads_as_name

    for word in [*words, (workspace or {}).get("name"), (harness or {}).get("name")]:
        if word and reads_as_name(word) and not any(same(word, c) for c in [*candidates, *([lead] if lead else [])]):
            candidates.append(word)
    terms = [w for w in candidates if w in words]
    parts = [lead, *terms[:1]] if lead else terms[:2]
    spare = [w for w in candidates if w not in parts]
    if not parts:
        parts.append(spare.pop(0) if spare else "unnamed")
    while " / ".join(parts) in taken and spare:
        parts.append(spare.pop(0))
    return " / ".join(parts)


def _top(counter: Counter) -> tuple[Any, int]:
    """The most common key (ties by its text), with its count; ``(None, 0)`` when empty."""
    if not counter:
        return None, 0
    key, count = sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))[0]
    return key, count


def _path_prefix_words(paths: list[str]) -> set[str]:
    """Every directory name above a workspace's own (``home``, the user's name, ``code``...)."""
    from siftd.embeddings.atlas import WORD

    out: set[str] = set()
    for path in paths:
        for part in path.strip("/").split("/")[:-1]:
            out.update(WORD.findall(part.lower()))
    return out


def _extend(survey: _Survey, view: _View, db: Path, owner: str | None) -> _Survey:
    """Bring a standing survey up to ``view`` without moving a grain: set down the new, drop the gone."""
    import numpy as np

    from siftd.embeddings import atlas as maths

    old_pos = {cid: i for i, cid in enumerate(survey.ids)}
    keep = [cid for cid in survey.ids if cid in view.pos]
    new = [cid for cid in view.ids if cid not in old_pos]
    if len(keep) == len(survey.ids) and not new:
        return survey
    mean = np.array(survey.mean, dtype=np.float32)
    ids = sorted([*keep, *new])
    pos = {cid: i for i, cid in enumerate(ids)}
    raw = view.raw[[view.pos[c] for c in ids]]
    M, _ = maths.centre_rows(raw, mean)
    is_new = np.array([cid not in old_pos for cid in ids])

    x = np.zeros(len(ids))
    y = np.zeros(len(ids))
    labels = np.zeros(len(ids), dtype=np.int64)
    later = [False] * len(ids)
    for cid in keep:
        i, j = pos[cid], old_pos[cid]
        x[i], y[i], labels[i], later[i] = survey.x[j], survey.y[j], survey.cluster[j], survey.later[j]
    if new:
        anchors = np.array([pos[c] for c in keep if not survey.later[old_pos[c]]] or [pos[c] for c in keep])
        rows = np.array([pos[c] for c in new])
        if len(anchors):
            placed, places = maths.set_down(
                M[rows], M[anchors], np.column_stack([x[anchors], y[anchors]]), labels[anchors], new,
            )
            x[rows], y[rows] = np.round(placed[:, 0], 4), np.round(placed[:, 1], 4)
            labels[rows] = places
        for r in rows:
            later[int(r)] = True

    # Neighbours: the old lists carried over, a new grain's computed in full, and each
    # old list offered the new grains (and recomputed whole if it lost a member).
    kin = _kin_rows(db, ids, owner)
    nn = np.full((len(ids), NN), -1, dtype=np.int64)
    score = np.full((len(ids), NN), -np.inf, dtype=np.float32)
    redo = []
    for cid in keep:
        i, j = pos[cid], old_pos[cid]
        carried = [(survey.nn_score[j][t], pos[survey.ids[m]]) for t, m in enumerate(survey.nn[j])
                   if m >= 0 and survey.ids[m] in pos]
        if len(carried) < sum(1 for m in survey.nn[j] if m >= 0):
            redo.append(i)
            continue
        for t, (s, m) in enumerate(carried):
            nn[i, t], score[i, t] = m, s
    redo.extend(int(r) for r in np.flatnonzero(is_new))
    if redo:
        _nn_rows(M, np.array(sorted(redo)), np.arange(len(ids)), kin, nn, score)
    fresh = np.flatnonzero(is_new)
    if len(fresh):
        others = np.array(sorted(set(range(len(ids))) - set(redo)), dtype=np.int64)
        if len(others):
            _offer(M, others, fresh, kin, nn, score)
    return _Survey(
        survey=survey.survey, surveyed_at=survey.surveyed_at, surveyed=survey.surveyed,
        neighbours_kept=survey.neighbours_kept, mean=survey.mean, ids=ids,
        x=[float(v) for v in x], y=[float(v) for v in y], cluster=[int(v) for v in labels], later=later,
        nn=[[int(v) for v in row] for row in nn],
        nn_score=[[round(float(v), 6) if np.isfinite(v) else -2.0 for v in row] for row in score],
        places=survey.places, basis=[],
    )


def _nn_rows(M, rows, cols, kin, nn, score, block: int = 1024) -> None:
    """Fill ``nn``/``score`` for ``rows`` with their ``NN`` best non-kin neighbours among ``cols``."""
    import numpy as np

    for start in range(0, len(rows), block):
        chunk = rows[start:start + block]
        S = M[chunk] @ M[cols].T
        for r, i in enumerate(chunk):
            S[r, i] = -np.inf  # cols is every row, so a row's own column is its index
            if (others := kin.get(int(i))):
                S[r, others] = -np.inf
        take = min(NN, S.shape[1])
        part = np.argpartition(-S, take - 1, axis=1)[:, :take]
        vals = np.take_along_axis(S, part, 1)
        order = np.lexsort((part, -vals), axis=1)
        part, vals = np.take_along_axis(part, order, 1), np.take_along_axis(vals, order, 1)
        for r, i in enumerate(chunk):
            nn[i] = -1
            score[i] = -np.inf
            good = np.isfinite(vals[r])
            nn[i, : good.sum()] = cols[part[r][good]]
            score[i, : good.sum()] = vals[r][good]


def _offer(M, rows, fresh, kin, nn, score) -> None:
    """Let each of ``rows`` take any of the ``fresh`` grains that beats one of its current neighbours."""
    import numpy as np

    where = np.full(len(M), -1, dtype=np.int64)
    where[rows] = np.arange(len(rows))
    for start in range(0, len(fresh), 256):
        cols = fresh[start:start + 256]
        S = M[rows] @ M[cols].T
        for c, j in enumerate(cols):
            for i in kin.get(int(j), ()):
                if where[i] >= 0:
                    S[where[i], c] = -np.inf
        # Only a row whose best new score beats its worst kept one changes.
        worst = score[rows, -1]
        for r in np.flatnonzero(S.max(axis=1) > worst):
            i = int(rows[r])
            pool = [(float(score[i, t]), int(nn[i, t])) for t in range(nn.shape[1]) if nn[i, t] >= 0]
            pool += [(float(S[r, c]), int(j)) for c, j in enumerate(cols) if np.isfinite(S[r, c])]
            pool.sort(key=lambda b: (-b[0], b[1]))
            nn[i] = -1
            score[i] = -np.inf
            for t, (value, j) in enumerate(pool[: nn.shape[1]]):
                nn[i, t], score[i, t] = j, value


def _standing_survey(
    view: _View, ground: _Ground, vectors: _Vectors, db: Path, embed: Path, owner: str | None,
) -> _Survey | None:
    """The survey for ``view``: kept, extended, or surveyed afresh. None while a cold survey is being built."""
    key = _survey_key(vectors.key, owner)
    basis = [list(vectors.fingerprint), ground.digest]
    with _key_lock(f"s:{key}"):
        with _LOCK:
            survey = _SURVEYS.get(key)
        if survey is None:
            survey = _load_survey_file(key)
        if survey is None:
            if len(view.ids) > SYNC_LIMIT:
                _start_build(key, view, db, embed, owner, basis)
                return None
            survey = _cold_survey(view, db, embed, owner, key)
        if survey.basis != basis:
            survey = _extend(survey, view, db, owner)
            survey.basis = basis
            if survey.placed_later > RESURVEY_SHARE * len(survey.ids):
                if len(view.ids) > SYNC_LIMIT:
                    _start_build(key, view, db, embed, owner, basis)  # the extended sheet stands meanwhile
                else:
                    survey = _cold_survey(view, db, embed, owner, key)
                    survey.basis = basis
            _save_survey(key, survey)
        elif not _cache_file(f"atlas-survey-{key}.json").exists():
            _save_survey(key, survey)
        with _LOCK:
            _SURVEYS[key] = survey
        return survey


def _start_build(key: str, view: _View, db: Path, embed: Path, owner: str | None, basis: list) -> None:
    """Survey cold in a background thread; the next request after it finishes is served from it."""
    with _LOCK:
        running = _BUILDS.get(key)
        if running is not None and running.is_alive():
            return

        def build() -> None:
            try:
                survey = _cold_survey(view, db, embed, owner, key)
                survey.basis = basis
                _save_survey(key, survey)
                with _LOCK:
                    _SURVEYS[key] = survey
                    _ANSWERS.pop(key, None)
            except Exception:
                _logger.exception("atlas: the background survey failed")
            finally:
                with _LOCK:
                    _BUILDS.pop(key, None)

        thread = threading.Thread(target=build, name=f"siftd-atlas-{key[:6]}", daemon=True)
        _BUILDS[key] = thread
        thread.start()


def survey_building() -> bool:
    """True while a background survey is being computed."""
    with _LOCK:
        return any(t.is_alive() for t in _BUILDS.values())


# ---------------------------------------------------------------------------
# GET /api/v1/atlas
# ---------------------------------------------------------------------------


def _empty_count(db: Path, ground: _Ground, view: _View | None) -> int:
    """How many of the conversations ``ground`` sees, and the index does not place, have no exchange to embed.

    They are not waiting for ``siftd embed``: the chunker makes nothing of them
    (:func:`siftd.storage.queries.conversations_without_exchange`), so
    ``conversations_total - conversations_indexed - conversations_empty`` is what
    ``siftd embed`` would still place.
    """
    from siftd.storage.queries import conversations_without_exchange
    from siftd.storage.sqlite import open_database

    unplaced = [c for c in ground.ids if view is None or c not in view.pos]
    if not unplaced:
        return 0
    conn = open_database(db, read_only=True)
    try:
        return len(conversations_without_exchange(conn, unplaced))
    finally:
        conn.close()


def _index_block(info: _IndexInfo, ground: _Ground, view: _View | None, db: Path) -> dict | None:
    if info.status == "no_index":
        return None
    meta = info.meta
    dimension = meta.get("dimension")
    unknown = view is None and info.status == "building"  # not counted yet: null, not 0
    return {
        "built_at": meta.get("built_at"),
        "model": meta.get("model"),
        "dimension": int(dimension) if dimension and dimension.isdigit() else None,
        "conversations_indexed": None if unknown else (len(view.ids) if view else 0),
        "conversations_empty": None if unknown else _empty_count(db, ground, view),
        "conversations_total": len(ground.ids),
        "chunks": None if unknown else (view.chunks if view else 0),
    }


def get_atlas(
    *,
    db_path: Path | None = None,
    embed_db: Path | None = None,
    owner: str | None = None,
) -> Atlas:
    """The survey sheet of every conversation ``owner`` may see.

    Never raises for a missing or empty index: the status says what there is
    (``ready``, ``building``, ``no_index``, ``empty``, ``needs_rebuild``) and,
    when there is something to run, ``hint`` says what.
    """
    from siftd.paths import db_path as default_db_path
    from siftd.paths import embeddings_db_path

    db = db_path or default_db_path()
    if not db.exists():
        raise FileNotFoundError(f"Database not found: {db}")
    embed = embed_db or embeddings_db_path()
    ground = _ground(db, owner)
    info = _read_index(embed, background=True)
    if info.status == "building":
        return Atlas(status="building", index=_index_block(info, ground, None, db))
    if info.status != "ready" or info.vectors is None:
        hint = HINT_REBUILD if info.status == "needs_rebuild" else HINT_EMBED
        return Atlas(status=info.status, hint=hint, index=_index_block(info, ground, None, db),
                     unplaced=list(ground.ids))
    vectors = info.vectors
    view = _view(vectors, ground)
    if not view.ids:
        return Atlas(status="empty", hint=HINT_EMBED, index=_index_block(info, ground, view, db),
                     unplaced=list(ground.ids))

    from siftd.api.stats import db_witness

    key = _survey_key(vectors.key, owner)
    # Any write to the database can give an empty conversation an exchange (the count in `index`).
    basis = (vectors.fingerprint, ground.digest, db_witness(db))
    with _LOCK:
        cached = _ANSWERS.get(key)
    if cached is not None and cached[0] == basis:
        return cached[1]
    survey = _standing_survey(view, ground, vectors, db, embed, owner)
    if survey is None:
        return Atlas(status="building", index=_index_block(info, ground, view, db),
                     unplaced=[c for c in ground.ids if c not in view.pos])
    atlas = _compose(survey, info, ground, view, db)
    with _LOCK:
        if _SURVEYS.get(key) is survey:
            _ANSWERS[key] = (basis, atlas)
    return atlas


def _compose(survey: _Survey, info: _IndexInfo, ground: _Ground, view: _View, db: Path) -> Atlas:
    sizes = Counter(survey.cluster)
    placed = set(survey.ids)
    places = [
        AtlasPlace(
            id=p["id"], size=sizes.get(p["id"], 0), name=p["name"], terms=list(p["terms"]),
            workspace=p["workspace"], harness=p["harness"], centre=list(p["centre"]),
            exemplars=[e for e in p["exemplars"] if e in placed],
        )
        for p in survey.places
    ]
    layout = {
        "method": METHOD, "version": LAYOUT_VERSION, "k": NEIGHBOURS, "epochs": EPOCHS, "seed": SEED,
        "survey": survey.survey, "surveyed_at": survey.surveyed_at,
        "placed_later": survey.placed_later, "neighbours_kept": survey.neighbours_kept,
    }
    return Atlas(
        status="ready",
        index=_index_block(info, ground, view, db),
        layout=layout,
        ids=list(survey.ids),
        x=survey.x, y=survey.y, cluster=survey.cluster,
        nn=[v for row in survey.nn for v in row],
        places=places,
        unplaced=[c for c in ground.ids if c not in placed],
    )


# ---------------------------------------------------------------------------
# GET /api/v1/conversations/{id}/related
# ---------------------------------------------------------------------------


def related_conversations(
    id: str,
    *,
    db_path: Path | None = None,
    embed_db: Path | None = None,
    n: int = 12,
    kin: str = "flag",
    owner: str | None = None,
) -> Related | None:
    """``id``'s nearest conversations by meaning (cosine of the centred mean vectors), or None for no such id.

    ``kin="flag"`` names each neighbour's relation (``parent``, ``child``,
    ``fork``, ``sibling``, or None); ``kin="exclude"`` leaves kin out before
    taking ``n`` (1 to 50).
    """
    from siftd.api.conversations import resolve_entity_id
    from siftd.paths import db_path as default_db_path
    from siftd.paths import embeddings_db_path
    from siftd.storage.sqlite import open_database
    from siftd.storage.survey import kin_of

    if kin not in ("flag", "exclude"):
        raise ValueError(f"kin must be 'flag' or 'exclude', got {kin!r}")
    if not 1 <= n <= 50:
        raise ValueError(f"n must be between 1 and 50, got {n}")
    db = db_path or default_db_path()
    if not db.exists():
        raise FileNotFoundError(f"Database not found: {db}")
    conn = open_database(db, read_only=True)
    try:
        cid = resolve_entity_id(conn, "conversation", id, owner=owner)
        if not cid:
            return None
        relations = kin_of(conn, cid, owner=owner)
    finally:
        conn.close()

    info = _read_index(embed_db or embeddings_db_path())
    index = {"built_at": info.meta.get("built_at"), "model": info.meta.get("model")} if info.meta else None
    if info.status == "no_index":
        return Related(id=cid, status="no_index")
    if info.status == "needs_rebuild":
        return Related(id=cid, status="needs_rebuild", index=index)
    if info.vectors is None:
        return Related(id=cid, status="not_indexed", index=index)
    view = _view(info.vectors, _ground(db, owner))
    i = view.pos.get(cid)
    if i is None:
        return Related(id=cid, status="not_indexed", index=index)
    import numpy as np

    scores = view.centred @ view.centred[i]
    scores[i] = -np.inf
    if kin == "exclude":
        for other in relations:
            if (j := view.pos.get(other)) is not None:
                scores[j] = -np.inf
    order = np.lexsort((np.arange(len(scores)), -scores))
    kept: list[int] = []
    duplicates = 0
    for j in order:
        if len(kept) == n or not np.isfinite(scores[j]):
            break
        # A copy of the conversation, or of a nearer neighbour, is collapsed into it.
        if scores[j] >= DUPLICATE_AT or any(float(view.centred[j] @ view.centred[k]) >= DUPLICATE_AT for k in kept):
            duplicates += 1
            continue
        kept.append(int(j))
    related = [
        RelatedConversation(id=view.ids[j], score=round(float(scores[j]), 3), kin=relations.get(view.ids[j]))
        for j in kept
    ]
    return Related(id=cid, status="ready", index=index, related=related, duplicates=duplicates)
