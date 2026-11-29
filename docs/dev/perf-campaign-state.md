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
| S1 | Tier 0 removals, six items | **merged** (`426c24d8`) |
| S2 | dirty layer: FTS drift tripwire, delta rollups | next |
| S3 | vector loader: stream, packed `source_ids`, mmap | not started |
| S4 | quantization spike → decision (needs bench sweep) | not started |
| S5 | ingest batching + `orjson` codec shim | not started |
| S6 | merge scoping + `asyncio.to_thread` | not started |

### S1 — done, with what each item actually measured

Warm numbers against the same anchor the S0 baseline used; the harness's absolute
values move with page-cache state, so compare like with like.

- [x] **T0-1** active-session exclusion without assembling live logs:
      `list_active_session_paths()`; `search.fts` 759 → 59 ms, `search.hybrid`
      797 → 211 ms, `search.fts.cli` 1,155 → 496 ms.
- [x] **T0-2** lazy `asyncssh` and `siftd.api.caveats`: `import` 154 → 90 ms,
      `query.list.cli` 288 → 203 ms. Pinned in a fresh interpreter (in-process
      `sys.modules` passes vacuously).
- [x] **T0-3** reader pragmas — **the plan was wrong and the measurement said so**.
      The audit's probe joined an integer rowid to a ULID, matched zero rows and
      timed a full scan per FTS hit; the "-13% from a 64 MiB cache" was that.
      Re-measured with the real join: an 8 MiB cache is neutral on the dominant
      FTS join, ~20-40% better on hydrate/rollup, ~6 MB RSS; `mmap_size` wins
      only bulk scans and loses 40-140% on selective shapes; `temp_store=MEMORY`
      measured nothing. Only the 8 MiB cache landed. Probe committed as
      `bench/reader_pragmas.py` with `--check` (prints plans + row counts).
- [x] **T0-4** λ=1.0 MMR is a relevance sort: 48-55 ms → 0.2 ms at the candidate
      cap, bit-identical selection (no float arithmetic on that path).
      `mmr_penalty` now reports 0.0 at λ=1 (no penalty was applied). **λ<1 keeps
      the loop and was not vectorized**: it is unreachable in the shipped
      configuration, and a matvec changes float accumulation order, which could
      flip exact ties the fidelity gate pins. The gate itself cannot run offline
      here (needs `bench/runs/embed-<backend>.db` + artifacts); the substitute is
      a randomized test against a reference implementation of the loop.
- [x] **T0-5** no write-open on read paths: `show.detail` 341 → 26 statements
      (21 → 8 ms). Capture resolves read-only and writes only when a link exists,
      in a separate connection (read conn closed first); `run_query_file` is
      read-only, which also removes the write-open's migration/pricing bootstrap.
- [x] **T0-6** `load_presets()` parses once per process (returns a copy, so a
      caller cannot poison the cache).

### S2 pre-flight — invariants to design around (from review)

The dirty layer replaces "recompute from scratch" with "apply the write delta".
Two failure modes have to be closed by construction, not by discipline:

1. **The drift tripwire must not be a Python-side dirty flag.** `delete_conversations`,
   `merge_database`, backfill, schema migrations and an out-of-band `sqlite3` edit all
   mutate `event_content` without going through ingest. Plan: SQL triggers on
   `event_content` (`INSERT`/`UPDATE`/`DELETE`) that set a row in a small
   `derived_state_dirty` table, cleared only when the indexer finishes — the flag then
   cannot be forgotten by a new writer. FTS5 virtual tables cannot carry triggers of
   their own, so a direct `DELETE FROM content_fts` needs separate thought: the
   external-content design already makes the index a function of `event_content`, so a
   raw FTS delete is repaired by the same "reindex what the flag covers" pass — encode
   that in the test rather than assuming it.
   Test: mutate `event_content` outside the ingest path (direct SQL, and a
   `delete_conversations` call) and assert `fts-stale` still surfaces.
2. **Delta-maintained rollups must equal a full rebuild, row for row.** The trap is
   replacement and deletion: `--reparse`, merge overwriting an existing conversation,
   workspace/tag re-attribution. Plan: a property test that runs
   ingest → reparse/replace → delete → merge → and compares `usage_rollup` +
   `conversation_stats` against `rebuild_rollups` on a copy, asserting row equality
   (not just totals).

Both land as `S2a` (tripwire) and `S2b` (delta rollups), each with its own
`perf/s2-*` branch off `perf/campaign`.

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
