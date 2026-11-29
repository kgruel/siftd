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
5. **S2 dirty-layer migration is create-if-missing, not a schema bump** (decided
   before S2a). `derived_state` + its triggers are created on any write-open that
   lacks them, and "table absent" *is* the dirty signal (`SCHEMA_VERSION` is not
   bumped: no stored row changes meaning). First search after upgrade pays one
   FTS reindex either way; this way the cost lands on the lazy path instead of a
   version gate, and the invariant — derived state is a function of the writes —
   is the same rule the tripwire encodes.

## Slice board

| slice | scope | state |
|---|---|---|
| S0 | `./dev perf` cost harness (`bench/latency.py`, `scripts/perf.sh`) | **merged** (`da0c10ef`) |
| S1 | Tier 0 removals, six items | **merged** (`426c24d8`) |
| S2a | FTS dirty tripwire (`storage/derived_state.py`, doctor, tests) | **landed** (`perf/s2a-tripwire`) |
| S2b | delta-maintained rollups | **landed** (`perf/s2b-delta-rollups`) |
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

### S2a — landed, with the two design changes measurement and review forced

`storage/derived_state.py` (`derived_state` + three `event_content` triggers),
`storage/fts.py` (`count_fts_drift`, flag-aware `get_fts_sync_status`,
`fts_flag_and_drift`, `reconcile_fts_state`), `storage/sqlite.py` (write-open
ensure, `store_conversation` / `delete_conversations` scopes), `api/merge.py`,
and doctor's `fts-tripwire` check. Create-if-missing on write-open; no
`SCHEMA_VERSION` bump (decision 5).

**Warm, 5 runs each, back-to-back on the same anchors (small scale):**

| scenario | before | after |
|---|---|---|
| `search.fts.cli` | 492-523 ms | 260-310 ms (**-40 to -49%**) |
| `search.fts` | 63-73 ms | 59-76 ms (no change; range) |
| `search.fts.cli` peak RSS | 52.4 MB | 44.9 MB |
| `ingest.cold` | 2274.6 ms / 117,075 stmts | 2235.5 ms / **142,299** stmts |
| `ingest.noop` | 2154-2487 ms | 2190 ms / 3,866 stmts |

The gap the audit measured (CLI search paying the drift audit, finding #3) is
gone: the caveat now reads a one-row flag. The first measurement of the day
(1761.8 ms `ingest.cold`) was **not** comparable to the after-run; A/B was
re-run back-to-back in both directions, which is the only way these numbers mean
anything.

Two things the plan got wrong, both found by review/measurement:

1. **The `WHERE` guard does not remove the per-row cost — it removes the
   per-row *write*.** SQLite reports trigger *invocations* to a trace callback,
   so `ingest.cold`'s statement count rises by one per content row (24,000 rows
   ≈ +22%) even though the body runs once per clean period (~1.0 µs/row). Wall
time did *not* regress, so the plan's fallback (a single `mark_dirty` in
   `store_conversation`, triggers only for indirect writers) was **not** taken:
   it would move INSERT coverage out of the trigger, where a new writer cannot
   forget it, into a call site. Recorded as the trade it is, not a win.
2. **Reconciling on every dirty write-open was wrong.** The first cut re-ran the
   anti-joins inside `BEGIN IMMEDIATE` whenever the flag was dirty — including
   `search`'s capture open — so a drifted database paid the audit twice per
   search and every write command stalled on it. Now only `ensure_derived_state`
   creating or repairing something asks for a count (`created`, a recreated
   trigger, a deleted flag row): those are the states where the recorded value
   stopped describing the database. Measured on a 24k-block DB: dirty write-open
   7.7 ms vs the audit's 43.8 ms. A dirty flag that survives is a write nobody
   indexed, which only a rebuild resolves.

**Deviation from the S2a test list:** `delete_conversations` *clears* the flag
rather than leaving it set. Its closure deletes the content **and** the
`content_fts` rows, so afterwards the index is a function of what remains — a
stale finding would be a false positive, and a flag a read-only connection cannot
clear would keep every search auditing forever. The outsider case the list was
reaching for is the *cascade* delete from raw SQL, which leaves orphaned index
rows and is tested (`test_cascade_delete_of_a_conversation_marks_dirty`). The
clearing rule everywhere else is "covered, and clean entering":
`DirtyScope` snapshots the flag before a scope's own writes and settles only if
it was clean, so a direct `INSERT INTO event_content` cannot be cleared by a
later ingest that never indexed it (`test_partial_indexer_leaves_an_inherited_dirty_flag_alone`).

Known blind spot, by construction: FTS5 virtual tables carry no triggers, so a
raw `DELETE FROM content_fts` leaves the flag clean. `fts-tripwire` counts drift
*without* consulting the flag precisely for that case; the search-path caveat
trusts it.

### S2b — landed, with the three design changes review and measurement forced

`storage/usage_rollup.py` (`refresh_usage_by_conv_model`, `refresh_rollups`,
`rollup_sync_status`), `storage/conversation_stats.py` (shared `_insert_stats` +
`refresh_conversation_stats`), `storage/sql_helpers.py` (`correlated_model_ids`,
`scoped_conversations`), `ingestion/orchestration.py` (`_maintain_rollups`),
`api/merge.py` (delta inside the merge transaction), `api/ingest.py`
(`run_rebuild_rollups`), doctor's `derived-rollups` check, and `tests/test_rollup_delta.py`.

The shape: a write maintains what it touched and flags what it did not. Ingest
skips the tier entirely when nothing changed and the `rollups` flag is clean,
refreshes the touched conversations when it is, and rebuilds when the flag was
dirty *before the run* (an upgrade, a changed price, a writer that never
maintained the tier). A merge does its delta inside its own transaction when the
flag was clean at entry — the same rule as the FTS scope — and leaves a dirty
flag for the post-commit rebuild.

**Warm, alternating A/B on the same DB copies (mode swapped by monkeypatch, so
only the maintenance differs):**

| scenario | before (always rebuild) | after | |
|---|---|---|---|
| `ingest.noop` (anchor b, steady state) | 2190 ms / 3,866 stmts | **489 ms / 1,024 stmts** | −78% / −73% |
| one new conversation into a 2,020-conv DB | 1,258 ms | **447 ms** | −64% |
| `ingest.cold` (404 files, fresh DB) | 2,235 ms / 142,299 | 1,773 ms / **142,705** | no regression; +1 stmt/conversation |
| `search.fts` / `search.fts.cli` / `sql.stats` | — | 64 / 270 / 193 ms | unchanged |

The cold +404 statements are `store_conversation`'s `mark_dirty` (one per stored
conversation, guarded so only the first writes a page): a run killed between
committing content and maintaining the tier must not look current to the next
one. That is the crash-safety half of the design, and `test_an_interrupted_ingest_is_repaired_by_the_next_one`
pins it.

Scoped-refresh cost, per conversation, on the real anchor (548 conversations /
94k events / 209k attributes): **0.58 ms** scoped vs 0.46 ms for a full rebuild's
per-conversation share, crossover ~80% of the corpus. Hence the policy in
`_maintain_rollups`: a scope over a third of the corpus is served by one grouped
rebuild (a `--reparse` fix is exactly that case).

Three things the plan got wrong:

1. **The `attributes` reads were corpus-wide even when scoped.** `usage_model_id_sql`
   used `event_id IN (SELECT target_id FROM attributes ...)`, which SQLite
   materializes once over the whole key — measured **52 ms for a ONE-conversation
   refresh** on the real anchor. Fixed with a `correlated=True` form (per-response
   `EXISTS` on `idx_attributes_key`): 52.7 → 0.9 ms. The same bug lived in
   `_apply_session_model_usage`, whose gate asked the whole corpus rather than the
   scope, so a single session-billed conversation anywhere dragged every refresh
   through it. `tests/test_rollup_delta.py::TestScopedPlans` asserts the *index
   constraints* (every `attributes` access must bind `target_id`), not just that
   the plan says SEARCH.
2. **Materializing the flatten is 1.7x faster.** SQLite inlines the derived table,
   re-evaluating the correlated per-response lookups once per reference (price
   join, GROUP BY, token sum, cost sum). `WITH r AS MATERIALIZED (...)`: 89 → 57 ms
   for 100 conversations, 469 → 281 ms for all 548, identical rows.
3. **The rollups flag needed a writer, not just a price-change hook.** Only
   `open_database` set it, so a crash mid-ingest committed conversations with a
   clean flag and the next no-op ingest never repaired them. `store_conversation`
   now sets it (guarded), and ingest reads the flag through a `dirty_scope`
   snapshot taken before its first store — the live flag is dirty by design by
   the time maintenance runs.

Divergences found while pinning equivalence, both fixed in the shared SQL rather
than papered over: a session whose usage was *entirely* unallocated has an
attribute and no `conversation_model_usage` row — the old early return skipped it
and the `live` union could delete its NULL-model group without re-inserting it.
Both paths now ask `_has_session_billing` (usage row **or** unallocated
attribute) and both name the same conversations.

**Invariant 3 (staleness / recovery), as implemented:** the flag decides
maintenance; the `derived-rollups` doctor check decides whether to *believe* it,
by counting (conversation_stats rows vs conversations, and
`SUM(usage_by_conv_model.response_count)` vs response events) without consulting
the flag — a truncated tier behind a clean flag is an error with
`siftd ingest --rebuild-rollups` as the fix. A plain ingest deliberately does
*not* repair that case (`test_a_plain_ingest_does_not_repair_a_clean_flagged_tier`
documents the division of labour: the flag for the common path, doctor for the
flag's blind spot).

Known blind spot, symmetrical to S2a's: nothing marks the flag on a raw
`INSERT INTO events` / `DELETE FROM events`, because a trigger there costs a
probe per event row on the hot ingest path — the exact cost this slice removes.
The doctor check is the tripwire for that class, and the search/listing reads
never consult the flag.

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

### S2a plan (executed — the landed section above records what measurement changed)

Branch `perf/s2a-tripwire` off `perf/campaign`. Read
`src/siftd/storage/fts.py` (`get_fts_sync_status`, the incremental indexer) and
`src/siftd/api/caveats.py` (`fts-stale` producer) before writing anything: the
goal is to replace the two anti-joins with one flag read, not to add a second
source of truth.

1. **`storage/derived_state.py`** — `derived_state(name TEXT PRIMARY KEY, dirty
   INTEGER NOT NULL DEFAULT 0)`; `ensure_derived_state(conn)` creates the table
   *and* the triggers idempotently; `is_dirty(conn, name)` treats an absent table
   as dirty (decision 5); `mark_dirty`/`mark_clean`.
2. **Triggers on `event_content`** — `AFTER INSERT`, `AFTER UPDATE OF content,
   event_id, block_index`, `AFTER DELETE`, each `INSERT INTO derived_state(name,
   dirty) VALUES ('fts', 1) ON CONFLICT(name) DO UPDATE SET dirty = 1 WHERE
   dirty = 0` (the `WHERE` keeps the steady state to a btree probe).
3. **Wire it**: `ensure_derived_state` on the write-open path only; the indexer
   (full and incremental) calls `mark_clean('fts')` in the same transaction as its
   final insert; `get_fts_sync_status` reads the flag and only falls back to the
   anti-join when the table is absent (i.e. before the first write-open).
4. **Doctor** — one check that the triggers exist and that `dirty` is consistent
   with a sampled anti-join, since a dropped trigger is silent.
5. **Tests**: direct `INSERT`/`UPDATE`/`DELETE` on `event_content` marks dirty;
   `delete_conversations` marks dirty; absent table ⇒ stale; indexer clears;
   a raw `DELETE FROM content_fts` is repaired by the reindex the flag triggers.
6. **Measure the write cost**: the third trigger is one extra btree op per content
   row, and ingest is already statement-bound (#4). `./dev perf --only 'ingest.*'
   --only 'search.fts*'` before/after; if `ingest.cold` regresses materially, the
   flag update moves to a single `mark_dirty` call in `store_conversation`'s
   transaction and the triggers cover only the indirect writers. Record whichever
   way it goes.

Acceptance: `search.fts.cli` loses the drift audit (the 420-500 ms vs 59 ms gap
between CLI and in-process search is almost entirely this), `search.fts`
statement count drops, and the two mutation-outsider tests above pass.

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
- `ingest.noop` now takes one **untimed** pass over its copy before measuring.
  A copy of the anchor has never recorded its derived-tier state, so the first
  pass pays the one-time upgrade rebuild; measuring that as "no-op" made the
  scenario report the upgrade, not the steady state. Pre-S2b code rebuilt either
  way, so the earlier baseline is unaffected.
- The CLI `search` path used to pay the `fts-stale` drift audit (dispatch runs
  caveat producers) while the in-process `search_view` did not — audit finding
  #3. **Fixed by S2a**: the caveat reads the one-row `derived_state` flag and
  runs the anti-joins only when it is dirty or absent. The remaining
  `search.fts.cli` vs `search.fts` gap is CLI process start, not the audit.
- Upgrading an existing database installs the tripwire on the first **write**
  open (any `ingest`, `tag`, or a `search` that captures a search-log row) and
  re-derives the flag once there. Until then every search runs the old audit —
  decision 5's "first search after upgrade pays one reindex", on the lazy path.
- Cold page cache roughly doubles-to-quintuples every number here. State whether
  a measurement was warm; the 440k baseline records both.
