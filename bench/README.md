# bench — offline harnesses

Two harnesses live here, and they answer different questions:

| harness | question | entrypoint |
|---|---|---|
| search quality (`stage1/`, `ab_rrf.py`, `strategies/`) | *did ranking change, and is it better?* | `bench/stage1/fidelity_gate.py`, `sweep.py` |
| cost (`latency.py`) | *what does a path cost in wall time, memory, and SQL statements?* | `./dev perf` |

Cost numbers are inputs to `docs/dev/perf-audit-2026-11-29.md` and its fix plan.
They are **never** asserted in CI: wall time is machine-dependent. The harness
reports statement counts and peak RSS too, which are the deterministic signals a
test may pin.

## Running the cost harness

```console
./dev perf                          # real DB (if present) + small synthetic anchors
./dev perf --only 'vector.*'        # one family
./dev perf --scale power            # 2,000-file corpus, 200k x 1536 vectors
./dev perf --json bench/runs/perf-before.json
```

Each scenario runs in a fresh child process, so wall time includes a cold import
and peak RSS belongs to that scenario alone. Anchors are cached under
`bench/runs/anchors/` (gitignored) and rebuilt with `--rebuild`:

- `a` — a copy of `~/.local/share/siftd`; skipped when absent. CLI scenarios run
the real binary against it with isolated `XDG_DATA_HOME`/`XDG_CONFIG_HOME` and
`SIFTD_EMBED_BACKEND=off`, so no user config is read and nothing egresses.
- `b` — a synthetic main DB built by *really ingesting* a seeded JSONL corpus,
  plus a small synthetic embeddings DB.
- `b-power` — the vector anchor at `--chunks`/`--dim`.

The `search.hybrid` scenario uses a deterministic in-process embedding stub that
borrows the index's identity (so compatibility validation passes) but draws
vectors from a hash of the query. It measures cost only — never ranking.

Disk footprint: `bench/runs/` is gitignored and fully rebuildable — the real-DB
copy is ~0.85 GB, the power vector anchor ~1.65 GB, and the audit-scale corpus
~0.5 GB. Delete the directory (or `--rebuild`) to reclaim it.

## Standing policy: no search-behavior change ships without a bench re-gate

Any change touching `hybrid_search`, fusion (RRF/narrow), rollup, or the
strategy/preset defaults must pass the offline fidelity gate
(`bench/stage1/fidelity_gate.py`) against the cached artifacts before it ships.
The gate proves the offline replica still reproduces the LIVE engine's top-10
exactly — if the engine changed and the gate fails, either the replica must be
updated to match (and the sweep conclusions re-derived) or the change is a
ranking change and needs justification. **Material ranking changes require a
sweep re-run** (`bench/stage1/sweep.py`), not just the gate: the gate proves
fidelity, the sweep measures quality.

## Running the fidelity gate

The gate needs a run directory of cached artifacts (snapshot DB, per-arm embed
DB, cached query embeddings + FTS results — produced by `build_index.py` and
`cache_artifacts.py`; the current run lives at `bench/runs/stage1-2026-07-05/`,
which is local-only and not tracked in git). From the worktree root:

```console
env -u VIRTUAL_ENV UV_NO_SYNC=1 uv run --no-sync python bench/stage1/fidelity_gate.py --backend voyage
```

`--backend` selects the arm (`voyage`, `fastembed`, …) and expects
`embed-<backend>.db` plus `artifacts-<backend>/` in the run directory. The
script pins `PYTHONHASHSEED=0` (re-execing itself if needed), runs the REAL
engine (`siftd.api.search.hybrid_search`, with a cached-query backend so no
provider is called) and the offline replica over a deterministic ~40-query
probe for both engine configs (`narrow` and `rrf`), compares top-10
conversation rankings position-by-position, writes
`fidelity-report-<backend>.json` into the run directory, and exits nonzero on
any mismatch.

## Design and results records

The bench arc's records live in `docs/dev/` (note: `docs/dev/` is **gitignored**
— these files were force-added with `git add -f`; any new doc added there must
also be `git add -f`'d or it won't be tracked):

- `docs/dev/bench-plan-2026-07-05.md` — the stage-1 plan (arms, query classes,
  metrics, pre-committed decision rules).
- `docs/dev/bench-stage1-results-2026-07-06.md` — stage-1 results (provider
  arms, narrow-vs-RRF, dedup-on-RRF promotion).
- `docs/dev/bench-stage2-chunking-design-2026-07-06.md` — stage-2 typed-chunking
  design and its empirical rejection.
- `docs/dev/bench-lambda-sweep-2026-07-07.md` — MMR lambda sweep on the narrow
  path.
- `docs/dev/bench-topical-regen-2026-07-07.md` — topical query-class
  regeneration notes.
