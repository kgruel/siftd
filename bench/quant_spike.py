#!/usr/bin/env python
"""S4 quantization spike: what would fp16 / int8 / 4-bit buy, and what would they cost?

S3 landed a lossless float32 memory-mapped sidecar, so the baseline this spike
compares against is *shipping code* (``vector.load`` 363-452 ms / 111-187 MB,
``vector.scan`` 30-39 ms at 200k x 1536). Quantization trades exact scores for
bytes, so the decision needs two kinds of number from *this* machine and real
embeddings, not from a paper:

1. **Accuracy and ranking fidelity** on anchor ``a`` — 12,708 real
   ``bge-small-en-v1.5`` 384-dim vectors, cosine. 200 deterministic query
   vectors sampled from the corpus (self-match excluded), exact fp32 cosine as
   ground truth, measured for ``K=10`` (the narrow engine's answer) *and*
   ``K=300`` (the RRF candidate pool: a pool that loses 1% of the true 300 is a
   different answer than a top-10 that does).
2. **Throughput and residency** on anchor ``b-power`` — 200,000 x 1536, 1.2 GB
   float32. A 4x smaller matrix only wins if the decode does not cost what the
   memory bandwidth saved, and OpenBLAS has no native int8/fp16 GEMM to help; so
   every dtype is measured both native and block-cast.

Nothing here imports into ``src/siftd/`` and nothing ships: this is the
measurement a go/defer decision is made from. The campaign gate rule still
stands — a score change needs ``bench/stage1/sweep.py``, whose offline artifacts
are not in this worktree.

Usage (from the perf worktree; writes only under ``bench/runs/quant-spike/``)::

    .venv/bin/python bench/quant_spike.py --only prepare      # ~1.1 GB of variants
    .venv/bin/python bench/quant_spike.py --only accuracy --json bench/runs/quant-spike/acc.json
    .venv/bin/python bench/quant_spike.py --only throughput --reps 3 --json bench/runs/quant-spike/thr.json
    .venv/bin/python bench/quant_spike.py --only throughput --cold

Determinism: fixed seeds, variants are pure functions of the loaded matrix, and
each throughput variant runs in a fresh child process so its ``ru_maxrss`` is its
own peak rather than the maximum of everything that ran before it. ``RssAnon`` is
reported separately because a memory-mapped file inflates RSS with clean,
reclaimable pages that are not the process's memory.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import sqlite3
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

BENCH_DIR = Path(__file__).resolve().parent
SPIKE_DIR = BENCH_DIR / "runs" / "quant-spike"
ANCHOR_A = BENCH_DIR / "runs" / "anchors" / "a" / "siftd" / "embeddings.db"
POWER_DB = BENCH_DIR / "runs" / "anchors" / "b-power" / "siftd" / "embeddings.db"
POWER_F32 = BENCH_DIR / "runs" / "anchors" / "b-power" / "siftd" / "embeddings.vectors.f32"

SEED = 20260729
N_QUERIES = 200
K_NARROW = 10
K_RRF = 300

#: Rerank pool per answer size. 64 is enough to repair a top-10 that int8's
#: rounding disturbed; the RRF pool gets 2x oversampling before it is cut to 300.
RR_POOL = {K_NARROW: (64, 256), K_RRF: (600,)}

_BLOCK = 1024  # rows per decode/pack block: the matrix stays the only large object
_CAST_BLOCKS = (512, 2048, 8192)  # dequantize block sweep


def now() -> float:
    return time.perf_counter()


def peak_rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def rss_anon_mb() -> float:
    """Anonymous resident memory: excludes clean pages of a mapped file."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("RssAnon:"):
                return int(line.split()[1]) / 1024
    except OSError:
        pass
    return float("nan")


def mb(nbytes: float) -> float:
    return nbytes / 1e6


def drop_page_cache(path: Path) -> None:
    """Evict a file from the page cache without root (POSIX_FADV_DONTNEED)."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


# --------------------------------------------------------------------------- data


def connect(emb_db: Path) -> sqlite3.Connection:
    from siftd.storage.sqlite import connect_read_only

    conn = connect_read_only(emb_db)
    conn.row_factory = sqlite3.Row  # the sidecar manifest helpers read by key
    return conn


def stream_matrix(emb_db: Path) -> tuple[np.ndarray, list[str]]:
    """Normalized rows in cache order (``chunks ORDER BY rowid``), like the loader."""
    conn = connect(emb_db)
    try:
        first = conn.execute("SELECT LENGTH(embedding) FROM chunks LIMIT 1").fetchone()
        if first is None:
            raise SystemExit(f"{emb_db} has no chunks")
        dim = int(first[0] / 4)
        n = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        matrix = np.empty((n, dim), dtype=np.float32)
        ids: list[str] = []
        filled = 0
        cur = conn.execute("SELECT id, embedding FROM chunks ORDER BY rowid")
        while True:
            rows = cur.fetchmany(_BLOCK)
            if not rows:
                break
            view = matrix[filled:filled + len(rows)]
            view[:] = np.frombuffer(b"".join(row[1] for row in rows), dtype=np.float32).reshape(
                len(rows), dim)
            norms = np.linalg.norm(view, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            view /= norms
            ids.extend(row[0] for row in rows)
            filled += len(rows)
        return matrix[:filled], ids
    finally:
        conn.close()


def load_power_matrix() -> tuple[np.ndarray, int]:
    """The S3 baseline exactly as search sees it: a validated memmap, no copy."""
    from siftd.storage.vector_sidecar import load_sidecar

    conn = connect(POWER_DB)
    try:
        mapped = load_sidecar(conn, str(POWER_DB))
        if mapped is None:
            raise SystemExit("no usable fp32 sidecar for b-power; run ./dev perf first")
        matrix, rows = mapped.matrix, mapped.n
        return matrix, rows
    finally:
        conn.close()


# ------------------------------------------------------------------ quantization


def to_int8(matrix: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per-row symmetric scalar quantization: 4x smaller, 8-bit, no codebook.

    ``dequantized = codes * scales``; ``norms`` are the L2 norms *of the
    dequantized rows*, because cosine is not the raw dot once rounding has bent
    each row (the scaled dot alone biases toward rows with a small max-|x|).
    """
    scales = np.abs(matrix).max(axis=1) / 127.0
    scales[scales == 0] = 1.0
    codes = np.rint(matrix / scales[:, None]).clip(-127, 127).astype(np.int8)
    dequant = codes.astype(np.float32) * scales[:, None]
    norms = np.linalg.norm(dequant, axis=1)
    norms[norms == 0] = 1.0
    return codes, scales.astype(np.float32), norms.astype(np.float32)


# 4-bit probe: one Randomized Hadamard Transform round conditions any input toward
# N(0, 1) — orthonormal, so the row norm is preserved and no per-row metadata is
# needed — then a fixed 16-level Lloyd-Max codebook for the standard normal. The
# codebook depends on nothing in the corpus. Pure NumPy by design: the unpack cost
# is what decides viability, not the accuracy.
_Q4_LEVELS = 16
_Q4_BLOCK = 128  # Hadamard block; D must be a multiple of it
_Q4_CODEBOOK = SPIKE_DIR / "q4.codebook.json"


def to_int8_global(matrix: np.ndarray) -> tuple[np.ndarray, float, np.ndarray]:
    """One scale for the whole corpus: lets a scan skip the per-row multiply."""
    scale = float(np.abs(matrix).max()) / 127.0 or 1.0
    codes = np.rint(matrix / scale).clip(-127, 127).astype(np.int8)
    norms = np.linalg.norm(codes.astype(np.float32) * scale, axis=1)
    norms[norms == 0] = 1.0
    return codes, scale, norms.astype(np.float32)


def q4_levels(levels: int = _Q4_LEVELS, seed: int = SEED, iters: int = 60) -> np.ndarray:
    """Lloyd-Max codebook for N(0, 1): fixed table, no corpus pass."""
    cached = _Q4_CODEBOOK if levels == _Q4_LEVELS else None
    if cached is not None and cached.exists():
        return np.asarray(json.loads(cached.read_text()), dtype=np.float32)
    x = np.random.default_rng(seed).standard_normal(1_000_000)
    centroids = np.quantile(x, (np.arange(levels) + 0.5) / levels)
    for _ in range(iters):
        edges = (centroids[1:] + centroids[:-1]) / 2
        assign = np.searchsorted(edges, x)
        counts = np.bincount(assign, minlength=levels)
        sums = np.bincount(assign, weights=x, minlength=levels)
        updated = np.where(counts > 0, sums / np.maximum(counts, 1), centroids)
        if np.allclose(updated, centroids, atol=1e-9):
            break
        centroids = updated
    table = centroids.astype(np.float32)
    if cached is not None:
        SPIKE_DIR.mkdir(parents=True, exist_ok=True)
        cached.write_text(json.dumps(table.tolist()))
    return table


def _fwht(x: np.ndarray) -> np.ndarray:
    """Fast Walsh-Hadamard transform along the last axis (power-of-two length)."""
    out = x
    n = out.shape[-1]
    lead = out.shape[:-1]
    h = 1
    while h < n:
        view = out.reshape(*lead, n // (2 * h), 2, h)
        a, b = view[..., 0, :], view[..., 1, :]
        out = np.stack((a + b, a - b), axis=-2).reshape(*lead, n)
        h *= 2
    return out


def rht(x: np.ndarray, signs: np.ndarray) -> np.ndarray:
    """Orthonormal Randomized Hadamard Transform on the last axis."""
    rows, dim = x.shape
    blocks = dim // _Q4_BLOCK
    view = x.reshape(rows, blocks, _Q4_BLOCK) * signs[None, :, :]
    return (_fwht(view) / np.sqrt(_Q4_BLOCK)).reshape(rows, dim)


def rht_signs(dim: int, seed: int = SEED) -> np.ndarray:
    blocks = dim // _Q4_BLOCK
    rng = np.random.default_rng(seed)
    return (rng.integers(0, 2, size=(blocks, _Q4_BLOCK), dtype=np.int8) * 2 - 1).astype(np.float32)


def to_q4(matrix: np.ndarray, *, pack: bool = True) -> np.ndarray:
    """4 bits per dim: RHT -> unit-variance coordinates -> nearest codebook level.

    Packs two levels per byte in ``[hi, lo]`` order, so a row is ``D/2`` bytes.
    """
    levels = q4_levels()
    edges = ((levels[1:] + levels[:-1]) / 2).astype(np.float32)
    signs = rht_signs(matrix.shape[1])
    dim = matrix.shape[1]
    out: list[np.ndarray] = []
    for start in range(0, matrix.shape[0], _BLOCK):
        chunk = matrix[start:start + _BLOCK]
        norms = np.linalg.norm(chunk, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        # Unit rows here, so one coordinate has variance 1/D after an orthonormal
        # transform: * sqrt(D) lands the values in the codebook's N(0, 1) domain.
        block = rht(chunk / norms, signs) * np.sqrt(dim)
        codes = np.searchsorted(edges, block).astype(np.uint8)
        if pack:
            codes = (codes[:, 0::2] << 4) | codes[:, 1::2]
        out.append(codes)
    return np.concatenate(out)


def unpack_q4(packed: np.ndarray, dim: int, levels: np.ndarray | None = None) -> np.ndarray:
    """(rows, dim) float32 of the dequantized 4-bit rows — the expensive step."""
    table = q4_levels() if levels is None else levels
    codes = np.empty((packed.shape[0], dim), dtype=np.uint8)
    codes[:, 0::2] = packed >> 4
    codes[:, 1::2] = packed & 0x0F
    return table[codes] / np.sqrt(dim)


# ----------------------------------------------------------------------- ranking


def topk(scores: np.ndarray, k: int) -> np.ndarray:
    """S3's canonical selection: top k by (-score, ascending row)."""
    return np.argsort(-scores, kind="stable")[:k]


def fast_topk(scores: np.ndarray, k: int) -> np.ndarray:
    """argpartition + canonical re-sort: what a search actually runs at 200k."""
    part = np.argpartition(-scores, k - 1)[:k]
    return part[np.argsort(-scores[part], kind="stable")]


def score_error(coarse: np.ndarray, exact: np.ndarray) -> tuple[float, float]:
    finite = np.isfinite(exact)
    diff = np.abs(coarse[finite] - exact[finite])
    return float(diff.max()), float(np.percentile(diff, 99))


def rerank(coarse: np.ndarray, exact: np.ndarray, k: int, pool: int) -> np.ndarray:
    """Cut the pool from the coarse scores, then rescore exactly (fp32)."""
    rows, queries = exact.shape
    out = np.empty((queries, k), dtype=np.int64)
    for i in range(queries):
        cand = topk(coarse[:, i], min(pool, rows))
        order = np.argsort(-exact[cand, i], kind="stable")
        out[i] = cand[order][:k]
    return out


# --------------------------------------------------------------------- accuracy


def quantize_query_int8(queries: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    scales = np.abs(queries).max(axis=1) / 127.0
    scales[scales == 0] = 1.0
    codes = np.rint(queries / scales[:, None]).clip(-127, 127).astype(np.float32)
    norms = np.linalg.norm(codes * scales[:, None], axis=1)
    norms[norms == 0] = 1.0
    return codes, scales, norms


def int8_scores(codes: np.ndarray, scales: np.ndarray, norms: np.ndarray,
                queries: np.ndarray) -> np.ndarray:
    q_codes, q_scales, q_norms = quantize_query_int8(queries)
    scores = (codes.astype(np.float32) @ q_codes.T) * scales[:, None] * q_scales[None, :]
    return scores / (norms[:, None] * q_norms[None, :])


def q4_scores(packed: np.ndarray, packed_q: np.ndarray, dim: int) -> np.ndarray:
    levels = q4_levels()
    rows = unpack_q4(packed, dim, levels)
    queries = unpack_q4(packed_q, dim, levels)
    return (rows @ queries.T) / (
        np.linalg.norm(rows, axis=1)[:, None] * np.linalg.norm(queries, axis=1)[None, :])


def build_coarse(name: str, matrix: np.ndarray, queries: np.ndarray) -> np.ndarray:
    if name == "fp16":
        return matrix.astype(np.float16).astype(np.float32) @ queries.T
    if name == "int8":
        codes, scales, norms = to_int8(matrix)
        return int8_scores(codes, scales, norms, queries)
    if name == "int8 global":
        codes, scale, norms = to_int8_global(matrix)
        q_scale = float(np.abs(queries).max()) / 127.0 or 1.0
        q_norms = np.linalg.norm(np.rint(queries / q_scale).clip(-127, 127) * q_scale, axis=1)
        scores = (codes.astype(np.float32) @ np.rint(queries / q_scale).clip(-127, 127).T)
        scores *= scale * q_scale
        return scores / (norms[:, None] * np.maximum(q_norms, 1e-12)[None, :])
    if name == "4-bit":
        dim = matrix.shape[1]
        return q4_scores(to_q4(matrix), to_q4(queries), dim)
    raise ValueError(name)


def run_accuracy(anchor: Path, n_queries: int) -> dict[str, Any]:
    t0 = now()
    matrix, _ids = stream_matrix(anchor)
    n, dim = matrix.shape
    rng = np.random.default_rng(SEED)
    q_idx = np.sort(rng.choice(n, size=min(n_queries, n), replace=False))
    queries = matrix[q_idx].copy()
    nq = len(q_idx)

    exact = matrix @ queries.T
    exact[q_idx, np.arange(nq)] = -np.inf  # self-match is the trivial answer
    truth = {k: np.stack([topk(exact[:, i], k) for i in range(nq)]) for k in (K_NARROW, K_RRF)}
    truth_sets = {k: [set(row.tolist()) for row in truth[k]] for k in truth}

    rows: list[dict[str, object]] = []

    def record(name: str, chosen: dict[int, np.ndarray], coarse: np.ndarray | None) -> None:
        for k, got in chosen.items():
            sets = truth_sets[k]
            recall = float(np.mean([len(set(row.tolist()) & s) / k for row, s in zip(got, sets)]))
            order_ok = float(np.mean([bool(np.array_equal(row, truth[k][i]))
                                      for i, row in enumerate(got)]))
            entry: dict[str, object] = {
                "variant": name, "k": k,
                "recall": round(recall, 4), "order_ok": round(order_ok, 4),
            }
            if coarse is not None:
                max_err, p99_err = score_error(coarse, exact)
                entry["max_err"] = round(max_err, 6)
                entry["p99_err"] = round(p99_err, 6)
            rows.append(entry)

    record("fp32 (S3 baseline)", {k: truth[k] for k in truth}, None)
    for name in ("fp16", "int8", "int8 global", "4-bit"):
        coarse = build_coarse(name, matrix, queries)
        record(name, {k: np.stack([topk(coarse[:, i], k) for i in range(nq)]) for k in truth},
               coarse)
        for k in truth:
            for pool in RR_POOL[k]:
                record(f"{name} + rerank {pool} @{k}", {k: rerank(coarse, exact, k, pool)}, None)

    sizes = {
        "fp32": n * dim * 4,
        "fp16": n * dim * 2,
        "int8": n * dim + n * 8,
        "4-bit": n * dim / 2,
    }
    return {
        "anchor": str(anchor), "n": n, "dim": dim, "queries": nq,
        "unit_norm_max_deviation": round(float(np.abs(np.linalg.norm(matrix, axis=1) - 1).max()), 6),
        "matrix_mb": round(mb(matrix.nbytes), 1),
        "elapsed_s": round(now() - t0, 1),
        "rows": rows,
        "sizes_mb": {k: round(mb(v), 1) for k, v in sizes.items()},
    }


# --------------------------------------------------------------------- prepare


def run_prepare() -> dict[str, object]:
    """Write the variant files from the fp32 sidecar (untimed work, timed for the record)."""
    SPIKE_DIR.mkdir(parents=True, exist_ok=True)
    matrix, rows = load_power_matrix()
    n, dim = matrix.shape[0], int(matrix.shape[1])
    timings: dict[str, float] = {}

    t0 = now()
    with open(SPIKE_DIR / "matrix.fp16", "wb") as fh:
        for start in range(0, n, _BLOCK):
            fh.write(np.ascontiguousarray(matrix[start:start + _BLOCK], dtype=np.float16).tobytes())
    timings["fp16"] = now() - t0

    t0 = now()
    scales = np.empty(n, dtype=np.float32)
    norms = np.empty(n, dtype=np.float32)
    with open(SPIKE_DIR / "matrix.int8", "wb") as fh:
        for start in range(0, n, _BLOCK):
            codes, blk_scales, blk_norms = to_int8(np.asarray(matrix[start:start + _BLOCK],
                                                              dtype=np.float32))
            fh.write(codes.tobytes())
            scales[start:start + len(codes)] = blk_scales
            norms[start:start + len(codes)] = blk_norms
    scales.tofile(SPIKE_DIR / "matrix.int8.scales")
    norms.tofile(SPIKE_DIR / "matrix.int8.norms")
    timings["int8"] = now() - t0

    t0 = now()
    q4_parts: list[np.ndarray] = []
    for start in range(0, n, _BLOCK):
        q4_parts.append(to_q4(np.asarray(matrix[start:start + _BLOCK], dtype=np.float32)))
    np.concatenate(q4_parts).tofile(SPIKE_DIR / "matrix.q4")
    timings["4-bit"] = now() - t0

    (SPIKE_DIR / "meta.json").write_text(json.dumps({"rows": n, "dim": dim, "env": {
        "numpy": np.__version__, "cpus": os.cpu_count()}}))
    return {
        "rows": n, "dim": dim,
        "build_s": {k: round(v, 1) for k, v in timings.items()},
        "sizes_mb": {k: round(mb(p.stat().st_size), 1) for k, p in (
            ("fp32", POWER_F32), ("fp16", SPIKE_DIR / "matrix.fp16"),
            ("int8", SPIKE_DIR / "matrix.int8"), ("4-bit", SPIKE_DIR / "matrix.q4"))},
    }


# ------------------------------------------------------------------ throughput


def _variant_files() -> dict[str, Path]:
    return {
        "fp16": SPIKE_DIR / "matrix.fp16",
        "int8": SPIKE_DIR / "matrix.int8",
        "4-bit": SPIKE_DIR / "matrix.q4",
    }


def _open_mmap(name: str) -> tuple[np.ndarray, int, int]:
    meta = json.loads((SPIKE_DIR / "meta.json").read_text())
    n, dim = int(meta["rows"]), int(meta["dim"])
    dtype = {"fp16": np.float16, "int8": np.int8, "4-bit": np.uint8}[name]
    shape = (n, dim // 2) if name == "4-bit" else (n, dim)
    return np.memmap(_variant_files()[name], dtype=dtype, mode="r", shape=shape), n, dim


def _query_vector() -> np.ndarray:
    from siftd.storage.vector_sidecar import load_sidecar as load

    conn = connect(POWER_DB)
    try:
        mapped = load(conn, str(POWER_DB))
        if mapped is None:
            raise SystemExit("no fp32 sidecar")
        matrix, rows = mapped.matrix, mapped.n
        view = matrix[rows // 3]
        return np.asarray(view, dtype=np.float32).copy()
    finally:
        conn.close()


def _scan_blocks(kind: str, block: int, reps: int) -> dict[str, object]:
    """Blocked scan: read a block of quantized rows, dequantize, GEMM with the query."""
    query = _query_vector()
    dim = query.shape[0]
    mmap, n, _dim = _open_mmap(kind)
    scores = np.empty(n, dtype=np.float32)
    if kind == "int8":
        scales = np.fromfile(SPIKE_DIR / "matrix.int8.scales", dtype=np.float32)

    times: list[float] = []
    for _ in range(reps):
        t0 = now()
        for start in range(0, n, block):
            stop = min(start + block, n)
            if kind == "fp16":
                dequant = np.asarray(mmap[start:stop], dtype=np.float32)
                scores[start:stop] = dequant @ query
            elif kind == "int8":
                dequant = np.asarray(mmap[start:stop], dtype=np.float32) * scales[start:stop, None]
                scores[start:stop] = dequant @ query
            else:
                dequant = unpack_q4(np.asarray(mmap[start:stop]), dim)
                scores[start:stop] = dequant @ query
        times.append((now() - t0) * 1000)
    return {"wall_ms": round(min(times), 1), "first_ms": round(times[0], 1), "reps": reps,
            "rows": n, "dim": dim, "block": block, "rss_anon_mb": round(rss_anon_mb(), 1),
            "peak_rss_mb": round(peak_rss_mb(), 1)}


def _decode_only(kind: str, block: int, reps: int) -> dict[str, object]:
    """The decode cost on its own: no BLAS, just bytes -> float32."""
    query = _query_vector()
    dim = query.shape[0]
    mmap, n, _dim = _open_mmap(kind)
    buf = np.empty((block, dim), dtype=np.float32)
    if kind == "int8":
        scales = np.fromfile(SPIKE_DIR / "matrix.int8.scales", dtype=np.float32)
    nbytes = 0
    times: list[float] = []
    for _ in range(reps):
        t0 = now()
        for start in range(0, n, block):
            stop = min(start + block, n)
            rows = stop - start
            if kind == "fp16":
                np.copyto(buf[:rows], np.asarray(mmap[start:stop], dtype=np.float32))
            elif kind == "int8":
                np.multiply(np.asarray(mmap[start:stop]), scales[start:stop, None],
                            dtype=np.float32, out=buf[:rows])
            else:
                np.copyto(buf[:rows], unpack_q4(np.asarray(mmap[start:stop]), dim))
            nbytes += buf[:rows].nbytes
        times.append((now() - t0) * 1000)
    return {"wall_ms": round(min(times), 1), "first_ms": round(times[0], 1), "reps": reps,
            "block": block, "rows": n,
            "gb_per_s": round(nbytes / 1e9 / (min(times) / 1000), 2),
            "rss_anon_mb": round(rss_anon_mb(), 1), "peak_rss_mb": round(peak_rss_mb(), 1)}


def _scan_int8_global(block: int, reps: int) -> dict[str, object]:
    """int8 with one global scale: cast, then GEMM — no per-row multiply."""
    query = _query_vector()
    dim = query.shape[0]
    mmap, n, _dim = _open_mmap("int8")
    scores = np.empty(n, dtype=np.float32)
    times: list[float] = []
    for _ in range(reps):
        t0 = now()
        for start in range(0, n, block):
            stop = min(start + block, n)
            scores[start:stop] = np.asarray(mmap[start:stop], dtype=np.float32) @ query
        times.append((now() - t0) * 1000)
    return {"wall_ms": round(min(times), 1), "first_ms": round(times[0], 1), "reps": reps,
            "block": block, "rows": n, "dim": dim,
            "rss_anon_mb": round(rss_anon_mb(), 1), "peak_rss_mb": round(peak_rss_mb(), 1)}


def _decode_int8_plain(block: int, reps: int) -> dict[str, object]:
    """int8 -> float32 cast only (what a global-scale scan must pay for its bytes)."""
    query = _query_vector()
    dim = query.shape[0]
    mmap, n, _dim = _open_mmap("int8")
    buf = np.empty((block, dim), dtype=np.float32)
    nbytes = 0
    times: list[float] = []
    for _ in range(reps):
        t0 = now()
        for start in range(0, n, block):
            stop = min(start + block, n)
            rows = stop - start
            np.copyto(buf[:rows], np.asarray(mmap[start:stop], dtype=np.float32))
            nbytes += buf[:rows].nbytes
        times.append((now() - t0) * 1000)
    return {"wall_ms": round(min(times), 1), "first_ms": round(times[0], 1), "reps": reps,
            "block": block, "rows": n,
            "gb_per_s": round(nbytes / 1e9 / (min(times) / 1000), 2),
            "rss_anon_mb": round(rss_anon_mb(), 1), "peak_rss_mb": round(peak_rss_mb(), 1)}


def _scan_int8_int32(block: int, reps: int) -> dict[str, object]:
    """Integer GEMM: cast to int32 and let NumPy do an integer dot (no BLAS path)."""
    query = _query_vector()
    dim = query.shape[0]
    mmap, n, _dim = _open_mmap("int8")
    q_int = np.rint(query / (float(np.abs(query).max()) / 127.0)).astype(np.int32)
    scores = np.empty(n, dtype=np.float32)
    times: list[float] = []
    for _ in range(reps):
        t0 = now()
        for start in range(0, n, block):
            stop = min(start + block, n)
            partial = np.asarray(mmap[start:stop], dtype=np.int32) @ q_int
            scores[start:stop] = partial.astype(np.float32)
        times.append((now() - t0) * 1000)
    return {"wall_ms": round(min(times), 1), "first_ms": round(times[0], 1), "reps": reps,
            "block": block, "rows": n, "dim": dim,
            "rss_anon_mb": round(rss_anon_mb(), 1), "peak_rss_mb": round(peak_rss_mb(), 1)}


def _scan_native(name: str, reps: int) -> dict[str, object]:
    """Whole-matrix GEMM in the stored dtype (no blocking, no cast)."""
    query = _query_vector()
    matrix, rows = load_power_matrix()
    n, dim = matrix.shape[0], int(matrix.shape[1])
    if name == "fp16":
        mmap, n, dim = _open_mmap("fp16")
        q = query.astype(np.float16)
        target = mmap
    else:
        target = matrix
        q = query
    times: list[float] = []
    for _ in range(reps):
        t0 = now()
        scores = np.asarray(target) @ q
        times.append((now() - t0) * 1000)
    return {"wall_ms": round(min(times), 1), "first_ms": round(times[0], 1), "reps": reps,
            "rows": n, "dim": dim, "dtype": str(scores.dtype),
            "rss_anon_mb": round(rss_anon_mb(), 1),
            "peak_rss_mb": round(peak_rss_mb(), 1)}


def _load_only(reps: int) -> dict[str, object]:
    t0 = now()
    matrix, rows = load_power_matrix()
    ms = (now() - t0) * 1000
    return {"wall_ms": round(ms, 1), "first_ms": round(ms, 1), "reps": reps, "rows": rows,
            "rss_anon_mb": round(rss_anon_mb(), 1), "peak_rss_mb": round(peak_rss_mb(), 1)}


def _rerank_sqlite(reps: int, pool: int) -> dict[str, object]:
    """Fetch `pool` fp32 rows by chunk id from SQLite and rescore them exactly."""
    matrix, rows = load_power_matrix()
    query = np.asarray(matrix[rows // 3], dtype=np.float32).copy()
    conn = connect(POWER_DB)
    try:
        ids = [r[0] for r in conn.execute(
            "SELECT id FROM chunks ORDER BY rowid LIMIT ?", (pool,)).fetchall()]
        times: list[float] = []
        for _ in range(reps):
            placeholders = ",".join("?" * len(ids))
            t0 = now()
            found = conn.execute(
                f"SELECT embedding FROM chunks WHERE id IN ({placeholders})", ids
            ).fetchall()
            exact = np.frombuffer(b"".join(r[0] for r in found),
                                  dtype=np.float32).reshape(len(found), -1) @ query
            exact = np.argsort(-exact, kind="stable")[:K_NARROW]
            times.append((now() - t0) * 1000)
        return {"wall_ms": round(min(times), 1), "reps": reps, "pool": pool,
                "rss_anon_mb": round(rss_anon_mb(), 1), "peak_rss_mb": round(peak_rss_mb(), 1)}
    finally:
        conn.close()


def _rerank_file(reps: int, pool: int) -> dict[str, object]:
    matrix, rows = load_power_matrix()
    query = np.asarray(matrix[rows // 3], dtype=np.float32).copy()
    times: list[float] = []
    for _ in range(reps):
        t0 = now()
        idx = np.arange(pool) * 7 % rows
        exact = np.asarray(matrix[idx]) @ query
        exact = np.argsort(-exact, kind="stable")[:K_NARROW]
        times.append((now() - t0) * 1000)
    return {"wall_ms": round(min(times), 1), "reps": reps, "pool": pool,
            "rss_anon_mb": round(rss_anon_mb(), 1), "peak_rss_mb": round(peak_rss_mb(), 1)}


def _e2e(kind: str, block: int, pool: int, reps: int) -> dict[str, object]:
    """A whole quantized search: block scan, cut `pool`, rescore those rows in fp32.

    ``kind="int8global"`` is the cheapest int8 shape (one scale, no per-row
    multiply) and exists to give quantization its best possible case.
    """
    query = _query_vector()
    dim = query.shape[0]
    mmap, n, _dim = _open_mmap("int8" if kind == "int8global" else kind)
    scales = np.fromfile(SPIKE_DIR / "matrix.int8.scales", dtype=np.float32)
    levels = q4_levels() if kind == "4-bit" else None

    conn = connect(POWER_DB)
    try:
        chunk_ids = [r[0] for r in conn.execute("SELECT id FROM chunks ORDER BY rowid")]
        times: list[float] = []
        for _ in range(reps):
            t0 = now()
            scores = np.empty(n, dtype=np.float32)
            for start in range(0, n, block):
                stop = min(start + block, n)
                if kind == "fp16":
                    dequant = np.asarray(mmap[start:stop], dtype=np.float32)
                    scores[start:stop] = dequant @ query
                elif kind == "int8":
                    dequant = (np.asarray(mmap[start:stop], dtype=np.float32)
                               * scales[start:stop, None])
                    scores[start:stop] = dequant @ query
                elif kind == "int8global":
                    scores[start:stop] = np.asarray(mmap[start:stop], dtype=np.float32) @ query
                else:
                    dequant = unpack_q4(np.asarray(mmap[start:stop]), dim, levels)
                    scores[start:stop] = dequant @ query
            cand = fast_topk(scores, pool)
            placeholders = ",".join("?" * len(cand))
            found = conn.execute(
                f"SELECT embedding FROM chunks WHERE id IN ({placeholders})",
                [chunk_ids[i] for i in cand]).fetchall()
            exact = np.frombuffer(b"".join(r[0] for r in found),
                                  dtype=np.float32).reshape(len(found), -1) @ query
            order = np.argsort(-exact, kind="stable")[:K_NARROW]
            times.append((now() - t0) * 1000)
            del order
        return {"wall_ms": round(min(times), 1), "first_ms": round(times[0], 1), "reps": reps,
                "pool": pool, "block": block, "rss_anon_mb": round(rss_anon_mb(), 1),
                "peak_rss_mb": round(peak_rss_mb(), 1)}
    finally:
        conn.close()


VARIANTS: dict[str, Callable[..., dict[str, object]]] = {}


def _register() -> None:
    for block in _CAST_BLOCKS:
        for kind in ("fp16", "int8", "4-bit"):
            VARIANTS[f"scan.{kind}.b{block}"] = (
                lambda kind=kind, block=block, reps=1:
                _scan_blocks(kind, block, reps))
    VARIANTS["scan.fp32"] = lambda reps=1: _scan_native("fp32", reps)
    VARIANTS["scan.fp16.native"] = lambda reps=1: _scan_native("fp16", reps)
    VARIANTS["load.fp32"] = lambda reps=1: _load_only(reps)
    for pool in (64, 256, 600):
        VARIANTS[f"rerank.sqlite.{pool}"] = lambda reps=1, pool=pool: _rerank_sqlite(reps, pool)
        VARIANTS[f"rerank.file.{pool}"] = lambda reps=1, pool=pool: _rerank_file(reps, pool)
    for kind, block in (("fp16", 2048), ("int8", 2048), ("int8global", 2048),
                        ("4-bit", 2048)):
        for pool in (256, 600):
            VARIANTS[f"e2e.{kind}.b{block}.rr{pool}"] = (
                lambda kind=kind, block=block, pool=pool, reps=1:
                _e2e(kind, block, pool, reps))
        VARIANTS[f"decodeonly.{kind}.b{block}"] = (
            lambda kind=kind, block=block, reps=1: _decode_only(kind, block, reps))
    for block in _CAST_BLOCKS:
        VARIANTS[f"scan.int8.global.b{block}"] = (
            lambda block=block, reps=1: _scan_int8_global(block, reps))
    VARIANTS["decodeonly.int8.plain.b2048"] = lambda reps=1: _decode_int8_plain(2048, reps)
    VARIANTS["scan.int8.int32.b2048"] = lambda reps=1: _scan_int8_int32(2048, reps)
    # How much of the fp32 baseline is BLAS threading? Sets the low-core picture.
    VARIANTS["scan.fp32.t1"] = lambda reps=1: _scan_native("fp32", reps)
    VARIANTS["scan.fp32.t4"] = lambda reps=1: _scan_native("fp32", reps)


_register()


def _child(name: str, reps: int) -> dict[str, object]:
    result = VARIANTS[name](reps=reps)
    result["variant"] = name
    return result


def evict_everything() -> None:
    """Drop every spike file's clean pages, in the parent, before a cold child.

    In-child ``POSIX_FADV_DONTNEED`` is a no-op for a file the same process has
    mapped (Linux does not evict a live mapping), which is why cold runs must be
    evicted here, before the child opens its map.
    """
    for path in (POWER_F32, POWER_DB, *_variant_files().values()):
        drop_page_cache(path)


def run_throughput(only: list[str], reps: int, cold: bool) -> list[dict[str, object]]:
    import subprocess

    results: list[dict[str, object]] = []
    names = [n for n in VARIANTS if not only or any(n.startswith(o) or o in n for o in only)]
    for name in names:
        if cold:
            evict_everything()
        cmd = [sys.executable, str(Path(__file__).resolve()), "--child", name,
               "--reps", str(reps)]
        env = dict(os.environ)
        if name.endswith((".t1", ".t4")):
            env["OPENBLAS_NUM_THREADS"] = name[-1]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, env=env)
        last = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
        if not last:
            print(f"  {name}: FAILED rc={proc.returncode}\n{proc.stderr[-1200:]}")
            continue
        row = json.loads(last[-1])
        results.append(row)
        print(f"  {row['variant']:<26}{row['wall_ms']:>9.1f} ms"
              f"  anon {row.get('rss_anon_mb', 0):>7.1f} MB"
              f"  peak {row.get('peak_rss_mb', 0):>7.1f} MB")
    return results


# -------------------------------------------------------------------------- cli


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--only", default="all",
                        choices=("all", "accuracy", "throughput", "prepare"))
    parser.add_argument("--variant", default="", help="comma-separated throughput prefixes")
    parser.add_argument("--anchor", default=str(ANCHOR_A))
    parser.add_argument("--queries", type=int, default=N_QUERIES)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--cold", action="store_true")
    parser.add_argument("--json", default="")
    parser.add_argument("--child", default="")
    args = parser.parse_args(argv)

    if args.child:
        print(json.dumps(_child(args.child, args.reps)))
        return 0

    print(f"numpy {np.__version__}  cpus {os.cpu_count()}  "
          f"load {os.getloadavg()[0]:.1f}  cold={args.cold}")
    out: dict[str, object] = {}
    if args.only in ("all", "prepare"):
        out["prepare"] = run_prepare()
        print(f"prepare: {out['prepare']}")
    if args.only in ("all", "accuracy"):
        out["accuracy"] = run_accuracy(Path(args.anchor), args.queries)
        _print_accuracy(out["accuracy"])
    if args.only in ("all", "throughput"):
        only = [v.strip() for v in args.variant.split(",") if v.strip()]
        out["throughput"] = run_throughput(only, args.reps, args.cold)
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(out, indent=1))
        print(f"wrote {args.json}")
    return 0


def _print_accuracy(result: dict[str, Any]) -> None:
    rows = result["rows"]
    print(f"\naccuracy — {Path(str(result['anchor'])).parent.parent.parent.name}"
          f"  {result['n']} x {result['dim']}, {result['queries']} queries"
          f"  (fp32 {result['matrix_mb']} MB, unit-norm max dev"
          f" {result['unit_norm_max_deviation']})")
    print(f"{'variant':<30}{'K':>5}{'recall':>9}{'order':>8}{'max err':>10}{'p99 err':>10}")
    for row in rows:
        err = "" if "max_err" not in row else f"{row['max_err']:.4f}"
        p99 = "" if "p99_err" not in row else f"{row['p99_err']:.4f}"
        print(f"{row['variant']:<30}{row['k']:>5}{row['recall']:>9.4f}"
              f"{row['order_ok']:>8.4f}{err:>10}{p99:>10}")
    print("file sizes (MB): " + "  ".join(f"{k} {v}" for k, v in result["sizes_mb"].items()))


if __name__ == "__main__":
    sys.exit(main())
