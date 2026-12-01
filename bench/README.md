# bench — offline harnesses

Two harnesses live here, and they answer different questions:

| harness | question | entrypoint |
|---|---|---|
| search quality (`stage1/`, `ab_rrf.py`, `strategies/`) | *did ranking change, and is it better?* | `bench/stage1/fidelity_gate.py`, `sweep.py` |
| cost (`latency.py`) | *what does a path cost in wall time, memory, and SQL statements?* | `./dev perf` |
| production breakdown (`server_scale.py`) | *where does the time go on the real 7.8 GB database?* | `bench/server_scale.py` |
| server under load (`serve_push.py`) | *does the server still answer while a push merges?* | `bench/serve_push.py` |
| upgrade rehearsal (`release_rehearsal.py`) | *what does the first open of an older database cost, and does it block the loop?* | `bench/release_rehearsal.py` |
| push cost per statement (`merge_scope.py`) | *is a push proportional to the slice or to the target?* | `bench/merge_scope.py` |
| statistics sweep (`stats_cost.py`) | *which statement in `/api/v1/stats` costs what, and what would fix it?* | `bench/stats_cost.py` |
| quantization spike (`quant_spike.py`) | *would a smaller vector dtype be faster, and at what accuracy?* | `bench/quant_spike.py` |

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
- `server` — a local pull of `siftd.gruel.network`'s data dir (21k
  conversations, 1.8M events, 7.8 GB), at
  `bench/runs/anchor-server/{data,config}`; skipped when absent, never rebuilt
  and never written (every writing scenario copies it first). The `server.*`
  scenarios run the same bodies as their small-anchor twins at production scale.

The `search.hybrid` scenario uses a deterministic in-process embedding stub that
borrows the index's identity (so compatibility validation passes) but draws
vectors from a hash of the query. It measures cost only — never ranking.

Disk footprint: `bench/runs/` is gitignored and fully rebuildable — the real-DB
copy is ~0.85 GB, the power vector anchor ~1.65 GB, and the audit-scale corpus
~0.5 GB. Delete the directory (or `--rebuild`) to reclaim it.

## Production breakdowns

`bench/server_scale.py` answers "why", where `./dev perf` answers "how long": it
timestamps every statement any connection executes (so each statement's cost is
the gap to the next one) and buckets them the way the audit's finding #5 did.
Three operations, all on copies under `bench/runs/server-scale/`:

```console
.venv/bin/python bench/server_scale.py upgrade      # first write-open, first run, steady state
.venv/bin/python bench/server_scale.py noop --runs 2
.venv/bin/python bench/server_scale.py push --runs 2 [--replace]
```

A push is measured here and not in `./dev perf`, because that harness repeats one
prepared operation: a second merge of the same slice into the same target is a
no-op. `push --runs N` pushes N *different* conversations into one shared copy, so
the first run is the cold number and the later ones are steady state.

`servepush` measures what the HTTP route makes the server do — the merge, the
push-log write, and then the stats refresh it schedules behind the response —
without an HTTP stack in the way. `--inline-stats` puts the refresh back inside
the response (the pre-S6a shape), so a before/after pair comes from one binary;
`--cold` evicts the copy's pages first. `stats` profiles the `get_stats` sweep
against a warm cache hit.

`merge_scope.py` is the other half of the push question. `server_scale.py` buckets
a push into named groups, which is what a bottleneck *report* wants; scoping the
merge needs every statement's own cost and plan, because a bucket matched on the
word `_eligible_convs` hid eight child inserts inside the group that was supposed
to name one bottleneck. It builds tagged slices of 1/100/1000 conversations (and
grown revisions that really replace), can populate `conversation_owners` to
measure the owner-scoped path a multi-tenant server takes, and plans every
statement:

```console
./dev perf-merge slices --sizes 1,100,1000 --grow
./dev perf-merge push --size 100 --cold --owners
./dev perf-merge plans
./dev perf-merge yardstick --cold
```

`stats_cost.py` is the same treatment for the statistics sweep: every statement
of `get_stats` with its own cost, cold and warm, unscoped and per owner, plus the
candidate rewrites measured side by side on the same cold copy (an index is only
worth its build if the query can use it; `top-tools` and `kind-counts` show the
two shapes, `index` builds the indexes cold and reports what they buy).

```console
./dev perf-stats trace        # every statement of get_stats
./dev perf-stats sweep        # the tier rebuild, then the sweep (cold + warm)
./dev perf-stats sweep --owners
./dev perf-stats ingest       # the client yardstick: one conversation, run_ingest
```

`release_rehearsal.py upgrade` is the upgrade path: it copies the server anchor,
serves it, and walks the first-time steps a server pays after a release (first
read, first stats sweep, first push, second push) while polling the health check
every 25 ms — so each step reports its cost *and* the largest gap in health
answers during it, which is how "did that block the event loop?" is answered
rather than argued. It also builds a v2 embeddings index and measures the in-place
migration. Needs the serve extra:

```console
/tmp/siftd-serve-venv/bin/python bench/release_rehearsal.py upgrade --workdir /tmp/rehearsal
```

The HTTP-level question — *is the server still answering?* — needs a real server,
so it has its own harness: `serve_push.py` starts uvicorn on a copy of the
production database, pushes from one thread and polls `/api/v1/health` from
another, and reports the health distribution while the push is in flight. It
needs the `serve` extra:

```console
/tmp/siftd-serve-venv/bin/python bench/serve_push.py --runs 2 [--replace] [--base-url URL]
```

## Running the quantization spike

Answers a dtype question, not a code-path question: it loads the real anchor
matrix, quantizes it in memory, and reports accuracy against exact fp32 cosine
plus scan/load/rerank cost. Variants are written under `bench/runs/quant-spike/`
(gitignored, ~1.1 GB) and are regenerable from the fp32 sidecar:

```console
.venv/bin/python bench/quant_spike.py --only prepare      # build variant files
.venv/bin/python bench/quant_spike.py --only accuracy     # 200 real queries, K=10 and K=300
.venv/bin/python bench/quant_spike.py --only throughput --reps 3
.venv/bin/python bench/quant_spike.py --only throughput --cold
```

`vector.sidecar.growth` and `vector.load.after_growth` are the write-path pair:
they grow one conversation on a scratch copy of the power anchor (the way a live
session does) and measure the sidecar refresh and the load after it. Both take an
untimed pass first, because a fresh copy's 3.9 GB table is cold.

`--cold` evicts the files from the page cache **in the parent**, before each
child starts: `POSIX_FADV_DONTNEED` from inside a process that has the file
mapped is a no-op on Linux, which is why an in-child drop silently measures a
warm cache. Peak RSS is reported alongside `RssAnon` because a mapped matrix
inflates RSS with clean, reclaimable pages. Results and the decision they fed
are recorded in `docs/dev/perf-campaign-state.md` (S4).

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
