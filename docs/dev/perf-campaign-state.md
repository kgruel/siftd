# Perf campaign — state, guardrails, and how to resume

Handoff for the complexity-audit campaign. Read this first in a new session; the
plan itself is `docs/dev/perf-audit-2026-11-29.md` (+ four
`perf-audit-domain-*.md` appendices). This file is the *state*, not the argument.

## Where the work lives

| | |
|---|---|
| Worktree | `/home/kaygee/code/siftd-perf-audit` (the **only** place this work happens) |
| Integration branch | `perf/campaign` — always checked out in that worktree |
| Slices | branch off `perf/campaign`, merge back `--no-ff`, delete the slice |
| Main checkout | `/home/kaygee/code/siftd` — never touched by this work |
| Harness output | `bench/runs/` (gitignored, ~7 GB, fully rebuildable) |

Preflight every session, before editing anything:

```console
cd /home/kaygee/code/siftd-perf-audit
git branch --show-current   # must be perf/campaign (or the slice you're on)
git status --short          # must be clean, or explain why not
git log --oneline -3
```

If the branch was switched from under you: `git switch perf/campaign` (or
`git stash` first if the tree is dirty), then re-run the preflight. Do not
"fix" it from the main checkout.

**Data isolation:** never run a bare `siftd …` in this worktree — it reads and
writes the real `~/.local/share/siftd`. Use `./dev perf` (isolated anchors) or
pass explicit `XDG_DATA_HOME`/`XDG_CONFIG_HOME` pointing under `bench/runs/`.

## Decisions already made

1. **Embeddings sidecar format bump is approved** — embeddings are derived data,
   so a rebuild is the migration (`siftd embed --rebuild`).
2. **`orjson` is adopted** (S5) but behind a small codec shim: `orjson` when
   importable, stdlib `json` otherwise. Measure the delta before making it
   load-bearing.
3. **Keep the 440k-event baseline** (`bench/runs/perf-baseline-audit.json`) for
   later comparison; don't prune `bench/runs`.
4. Timings never gate CI. Statement counts, connection kinds and call counts do.

## Slice board

| slice | scope | state |
|---|---|---|
| S0 | `./dev perf` cost harness (`bench/latency.py`, `scripts/perf.sh`) | **merged** (`da0c10ef`) |
| S1 | Tier 0 removals, six items | **in progress** — T0-1 merged; five left |
| S2 | dirty layer: FTS drift tripwire, delta rollups | not started |
| S3 | vector loader: stream, packed `source_ids`, mmap | not started |
| S4 | quantization spike → decision (needs bench sweep) | not started |
| S5 | ingest batching + `orjson` codec shim | not started |
| S6 | merge scoping + `asyncio.to_thread` | not started |

### S1 remaining items (each its own commit on one `perf/s1-tier0` branch)

- [x] **T0-1** active-session exclusion without assembling live logs:
      `list_active_session_paths()`; `search.fts` 759 → 59 ms (warm),
      `search.hybrid` 797 → 211 ms, `search.fts.cli` 1,155 → 506 ms.
- [ ] **T0-2** lazy `asyncssh` (`api/sync.py`) and lazy `siftd.api.caveats`
      producers. Target: import 226 → ~90 ms; `query.list.cli` 288 → ~150 ms.
      Assert: `asyncssh not in sys.modules` after importing `siftd.cli`.
- [ ] **T0-3** read-only connections get `cache_size=-64000`, `mmap_size=256 MB`,
      `temp_store=MEMORY` (they currently run at SQLite defaults: 2 MB cache, no
      mmap, file temp store). Assert: pragma values on a `connect_read_only` conn.
- [ ] **T0-4** MMR: skip the penalty loop when `λ == 1.0` (the shipped RRF default
      makes it provably zero-weighted), vectorize the rest, drop the Θ(K²)
      `set(selected[:rank])` rebuild. Measure `search.hybrid`; the fidelity gate
      covers λ<1.
- [ ] **T0-5** no write-open for capture: `show`/`report`/captured `search` must
      not run `open_database(read_only=False)`. Assert: `show.detail` opens zero
      write connections (currently 340 statements, ~21 ms).
- [ ] **T0-6** cache `load_presets()` at module level (re-parsed 2–3× per search).

### Target numbers for the rest of S1 (from the S0 baseline)

| scenario | baseline | after S1 |
|---|---|---|
| `import` | 154 ms | ~90 ms |
| `query.list.cli` | 288 ms | ~150 ms |
| `search.fts` | 759 ms (59 now) | ~55 ms |
| `show.detail` | 340 stmts | ~17 stmts |

## Measuring

```console
./dev perf --list
./dev perf --only 'search.*' --runs 3
./dev perf --scale power --json bench/runs/perf-before.json
```

Anchors: `a` = copy of the real DB (skip if absent), `b` = synthetic main DB
built by real ingest, `b-power` = 200k×1536 vectors. `--scale power --lines 200`
reproduces the audit's ~440k-event anchor. Record before/after in the commit
message; the JSON baselines are local-only.

Gate rules: bit-identical changes → `bench/stage1/fidelity_gate.py` only.
Candidate-selection or score changes → gate + determinism check. Quantization →
`bench/stage1/sweep.py`, not just the gate.

## Gotchas learned the hard way

- `_EmbeddingCache.invalidate()` does **not** free the matrix: a reload keeps the
  old 1.2 GB array referenced, which is why peak RSS measured 5.0–6.4 GB for a
  1.2 GB matrix. Fix belongs with S3.
- `./dev perf` scenarios are isolated on purpose: corpora are keyed by
  `(scale, lines)` and `ingest.noop` runs against a throwaway copy. Both were
  bugs that made early numbers lie (silent full re-ingest; mutated anchor).
- The CLI `search` path pays the `fts-stale` drift audit (dispatch runs caveat
  producers); the in-process `search_view` does not. That is the remaining
  `search.fts.cli` vs `search.fts` gap, and it is audit finding #3 → S2.
- Cold page cache roughly doubles-to-quintuples every number here. State whether
  a measurement was warm; the 440k baseline records both.
