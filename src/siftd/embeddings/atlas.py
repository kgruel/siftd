"""The atlas's maths: centred conversation vectors, neighbours, spherical k-means, the kNN force layout, place terms.

Pure NumPy, deterministic for a seed (the same vectors give the same sheet, bit
for bit), and blocked so 20,000 conversations never need an n-by-n matrix in
memory. ``siftd.api.atlas`` composes these into the survey and caches it.

Why each step (measured on a 590-conversation archive, recon-backend §2):

- Raw per-conversation mean vectors are nearly parallel (the 15th neighbour sits
  at cosine 0.93), so they are **centred** (the corpus mean taken off, then
  renormalised) before anything else; that is the step that makes islands.
- PCA alone keeps 18% of each grain's 10 nearest neighbours on the sheet. A
  **kNN force layout** (attraction along the 15-nearest-neighbour graph,
  repulsion from random samples, PCA start) keeps about 60%, so it is the layout.
- Places are a **spherical k-means** in the full space, k-means++ seeded.
"""

from __future__ import annotations

import collections
import functools
import hashlib
import math
import re
from collections.abc import Iterable, Mapping, Sequence

import numpy as np

# ---------------------------------------------------------------------------
# Vectors and neighbours
# ---------------------------------------------------------------------------


def centre_rows(raw: np.ndarray, mean: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """``raw`` minus ``mean`` (its own row mean when None), renormalised; and the mean used."""
    if mean is None:
        mean = raw.mean(axis=0) if len(raw) else np.zeros(raw.shape[1], dtype=np.float32)
    centred = raw - mean
    norms = np.linalg.norm(centred, axis=1, keepdims=True)
    centred = centred / np.maximum(norms, 1e-12)
    return centred.astype(np.float32), mean.astype(np.float32)


def neighbour_lists(
    M: np.ndarray,
    k: int,
    m: int,
    *,
    kin: Mapping[int, Sequence[int]] | None = None,
    block: int = 1024,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """One blocked pass over ``M @ M.T``: every row's ``k`` nearest (kin included) and ``m`` nearest not kin.

    Returns ``(nb_k, sc_k, nb_m, sc_m)``, each row sorted by falling cosine, self
    never included; a shortfall is padded with -1 and a score of -inf.
    """
    n = len(M)
    nb_k = np.full((n, k), -1, dtype=np.int64)
    sc_k = np.full((n, k), -np.inf, dtype=np.float32)
    nb_m = np.full((n, m), -1, dtype=np.int64)
    sc_m = np.full((n, m), -np.inf, dtype=np.float32)
    if n < 2:
        return nb_k, sc_k, nb_m, sc_m
    for start in range(0, n, block):
        S = M[start:start + block] @ M.T
        rows = np.arange(S.shape[0])
        S[rows, rows + start] = -np.inf
        _top_into(S, k, nb_k, sc_k, start)
        if kin:
            for r in rows:
                if (others := kin.get(int(r) + start)):
                    S[r, list(others)] = -np.inf
        _top_into(S, m, nb_m, sc_m, start)
    return nb_k, sc_k, nb_m, sc_m


def _top_into(S: np.ndarray, k: int, nb: np.ndarray, sc: np.ndarray, start: int) -> None:
    """Write each row's ``k`` best columns of ``S`` (falling) into ``nb``/``sc`` from row ``start``."""
    width = S.shape[1]
    take = min(k, width)
    part = np.argpartition(-S, take - 1, axis=1)[:, :take] if take < width else np.tile(np.arange(width), (len(S), 1))
    scores = np.take_along_axis(S, part, 1)
    # Ties broken by column so the order is the same on every run.
    order = np.lexsort((part, -scores), axis=1)
    part = np.take_along_axis(part, order, 1)
    scores = np.take_along_axis(scores, order, 1)
    finite = np.isfinite(scores)
    nb[start:start + len(S), :take] = np.where(finite, part, -1)
    sc[start:start + len(S), :take] = np.where(finite, scores, -np.inf)


def nearest_2d(Y: np.ndarray, k: int, rows: np.ndarray | None = None, *, block: int = 2048) -> np.ndarray:
    """The ``k`` nearest points on the sheet (Euclidean) of each of ``rows`` (all by default); -1 pads."""
    n = len(Y)
    rows = np.arange(n) if rows is None else np.asarray(rows, dtype=np.int64)
    out = np.full((len(rows), k), -1, dtype=np.int64)
    if n < 2:
        return out
    take = min(k, n - 1)
    sq = (Y * Y).sum(1)
    for start in range(0, len(rows), block):
        chunk = rows[start:start + block]
        D = sq[chunk, None] + sq[None, :] - 2.0 * (Y[chunk] @ Y.T)
        D[np.arange(len(chunk)), chunk] = np.inf
        part = np.argpartition(D, take - 1, axis=1)[:, :take]
        order = np.lexsort((part, np.take_along_axis(D, part, 1)), axis=1)
        out[start:start + len(chunk), :take] = np.take_along_axis(part, order, 1)
    return out


def sample_rows(n: int, size: int = 2000) -> np.ndarray:
    """Every row when there are at most ``size``, else ``size`` evenly spaced: the same rows every run."""
    return np.arange(n) if n <= size else np.linspace(0, n - 1, size).astype(np.int64)


def neighbours_kept(full: np.ndarray, sheet: np.ndarray) -> float:
    """The share of each row's neighbours in ``full`` that are also among its neighbours in ``sheet``."""
    kept = total = 0
    for a, b in zip(full, sheet, strict=True):
        want = {int(x) for x in a if x >= 0}
        if not want:
            continue
        kept += len(want & {int(x) for x in b if x >= 0})
        total += len(want)
    return kept / total if total else 0.0


# ---------------------------------------------------------------------------
# Places and the layout
# ---------------------------------------------------------------------------


def place_count(n: int) -> int:
    """How many places a sheet of ``n`` grains has: ``clamp(round(sqrt(n / 4)), 4, 40)``, never more than ``n``."""
    return max(1, min(n, max(4, min(40, round(math.sqrt(n / 4))))))


def kmeans(
    M: np.ndarray, k: int, *, seed: int = 0, iters: int = 50, restarts: int = 4, sample: int = 4000,
) -> np.ndarray:
    """Spherical k-means: the best of ``restarts`` k-means++ starts (seeds ``seed`` up), by total cosine to the centres.

    On more than ``sample`` rows the starts are compared on an evenly spaced
    sample of that many and the winner is refined on every row. Labels are
    renumbered by size, largest place 0, ties by first member, so the same
    vectors in the same order always give the same places.
    """
    n = len(M)
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    k = max(1, min(k, n))
    trial = M if n <= sample else M[np.linspace(0, n - 1, sample).astype(np.int64)]
    best_c, best_fit = None, -np.inf
    for attempt in range(restarts):
        C = _kmeans_pp(trial, k, seed=seed + attempt)
        _, C, fit = _lloyd(trial, C, iters)
        if fit > best_fit + 1e-9:
            best_c, best_fit = C, fit
    assert best_c is not None
    labels, _, _ = _lloyd(M, best_c, iters) if trial is not M else _lloyd(M, best_c, 0)
    sizes = np.bincount(labels, minlength=k)
    first = np.array([int(np.argmax(labels == c)) if sizes[c] else n for c in range(k)])
    rank = sorted((c for c in range(k) if sizes[c]), key=lambda c: (-sizes[c], first[c]))
    remap = np.full(k, -1, dtype=np.int64)
    for new_id, c in enumerate(rank):
        remap[c] = new_id
    return remap[labels]


def _kmeans_pp(M: np.ndarray, k: int, *, seed: int) -> np.ndarray:
    """k-means++ centres for ``M`` (cosine distance), from a fixed seed."""
    n = len(M)
    k = min(k, n)
    rng = np.random.default_rng(seed)
    centres = [M[int(rng.integers(n))]]
    dist = 1.0 - M @ centres[0]
    for _ in range(1, k):
        p = np.maximum(dist, 0.0).astype(np.float64) ** 2
        total = float(p.sum())
        pick = int(rng.choice(n, p=p / total)) if total > 0 else int(rng.integers(n))
        centres.append(M[pick])
        dist = np.minimum(dist, 1.0 - M @ centres[-1])
    return np.array(centres, dtype=np.float32)


def _lloyd(M: np.ndarray, C: np.ndarray, iters: int) -> tuple[np.ndarray, np.ndarray, float]:
    """Lloyd iterations from centres ``C``: ``(labels, centres, total cosine to the centres)``."""
    n, k = len(M), len(C)
    labels = np.argmax(M @ C.T, axis=1)
    for _ in range(iters):
        onehot = np.zeros((k, n), dtype=np.float32)
        onehot[labels, np.arange(n)] = 1.0
        sums = onehot @ M
        norms = np.linalg.norm(sums, axis=1, keepdims=True)
        C = np.where(norms > 0, sums / np.maximum(norms, 1e-12), C).astype(np.float32)
        new = np.argmax(M @ C.T, axis=1)
        if np.array_equal(new, labels):
            break
        labels = new
    return labels, C, float((M * C[labels]).sum())


def pca_2d(M: np.ndarray, *, iters: int = 100) -> np.ndarray:
    """The first two principal components of ``M`` (its rows centred), with fixed signs.

    By subspace iteration on the covariance from a fixed start: matrix products
    only, deterministic, and milliseconds where a full decomposition is not.
    """
    X = (M - M.mean(axis=0)).astype(np.float64)
    if len(X) < 2:
        return np.zeros((len(X), 2))
    C = X.T @ X
    Q = np.random.default_rng(0).normal(size=(C.shape[0], 2))
    for _ in range(iters):
        Q = _orthonormal(C @ Q)
    return _fix_signs(X @ Q)


def _orthonormal(A: np.ndarray) -> np.ndarray:
    """Gram-Schmidt on the columns of ``A`` (a near-zero column becomes zero)."""
    out = np.zeros_like(A)
    for j in range(A.shape[1]):
        v = A[:, j] - out[:, :j] @ (out[:, :j].T @ A[:, j])
        norm = np.linalg.norm(v)
        out[:, j] = v / norm if norm > 1e-12 else 0.0
    return out


def force_layout(
    Y0: np.ndarray, nb: np.ndarray, sc: np.ndarray, *, epochs: int = 200, negatives: int = 5, seed: int = 0,
) -> np.ndarray:
    """A kNN force layout: pull along the neighbour graph, push from random samples (UMAP-like, pure NumPy)."""
    n = len(Y0)
    if n < 3:
        return np.asarray(Y0, dtype=np.float64)
    rng = np.random.default_rng(seed)
    Y = (Y0 / (np.abs(Y0).max(axis=0) + 1e-9) * 10).astype(np.float64)
    valid = nb >= 0
    head = np.repeat(np.arange(n), nb.shape[1])[valid.ravel()]
    tail = nb.ravel()[valid.ravel()]
    w = np.clip(sc.ravel()[valid.ravel()], 0, None).astype(np.float64)
    w = w / w.max() if len(w) and w.max() > 0 else np.ones_like(w)
    per = max(1, nb.shape[1])
    neg_head = np.repeat(head, negatives)
    for epoch in range(epochs):
        lr = 1.0 - epoch / epochs
        d = Y[head] - Y[tail]
        d2 = (d * d).sum(1, keepdims=True)
        attract = np.clip(-2.0 / (1 + d2) * d * w[:, None], -4, 4) * lr
        neg_tail = rng.integers(0, n, size=len(neg_head))
        dn = Y[neg_head] - Y[neg_tail]
        dn2 = (dn * dn).sum(1, keepdims=True)
        repel = np.clip(2.0 / ((0.001 + dn2) * (1 + dn2)) * dn, -4, 4) * lr
        for j in range(2):
            Y[:, j] += (
                np.bincount(head, attract[:, j], n)
                - np.bincount(tail, attract[:, j], n)
                + np.bincount(neg_head, repel[:, j], n)
            ) / per
    return Y


def _fix_signs(Y: np.ndarray) -> np.ndarray:
    """Flip each axis so its third moment is non-negative: one orientation, the same every run."""
    for j in range(Y.shape[1]):
        if float(np.sum(Y[:, j] ** 3)) < 0:
            Y[:, j] = -Y[:, j]
    return Y


def orient(Y: np.ndarray) -> np.ndarray:
    """Rotate the layout so its long axis is ``x``, then scale by ONE factor so max(|x|, |y|) is 1."""
    Y = np.asarray(Y, dtype=np.float64)
    if len(Y) == 0:
        return Y.reshape(0, 2)
    Y = Y - Y.mean(axis=0)
    if len(Y) >= 2:
        cov = Y.T @ Y
        # The long axis of a 2-by-2 covariance, in closed form.
        angle = 0.5 * math.atan2(2 * cov[0, 1], cov[0, 0] - cov[1, 1])
        c, s = math.cos(angle), math.sin(angle)
        Y = _fix_signs(Y @ np.array([[c, -s], [s, c]]))
    extent = float(np.abs(Y).max())
    return Y / extent if extent > 0 else Y


def summits(Y: np.ndarray, labels: np.ndarray, *, grid: int = 48) -> dict[int, int]:
    """Each place's summit: the member nearest the middle of the grid cell where the place is densest on the sheet.

    The sheet is cut into ``grid`` by ``grid`` cells; ties go to the lower cell,
    then the member nearest that cell's members' mean, then the lower row. One
    pass, so it costs the same at 20,000 grains as at 20.
    """
    cells = np.clip(((Y + 1.0) / 2.0 * grid).astype(np.int64), 0, grid - 1)
    cell = cells[:, 0] * grid + cells[:, 1]
    out: dict[int, int] = {}
    for c in np.unique(labels):
        members = np.flatnonzero(labels == c)
        counts = np.bincount(cell[members], minlength=grid * grid)
        dense = int(np.argmax(counts))
        there = members[cell[members] == dense]
        middle = Y[there].mean(axis=0)
        dist = np.linalg.norm(Y[there] - middle, axis=1)
        out[int(c)] = int(there[np.lexsort((there, dist))[0]])
    return out


def set_down(
    new: np.ndarray, M: np.ndarray, Y: np.ndarray, labels: np.ndarray, ids: Sequence[str], *, k: int = 5,
) -> tuple[np.ndarray, np.ndarray]:
    """Positions and places for grains surveyed later: the mean position of each one's ``k``
    nearest surveyed grains, nudged by a small offset its id decides, in the place most of them hold."""
    if len(new) == 0:
        return np.zeros((0, 2)), np.zeros(0, dtype=np.int64)
    take = min(k, len(M))
    S = new @ M.T
    near = np.argpartition(-S, take - 1, axis=1)[:, :take] if take < len(M) else np.tile(np.arange(len(M)), (len(new), 1))
    order = np.lexsort((near, -np.take_along_axis(S, near, 1)), axis=1)
    near = np.take_along_axis(near, order, 1)
    pos = Y[near].mean(axis=1)
    places = np.empty(len(new), dtype=np.int64)
    for r, row in enumerate(near):
        votes = collections.Counter(int(labels[j]) for j in row)
        top = max(votes.values())
        # Ties go to the place of the nearest neighbour among the tied.
        places[r] = next(int(labels[j]) for j in row if votes[int(labels[j])] == top)
    for r, cid in enumerate(ids):
        digest = hashlib.sha1(cid.encode()).digest()
        angle = int.from_bytes(digest[:4], "big") / 2**32 * 2 * math.pi
        radius = 0.004 + 0.006 * digest[4] / 255
        pos[r] += (radius * math.cos(angle), radius * math.sin(angle))
    return np.clip(pos, -1.0, 1.0), places


# ---------------------------------------------------------------------------
# Place terms (c-TF-IDF, no model call)
# ---------------------------------------------------------------------------

WORD = re.compile(r"[a-z][a-z0-9]+(?:[-_][a-z0-9]+)*")

STOPWORDS = frozenset("""
a an the and or but if then else of to in on at by for with from into onto over under about as is are was
were be been being this that these those it its i me my we our you your he she they them their what which who
whom whose when where why how not no yes do does did done doing have has had having can could should would will
shall may might must just also only very so than too more most less least some any all each every both either
neither other another such own same here there now let lets please ok okay thanks thank sure get got make made
use used using run ran see look want need like going go one two three file files line lines code user assistant
tool tools result results output input error errors true false none null return don doesn didn isn aren wasn
weren won wouldn couldn shouldn new way thing things well out down via per etc vs also still yet really much
many few lot next last first then again back up off just even ever never always into after before while
because since until though although whether within without across along around against between through during
http https www com org json py md txt ts js html css yaml yml toml tmp users home src lib bin usr var etc dev
item items work works working done think know file_path path paths line content text value values type types
""".split())

# Words the harnesses wrap their transcripts in, and their own tool vocabulary: they
# say which tool recorded a conversation, not what it was about.
HARNESS_VOCABULARY = frozenset("""
command-name command-message command-args command-stdout local-command-stdout local-command-caveat
system-reminder user-prompt-submit-hook u2501 u2500 u2502 task subagent agent update_goal send_message
codex_internal_context function_call function_calls tool_use tool_result antml invoke parameter
""".split())


def tokens(text: str, strike: frozenset[str] | set[str] = frozenset()) -> list[str]:
    """The words of ``text`` a place could be named by: lowercase ASCII, not stopwords, not struck."""
    return [w for w in WORD.findall(text.lower()) if _nameable(w) and w not in strike]


@functools.lru_cache(maxsize=65536)
def _nameable(word: str) -> bool:
    if len(word) < 3 or len(word) > 24 or word in STOPWORDS or word in HARNESS_VOCABULARY:
        return False
    return sum(ch.isdigit() for ch in word) <= 2  # not a hash, an id or a version


def tool_words(tool_names: Iterable[str]) -> set[str]:
    """Every spelling of a tool's name a transcript can hold: the name and each ``__``-separated part."""
    out: set[str] = set()
    for name in tool_names:
        low = name.lower()
        out.add(low)
        out.update(part for part in low.split("__") if part)
        out.update(part for part in re.split(r"[.]", low) if "_" in part)
    return out


def place_terms(
    docs: Mapping[int, Sequence[str]],
    *,
    strike: Mapping[int, frozenset[str] | set[str]] | None = None,
    common: frozenset[str] | set[str] = frozenset(),
    per: int = 3,
) -> dict[int, list[str]]:
    """Each place's most distinctive words by c-TF-IDF, best first.

    A word counts once per document. Its score in a place is the share of the
    place's documents that hold it times ``log(K / places holding it)``; it must
    be in at least a tenth of the place's documents (and two), so a term is the
    place's and not one conversation's. ``common`` is struck everywhere and
    ``strike[c]`` in place ``c`` only.
    """
    places = sorted(docs)
    held: dict[int, collections.Counter[str]] = {}
    for c in places:
        counter: collections.Counter[str] = collections.Counter()
        for doc in docs[c]:
            counter.update(set(tokens(doc, common)))
        held[c] = counter
    spread: collections.Counter[str] = collections.Counter()
    for counter in held.values():
        spread.update(counter.keys())
    K = max(1, len(places))
    out: dict[int, list[str]] = {}
    for c in places:
        n_docs = max(1, len(docs[c]))
        floor = max(2, math.ceil(0.1 * n_docs))
        own = (strike or {}).get(c, frozenset())
        # A word every place holds says nothing about this one (unless there is only one).
        scored = [
            ((f / n_docs) * math.log(K / spread[w]), w)
            for w, f in held[c].items()
            if f >= floor and w not in own and (spread[w] < K or K == 1)
        ]
        scored.sort(key=lambda sw: (-sw[0], sw[1]))
        out[c] = [w for _, w in scored[:per]]
    return out


def reads_as_name(word: str | None) -> bool:
    """False for a word that is mostly an id (an agent worktree's ``agent-ae4c166f39f9c6792``): over four digits."""
    return bool(word) and sum(ch.isdigit() for ch in word or "") <= 4


def ascii_leaf(path: str | None) -> str | None:
    """A workspace path's last component, ASCII only, lowercase; None when nothing is left."""
    if not path:
        return None
    leaf = path.rstrip("/").rsplit("/", 1)[-1]
    leaf = "".join(ch for ch in leaf.lower() if ch.isascii() and (ch.isalnum() or ch in "-_."))
    return leaf or None
