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
5. **The deploy runs ahead of the clients.** The server image is built from
   `main` on every push touching `src/`, `pyproject.toml` or `uv.lock` and rolled
   out automatically; clients `uv tool`-install release tags. So the skew that
   matters is *a HEAD server receiving last-tag slices*, and that direction is
   the one `tests/test_version_skew.py` pins. The server image is
   `python:3.13-slim` with `.[serve]` only (no embeddings), 2 cores, 4 GB, shared
   with five other services: the 7.8 GB database never stays cached, so **cold
   is the server's reality** — report cold first, warm only as a contrast.
6. **S7 stays out of `api/stats.py`.** The user's `ui/sieve` branch (merging
   after this campaign) also edits that module, so the stats work belongs in the
   storage/query layer (`storage/queries.py`, `storage/usage_rollup.py`) where it
   can, with `api/stats.py` changing only if a signature forces it.
7. **The stats cache's witness is file-level** (`siftd.db` + `-wal`, mtime+size)
   because a *content* fingerprint of a 7.8 GB file is impossible to get cheaply
   and `PRAGMA data_version` cannot be compared across processes. The cost of
   that choice is one recompute per checkpoint (the WAL truncates; the main file
   moves), measured and accepted.
8. **S2 dirty-layer migration is create-if-missing, not a schema bump** (decided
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
| S2a | FTS dirty tripwire (`storage/derived_state.py`, doctor, tests) | **merged** (`4a9aa3da`) |
| S2b | delta-maintained rollups | **merged** (`d438c4ed`) |
| S3 | vector loader: stream, `chunk_events`, mmap sidecar, masking, determinism | **merged** (`9f5ae5e4`) |
| S4 | quantization spike → decision | **merged** (`060447c5`): spike + **DEFER** (quantization) |
| S3b | review follow-ups: sidecar tombstones, rollup flag generation, in-place v2→v3 | **merged** (`1d315b43`) |
| S3c | cache validity across processes, identity covering index, committed-only `touched`, server baseline | **merged** (`9a16cb46`) |
| S6a | the server around the merge: push off the loop, scheduled stats cache, O(1) planner stats | **merged** (`c2a3d2dd`) |
| S6a-gate | release gate: WAL witness for the stats cache, upgrade rehearsal, version skew, SQLite 3.46.1 lane | **merged** (`41a0cbbe`) |
| S6b | scope the merge: per-row parent/owner probes, generated FK channel, FTS prune skip | **merged** (`f543b928`) |
| S7 | the stats calculation: derived tier for counts and tool fan-out; ingest stops warming the cache | **merged** (`9b0b4969`) |
| S7b | upgrade reads: column probes + a real 0.14.0 fixture across the read surface | **merged** (`95fd45ac`) |
| S8a | search at server scale: paged recall, tag-chip index, statement/plan pins | **merged** (`8da5776b`) |
| S8b | the FTS prune: rowid-addressed, self-checking, one-time realignment | **merged** (`c36a0737`) |
| S8c | the realignment moved off the read path; search logging lean, default off | **merged** (`067b9630`) |
| S5 | per-run lookup memo (batched `executemany` + batch commits deferred, sized) | **merged** (`ae6dd3ad`) |
| wrap-up | memory curve, push curve, the 13 s list, `orjson` verdict, re-rank | **merged** (`c53bf2cc`) |
| S9 | pricing caveat scoped to the page: 13.1 s → 41 ms on a list page | **merged** (`59f16407`) |
| Pre-merge review, first batch | upgrade-safe stats reads and local cache refresh, SSH loading and push cancellation, trailing vector tombstones | **merged** (`2ebcbd89`) |
| Pre-merge review, closeout | collision-safe scoped FTS writes and bounded prune; dropped 22-trigger local-downgrade rollup witness (one-way local upgrade + 0.14.0 sync slices supported) | `2cbb6ff6`, simplified after `cd05c713` |

**Where to start, for a fresh reviewer:** the wrap-up section's VM-sizing table and
recommendation, then the re-rank (what is taken on vs declined and the number that
decided each), then S9 for the last behavioural change. Everything measured is in
`bench/runs/wrapup/sweep.jsonl`; the anchor is pristine and guarded, and the mutated
evidence copy is kept beside it.

### Pre-merge review: fixes and integrated verification

The review found failures at boundaries between slices that a correct steady-state
answer did not exercise. `2ebcbd89` makes stats fall back to raw data when the
new tier is unpopulated, refreshes stale standalone CLI caches, and notices a
*completed* 0.14.0 rebuild of a newer stats table. The same merge repairs SSH
loading in a fresh process, keeps an active push serialized through upload cleanup
after request cancellation, and trims trailing dead vectors from an identity-mapped
sidecar. The combined base and serve lanes passed. These are campaign commits,
not a deployment.

Three acceptance cases distinguish the rest of the review from the original slice
measurements. Use disposable databases; none needs the production anchor:

- Build a one-conversation slice with the **released client**, using the
  conversation owning the first FTS document in `tests/fixtures/v014/v0.14.0.db`.
  Push into an untouched copy of that fixture and repeat the push. Check HTTP
  status, public statistics, and all surviving indexed documents. On `2ebcbd89`
  the first push returned HTTP 500 before its end-of-merge realignment. With
  `2cbb6ff6` both pushes returned 200; all indexed documents and statistics
  agreed with the pre-upgrade data, and the target passed `foreign_key_check`.
- **Decision on local mixed-version writes (review finding #4):** `b793b9e4`
  prototyped 22 SQLite triggers across 11 tables, a 3-state `dirty` flag
  (`0/1/2`), and a `maintains_tool_stats` sentinel column solely to support a
  0.14.0 binary locally co-writing a HEAD-upgraded database file at schema v16.
  Because production skew is 0.14.0 clients pushing/pulling sync slices (not
  downgrading and co-writing a local DB), that machinery was removed: schema
  version stays at 16 for sync compatibility, upgrade-time write-opens mark
  `rollups` dirty and fall back to raw stats until maintenance completes, and
  running 0.14.0 directly against a locally upgraded DB is explicitly
  unsupported (`siftd doctor` / `siftd ingest --rebuild-rollups` recovers it).
- Measure the **entire** `delete_conversations` call for an aligned conversation
  as unrelated index rows grow, not the guarded DELETE alone. With 0, 10k and
  100k unrelated text rows in the released fixture, the old closure performed
  about 5k, 265k and 2.6M SQLite VM steps, respectively. The leftover query
  accounts for the linear growth hidden by the original 1 ms measurement. With
  `2cbb6ff6`, four same-connection samples per size stayed at ~4.4k–5.7k VM
  steps at **all three sizes** (SQLite 3.53.1); with the stats witnesses in
  place this was ~4.7k–6.2k, still independent of unrelated index size.
  Misalignment still deliberately pays for the ownership-checked scan; this
  bound is for the healthy path.

- **Decision on stats cache (review finding #6):** With rollups bringing the
  local sweep to ~31 ms warm, the on-disk JSON stats cache (`stats*.json`) and
  background refresh thread were replaced by a process-local per-`(db, owner)`
  in-memory cache (`get_cached_stats` / `invalidate_stats_cache`) stamped with
  the `(db, -wal)` witness. Standalone CLI `siftd db stats` delegates to a
  running server or computes directly without writing cache files; `serve`
  invalidates in-memory on push/tag.

## Findings outside perf (for the user)

- `siftd db pull` and `siftd db slice` do not copy `conversation_owners`
  (`_populate_slice`'s whitelist stops at tag_assignments), so a pulled backup
  loses ownership and a pull-based mirror reports everything as unowned. Whether
  that is intended — ownership as a server-local fact rather than data — is the
  user's call; it is not a performance matter and is not fixed here.

## Next slices, in order

The user reordered after S6a: this is a perf build, not a release. The brief for
each is below, with the baselines measured so far. One slice per turn, same
protocol (branch → `./dev check` → commit → `--no-ff` merge → delete → re-check →
state-doc handoff → report).

### S6b — landed: a push is proportional to the slice, not to the target

#### What was wrong, statement by statement

`bench/merge_scope.py` (new, `./dev perf-merge`) traces every statement of a
`merge_database` call rather than bucketing them, because the S6a-era buckets
lied: the `eligible_convs` bucket matched every statement that *mentioned* the
temp table, so the eight child inserts hid inside it. Per statement, a
one-conversation push into the anchor, before:

| statement | cold | warm | why it was corpus-sized |
|---|---|---|---|
| `INSERT … tag_assignments` (fan-out) | 11.2 s | 10.9 s | four `OR` branches, three of them `IN (SELECT id FROM main.events WHERE conversation_id IN …)` |
| `INSERT … event_response` | 7.6 s | 0.78 s | same predicate, one full scan of `events` |
| `INSERT … event_tool_call` | 0.74 s | 0.76 s | idem — cost this even with **zero** slice rows, because the scan came first |
| `INSERT … event_content` | 0.81 s | 0.79 s | idem |
| `PRAGMA foreign_key_check` | 5.8 s | 4.7 s | every table in a 7.8 GB database |
| `SELECT … FROM main.conversations` (`_eligible_convs`) | 20.7 s † | 4.4 s † | the set of eligible conversations, materialised on every push |
| `CREATE TEMP _pre_merge_conv_ids` + diff | 50 ms | 6.7 ms | a copy of every conversation, to count what landed |
| `content_fts` prune | 2.7 s | 0.14 s | FTS5 `conversation_id` is UNINDEXED, so any predicate scans the index |
| `SELECT COUNT(*) FROM content_blobs` ×3 | 240 ms | 4 ms | counting what an `INSERT OR IGNORE` just did |
| rollup `INSERT INTO usage_by_conv_model` | 12-20 s | ~10 ms | one-time tier build (S2b's delta handles the rest) |
| `ANALYZE` | 11-17 s | none | one-time, S6a's policy |

† The bucket these came from also contained the child inserts, so treat the
figure as "the temp table plus whatever the filters cost", not the table alone.
That mis-attribution is why the bench now reports per statement.

#### What replaced it

* **Parent existence + owner guard, asked per row.** `conv_exists(x)` /
  `event_exists(x)` are `EXISTS (SELECT 1 FROM main.<parent> WHERE id = x)` — one
  primary-key probe per slice row — and the owner guard is *inside* that probe
  (`conversation_owners` is keyed on `conversation_id`, so "owned by this pusher"
  and "owned by nobody" are the same lookup). The temp table of every eligible
  conversation is gone: it was a copy of `main.conversations` built to answer a
  question two index lookups answer per row. `owner_scoped` is now also skipped
  outright when `conversation_owners` is empty — the rule evaluated once instead
  of once per conversation, not a shortcut around it.
* **The tag fan-out asks the same question per row** (a `CASE` over
  `target_kind`, each branch an `EXISTS`), instead of four set expressions over
  `main.events`/`event_content`.
* **The rollup scope and the stale-match join drive from the slice**
  (`CROSS JOIN`, which pins the order). Left alone the analyzer scanned
  `main.conversations` and probed the slice for each row.
* **The FK channel is generated from a declaration.**
  `_FK_COVERAGE` lists, per table the merge writes, the key column that comes
  from the slice and each FK column's parent; `_fk_violations` turns that into
  one `CROSS JOIN` + `NOT EXISTS` probe per dangling candidate. `PRAGMA
  defer_foreign_keys` stays on, so COMMIT remains the backstop for anything the
  declaration misses — a miss rolls the push back, it does not corrupt it.
* **Counts come from the statements** (`changes()`) instead of counting the
  table before and after.
* **The FTS prune is skipped when there is nothing to prune.** A conversation
  new to the target has no index rows; a replaced one had them removed by the
  delete that replaced it. Only a conversation present under the same id — the
  case whose re-insert would duplicate — still prunes.
* **The FTS insert drives from the scope table** (`_scoped_relations` in
  `storage/fts.py`), so `events` is reached through
  `idx_events_conversation_kind` on any database size. It used to depend on the
  analyzer choosing that; on a small database it chose `event_content` instead
  (the plan test caught it).

#### Numbers (server anchor: 21,094 conversations, 7.8 GB, cold = pages evicted)

| scenario | before cold | after cold | before warm | after warm |
|---|---|---|---|---|
| Δ=1, new conversation | 28.0 s | **90 ms** | 17.4 s | **34 ms** |
| Δ=1, new, owner-scoped | 27.4 s | **63 ms** | — | — |
| Δ=100 new | 28.4 s | **0.27 s** | 18.7 s | **0.14 s** |
| Δ=1000 new | 30.2 s | **1.28 s** | 21.5 s | **0.75 s** |
| Δ=1000 new, owner-scoped | 30.0 s | **1.01 s** | — | — |
| Δ=1, replacing a grown conversation | 28.3 s † | **0.19 s** | 18.3 s | **0.19 s** |

† the first push of a run also builds the derived tier (rollup rebuild +
`ANALYZE`); the "before" figure is the steady-state one. First-push numbers:
34.6 s cold (was 52.8 s), 38.4 s owner-scoped (was 53.1 s) — the
remainder is the one-time tier build and `ANALYZE`, both reported by S6a.

Statement counts did not move (946 → 980 for Δ=1; 62,052 → 62,086 for Δ=1000):
the same statements, each one now starting from the slice. The count is what the
test pins, because it is deterministic where the timings are not.

#### The yardstick: `store_conversation` on the same conversation

`siftd ingest` of one conversation into the same copy: **9.05 s cold, of which
8.4 s is the stats sweep** S6a schedules inside `run_ingest` (`fetch_top_tools`
6.3 s + two `COUNT(*) FROM events` at 2.1 s) — that is S7's target, not the write
path. The ingest write path itself is ~0.65 s cold / ~0.35 s warm, which a scoped
push (90 ms / 34 ms) is now **faster** than: it does not re-project pricing, walk
the scanner or refresh stats. So the design option the brief held in reserve —
"push conversations as records and store them through the ingest path" — is not
needed, and was not built.

#### The owner-scoped path, and what the anchor was hiding

The anchor is a *pull*, and `_populate_slice` does not copy `conversation_owners`
— so a pulled database says "nobody owns anything" and every push through it took
the unscoped path. **That is a real fidelity gap in `db pull`/`db slice`, not a
bench artefact**: an ownership-aware local mirror of a team server cannot be built
from a pull. Out of scope here (it needs a decision about whether ownership is
data or a server-local fact), recorded as a deferral.

To measure what the server actually does, `bench/merge_scope.py --owners`
populates the anchor copy the way production looks (94% the pusher, 4% a second
tenant, 2% unowned) and pushes with `user_id`. Those rows are in the table above;
the scoped path is not slower than the unscoped one (63 ms vs 90 ms at Δ=1 —
fewer eligible conversations to insert into).

#### The other per-push items from the audit

* **`O(C)` temp-table diff** — gone; the created set is two anti-joins over the
  slice.
* **The blob copy that discarded every conflicting row** — the copy is still
  `INSERT OR IGNORE` (dedup is the point), but the three `COUNT(*)` scans around
  it are gone; the delta and the GC count come from `changes()`.
* **The write-opens** — unchanged and not corpus-sized: one open for the merge,
  one post-commit for the derived-tier repair and planner stats (2.1 ms each).

#### Deferrals from this slice

- **The `content_fts` prune is still Θ(index)** (2.7 s cold / 0.14 s warm when it
  runs, i.e. for a same-id re-push, and again inside the delete that replaces a
  conversation). `conversation_fts.conversation_id` is FTS5 UNINDEXED, so no
  predicate over it can be cheap. The fix is an external-content FTS table keyed
  by `event_content.rowid`, which makes the prune a rowid `IN` — an index
  redesign with a migration, and it belongs with S8 (keyword search), which is
  going to touch the same table.
- **`db pull` does not carry `conversation_owners`** (above).
- **A same-id, non-replacing push re-indexes the conversation's whole scope**
  (that is what makes the prune necessary). Rare — a grown session arrives under
  a new ULID and is replaced — but it is the one remaining shape where a push
  pays for content it did not add.

#### The brief this slice answered

### S6b, original brief — scope the merge, against `store_conversation` as the yardstick

A push still spends its time inside `merge_database`, and the audit's five items
are all still open. Cold push into a fresh 21,095-conversation copy, S6a-era
numbers (`bench/server_scale.py servepush`, 3.46.1), first push / second push:

| bucket | first (creates the tier + one ANALYZE) | second |
|---|---|---|
| `_eligible_convs` (owner scoping, 31 stmts) | 20.7 s | 4.4-5.1 s |
| rollup `INSERT INTO usage_by_conv_model` | 13.5-22.4 s | ~10 ms (S2b delta) |
| `INSERT OR IGNORE … tag_assignments` fan-out | 11.8-14.1 s | 2.3-2.7 s |
| `PRAGMA foreign_key_check` | 5.5-14.1 s | 3.2-7.9 s |
| `INSERT OR IGNORE … event_response` | 7.2-8.7 s | — |
| FTS delete/content scan | 0.2-2.9 s | — |
| bounded `ANALYZE` (first push only) | 6.8-9.0 s (up to 32 s standalone cold) | none |
| write-open | 2.1 ms | — |

**The yardstick the user asked for:** time the *same conversation* through
`store_conversation` (the ingest write path — `server.ingest.one` is 309 ms warm,
1,135 ms for the whole no-op ingest) **cold and warm**, and compare a scoped push
against it. If a scoped merge cannot get near it, write up "push conversations as
records and store them through the ingest path" as a design option — with the
numbers — and **do not build it** in this slice.

### S7 — the stats calculation

`get_stats` is 26 statements and 1.0-1.3 s at 21k conversations. `fetch_top_tools`
is ~70% of it (680-1,045 ms: `SCAN e` over 1.8M events, a per-row probe into
`event_tool_call`, no `tool_call(tool_id)` index, two temp b-trees), and the three
`SELECT COUNT(*) FROM events WHERE kind = …` are 75-150 ms each. S6a's leads:
drop the `events` join in the unscoped case (every `event_tool_call` row belongs
to a `kind='tool_call'` event by construction — verify first) and add a
`(tool_id)` index. Both change what the number *means*, so they want their own
slice. Keep it in the storage/query layer (decision 6).

### S7 — landed: the statistics sweep reads the tier, and ingest stops paying for it

#### What it cost, and why it was not just the dashboard

`bench/stats_cost.py` (new, `./dev perf-stats`) traces the sweep per statement.
On the server anchor, cold (the server's reality — 7.8 GB never stays cached) and
warm:

| statement | cold | warm |
|---|---|---|
| `fetch_top_tools`: `events` ⨝ `event_tool_call`, grouped | 7,948 ms | 599 ms |
| `COUNT(*) FROM events WHERE kind = …` ×3 | 3,928 ms | 199 ms |
| workspace rollup | 167 ms | 4 ms |
| harness counts | 11 ms | 3 ms |
| everything else (21 statements) | ~5 ms | ~2 ms |
| **sweep** | **12,010 ms** | **817 ms** |

The same sweep, **owner-scoped** (which is what `/api/v1/stats` runs for a signed-in
server user, and what a push invalidates):

| statement | cold | warm |
|---|---|---|
| `COUNT(DISTINCT etc.tool_id)` over the owner's tool calls | 5,728 ms | 435 ms |
| `COUNT(DISTINCT m.name)` over the owner's responses | 3,090 ms | 1,081 ms |
| `SELECT DISTINCT` model names, same source | 876 ms | 871 ms |
| `fetch_top_tools` (joins do not disappear when scoped) | 5,643 ms † | 519 ms |
| **scoped sweep** | **10,208 ms** | **2,556 ms** |

† measured separately; the scoped sweep total overlaps these statements.

So the server's dashboard paid ~2.5 s warm per load after a push, and every
client's `siftd ingest` paid a sweep it had no use for.

#### The semantic question first: is the tool-call join load-bearing?

`fetch_top_tools` filtered `e.kind = 'tool_call'` while joining the child to its
event. Dropping the join is only sound if every `event_tool_call` row's event is a
tool-call event. Answer:

* **The schema does not say so.** No CHECK can reference another table, and there
  is no trigger; `event_tool_call.event_id` has a plain FK to `events(id)`.
* **Both writers do.** `store_tool_call` (ingest) inserts the event with
  `kind='tool_call'` and the child row with the same id in one call, and the
  migration backfill does the same. Merge copies rows; adapters produce
  `Conversation` records and go through the same writer.
* **The data agrees.** On the anchor: 690,361 child rows, **0** with a parent of
  another kind, **0** orphaned, **0** `kind='tool_call'` events without a child,
  **0** NULL `tool_id`s.

Conclusion: the join's kind filter was a tautology *given the writer*, not given
the schema — so the cheaper read is a semantic change that is safe because the
writer guarantees it, and the guarantee is now tested rather than assumed
(`tests/test_stats_tier.py` compares the derived answer against the event-table
query, which stays in the code as `_fetch_top_tools_raw` to be that oracle).
The schema still does not enforce it; adding a trigger to enforce it would cost a
write on every tool call and a schema version, so it is declined.

#### (a) indexes vs (b) maintained counts — measured, and (b) won

**(a) two indexes** (`event_tool_call(tool_id)`, `events(kind)`), measured cold on
a copy of the anchor:

| | build (cold) | disk | effect |
|---|---|---|---|
| `idx_event_tool_call_tool` | 3.7 s | +24 MB | top-tools *without* the join: 8,663 → 35 ms cold, 612 → 25 ms warm |
| `idx_events_kind` | 7.0 s | +31 MB | the three kind counts: 3,928 → 51 ms cold, 199 → 41 ms warm |

But: with the join kept, the tool index does nothing (6.6 s cold); with both
indexes the whole sweep is still **6.34 s cold / 637 ms warm**, because
`fetch_top_tools` — 70 % of it — only benefits together with the semantic change;
and **neither index helps the owner-scoped form at all** (the owner is a property
of the event, so the plans do not change: 5.6 s cold / 0.52 s warm, and the two
`COUNT(DISTINCT …)` statements are untouched). The scoped form is the server's.

**(b) derived counts** — chosen:

* `tool_usage_by_conv(conversation_id, tool_id, uses)` — one row per
  (conversation, tool), maintained by the same delta and the same `rollups` flag
  as the usage rollups (`storage/tool_usage.py`). 55,336 rows on the anchor
  (690,361 tool calls), so the fan-out is now a 55k-row aggregate.
* `conversation_stats.tool_call_count` — the third kind count joins the two it
  already had, computed in the same per-conversation pass.
* The three kind counts are `SUM(...)` over `conversation_stats` (21k rows).
* The scoped model list and count read `usage_by_conv_model` (the ledger's grain,
  19,731 rows) instead of joining every one of the owner's response events.

Cost of (b): a one-time tier rebuild on upgrade, and two extra statements per
*touched* conversation in every write. Measured: the rebuild is **19.2 s cold** on
the anchor, of which the new table is **3.1 s** (`usage_by_conv_model` 15.0 s and
`conversation_stats` 1.0 s were already paid); the write-path delta is two
statements on the conversations a write touched, i.e. nothing a push of one
conversation would notice (S6b's push stayed at ~90 ms cold).

Owner scoping is answered without an owner column: `tool_usage_by_conv` is keyed
by conversation, and the scoped read filters by the row's conversation through
`conversation_owners`. Deliberately not keyed by owner — the receive path stamps
ownership *after* the merge has written the tier, so a stored owner would go stale
the moment a conversation is claimed.

Grain caveat, stated: the scoped model list is now at the *billed* model (the
ledger's grain) rather than each response's selected model. On a corpus without
per-response billing overrides the two sets are identical — verified on the anchor
(19,731 conversation/model pairs each way, 0 differing) and pinned by a test — and
where an override exists, the ledger's token attribution and the model list now
agree instead of disagreeing.

#### After

| | before | after |
|---|---|---|
| sweep, unscoped, cold | 12,010 ms | **268 ms** |
| sweep, unscoped, warm | 817 ms | **31 ms** |
| sweep, owner-scoped, cold | 10,208 ms | **567 ms** |
| sweep, owner-scoped, warm | 2,556 ms | **216 ms** |
| statements, unscoped / scoped (plannable) | 21 / 21 | **23 / 26** |

The scoped remainder is `COUNT(DISTINCT …)` and the workspace rollup over 21k
conversations and 55k tool rows — conversation-grain work, three orders of
magnitude below the event tables, and the sweep's own cache (S6a) means it runs
once per push per owner.

#### `run_ingest` no longer warms the cache

With the sweep at 31 ms warm, the warm-up cost more than the reader it spared: a
one-conversation ingest was **295 ms warm, of which 245 ms was the sweep**. Ingest
now leaves the cache alone (**32 ms** warm end to end) and the reader computes it
on demand (`serve` still schedules its own refresh off the write path). Cold, the
ingest number is dominated by the one-time `ANALYZE` S6a schedules, not by stats.

#### Tests

`tests/test_stats_tier.py` (12): the derived counts, top-tools (unscoped and per
owner) and the scoped model set equal the raw queries they replaced; a database
without `tool_usage_by_conv` falls back to the event tables; a database without
the count column rebuilds the whole tier instead of serving zeros; doctor's status
counts see all three projections and a raw write shows up as a mismatch; the sweep
plans no corpus-sized scan (with the conversation-grain tier explicitly exempted
and the reason stated) and its statement count is pinned (23 unscoped, 26 scoped).

#### Deferrals from this slice

- **`siftd db pull` / `db slice` do not copy `conversation_owners`** — found while
  checking what the anchor represents (see Findings).
- **`fetch_top_tags`** (`tag_assignments`, 272k rows) is index-driven and 3 ms
  warm; left alone.
- **The schema still does not enforce "a tool-call child belongs to a tool-call
  event"** — a trigger would enforce it at a write cost on every tool call; the
  equivalence test is the cheaper guard until something needs the constraint.

### S7b — landed: a read may arrive before the first write

S7's derived reads probed for the *table* and then named a *column* that 0.14.0's
`conversation_stats` does not have. On a read-only open of a real released
database that is a traceback, not a slow answer:

```
has column: False
prompts 64927      responses 1045146      tool_calls  ERROR: no such column: cs.tool_call_count
```

`_fetch_event_kind_count` now probes the **column** (`has_conversation_stats_column`,
one `PRAGMA table_info`, O(1)) and falls back to the event table when it is absent;
`rollup_sync_status` (which `doctor` runs on read-only opens) reports
`stats_tool_calls=None` rather than summing a column that is not there. Every other
derived read S7 added already probed its table (`tool_usage_by_conv`,
`usage_by_conv_model`) and falls back the same way.

**Why the S6a-gate rehearsal missed it:** it ran before S7 landed, and it rehearsed
a *pull* of the server's data — a copy already written by a newer build, so every
create-if-missing had already happened. A rehearsal cannot cover a slice that does
not exist yet; the fixture can cover the class.

#### The fixture: a real 0.14.0 database

`tests/fixtures/v014/v0.14.0.db` (460 kB, 3 conversations / 9 prompts / 9 responses
/ 9 tool calls) was built by the **released** 0.14.0 from PyPI, not by this code —
see its README and `make.sh`. Its point is what it *lacks*: no `derived_state`
table, no `planner_stats`, no `tool_usage_by_conv`, a `conversation_stats` without
`tool_call_count`, and none of the fts-dirty triggers. A fixture built by the
current code cannot have those absences.

`tests/test_upgrade_reads.py` (13) opens a copy **read-only** and drives the read
surface before any write: statistics unscoped and owner-scoped, listing, `show`,
keyword search, the `fts-stale` caveat (which must fall back to the exact
anti-joins, since there is no flag to read), `doctor`, and then asserts the reads
did not migrate anything into existence. A serve-marked class runs `/api/v1/stats`,
`/api/v1/conversations` and `/dashboard` against the same copy. Then one write, and
the answer must equal what a database built from the same corpus by this code
reports — counts, top tools (names and counts), models, token coverage. Verified
failing before the fix: the three stats reads fail, the other ten pass.

#### Rehearsal at HEAD, on a fresh copy

`bench/release_rehearsal.py upgrade` now refuses a workdir it has already used —
the stale-copy trap caught while re-running this (a leftover copy from the S6a-gate
run reported a "first write" that was the second). Numbers, cold, on a pristine
copy of the server anchor:

| step | S6a-gate | HEAD |
|---|---|---|
| first `/api/v1/stats` (un-upgraded tier, raw fallback) | 6.1-6.9 s | 5.6 s |
| first `/api/v1/conversations` | 13.1 s | 18.0 s (page-cache variance) |
| first push (builds the tier, then merges) | 39-41 s | **54.5 s**, +8.2 MB |
| second push | 8.2-9.0 s | **1.3 s** |
| scheduled stats refresh | 884-896 ms | **34 ms** |
| cached `/api/v1/stats` | 8.2 ms | 5.6 ms |
| worst health gap during any step | 76 ms | 162 ms |

The tier rebuild is what the first push gained (~19 s cold, of which the tool table
is 3 s), and S6b is what the second push lost. Health stayed off the loop
throughout: 162 ms worst gap against a 10 s container timeout.

### S8a — landed: the recall path stops reading content, and the tag chips stop scanning

#### What the 6,352 statements actually were

The audit's "6,352 statements per query, a per-hit loop" was a misdiagnosis, and
the trace says so plainly. For `search_view("error handling", mode="fts")` on the
server anchor, 5,823 of the 6,355 statements were FTS5's own
`SELECT sz FROM content_fts_docsize WHERE id=?` — **one per matching row**, because
bm25 scores every candidate and each score needs that document's length. Another
50 read `content_fts_content` (the returned rows, for `snippet()`). Our own code
issued ~430, and almost all of those were the create-if-missing write-open that
`_capture_search` pays when search logging is on.

So the count is O(matching rows) — a function of the query's selectivity (and the
index), not of the corpus and not of the limit — and it is the floor for exact
bm25. What we *can* change is how much content has to be read to answer, and that
is where the recall path was burning itself.

#### The recall path (audit #14): `GROUP BY MIN(rank)` read the index's content

`SELECT conversation_id … GROUP BY conversation_id ORDER BY MIN(rank) LIMIT n` is
the direct expression of "best hit per conversation", but `conversation_id` is an
FTS5 **UNINDEXED** column: reading it means fetching that row's content from
`content_fts_content` (307 MB on the anchor). Grouping therefore read the content
of *every match*. Head to head on the anchor, one common two-token query (5,823
matches):

| shape | cold | warm | statements |
|---|---|---|---|
| `GROUP BY conversation_id ORDER BY MIN(rank) LIMIT 80` | 1,324 ms | 29.2 ms | 11,587 |
| paged `ORDER BY rank LIMIT 320`, de-duplicated in `_fts5_conversation_ids_ordered` | **147 ms** | **9.0 ms** | **6,132** |

Same conversations, same order, same distinctness (the oracle in
`tests/test_search_scale.py` compares against the grouped query). A rare term is
unchanged: 11 statements either way, 2.6 → 0.0 ms.

#### `enrich_tags` scanned every tag assignment

`WHERE ta.target_id IN (…)` cannot use the index it has, `(target_kind, target_id)`
— a leading-column miss — so attaching chips to ten hits read all 272k tag rows:
**82 ms** of a 216 ms search. Adding `target_kind IN ('prompt','response',
'tool_call','exchange')` makes it index-driven (ULIDs are unique across tables, so
the predicate can only exclude rows that could never match a chunk's `event_id`).

#### After, on the server anchor

| | before | after |
|---|---|---|
| `search_view("error handling")`, cold | 1,159 ms † | 390 ms |
| `search_view("error handling")`, warm | 216 ms | **43 ms** |
| `search_view("zeugma")` (rare), cold | 138 ms † | 150 ms |
| `search_view("zeugma")`, warm | 29 ms | 26 ms |
| `fts5_recall_details("error handling", 80)` | 1,324 ms cold / 11,587 stmts | **147 ms / 6,132** |

† measured before the change on the same anchor, page cache cold between runs.
Rare-term numbers are unchanged by design: with no matches there is nothing to
read.

#### Pinned, not measured

`tests/test_search_scale.py` (8): the paged recall equals the grouped oracle;
the result limit is respected and conversations are distinct; a no-match query
says so; our own statement count does not grow with the corpus (8 vs 40
conversations, identical) and grows with `n` at a bounded slope; FTS5's own
statements are bounded by `matches + 400`; and no statement of ours scans a corpus
table **except one, asserted by name** (`test_the_exemption_is_the_one_recorded_scan`).

#### Deferrals from this slice

- **The derivative-tag default materialises every conversation id.** Excluding a
  few hundred derivative conversations builds the set of all 20,668 remaining ids
  (one `SCAN conversations`, ~12 ms, plus a 20k-element set) and then post-filters
  a `n*5` window. The fix is to pass an *exclusion* through `resolve_candidates`
  into the vector path, whose `conversation_ids` argument is an include-set — a
  type change in the filter contract, not a query tweak. It is the single exemption
  the plan test allows, and the test fails if a second appears.
- **`search_view` write-opens when search logging is on** (`_capture_search`), which
  costs the create-if-missing chain (~250 statements) plus a write lock on a read
  path. Logging is config-gated and the cost is O(1), so it is only listed here.

### S5 — landed: per-run lookup memo (the rest of the batch is sized, not built)

**Measured first, at HEAD, because S6b-S8c changed the store path.** The audit's
number (390,974 statements for a 2,020-file/80k-event export, ~7 per event, 4.62 s of
store) does not transfer: its corpus is not on disk, so the shapes here are its
100-transcript cousin (`bench/ingest_batch.py`, whose corpus is built from the v0.14
fixture transcripts).

| shape | before | after |
|---|---|---|
| 100 transcripts, fresh DB, warm (3 runs) | 9,050 stmts / 213-220 ms | **8,254 stmts / 210-235 ms** |
| one conversation, fresh DB, warm (3 runs) | 816 stmts / 37-45 ms | **812 stmts / 46-49 ms** |

Where the statements actually are, per 100 transcripts (300 conversations, 900
events, 1,900 content rows):

| statements | shape | reducible by |
|---|---|---|
| 1,900 | `INSERT INTO event_content` (one per block) | `executemany` |
| 900 | `INSERT INTO events` | `executemany` |
| 600 + 600 + 310 + 107 | FTS5's own internal writes | **nothing** (one per row) |
| ~800 | model / tag / harness / provider lookups | **per-run memo — landed** |
| 300 + 300 | `event_response`, `event_tool_call` | `executemany` |

So the landed part removes the ~800 lookups (8.8% of statements) and **buys no
measurable wall time warm** — they are indexed SELECTs at ~15-20 µs. Reported that way
rather than as a win: the store's remaining cost is the per-row inserts, which is
`executemany` work, and the batch-commit work (fsync amortisation) that only shows on
a cold or fsync-bound run. Both are the deferred remainder of T1-4, sized below.

The memo is `_Run.lookups` (`(table, name) -> id`), threaded through
`store_conversation` → harness/provider/model/tag resolution. `tests/test_ingest_lookups.py`
holds both halves of the contract:

* **the stale-id problem, shown before it is fixed** — a model created inside a
  savepoint, the savepoint rolled back, and the memo still answering with an id whose
  row is gone; a write that trusts it fails only at COMMIT with an `IntegrityError`
  (deferred FKs mention it that late, and only where the declaration covers the
  column). So the answer is not a rename or a check: every rollback in the ingest
  loop drops the memo (`_invalidate_lookups`), and the test proves the next lookup
  re-creates the row with a fresh id;
* **the saving** — a reparse of the fixture corpus resolves each model/tag once per
  run, not once per event (pinned counts, not timings).

Known residue, measured not hidden: harness resolution is still per source in the
plan/lookup helpers (`_find_target`, `_plan`, `_parent_conversation_exists` call sites
that have no `_Run`), 5 lookups for a 3-file corpus. Threading the memo there is a
mechanical follow-up with no transaction risk.

**Deferred, with the numbers above as its budget: `executemany` + batch commits.**
The design the audit asks for, and the reason it is not in this slice:

* `executemany` per table per conversation (buffer the rows `insert_event` /
  `insert_event_content` build, flush once at the end of `store_conversation`) —
  ~3,700 of the 8,254 statements, zero transaction-boundary risk, since the flush
  lands inside the same conversation's transaction;
* one commit per N files instead of per file, with the `ingested_files` row in the
  same transaction as the file's content (it already is — `_ingest_file` writes both
  then commits), and a **savepoint per file** so one poisoned file rolls back alone.
  That last part is why the slice needs its own turn: the DECLINE/LINK/SETTLE paths
  currently call `conn.rollback()` (which would discard earlier files in the batch)
  and would each have to become `ROLLBACK TO <file savepoint>`. N is chosen from the
  WAL size and the measured lock hold, not from throughput.

Nothing here changes a commit boundary: every file still commits its content *and*
its bookkeeping row together, so a kill re-ingests exactly the uncommitted files.

### S8c — the realignment moved off the read path, and logging went opt-in

S8b put the one-time rowid realignment in `open_database`, and every write-open
reaches it — including three that a *read* triggers: the search-log capture, the
clicked-signal capture, and `doctor`. Logging was still on by default at that point,
so an upgraded server's first web search would have paid a 1.26M-row FTS rebuild
inside the request, holding the write lock that pushes queue on.

Measured, and the numbers are the argument: on the anchor, rebuilding the index is
**29.7 s cold**; a search with logging on costs **525 ms** and leaves the claim
unproven; a click-through 12 ms; `doctor` 10.0 s of its own checks (pre-existing,
explicit diagnostic, not a request). Before the move, the first of those three paid
the 29.7 s.

So the claim is now established by **maintenance**: the tail of an ingest run,
merge maintenance, or an explicit `siftd db rebuild-fts` — the places where Θ(corpus)
is already accepted (the first push after upgrading runs 55 s → **110 s**, of which
the index rebuild is ~30 s and the rest is its write amplification: +33.5 MB against
+8.2 MB before). Until then the prune falls back to the scan: correct, slower, which
is what S8b's guard bought. A fresh database (or a `--no-fts` slice) records the
claim for free at creation — an empty index is aligned by definition — so no test
fixture and no new install pays a verification pass.

**Verify-instead-of-rebuild was measured and rejected.** An agreeing index still
costs a probe per indexed row (`event_content_id` is a column in the FTS table, so
it reads the index once and seeks content): **13.7 s cold** against 29.7 s to
rebuild — 2.2×, not the order of magnitude that would justify a second code path.
And on this anchor verification *fails* anyway: 319,898 documents for 1,264,847
content rows, so a verify-first design would pay 13.7 s and then rebuild.

`tests/test_upgrade_reads.py::TestTheRowidClaimIsNotEstablishedByARead` pins it on
the 0.14.0 fixture with logging **on**: a search, a click-through and `doctor` leave
`fts_rowids` unproven and the index untouched; the first ingest establishes it.

#### Ride-along landed: lean capture, default off

The user chose **lean + default off** over removing the feature, and it is no longer
just an upgrade hazard — with logging on, every search took a write-open (~250
statements and a write lock) to append one row.

* `storage/search_log.py::capture_connection` — a plain `sqlite3.connect(timeout=0)`
  with `busy_timeout = 0`, one table probe, then the caller's single insert. The full
  `open_database` remains as the fallback only when the side table is absent (a
  database this build has never written). `busy_timeout = 0` is the point: capture is
  best-effort, so a held lock skips the row instead of waiting behind a push. Both
  capture sites use it (search, and the clicked-signal in `api/conversations.py`).
  Pinned: a logged search takes **no write-open** and ≤6 statements on its capture
  connection.
* `search.log` defaults to **false** (`siftd config set search.log true` to opt in),
  with the schema help text and docs updated. `siftd search --history` with logging
  off still lists what was captured and says how to re-enable — it must not look
  like the history was lost. Existing `search_events` rows are untouched.
  Consequence to know: the web UI's click-through linkage is dark by default too —
  it depends on the same capture — which is consistent with opt-in, and worth saying
  in the docs for `serve` if it is not already.
* **Removing** the feature (the compat-ledgered key, `--history`, and the
  `search_event_id` plumbing in `html_fmt.py` that `ui/sieve` also edits) is a
  separate, non-perf slice after the campaign merges to main: it belongs in
  "Findings outside perf (for the user)", not on the perf board.

### S8b — landed: the FTS prune addresses rowids, and checks itself

The prune is the delete half of every *replacing* push. It addressed
`content_fts.conversation_id`, an FTS5 **UNINDEXED** column, so it read the whole
index. Measured on the anchor, one conversation's 1,035 content rows:

| prune | cold | warm |
|---|---|---|
| `DELETE … WHERE conversation_id IN (…)` (the scan) | **3,626 ms** | 134 ms |
| `DELETE … WHERE rowid IN (…) AND event_content_id IN (…)` | **1.0 ms** | 0.3 ms |

`content_fts.rowid` is now the `event_content.rowid` it indexes (`INSERT OR IGNORE`
with an explicit rowid; verified that FTS5 honours it — a duplicate rowid is
ignored, not inserted twice).

**The delete checks itself.** It only removes a row whose `event_content_id` is one
of *our* captured content ids, so a rowid that (through broken alignment) names
someone else's index row is left alone rather than deleted. If any of our rows
survive — the tell-tale of drift — the leftover count marks both the `fts` drift
flag and the new `fts_rowids` alignment marker dirty, and the repair path (a full
rebuild with explicit rowids) re-establishes both. Safety beats speed here: a
stale row costs a later rebuild, a wrongly deleted one is silent search corruption.
`tests/test_fts_prune.py` (8) misaligns the index deliberately and asserts a foreign
row is never lost, and that a lying marker still cannot reach one.

**How HEAD notices an old build.** The S2a dirty triggers live *in the database*,
so they fire under any build; 0.14.0 cannot clear a `derived_state` row it does not
know exists. `rowids_aligned()` therefore requires both the marker and a clean
`fts` flag — an old build's insert guarantees the flag is dirty, which both disables
the fast path (scan fallback, correct and slow) and schedules the rebuild that
realigns. `siftd db vacuum` drops the claim too: `event_content` has a TEXT primary
key, so `VACUUM` may renumber its rowids.

**The one-time realignment** happens on the first write-open after upgrading, on
the same write path that already rebuilds the derived tier: **32 s cold** on the
21k-conversation, 7.8 GB anchor (rebuilding 1.26M index rows), **11 ms** on every
open afterwards. It is skipped when the index is empty (a fresh database, or a slice
built with `--no-fts`), where alignment is true by definition.

Caveat recorded: the ledger-level proof that a 0.14.0 *delete* is safe against a
HEAD-aligned index was not exercised end to end (its ingest kept skipping my
fixture's replacement as a duplicate path) — but that is no longer load-bearing,
because the guarded delete does not rely on an old build having been correct: it
refuses anything it does not own and reports the rest.

#### Not landed this slice: search logging (user decision recorded)

The user chose **lean capture + default off** over removing the feature. It is not
in this slice: the leftover room went to making the prune green (forced-rebuild
ordering, the empty-index and `--no-fts` cases, the merge trace pins). What is
settled for the next commit: `_capture_search` and `_capture_open` take a plain
`sqlite3.connect(timeout=0)` + `busy_timeout 0`, one insert and commit, with the full
`open_database` only as the fallback when `search_events` is absent (so a held lock
skips the capture instead of waiting); `search.log` defaults to `False` with the
schema help text and docs updated to "opt in"; `siftd search --history` with logging
off still lists what was captured and says how to enable it; tests that assumed the
default opt in explicitly; a CHANGELOG line under Changed, since the default is
user-visible. **Removing** the feature (the compat-ledgered key, `--history`, and
the `search_event_id` plumbing in `html_fmt.py` that `ui/sieve` also edits) is a
separate non-perf slice after the campaign merges, and belongs in "Findings outside
perf", not on the board.

### S8b — the prune: design note (superseded by the landed section above)

The problem, unchanged: `content_fts.conversation_id` is FTS5 UNINDEXED, so the
delete that replaces a conversation — the server's most common push, a live session
re-sent — scans the whole index. Measured by the reviewer on `perf-merge push
--size 1 --mode replace --runs 2`: 188 ms warm total, **147.5 ms in one
`content_fts_content` range scan**; cold, one such scan was 2.65 s in S6b's Δ=1
measurements. Disk on the anchor (`dbstat`): `content_fts_content` 307 MB,
`content_fts_data` 87 MB, `event_content` 1,891 MB.

Three routes, and what was measured for each.

**(1) External content (drop the 307 MB).** Converted the anchor copy for real:
a view over `event_content` (because `text_content` is *derived* —
`json_extract(content, '$.text')` — not a stored column), then
`content='event_content_text', content_rowid='rowid'` and a 1.26M-row rebuild. It
works: 1,264,847 docs, matches unchanged. But:

- **`text_content` is computed, not stored**, so `snippet()`/`highlight()` would
  re-`json_extract` on every read, and the view has to be maintained forever (any
  future column becomes a view change).
- **Rollback is the open question.** The server image is `:latest` from `main`;
  the safety net is redeploying an older sha, and 0.14.0 refuses a newer
  `user_version`. Shape detection leaves the version at 16, so an old build *would*
  open the file. I tested 0.14.0's **insert** into the converted table on a
  synthetic copy (`uvx --from siftd==0.14.0`, v0.14.0 fixture): it did not error,
  indexed the new rows, and `integrity-check` passed — but *only because the FTS
  auto-rowids happened to keep pace with `event_content`'s*, which is luck rather
  than contract. The **delete** half (`DELETE FROM content_fts WHERE
  conversation_id = ?` after the content rows are gone) I could not exercise: my
  fixture's ingest kept skipping the replacement as a duplicate path. **So the one
  answer that decides this option — "does an old build silently corrupt the index
  when it deletes" — is still unmeasured, and until it is, external content cannot
  be called rollback-safe.**

**(3) Rowid alignment (keep the table's shape).** If each FTS row's rowid equals
its `event_content.rowid`, the prune is `DELETE FROM content_fts WHERE rowid IN
(<the conversation's content rowids, captured before the cascade>)` — FTS5 rowid
lookups, O(conversation), and the table definition never changes, so an old build
keeps working (slow, correct). The measurement that matters: **on the anchor the
two rowid spaces are already identical** — both 1,264,847 rows, `min/max` 1/1,264,847
each, and sampled rows name the same content row — because a pull appends to both
in lockstep. Nothing enforces it (the insert does not set rowids; today's index has
never lost an `event_content` row), so it is coincidence that survives only until
a replacement deletes content. Making it a contract means: insert with explicit
`rowid = ec.rowid`, rebuild with explicit rowids, and mark the alignment in
`derived_state` so a rebuild after an old build drifted it re-aligns.

**(2) Version bump.** The loud option: it makes a rollback fail *visibly* instead
of silently, at the cost of a migration pause on first open for everyone, and this
campaign has held `SCHEMA_VERSION` at 16 deliberately.

**Recommendation: (3), with (1) revisited only if the 307 MB matters later.**

- (3) keeps the file shape, so the rollback story stays "old build opens it and is
  slow", which is a property that can be *demonstrated* today (0.14.0's plain
  insert and delete are both valid on the plain table — that is what it does now).
- (1) needs the delete-compatibility experiment before it can be called safe, pays
  a permanent view for a derived column, and re-extracts JSON on every snippet.
- (2) is the fallback if (1) is ever chosen; it is not needed for (3).

Before building (3): verify `INSERT INTO content_fts(rowid, …)` keeps FTS5 happy
with explicit rowids under `INSERT OR IGNORE`/dedup, and that the one-time reindex
can be done lazily (marker + rebuild at the first write) — the same vehicle S7 used,
whose cost on the anchor is ~20 s cold for the whole tier and would be one FTS
rebuild (~11 s warm for 1.26M rows) here.

### S5 — ingest batching + the `orjson` shim

Unchanged from the audit: batch the per-row inserts in the ingest write path and
put `orjson` behind a codec shim (importable → use it, else stdlib), measuring the
delta before making it load-bearing (decision 2).

## Wrap-up

Measured on a copy of the production anchor (7.8 GB, 21,094 conversations) on the
**3.14.10 venv, SQLite 3.53.1** — not the server image's 3.13/3.46 pairing, whose
plans were verified identical at S6a-gate, each run cold — the anchor's pages evicted
with `posix_fadvise(DONTNEED)` before the path and the eviction **verified by
`/proc/self/io` read counters** (the `cold_reads` column; a zero would mean the run
was warm and is reported as such). Cgroup v2 charges page cache to the scope, so each
cap behaves like a VM with that RAM. Load average was 1.3-1.9 throughout (quiet box;
the campaign's earlier runs saw 13-29) and is recorded with every run in
`bench/runs/wrapup/sweep.jsonl`. Reads are medians of 3 cold runs; pushes and ingests
are single cold runs (a 7.8 GB copy per repetition is the budget).

### VM sizing: what each step of RAM buys

| path (cold) | 3500M | 2G | 1G | 512M |
|---|---|---|---|---|
| stats page | 269 | 190 | 343 | 352 |
| owner-scoped stats | 171 | 307 | 184 | 283 |
| FTS search, common term | 228 | 240 | 247 | 243 |
| FTS search, rare term | 123 | 112 | 119 | 118 |
| conversation list (10 rows) | **17** | 18 | 21 | 18 |
| conversation detail | 71 | 77 | 74 | 67 |
| ingest 100 transcripts into the anchor | 325 | 222 | 227 | 317 |
| **first push after upgrade** | not run | **88 s** | **161 s** | not run |
| largest health gap during that push | — | **83 ms** | **85 ms** | — |
| peak RSS (process high-water) | 613 MB | 997 MB | 991 MB | 511 MB |
| cgroup `memory.peak` (incl. page cache) | 3,670 MB | 2,147 MB | **1,074 MB** | **537 MB** |
| OOM kill | no | no | no | no |

**What this table does and does not say.** Cold reads are flat from 3.5 GB to 512 MB
because eviction, not RAM, sets their price — that part is a property of the method, not
a finding. What sizes a VM is the warm-under-cap table and the upgrade push, both above:
reads stay warm at every cap (their active set is 75-568 MB), the **Δ=1 replace push
degrades 281 ms → 2.8 s** between 3.5G and 2G, and the **first push after an upgrade
takes ~103 s** from a pristine copy at both 2G and 1G (102.2 s / 104.8 s), with a 120-135 ms
health gap and no OOM. The earlier "88 s at 2G, 161 s at 1G" does not reproduce from the
restored copy and is withdrawn.

**The trade, for you to choose.** Pushes are background sync: a slower push does not
slow a page, it holds the write lock longer and queues the next client. Reads stay
warm down to 512M, a logged search no longer write-opens (S8c), and the lean capture
skips rather than waits on a held lock. So the only cost of a small VM is push latency
and the lock hold it implies.

| budget | push p50 / p95 | what it means for concurrent clients |
|---|---|---|
| 3.5G | 110 / 206 ms | 5-6 pushes/s fits in one core; no queueing below ~4 clients |
| 2G | 114 / 241 ms | same median; one push in twenty costs 3.4 s and reads 377 MB, so two clients can collide on the lock for seconds |
| 1G | 106 / 1,447 ms | median fine, tail 1.4 s; three concurrent clients will queue behind the tail |
| 512M | 1,365 / 3,112 ms | every push is seconds and re-reads 176 MB; treat as one client at a time |

siftd's own budget, decomposed: **~0.5-0.7 GB anon** during maintenance (the `ANALYZE`
sorts, the tier rebuilds, the FTS rewrite — the part that does not shrink with the
cache, and without which the upgrade push cannot finish), plus **~0.5-1.5 GB of file
cache** that keeps the read paths warm (only 568 MB of it was active at 3.5G). If the
VM has 2 GB to spare, siftd is a comfortable tenant with cold-cache tolerance on push
tails; at 1 GB it is still correct and pages stay fast, with multi-second push tails;
at 512 MB it is a single-client service.

For reference, the one-time upgrade push is **~103 s at either 2G or 1G** (from the
restored copy), unchanged by the cap within that band, and it is the peak-RSS step
(~624 MB during `ANALYZE`) — so the anon floor matters there more than the cache.


### The anchor was mutated in place (found in review, fixed here)

`bench/latency.py::anchor_data_home("server")` returns the production pull's own path,
and `isolated_env` handed it to CLI scenario children as `XDG_DATA_HOME`. A scenario
that ran `siftd search` therefore let the *application* decide to write, and until S8c
the search-log capture write-opened on every search: the upgrade chain bootstrapped
`derived_state`, the three `tr_event_content_fts_dirty_*` triggers, `tool_usage_by_conv`
(empty), the S7 `conversation_stats` columns, and the S2a Θ(`event_content`) drift
re-derive of the `fts` flag. The file's mtime (2026-11-30 16:29) sits between S8a and S8b.

So every "first push after upgrade" measured before this slice — S8c's 110 s, the
earlier sweep's 88 s at 2G — started from a database that had already paid a visible
part of the upgrade. Three fixes, in this order:

* `bench/anchor_restore.py` undoes exactly that diff **on a copy** and proves it:
  `sqlite_master` is identical to `tests/fixtures/v014/v0.14.0.db` object for object
  (113 objects both), `user_version` 16, `integrity_check` ok, 21,094 conversations
  intact. The mutated file is kept at
  `bench/runs/anchor-server/mutated/siftd.db.mutated-2026-11-30` as the evidence.
* `assert_anchor_pristine()` refuses to run anything when the anchor's schema differs
  from `bench/runs/anchor-server/fingerprint.json` (re-recorded from the restored
  file), and the anchor is `chmod a-w`. The guard is on the *schema* because the
  application, not the harness, chooses whether to write.
* `scenario_data_home()` is the actual fix: a scenario child is pointed at a copy of
  the anchor's data dir (`bench/runs/scratch/anchor-server-copy`, refreshed when the
  anchor's size or mtime moves), never at the anchor. The guard still runs first.
* `tests/test_anchor_guard.py` (5) holds all of it: a pristine anchor passes; a schema
  that gains `derived_state` is refused; a missing fingerprint is refused; a
  write-opening scenario (`search`) run through `isolated_env` leaves the anchor's
  bytes byte-identical while writing to its copy.

Re-measured from the restored copy (single cold run each, load 2.8 / 1.5):

| | 2G | 1G |
|---|---|---|
| first write-open | **12.9 s** | **10.1 s** |
| first push after upgrade | **102.2 s** | **104.8 s** |
| largest health gap during it | 135 ms | 120 ms |
| stats right after | 142 ms | 181 ms |
| first conversation list right after | **6.1 s** | **15.0 s** |

The mutation had been hiding ~3-5 s of write-open and ~14 s of push. The earlier
1G-vs-2G push spread (88 s vs 161 s) does not reproduce: on a pristine copy both caps
land at ~103 s, so that spread was an artifact of the partly-upgraded file, not of RAM.
The first conversation list after that push is the audit's 13-18 s, and it is now
explained: it is **not the list**. Traced per statement right after the push at 2G
(`bench/wrapup_list_trace.py`, then the route through `TestClient`):

* `list_conversations` itself: **34 ms** immediately after the push, 4.2 MB read, WAL
  0 MB — so it is not eviction, not a WAL drain, not a plan change (the plan is
  `SCAN c USING INDEX idx_conversations_ended` on both sides of the push);
* `GET /api/v1/conversations`: **13,251 ms**, of which **13,146 ms is one statement** —
  `get_models_without_pricing()`, the model/provider facet the page offers:
  `SELECT DISTINCT m.name, p.name FROM (SELECT DISTINCT model_id, provider_id FROM
  event_response JOIN events …) …`. It **scans `event_response`** (1.8M rows) and builds
  a temp B-tree for the inner `DISTINCT`; the second call is 1.8 s because the pages
  are then cached. There is no index on `event_response(model_id)` (only the PK on
  `event_id`), and the S7 tier (`usage_by_conv_model`, 19.7k rows) already holds the
  same pairs.

Proposed slice ("conversation-list model facet"): drive the facet from the tier —
`SELECT DISTINCT m.name, p.name FROM usage_by_conv_model u JOIN models m … JOIN
providers p …` — with the raw `event_response` form as the fallback when the tier
column is missing (the S7b probe), and add `idx_event_response_model` only if the
fallback still shows up in traces. Expected: 13.1 s → tens of ms cold; the plan pin is
"no `SCAN event_response` on a conversation-list request".

### Steady state under each cap (the curve that sizes a VM)

Cold reads cost the same at every cap, because eviction — not RAM — sets their price.
The question a VM size answers is whether the working set of *repeated* traffic stays
cached. So: a mixed loop for 90 s per scope (stats, owner stats, list pages, details
over 200 conversations, common and rare searches, a Δ=1 replace push every 30 s) after
one untimed upgrade push, reporting p50/p95 of the last third.

| path (warm, p50/p95 ms) | 3500M | 2G | 1G | 512M |
|---|---|---|---|---|
| stats | 34 / 38 | 33 / 37 | 34 / 38 | 34 / 39 |
| owner-scoped stats | 33 / 36 | 33 / 35 | 33 / 36 | 34 / 37 |
| conversation list | 4.8 / 5.1 | 4.8 / 5.0 | 4.7 / 5.1 | 4.8 / 5.2 |
| conversation detail | 6.5 / 16 | 6.9 / 16 | 9.4 / 25 | 9.3 / 25 |
| search, common | 36 / 243 | 36 / 239 | 36 / 242 | 37 / 244 |
| search, rare | 16 / 18 | 16 / 18 | 16 / 18 | 16 / 22 |
| Δ=1 replace push (one sample) | 281 | 1,758 | 2,746 | 2,843 |
| peak RSS | 557 | 557 | 620 | 502 |
| `memory.stat` anon / file | 439 / 1,523 MB | 495 / 1,424 | 470 / 556 | 278 / 234 |

Reads stay warm all the way down to 512M — their active file set is 75-568 MB, so a
small scope keeps what they touch.

The single-sample push column above was misleading (one push landed in "the last
third", right after the upgrade, and that was the cold one). Re-run with **12 pushes
per cap** in steady state, each with its own page reads:

| cap | p50 | p95 | min | max | reads/push (p50, max) |
|---|---|---|---|---|---|
| 3500M | **110 ms** | 206 | 25 | 656 | 0.0 MB (22.5) |
| 3G | 120 ms | 234 | 40 | 1,113 | 0.0 MB (65.9) |
| 2.5G | 101 ms | 193 | 25 | 1,694 | 0.0 MB (81.4) |
| 2G | 114 ms | 241 | 37 | 3,402 | 0.0 MB (377.3) |
| 1G | 106 ms | **1,447** | 26 | 3,716 | 0.0 MB (383.0) |
| 512M | **1,365 ms** | 3,112 | 24 | 3,772 | **175.6 MB** (400.9) |

So the median push is ~110 ms from 3.5G down to 1G, and the *distribution* is what
breaks: by 1G one push in twenty costs 1.4 s, at 512M the median is 1.4 s and each
push re-reads ~176 MB. The knee for the median is between **1G and 512M**; for the tail
it is between **2.5G and 2G** (the first multi-second, 377 MB-read push appears there).
Neither is where the earlier single sample put it — the correction is the 12-sample run,
not a reinterpretation.

### What the ~1 GB peak is

Sampled per phase during a first push into a pristine copy (100 ms RSS samples with
the executing statement's bucket recorded at each sample): baseline 34 MB, after the
write-open 122 MB, peak **624 MB during `ANALYZE`**, with the rollup refresh and the
`tool_usage_by_conv` build at ~611 MB and the scoped FTS insert at ~602 MB. So it is
not a `fetchall` holding rows: it is SQLite's own arenas during the sorts — `ANALYZE`
sampling `sqlite_stat1` over 1.8M-row tables, then the tier rebuilds. The fix worth
measuring is `PRAGMA analysis_limit` (bounded ANALYZE) plus reusing one temp store per
maintenance run; proposed, not built.

### The first conversation list after an upgrade: 46 ms on an already-upgraded database

Measured on a fresh copy, upgrade included: first write-open **8.1 s**, then the first
`list_conversations` cold **46 ms** for 10 rows (1.7 MB read). The audit's 13-18 s was
not the query: it was the **first write-open** landing in the first request that
needed one — the derived-tier rebuild, rollup build and `ANALYZE` (S7) plus, before
S8c, the search-index realignment. The list query itself is a bounded `ORDER BY
ended_at DESC LIMIT n` on `idx_conversations_ended` and needs no change.

Residual, and the reason this stays on the list as an investigation rather than a fix:
a *read-shaped* command still reaches a write-open in three places (search-log
capture, clicked-signal capture, `doctor`), and with capture now off by default the
first of those is normally a push or an ingest — which is where that 8 s belongs. The
open question is whether `doctor` should write-open at all, or report "unverified"
instead; it is a one-line policy change with a test, not a perf slice.

### `orjson`: declined, on a measurement

Profile of a cold 100-transcript ingest (476 ms profiled): the top entries are
`sqlite3.execute` (44 ms), the run's own import/exec overhead (38 ms) and 105 commits
(12 ms). **`json.loads` does not appear in the top 14 at all** — under ~1% of this
ingest. The audit's ~70 MB/s parse estimate only becomes material at its 93 MB corpus,
which this harness has no copy of, and `orjson` is not installed here (it would be a
new dependency). Per decision 2 (shim, adopt only if material, byte-identical output
where a hash depends on it) the honest verdict is **decline**: the store dominates,
and there is no measured case where JSON decode does.

### S9 — the pricing caveat asks about the page, not the corpus

`_pricing_caveats` (`api/caveats.py`) runs whenever a listed row has `cost is None` at
depth ≥3, and it answered with `get_models_without_pricing(conn)`: `SELECT DISTINCT`
over `event_response` (1.8M rows on the anchor) plus a temp B-tree, then priced. On a
server where some model is unpriced — common — every such list page paid that. The
audit's 13-18 s "first conversation list" was this statement: of a 13,251 ms
`GET /api/v1/conversations` right after an upgrade push, **13,146 ms was the facet**,
and the list query itself was 34 ms.

**Scoped form** (`storage/sqlite.py::unpriced_models_for_conversations`): same price
rule and the same fragments (`usage_model_id_sql`, `price_join_sql`,
`price_is_complete_sql`, the `conversation_model_usage` union), with the predicate
restricted to the page's conversations. `usage_model_id_sql(correlated=True)`, because
the scoped shape must not read every attribute row of the billed-model keys — measured
below.

| anchor, 20-conversation page | warm | cold |
|---|---|---|
| global (`get_models_without_pricing`) | 6,179 ms | 9,067 ms |
| scoped, `correlated=True` (**chosen**) | **70 ms** | **196 ms** |
| scoped, set-form (`correlated=False`) | 7,401 ms | 7,631 ms |
| the S7 tier (`usage_by_conv_model`) | 0.5 ms | — |

The tier is clearly faster, and **rejected anyway**: it is a cache, and while `rollups`
is dirty — an old build's write, or before the first write after an upgrade — it is
empty or stale, so the caveat would vanish instead of load. It also stores
(conversation, model) pairs without the provider the price rule needs. The raw scoped
form has no staleness question, works on the 0.14.0 copy before its first write
(`tests/test_upgrade_reads.py`), and is 90× / 46× faster than what it replaced. The
set-form variant confirms the fragment's docstring: for a page it reads every attribute
row of those keys (7.4 s).

**Behaviour change, deliberate and small.** The global form flags a model unpriced
*anywhere*; the scoped form flags it when it is unpriced in *these* conversations. The
scoped question is the one a caveat explaining this row's missing cost should ask. The
global query stays as the test oracle, and the property pinned is scoped ⊆ global
(`tests/test_pricing_scope.py`, 8). On the anchor, over 400 conversations with
`cost IS NULL`, 0 conversations gained or lost a caveat.

**Numbers.** `GET /api/v1/conversations` on a post-upgrade-push copy, 2G cap, cold:
**41 ms** (was 13,251 ms), top statement now 15.7 ms; warm **31 ms** (was 1,784 ms).
The facet statement is 4.0 ms there because the page's unpriced candidates are few —
the 70/196 ms above is the 20-conversation worst case taken directly.

`get_models_without_pricing` keeps its behaviour and callers (the maker-pricing report
and the CLI); nothing else needs scoping because nothing else runs per request.

### Housekeeping: what `bench/runs/` holds (nothing deleted — your call)

`bench/runs` is 65 GB of a 7.8 GB anchor copied repeatedly; the disk is at 88% with
~27 GB free. Each row is a copy of the production anchor:

| path | size | still needed? |
|---|---|---|
| `wrapup/work-{3500M,3G,2500M,2G,1G,512M}/` | 44 GB | **deleted** (user, after this slice's review) — the sweep JSONL is the record |
| `wrapup/investig, wrapup/route-trace` | 15 GB | **deleted** — the traces are in this doc |
| `server-scale/*.db` (5 files) | 37 GB | **deleted** (kept `empty-corpus/`) — regenerable from the anchor |
| `anchor-server/` | 15 GB | **yes** — the pristine anchor (7.8 GB), the mutated evidence copy (7.8 GB, keep until the campaign closes), the copies made by the guard |
| `anchors/` | 2.3 GB | **yes** — synthetic anchors `a`/`b`/`b-power` |
| `ingest-noop*.db`, `server-one-scratch.db` | ~13 GB | **deleted** (kept `server-push-*.db`, `ingest-cold.db`) |
| `corpora/`, `quant-spike/` | 0.6 GB / 1.1 GB | **yes** — reproducible inputs, and `quant-spike` is the S4 record |
| `scratch/` (push slices, anchor copy) | 147 MB | **yes** — cheap, and the cached slices make the harness fast |

The deletion above took the disk from 93% to 65% (134 GB free) and left the anchor, the
mutated evidence copy, the synthetic anchors, `corpora/`, `quant-spike/`, `scratch/`,
`wrapup/sweep.jsonl`, `wrapup/corpus-100*`, `server-push-*.db` and `ingest-cold.db`.
Every per-run 7.8 GB copy made by S9 is deleted when its run ends (`--keep` is off by
default, and `/tmp/s9.db` is removed in the same way).

### Re-rank of the deferred list

| item | verdict | the number that decided it |
|---|---|---|
| `executemany` per table per conversation | **take on** | 3,700 of 8,254 statements per 100 transcripts; no transaction-boundary change needed |
| batch commits (one per N files) | **decline** | writers run `synchronous = NORMAL` in WAL (`sqlite.py:407`), so a commit does not fsync — only a checkpoint does. One commit per N files would buy statement/frame overhead on a path already at ~230 ms per 100 files, against real crash/poison-file/first-file-precision complexity |
| the 13-18 s conversation list | **closed as a misattribution**, residual kept | 46 ms for the query; the 8.1 s is the first write-open, and the policy question is `doctor`'s, not the list's |
| `doctor` write-opening to report | **take on** (tiny) | it is the last read-shaped command that pays an 8 s upgrade inline |
| page-cache warm-up after a deploy restart | **take on** (small) | reads are 17-350 ms cold and flat across caps; a warm-up would hide the first-request cost, but the *upgrade* push cannot be warmed away (it is a write), so this is cosmetic unless it also pre-touches the indexes the reads need |
| database size / locality | **decline** | locality is already exploited: the cold read set is 1.7-19 MB, so "smaller DB" would not move a 46 ms list or a 240 ms search |
| duplicated text in `content_fts` | **take on** (as a design question, not a slice) | `content_fts_content` is 307 MB and `event_content` 1,891 MB; external content would remove the copy, but S8b's rowid alignment now depends on the index's own rowids, and the delete-compat measurement from S4 was never taken — the slice is "measure external-content delete cost, then decide" |
| `fetch_top_tags` (3 ms) | **decline** | under noise; it was already left alone in S7 |
| derivative-tag exclusion materialising all ids | **decline** | it was a deferral from S8a with no measurement behind it; nothing in the sweep makes it hot |
| embeddings quantization (S4 deferral) | **decline** (stands) | the spike in S4 found no accuracy/memory case that justified it, and the server image has no embeddings extra |
| `skew` subcommand, synthetic v2 vectors, `db remote add http://` | **decline** (stand) | recorded at S6a-gate as unexercised edges, not costs |
| ownership fidelity on `db pull`/`db slice` (`conversation_owners` not copied) | **needs your decision, not a slice** | it is a data-vs-server-local-fact question (S6b/S7 finding); no perf reading changes it |
| bounded `ANALYZE` (`PRAGMA analysis_limit`) + one temp store per maintenance run | **take on** (proposed) | 624 MB peak during `ANALYZE` on the upgrade push; it is SQLite's sorter, not a `fetchall`. **Caveat: it changes `sqlite_stat1`, so the plan pins must be regenerated against stats produced with the limit** — otherwise the pins guard a plan the build no longer produces |
| conversation-list model facet (`get_models_without_pricing` scans `event_response`) | **done (S9)** | 13.1 s of a 13.3 s `GET /api/v1/conversations` → 41 ms cold, 31 ms warm |
| tool-call-kind trigger | **decline** | the tautology is proven by the writer (S7: 690,361 rows, 0 violations); a trigger would add a write cost to defend a schema-level hypothetical |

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

### S3 — landed, with the four things measurement and review changed

`storage/embeddings.py` (streamed loader, `_CacheSnapshot`, mask-or-gather scopes,
`_top_k`, `chunk_events` bridge), new `storage/vector_sidecar.py`,
`embeddings/indexer.py` (`SCHEMA_VERSION` 3, sidecar refresh), `api/search.py`
(`exclude_conversation_ids` passthrough), `tests/test_vector_loader.py` (37 tests),
plus `bench/latency.py` (`vector.load.stream`, `vector.bridge`,
`ensure_anchor_bridge`) and an indexer-level bridge/sidecar test.

**Warm, `--scale power` (200k × 1536, 1.7 GB embeddings.db), 5 runs each, min of
runs; the box carried a load average of ~11–15, so treat ±20% as noise:**

| scenario | before | after | |
|---|---|---|---|
| `vector.load` | 4,670 ms / **5,025 MB** | **363–452 ms / 111–187 MB** | −92% wall, −96% peak |
| `vector.load.stream` (new: SQLite path) | — | 1,615–2,010 ms / 1,301 MB | the fallback, still −60% / −74% vs before |
| `vector.scan` (k=10, 26 ms matmul) | 25.0 ms | 30–39 ms | +4 ms: file-backed page faults on the map |
| `vector.scan.filtered` (5% of conversations) | 14.2 ms | 16–21 ms | gather path, unchanged shape |
| `vector.scan.excluding` (99% of conversations) | **245.6 ms** | **39–43 ms** | the 1.2 GB candidate copy is gone |
| `vector.eventmap` → `vector.bridge` | 679.5 ms / +206 MB | **1.5 ms / ~0 MB** | bridge is now an index lookup |

`search.*` at small scale: `search.fts` 63–66 ms (was 64), `search.fts.cli`
267–301 ms (was 270), `search.hybrid` 152 ms / 111 MB (stub query vectors).
Statement counts: `vector.scan` 1 → 2 (the payload query), `vector.load` 4–5.

Design, in the order the measurements forced it:

1. **The loader streams into one preallocated matrix.** `fetchall` → `b"".join` →
   `.copy()` held three full copies (5.0 GB peak for a 1.2 GB matrix). Now: size
   from `COUNT(*)` + `LENGTH(embedding)`, fill in 1024-row blocks, normalize each
   block in place while it is hot, grow once if a concurrent writer appended
   between the count and the scan. `text` and `source_ids` left the cache
   entirely (~0.36 GB at 200k) and are read for the winning rows only
   (`_chunk_payload`, one batched statement per search).
2. **`chunk_events` replaces the per-process JSON decode.** `ensure_event_map`
   was 0.68 s and +206 MB *retained*, rebuilt after every ingest. A
   `WITHOUT ROWID (chunk_id, event_id)` table plus an index on `event_id` (schema
   v3, `siftd embed --rebuild` is the migration) turns the FTS→vector bridge into
   a few hundred index seeks with the text joined in the same query. Rejected
   alternative: packed binary `source_ids` speeds the full scan by ~4× but keeps
   the O(Σ ids) retained map, and the bridge is the only reader that ever wants
   the reverse direction.
3. **The sidecar is worth a file.** `embeddings.vectors.f32` holds the same
   normalized float32 matrix in loader row order; `np.memmap` makes a load a
   `stat` + two identity queries + the identity scan (**363 ms / 113 MB** vs
   1,615 ms / 1,301 MB for the streamed path). It is refreshed by the indexer
   after a build: append when the file's prefix survived (pure new
   conversations), rewrite on a rebuild or when the run changed ≥10% of the
   corpus, otherwise leave it stale — a stale file is ignored, never read, and a
   1.2 GB rewrite per ingest is not a trade worth making.
4. **Scope handling follows the measured break-even.** Below 15% of the corpus a
   positive scope gathers the in-scope rows (copy is memory-bandwidth bound
   at ~250·s ms); above it, scores are masked instead, built from the *smaller* of
   the scope and its complement. `exclude_conversation_ids` is now wired through
   `api/search.py`, and the default `exclude_active=True` shape — a positive scope
   covering everything but one live session — takes the mask path instead of the
   245 ms / 1.2 GB copy.

Four things review caught that the plan did not:

1. **`_top_k` dropped every result when unmasked < limit.** `kth == -inf` is the
   *mask* boundary, not a ranking boundary: with 46 unmasked rows and
   `limit=48` the old shape returned `[]` (RRF asks for 300 against any corpus).
   Now the boundary case keeps every unmasked row, canonically ordered.
2. **Ties were not canonical across scope paths.** A gathered candidate array was
   ordered by conversation id and a masked one by rowid, and both `argsort` and
   `argpartition` are unstable at the k-th value — so the same query could keep
   different members of a tie group depending on how the scope was served. The
   gather now sorts row indices ascending, and selection is defined as
   "top k by `(-score, ascending row)`" with the boundary tie group expanded and
   stably re-sorted. `tests/test_vector_loader.py::TestScopePathsAgree` pins
   gather ≡ mask on an interleaved corpus where conversation order ≠ rowid order
   (without that shape the sort looks like a no-op), and a subprocess test pins
   identical output across `PYTHONHASHSEED` values.
3. **The cache could free the matrix under a running search, and could load it
   twice.** Readers now take a frozen `_CacheSnapshot`; `invalidate()` clears the
   cache's reference so the reload is a replacement, in-flight searches keep
   theirs (no `NoneType` crash, memory released when the last one finishes), and
   the validity check happens inside the lock so a stampede loads once
   (`test_concurrent_cold_searches_load_the_matrix_once`).
4. **A sidecar must not describe another database.** Row counts and rowids can
   coincide across corpora; the file header carries a per-database token (stamped
   in `index_meta` on first write), so a sidecar copied from elsewhere is rejected
   after a 48-byte read. Also fixed: `prune_orphaned_chunks` had its own
   `DELETE FROM chunks`, which left `chunk_events`, `indexed_state` and a
   still-"ok" manifest behind; it now delegates to `delete_indexed_conversations`,
   the one deletion closure.

Invariants, and where they are held: losslessness (sidecar ≡ SQLite matrix, bit
for bit, `test_sidecar_and_sqlite_paths_are_bit_identical`), fallbacks (stale,
truncated, foreign, absent, `SIFTD_VECTOR_SIDECAR=off`, read-only open), one
bridge equality against a `source_ids` scan, v2→v3 rejection by both validators,
and the schema upgrade path (create-if-missing adds `chunk_events` to an old
file; the version gate still refuses to *use* it).

Known trade-offs: a full-matrix scan pays ~4 ms (27–33 ms memmap vs 24–25 ms
anonymous, measured in one process) for the 4.2 s / 4.9 GB it saves on load;
peak RSS after a scan reports the file-backed pages it touched (they are
evictable, so the number is honest but not anonymous memory — `vector.load`'s
111–187 MB is the real resident cost).

Not done here: quantization (S4), and the `./dev check --embed` lane cannot run
in this worktree (onnxruntime has no cp314 wheel); the embeddings-marked tests
(~80, all fake-backend) run in the base venv instead, and `bench/runs/stage1-*`
artifacts needed by `bench/stage1/fidelity_gate.py` are not present here, so the
determinism checks above stand in for it.

### S3b — review follow-ups: the sidecar in steady state, a flag that outlives its writer, and a migration that needs no model

Three review findings, one deployment fact, and one requirement that changed the
design of the first. Landed as one slice because they share a theme: **derived
data must be cheap to keep current, and cheap to trust.**

#### 1. The sidecar was stale in a real user's steady state (the biggest finding)

`embeddings/indexer.py` re-embeds a changed conversation by deleting its prior
chunks and inserting new ones. A live session grows between ingests, so nearly
every incremental `siftd embed` replaces at least one conversation — which broke
the old design in two ways:

* a delete in the middle shifts every later row, so the old *positional* file
  could not append;
* the rewrite was gated on this run's churn being ≥10% of the corpus, and a
  grown session is a few hundred rows of 200k. So `refresh` marked the file
  `stale` and left it — and the next run did the same. Nothing short of
  `--rebuild` brought it back.

Reproduced first, at small scale, with the real calls (`delete_indexed_conversations`
+ `store_chunk` + `refresh`): one grown conversation → `vectors_state = stale`,
`load_matrix` unusable, and a second no-change run still stale. Then as a
permanent bench scenario (`vector.sidecar.growth`, `vector.load.after_growth`,
see *Measuring*).

**The fix: append-only with tombstones** (the review's option (c)), because the
deployment that matters pushes continually: `siftd.gruel.network` runs `serve`
with 20k+ conversations (~460k chunks) and takes pushes from two machines, and
almost every push replaces a growing session. Always rewriting (option (b)) is
O(corpus) *per push* there — 30 s of writes at 460k, measured below.

How it works now (`storage/vector_sidecar.py`):

* a file row belongs to the **chunk** (`rowid`), never to the corpus position:
  new chunks append past the tail, and a replaced conversation's old rows stay
  in place as dead rows;
* `<stem>.vectors.rows` holds one record per row — the chunk `rowid` and the
  chunk id it was written for. The loader maps each live chunk to its row with a
  `searchsorted` on the rowid column, and scores *all* rows then gathers to live
  order (bit-identical to the compact matrix — asserted in the tombstone test).
  Dead rows are never selected, so `.rows` is the only thing that knows the file
  is sparse;
* `rowid` reuse (SQLite hands back the max rowid after a tail delete) is caught
  by that recorded chunk id: the dead row is *patched* in place. A live rowid
  below the tail with no row at all (a chunk created and deleted between two
  refreshes, then reused) cannot keep the id map ordered, so it forces a rewrite;
* dead rows are compacted when they pass 25% of the file (floor 2048 rows), or on
  a rebuild. `.rows` records are 40 bytes: 18 MB at 460k, 1.5% of the matrix.

Measured (200k × 1536, warm, min of 3; `bench/runs/perf-s3b-200k-full.json`):

| scenario | before (S3 policy) | after |
|---|---|---|
| `vector.sidecar.growth` — one conversation grew, refresh | n/a (left stale) | **309.4 ms** / 208 MB |
| `vector.load` — mmap load, no dead rows | 363–452 ms / 113 MB | 382.3 ms / 208 MB |
| `vector.load.after_growth` — mmap load over dead rows | **1 949 ms** (streamed: stale file) | **371.5 ms** / 208 MB |
| `vector.load.stream` — SQLite fallback | 1 949 ms / 1 316 MB | unchanged |
| one search after one push | 1.95 s | **0.37 s** |

(Peak RSS is a high-water mark that includes the child's untimed `prepare` load,
so it reads higher than the isolated load in S3's table; `RssAnon` is ~90 MB.)

At the server's size (`--scale power --chunks 460000`, i.e. 2.8 GB of vectors,
min of 3; `bench/runs/perf-s3b-460k.json`):

| scenario | ms | peak MB |
|---|---|---|
| `vector.load` (mmap, warm) | **919.8** | 253 |
| `vector.load.stream` (SQLite, warm) | 6 396.4 | 2 902 |
| `vector.scan` / `.pool` / `.excluding` | 64.9 / 68.7 / 72.1 | 2 908 (mapped pages) |
| `vector.scan.filtered` (5% scope) | 35.8 | 480 |
| `vector.bridge` (300 events) | 1.3 | 245 |
| `vector.sidecar.growth` (warm) | ~750 | — |
| sidecar rewrite / compaction (460k) | 30 460 | — |
| v2 → v3 index migration (460k chunks, 1.84M bridge rows) | 7 416 | — |

**The remaining O(corpus) cost is a read, and it is the identity scan.**
`refresh` (and every load) reads `rowid, id` for every live chunk — 0.73 s at
460k warm, 11.0 s when the table is cold. It is 82% of a warm push refresh and
100% of a no-op refresh. That is the price of knowing exactly which chunks the
file must cover, and it is paid once per embed run instead of once per search
(where the same scan is part of the 0.92 s load). It also means a *cold* load at
460k costs ~11 s already before the mmap: the streamed path pays the same scan
*plus* 2.8 GB of blob decode (6.4 s warm / 26.9 s cold). Two ways to remove it,
both deferred:

* store the identity (id, conversation id, type) in the `.rows` record, so a load
  needs no SQLite scan at all and a refresh is O(delta) end to end — the loader
  would then trust the file for identity, guarded by the manifest state plus a
  count/`MAX(rowid)` witness;
* a covering index over `(id, conversation_id, chunk_type)` — 28 MB, scanned
  instead of a 3.9 GB table (100× fewer bytes, at the cost of one more index on
  the embed hot path).

**Disk cost, now in the CHANGELOG**: the sidecar doubles the embeddings
footprint — ~0.7 GB at 20k conversations × 384 dims, ~2.8 GB at 1536 — plus
`.rows` (18 MB at 460k). `SIFTD_VECTOR_SIDECAR=off` keeps only `embeddings.db`.
Dead rows transiently add up to 25% until compaction.

#### 2. The rollups flag was cleared by a run that did not cover it

`DirtyScope`'s argument was "SQLite serializes writers, so a clean flag at entry
proves every later write is ours". True *inside one transaction*; false for the
ingest run, which snapshots `rollups` once at the start and settles after many
per-conversation commits. A price change (`mark_dirty` in `open_database`) or a
concurrent merge landing mid-run was cleared by a scope that only refreshed its
own conversations — stale costs, and `derived-rollups` counts rows and response
counts, not dollars, so nothing would notice.

Confirmed with a test that interleaves a second connection's pricing change +
`mark_dirty(ROLLUPS)` between the run's first store and its maintenance
(`TestConcurrentWriters`): the pre-slice code clears the flag, the fixed code
keeps it and the next run rebuilds.

**The fix: a generation counter, not a boolean.** `mark_dirty` bumps
`derived_state.generation` on *every* call (creating the column where a table
predates it, create-if-missing — no `SCHEMA_VERSION` bump), and `settle` takes
`own_bumps` and clears only when `generation == entry + own_bumps`. Calling it
with no count (`None`) keeps the old clean-at-entry rule, which is correct for
the FTS scopes: their own writes are serialized inside one transaction
(`store_conversation` holds the write lock, merge runs under its own `BEGIN`).
A `PRAGMA data_version` witness was tried first and rejected on evidence: it is
a cached value that does not move while a transaction is open, so it cannot see
a commit that landed before the settling transaction began (measured: 2 → 2
across a real foreign commit inside the ingest run).

Cost of bumping per call, measured: `ingest.cold` **1 647.8 ms / 143 111
statements** vs 1 773 ms / 142 705 before (+406 statements = one guarded upsert
per stored conversation, wall time inside the run-to-run noise);
`ingest.noop` 443.8 ms / 1 026.

#### 3. v2 → v3 upgrades in place, so no server re-embeds 460k chunks

The v3 bump (the `chunk_events` bridge) required `siftd embed --rebuild`, which
re-embeds every chunk — pointless work for a table that is *derivable*: the
bridge comes from each chunk's own `source_ids`, and the vectors do not change.
The bench had already proved it with `ensure_anchor_bridge`; that logic now lives
in the product.

`storage/embeddings.py::migrate_schema(conn, current=...)` applies a chain of
per-version steps, each in one `BEGIN IMMEDIATE`, each idempotent; v2 → v3 fills
`chunk_events` with a single `json_each` pass (348,788 rows on the 12,708-chunk
real anchor; 1.84M rows in 7.4 s on the 460k one) and stamps the version. The
indexer runs it on the write path before the fingerprint diff, so an incremental
`embed` adds zero chunks:: `test_a_v2_index_upgrades_in_place_without_reembedding`
asserts the backend is never called. A v1/version-less index has no per-chunk
event identity, so it still needs `--rebuild` — the read path
(`validate_index_compat`) cannot write and now names `siftd embed` for a v2
index instead of claiming a rebuild is required. `bench/latency.py` calls
`migrate_schema` rather than keeping its own copy.

#### 4. Small items, and one judgment call

* `reconcile_fts_state`'s docstring said it runs "when the flag is dirty"; it
  runs when `ensure_derived_state` created or repaired the tripwire. Fixed.
* The sidecar module docstring cited `tests/test_vector_sidecar.py`, which never
  existed; the tests live in `tests/test_vector_loader.py`. Fixed (and the
  docstring rewritten for the tombstone design, keeping the invariants).
* **A dirty FTS flag with zero drift now clears itself.** Judgment: it is worth a
  cheap path, because the flag is read on *every search* (the anti-joins run
  whenever it is dirty) and the doctor's only advice was `ingest --rebuild-fts`.
  `run_ingest` records whether the flag was dirty at entry and, if so, runs
  `reconcile_fts_state` once at the end — one exact count, on a run that already
  holds the write lock and pays far more per file. A flag that the count finds
  dirty stays dirty (real drift is still a rebuild's job), and a run that starts
  clean never pays for the count. Tests:
  `test_an_entry_dirty_fts_flag_is_reverified_by_the_run` and
  `test_the_reconciliation_does_not_clear_real_drift`.

#### Invariants, and where each now holds

| invariant | held by |
|---|---|
| lossless: bit-identical scores to the SQLite path | `test_a_replaced_conversation_appends_over_its_dead_rows` compares scores *and* order through the tombstone mapping; `_write_vectors` and the loader share `_normalize_rows_in_place`'s arithmetic |
| a file that is not this database's is never read | 48-byte header token in both files, distinct file kinds (`_KIND_MATRIX` / `_KIND_ROWS`), `test_sidecar_from_a_different_database_is_rejected` |
| every live chunk has a row, or the file is not used | `_identity_snapshot` checks rowid *and* chunk id per row; a missing row falls back to SQLite (`test_a_gap_in_the_position_index_forces_a_rewrite` exercises the writer side) |
| deterministic ranking | live rows are gathered in live rowid order, so the candidate array is exactly what the compact matrix produced; `TestScopePathsAgree` + the 3-seed subprocess test still pass unchanged |
| a stale file is never read | `mark_stale` on every mutation, `load_sidecar` requires `state = ok`; the writer maps without the state check so it can append to a stale file |
| a flag is only cleared by a run that covered it | `DirtyScope.settle(own_bumps=...)` for rollups, unchanged clean-at-entry for FTS (one transaction), `reconcile_fts_state` for exact verification |

#### Not done (named, not hidden)

* identity in the sidecar (or the covering index) to remove the O(corpus) scan —
  see above; this is the next real win at 460k and it would also make `refresh`
  O(delta) in the strict sense.
* compaction thresholds (`25%`, floor 2048) are reasoned, not tuned against a
  real server's dead-row ratio; the scenario that would tune them is
  `vector.sidecar.growth` with a long-lived scratch copy.
* `.rows` is a second file to keep in step with `.f32`; the writer patches both
  under one review, and a torn patch self-heals (the loader keys on rowid, the
  writer re-patches on a chunk-id mismatch) — but a crash mid-append leaves an
  over-long `.f32` with no `.rows` record, which the loader rejects as
  size-mismatched (streams) and the next refresh rewrites.

### S3c — the load path, the serve cache, and the first production-scale baseline

Three review findings, one of which was a real correctness bug in the server's
exact workload, plus the measurement the campaign had been missing: a copy of
`siftd.gruel.network`'s own database.

#### 1. The cache's staleness check could not see a commit (high; confirmed as a bug)

`_EmbeddingCache` decided a snapshot was current from **the main embeddings
file's mtime**. That file is WAL-journaled: a commit appends to `-wal`, and the
main file moves only at a checkpoint — which SQLite skips while another
connection has the database open, i.e. always, under `serve`. S3b then made the
miss *harmful*: an embed run in another process patches tombstoned rows of the
sidecar **in place**, and a replaced live session reuses its own rowids, so the
stale snapshot scored a live chunk id against a different chunk's vector; the
payload lookup for the replaced id then returned `""`.

Reproduced with a real second process, in both shapes (the child exiting after
`embed`, and the child holding the database open):

```
db mtime before: 1795991319120786026  wal: 94792
child refresh: patched
db mtime after : 1795991319120786026  wal: 140112   <- byte-identical main file
after : [('01M8MPSCKC', ''), ('01M8MPSCKC', ''), ('01M8MPSCKB', 'conv-a chunk 1')]
```

Two hits with empty text, from dead chunk ids, on a search that was correct
before the push. The regression test is
`TestCacheLifecycle::test_a_commit_in_another_process_retires_the_snapshot`: it
asserts the main file's witness is unmoved (so the test still fails for the
reason it was written), then that the snapshot is retired and the next search
returns the new chunk's text and no dead id.

**Fix: witness every file a write touches** — `_write_witness` stats the
database, its `-wal`, and both sidecar files (`.f32` and `.rows`); mtime in
nanoseconds, size, and inode. `-shm` is deliberately excluded: it changes on
every *reader's* read mark, so including it would invalidate the cache on every
search. Cost: **11.2 µs** per `is_valid` (four `stat`s), against a 40–900 ms
search. The witness is captured *before* the load and published with it, so a
write landing mid-load leaves the witness older than the disk and the next call
reloads — capturing it after would certify a half-old matrix as current.

**The in-flight window (the review's question).** A refresh that *patches* a
reused rowid rewrites a row in the file an in-flight search has mapped, so that
search can score a vector belonging to the chunk that replaced it (or, mid-write,
a torn mix of both). Measured with a deliberately maximal race — one thread
patching the same 6 KB row in a tight loop, another scanning it: 34,685 of
631,476 reads observed a value that was neither. That ceiling is not the
production rate: a patch is one 6 KB `pwrite` plus `fsync` (~0.2–1 ms), a
re-embedded session patches ~23 rows (5–25 ms), and a search spans 40–900 ms, so
the exposure is roughly one search in 10⁴–10⁵ overlapping a refresh — and only
for rows whose chunk *changed* under it, which is the tail conversation.
Consequence: one hit with empty text, for that one response. **Accepted and
documented rather than designed around**: removing it means either rewriting the
whole file per push (the O(corpus) cost S3b removed) or appending a new row for a
reused rowid, which breaks the ordered `searchsorted` map and buys nothing at
this rate. Appends — the common case — never rewrite a live row.

#### 2. The identity scan read the whole chunks table; now it reads an index (medium)

`_identity_snapshot` and `vector_sidecar._live_rows` both scanned
`chunks WHERE embedding IS NOT NULL` to answer "which chunks are live, in rowid
order". That touches every row's `text` and its ~1.5 KB blob: **3.9 GB** at 460k
chunks, **11 s cold**.

Added `idx_chunks_identity ON chunks(id, conversation_id, chunk_type) WHERE
embedding IS NOT NULL` (15.3 MB at 460k = 0.4% of the table), created
create-if-missing through `_create_schema` and reached from `migrate_schema` —
so an existing v3 index gains it on the next `siftd embed`, with no version bump
(an index changes no stored row's meaning). `migrate_schema` now runs on every
incremental build, not only on an upgrade, and costs one catalog lookup when the
index is already there.

Two details that make it work are pinned in
`tests/test_vector_loader.py::TestIdentityScanPlans`:

* **No `ORDER BY rowid` in the SQL.** MySQLite cannot key an index on `rowid`
  ("no such column: rowid"), so the covering index is ordered by chunk id; asking
  for rowid order makes the planner correctly abandon the index for a table scan.
  Rowid order is restored in numpy (`vector_sidecar.in_rowid_order`: `argsort` +
  list permutation, 25 ms at 460k) — measured at 200k: index scan + numpy sort
  140 ms, `ORDER BY rowid` 167 ms, table scan 143 ms.
* **The `WHERE` clause is the partial index's predicate**, verbatim, or the
  planner may not use it. The test asserts `USING INDEX idx_chunks_identity`, no
  `SCAN chunks`, and no temp b-tree.

| 460k × 1536, min of 3 | before | after |
|---|---|---|
| identity scan, warm | 523.5 ms | **198.7 ms** |
| identity scan, cold | ~3 900 MB read | 15 MB read |
| `vector.load`, warm | 4 013 ms | **513.5 ms** |
| `vector.load`, cold (`--cold-io`) | **15 737.7 ms** | **961.4 ms** |
| `vector.sidecar.growth` (refresh), warm | 735.6 ms | **369.3 ms** |
| `vector.sidecar.growth`, cold | **15 619.7 ms** | **769.0 ms** |
| `vector.load.stream` (no sidecar), warm | 9 800.8 ms | 7 569.3 ms |
| `vector.scan` / `.excluding` / `.bridge` | 65.6 / 68.8 / 1.3 | 67.0 / 75.7 / 1.3 |

At 200k × 1536: `vector.load` 374.1 → 208.6 ms warm, **6 804 → 214.6 ms cold**;
refresh 312.1 → 159.6 ms warm, **6 827 → 269.5 ms cold**. (Warm numbers on this
box move with page-cache pressure — `bench/runs/` holds ~20 GB of anchors and the
machine has 15 GB — so the cold pairs and the isolated scan A/B are the
dependable comparison; the 460k "before" warm run also carried a 6.7 GB scratch
copy's evictions.)

Build cost of the index at 460k: 474 ms with the table warm, ~4 s cold, once per
index. **It is the last O(corpus) item in the load path** — what remains is
Python object construction for 460k × 4 values (~200 ms), which the snapshot
needs anyway.

#### 3. A rolled-back store left a claim behind (low; confirmed, narrower than described)

`_execute` added the conversation id to `run.touched` before the caller committed.
`_maintain_rollups` passes `len(touched)` as the number of rollup flags the run
raised, so the count had to match the generation delta — and a rolled-back store's
flag rolls back with it. Narrower than the review described, though: a run where
*every* source rolls back leaves the flag exactly as it was (clean), so nothing
breaks. The bug needs a run that also **commits** a source — the normal case on a
server taking pushes from two machines while one file keeps failing:

```
stored sess-good gen 1
stored sess-a gen 2
maintain: touched 2 was_dirty False snap 0 gen_now 1   <- 2 ≠ 1: settle refuses
```

The flag then stays dirty and the *next* run does a full rebuild — correct
output, silently O(corpus) per ingest, forever, because errored files are retried
every run. Fix: both callers add ids only after `conn.commit()` (the file path
does it beside the existing "counted after the commit" line; the session path
collects `(conversation, plan, conv_id)` and updates `touched` after its single
container commit). Test:
`TestIngestPath::test_a_source_that_rolls_back_leaves_no_claim_behind` — a clean
flag at entry, one committing source, one failing after its first store; fails on
the old code (`settle` refuses, flag dirty), passes now.

#### The production baseline (`bench/runs/anchor-server`)

21,094 conversations · 1,800,434 events · 1,264,847 content rows · 319,898 FTS
docs · 7.8 GB, `user_version` 16, `derived_state` = `[('fts', 0, 0)]` (S2a but
not S2b), `ingested_files` empty, no embeddings index. New `server` anchor in
`./dev perf` (skipped when absent, never rebuilt, never written), with
`server.*` scenarios that run the *same bodies* as their small-anchor twins.

Read paths, warm, min of 3 (`bench/runs/perf-s3c-server.json`):

| scenario | wall ms | peak MB | stmts |
|---|---|---|---|
| `server.query.list` | 11.5 | 40.3 | 15 |
| `server.query.list.cli` | 207.6 | 41.9 | — |
| `server.show.detail` | 11.2 | 43.4 | 26 |
| `server.show.cli` | 211.7 | 46.7 | — |
| `server.stats` (`get_stats` sweep) | **1 444.6** | 53.9 | 26 |
| `server.search.fts` | 171.6 | 51.5 | **6 352** |
| `server.search.fts.cli` | 373.0 | 53.6 | — |
| `server.ingest.noop` (copy, nothing to read) | **12 027.7** | 503.7 | 1 179 |
| `server.ingest.one` (copy, one new conversation) | 539.4 | 390.4 | 624 |

Two of those are findings in their own right, recorded for S5/S6 rather than
fixed here:

* **The stats sweep is 1.4 s** on 21k conversations — 26 statements, so it is a
  handful of corpus-sized scans, and `get_stats` is on the `serve` request path.
* **One FTS search runs 6,352 statements.** Not the match (that is one); the
  per-hit enrichment loop is issuing one statement per row.

**What the first upgrade costs** (`bench/server_scale.py upgrade`, cold copies):
first write-open **2.6 s** (`PRAGMA foreign_keys=ON` + the pricing projection's
COMMIT, 383 statements); first ingest run **73.4 s**, of which the rollup
derivation is 28.5 s (`INSERT INTO usage_by_conv_model` 27.4 s +
`conversation_stats` 1.1 s) and a cold `ANALYZE` 37 s; the second (steady-state)
run 43.8 s, of which `ANALYZE` 33 s. Nothing there is a schema migration: the
database is already at 16, and S2a's table exists — the cost is the derived tier
being built once and the planner statistics being refreshed.

**`ANALYZE` is a top-3 cost and the audit never saw it.** `refresh_planner_stats`
(a *bounded* `ANALYZE`, `analysis_limit=400`) runs at the end of every ingest and
every merge. On this database: **94.5 s cold / 0.77 s warm** with the write-open's
64 MB cache, and 148 s total unattributed by table with a 2 MB cache —
`attributes` alone is 92.6 s, `events` 20.3 s, `event_content` 9.8 s. Its cost is
entirely page-cache dependent, so a server that keeps its database hot pays ~1 s
per run and pays ~95 s after a restart. That is an S5/S6-shaped finding (analyse
only when the corpus changed, or drop the per-write refresh for a scheduled one),
not an S3c fix.

**One push, as it is today** (`bench/server_scale.py push`, cold target, 21k
conversations — S6's baseline, nothing optimized):

| bucket | run 1 (first push, flag dirty) | run 2 |
|---|---|---|
| `_eligible_convs` (owner scoping) | 19.5 s / 21 stmts | 17.7 s / 31 stmts |
| rollup rebuild / delta | **21.9 s** (full rebuild) | 3.9 ms (delta) |
| `foreign_key_check` | 7.5 s | 15.6 s |
| `tag_assignments` fan-out | 13.5 s | 14.6 s |
| `ANALYZE` | 13.6 s | 30.9 s |
| FTS delete/rebuild | 1.1 s | 3.8 s |
| blob copy | 0.1 s | 0.3 s |
| **total** | **63.9 s** | **68.5 s** |

The audit's finding #5 is confirmed and then some: `PRAGMA foreign_key_check`
over the whole database, six statements that materialize `main.events` for the
owner scope, a full rollup rebuild whenever the flag is dirty (the delta path
takes over otherwise — S2b's win shows up here as 21.9 s → 3.9 ms), and two items
the audit did not have: the `tag_assignments` `INSERT … SELECT` fan-out and
`ANALYZE`. All of it is cold-cache I/O on a 15 GB box with a 7.8 GB database —
the server's steady state is faster — but the *shares* are what S6 has to attack,
and they are corpus-sized, exactly as #5 predicted.

### S6a — the server stops stalling on a push (and stops analyzing on every write)

The S3c baseline showed two different kinds of cost in a push: what the *server*
does around the merge (all of it on the event loop) and what the merge does
inside itself. This slice takes the first. S6b takes the second, and its baseline
is the bucket table at the end of this section.

#### 1. The push owned the event loop (high)

`@post("/api/v1/push")` was an `async def` that ran the body spool, the whole
merge, the push-log insert and a 1.3 s stats sweep synchronously. Since the
server takes pushes continually from two machines, every push froze health
checks, the web UI, and the *other* machine's push for its duration.

Measured with `bench/serve_push.py` (a real uvicorn on a copy of the production
database, one thread pushing, another polling `/api/v1/health` every 20 ms):

| | 1 push | health checks during it | median / p95 / max |
|---|---|---|---|
| before | 67.8 s | **7** | 8.6 / 12.8 / 12.8 ms |
| after | 74.3 s | **2 278** | 10.7 / 24.4 / 81.3 ms |
| after (new conversation) | 80.7 s | **2 466** | 10.9 / 24.6 / 110.3 ms |

Seven samples is not "the health check is fast" — it is the loop being free only
between the body's chunks (the 479 kB spool is 7–8 chunks), after which nothing
ran at all. The 20 ms poll interval would have produced ~3 400 samples.

The shape now: the body is accumulated and handed to a worker thread every 4 MiB
(`_SPOOL_FLUSH_BYTES`), then one `asyncio.to_thread` runs merge + push log, and a
stats refresh is *scheduled* rather than awaited. Three details carry the load:

* **Serialization is an `asyncio.Lock` in the app's state**, not a module global:
  pushes queue in submission order and the second one no longer races the first
  into `_database_busy` (a 503), while tests that build several apps stay
  independent. Lock contention from *other* writers still maps to 503 — the
  error mapping is untouched, and the lock is only ever taken by a push.
* **The worker owns the temporary file.** A client that disconnects mid-merge
  cancels the route's frame; the `finally` that unlinks the upload would then
  pull the file out from under a merge that is still reading it. Cleanup moved
  into `_receive_and_log`'s own `finally`, and the route only cleans up when it
  never handed the path over.
* **The IP is resolved before the hand-off**: `_record_push_log` takes
  `source_ip` instead of `request`, so nothing touches the request object from a
  thread.

Tests are in `tests/test_serve_push_concurrency.py`, against a real server:
`AsyncTestClient` drives the app through a blocking portal, so *every* request
blocks the caller regardless of what the app does — it can prove correctness, not
concurrency. The slow push is a patched `receive_database` that blocks on an
`Event`; the health check must answer while it is blocked. On the pre-slice code
that test fails with a client read timeout, which is exactly the bug.

#### 2. The stats sweep: what it is, and where it went (medium)

26 statements, **1.0–1.3 s warm** at 21k conversations, and one of them is ~70%
of it:

| statement | ms |
|---|---|
| `SELECT t.name, counts.uses FROM (SELECT etc.tool_id, COUNT(*) … FROM events e JOIN event_tool_call etc …)` (`fetch_top_tools`) | **680–1 045** |
| `SELECT COUNT(*) FROM events WHERE kind = 'prompt' / 'response' / 'tool_call'` | 75–150 each |
| everything else (13 statements) | ~100 total |

`fetch_top_tools` scans all 1.8M `events` and probes `event_tool_call` per row
(`EXPLAIN QUERY PLAN`: `SCAN e`, no index on `tool_call(tool_id)`, two temp
b-trees). Making it incremental from what a merge touched would mean a new
per-tool rollup table — that is a derived-tier change, not a server one — so this
slice moves the *cost* instead:

* a push schedules the refresh (`schedule_stats_refresh`) and answers; the worker
  thread coalesces bursts (N pushes during one sweep cost one more sweep) and
  exits when the queue is empty, so an idle server holds no thread;
* **`/api/v1/stats` now reads through the cache** the dashboard already used
  (`read_stats_cache(require_fresh=True)` → `refresh_stats_cache` on a miss):
  **1.3 s → 0.3 ms / 0 statements** on a hit;
* the freshness contract is unchanged: the cache is stamped with the database's
  *pre-sweep* mtime, so a reader that lands between a commit and the refresh
  recomputes rather than serving pre-push numbers. It pays ~1.1 s in a worker
  thread then (measured), not on the loop, and not more often than a push.

Left on the table, deliberately: the sweep itself is still O(corpus). A push now
pays 0 s for it and a dashboard read ~0 s, but a reader inside the ~1 s refresh
window still pays the sweep once. The lead for whoever takes it: drop the `events`
join in the unscoped case (every `event_tool_call` row belongs to a
`kind='tool_call'` event by construction — verify before relying on it) and give
`event_tool_call` a `(tool_id)` index; that is a ~700 ms → ~50 ms change, but it
changes what the number *means*, so it wants its own slice and its own review.

`run_ingest` keeps its inline warm: it is a CLI process whose next act is usually
a read, and a background thread would not survive the process. At server scale
that is 1.3 s of every `siftd ingest`, which the no-op numbers below include.

#### 3. `ANALYZE` after every write is not affordable (medium)

`refresh_planner_stats` ran a bounded `ANALYZE` at the end of every ingest and
merge: **0.6–3.1 s warm, 50.7 s cold** at 21k conversations / 7.8 GB. Two probes
decided the replacement, both on this SQLite (3.53.1):

* `PRAGMA optimize` **is not usable as the trigger.** Its growth heuristic is 25x
  *in pages* (a live corpus will not see it), and it is not even deterministic:
  in a fresh connection on a table that had grown 1 000 → 50 000 rows (47x in
  pages), the first `PRAGMA optimize` did nothing and the *second* analyzed it.
  Pre-3.46 it also skips a table it has never analyzed, which is the gap the old
  docstring named.
* A per-table `COUNT(*)` sweep to compare against `sqlite_stat1` costs
  **15.2 s cold** on this database (`attributes` 3.8 s, `content_fts_content`
  3.5 s, `events` 2.5 s, …) against **0.03 ms** for `PRAGMA page_count`.

So the policy is O(1) checks with the expensive action behind them:

| condition | action |
|---|---|
| `full=True` (`siftd db vacuum`) | `ANALYZE`, unconditionally (unchanged) |
| a table has no `sqlite_stat1` row and is non-empty | `ANALYZE "<table>"` — covers a new table and one that was empty at the last refresh, on every SQLite version |
| file size moved ≥10% since the last analyze, or that was >24 h ago | bounded `ANALYZE` |
| otherwise | two catalog lookups + `PRAGMA page_count` + `sqlite_stat1` probe |

State lives in a one-row `planner_stats(id, pages, analyzed_at)` table, created
create-if-missing (no `SCHEMA_VERSION` bump: no stored row changes meaning). A
one-table repair deliberately does not move the marker, so it cannot reset the
growth baseline and let the rest of the schema drift another 10%. Empty tables are
skipped by the sweep — they record nothing when analyzed and re-enter the set the
moment they hold a row.

| no-op ingest on the server anchor | before | after |
|---|---|---|
| warm, first run of a session | 4 369 ms (`ANALYZE` 3 136) | 1 657 ms |
| warm, steady state | 1 901 ms (`ANALYZE` 584) | 1 352 ms |
| **cold page cache** | **56 247 ms** (`ANALYZE` 50 737) | **11 648 ms** |
| statements | 774 | 785 (13 O(1) checks) |

`./dev perf --only 'server.ingest.*'` after the change: `server.ingest.noop`
**12 027 → 1 135 ms**, `server.ingest.one` **539 → 309 ms**. A *changed* database
still pays one analyze when the file has grown ≥10% (or once a day), and the
first push into a freshly upgraded database pays one because it has no marker yet
(measured: 8–12 s cold, 0.6–1.0 s warm, once).

Tests: `tests/test_planner_stats.py` — an unchanged database runs no `ANALYZE` at
all (asserted from the statement trace, not a timer), growth/shrink/age each
trigger one, a new table is analyzed alone without moving the marker,
`full=True` analyzes regardless, and the marker stays a single row.

#### Measurement conditions

The box was **contended** for most of this slice (load average 13–29 from other
work on the machine; 15 GB RAM against a 7.8 GB database plus scratch copies), so
absolute wall times move by up to 3x between runs of the same command — one
`servepush` run reported 199.8 s where the next reported 49.3 s for the identical
operation. Every before/after pair above was taken back to back under the same
load, and the load-independent facts (statement counts, the presence or absence of
`ANALYZE`, health samples per push) are what the decisions rest on. The
differences S6a claims are structural: 7 → 2 278 health samples during a push,
50.7 s of `ANALYZE` → 0, 26 statements of sweep off the response path.

#### S6b baseline: what a push still costs inside `merge_database`

One push, cold I/O, 21,095 conversations (`server_scale.py servepush --cold`,
load ~14): 55.5–69.6 s of which

| bucket | run 1 (cold, first push into a fresh copy) |
|---|---|
| `_eligible_convs` (owner scoping, 31 statements) | 17–37 s |
| `tag_assignments` fan-out (`INSERT OR IGNORE … SELECT`) | 13–30 s |
| `foreign_key_check` | 6–8.3 s |
| FTS delete/rebuild | 4–11 s |
| rollup | 12–18 s on the first push, ~10 ms on later ones (S2b delta) |
| bounded `ANALYZE` (first push only, no marker) | 8–12 s |

Nothing in that list is S6a's; the push still *takes* that long. What changed is
that the server is answering while it does.

### S6a-gate — hardening: one real bug, the upgrade path, and SQLite 3.46

Not a perf slice: three questions a release (now: a "runs on the server" build)
has to answer before it goes anywhere. One of them was a bug.

#### The stats cache could serve pre-push numbers (bug, fixed)

S6a made `/api/v1/stats` read through the stats cache. The cache's freshness
check was `siftd.db`'s `st_mtime_ns`, and the main database is WAL — a repeat of
S3c's finding 1, on the main database this time:

```python
reader = sqlite3.connect(db); reader.execute("SELECT count(*) FROM conversations")
before = db.stat().st_mtime_ns
writer = sqlite3.connect(db); writer.execute("INSERT …"); writer.commit(); writer.close()
db.stat().st_mtime_ns == before        # True — the commit went to -wal
```

With the *pre-fix* code, in exactly that state: cache said 1 conversation, the
database had 2, and `read_stats_cache(require_fresh=True)` returned the cached
one. `serve` always has a connection open (a request in flight, the refresh
worker), so this is the normal case, not a corner: the cache stayed "fresh" until
a checkpoint moved the main file, and a busy server checkpoints on the WAL's own
size schedule, not on ours.

The fix is S3c's witness, on the main database: `db_witness()` = `(mtime_ns,
size)` of `siftd.db` and of `siftd.db-wal`, captured *before* the sweep and
stored as a JSON list in the cache's `_meta` (4 `stat`s, ~4 µs; a cache hit is
~50 µs including the JSON parse, against 1.3 s for the sweep). `-shm` is absent
for S3c's reason. Two details beyond S3c:

* **An empty or absent WAL normalises to `(0, 0)`.** SQLite truncates the WAL when
  the last connection closes, and a checkpoint of nothing must not read as a
  write. Without that, a server whose connections are per-request invalidates its
  own cache between requests: measured, the first read after a push recomputed
  (851 ms) and so would every one after it. With it, the post-push read is a hit
  (8.2 ms) and the *next* one after a real checkpoint is the only recompute.
* **A cache written before the witness existed is not fresh.** `require_fresh`
  treats a missing `db_witness` as stale (one recompute after upgrading).

Tests, `tests/test_stats_cache.py::TestWalWitness` (5): a cross-connection WAL
commit invalidates (asserting first that the main file did *not* move, so it fails
for the reason it is written for — verified failing on the pre-fix code: the read
returned `conversations=1` while the database had 2); a commit inside the sweep
is never certified; the witness is stable across repeated calls and moves on both
a commit and the checkpoint; an idle reader does not invalidate; a witness-less
cache is stale. `test_refresh_uses_pre_sweep_witness_and_owner` pins the capture
order.

#### Upgrade rehearsal (`bench/release_rehearsal.py upgrade`)

A real uvicorn on a copy of the 7.8 GB production database, a health check polled
every 25 ms throughout, every step reporting its wall time *and* the largest gap
in health answers during it. A gap ≈ the step's duration means the loop was held.

| step | first time | max health gap |
|---|---|---|
| `GET /api/v1/health` | 11 ms | — |
| `GET /api/v1/conversations` (cold pages) | 13.1 s | 52 ms |
| `GET /api/v1/stats` (no cache yet) | 6.1-6.9 s | 56 ms |
| `GET /dashboard` (cached) | 10 ms | — |
| `POST /api/v1/push` (cold target) | 39-41 s | 60 ms |
| second push | 8.2-9.0 s | 76 ms |
| scheduled stats refresh | 0.9 s | — |
| `GET /api/v1/stats` (cached) | 8 ms | — |

Nothing holds the loop: every step's own cost is in a worker thread (the read
routes are `sync_to_thread=True`, the push hands off as of S6a), so the
container's 30 s/10 s/3-retry health check cannot be tripped by an upgrade. The
*requests* are slow on a cold page cache — 13 s for the first page of
conversations, 6.1-6.9 s for the first stats — but they are that one request, not
a stall.

What the first push creates (one-time, in the database): `derived_state` with
both flags clean, a `planner_stats` row, and the missing `sqlite_stat1` rows from
one bounded `ANALYZE`. Disk: +725 KB on the main file, no new files. Second push:
no `ANALYZE`, no rollup rebuild (S2b's delta), 8-9 s dominated by the merge body
that S6b has not touched yet.

The v2 embeddings index (20k chunks × 384 synthetic vectors, a real v2 shape):
a *search* refuses it with `IndexCompatError` naming `siftd embed` (0 ms);
`migrate_schema` upgrades it in place in 119 ms and fills 60k bridge rows; the
search then passes in 0.1 ms. Sidecar: the loader does not write it (only an
ingest does), so the file the indexer writes on a real `siftd embed` is
`refresh()`'s — measured elsewhere as 0.7 GB at 460k × 384.

**The server has no embeddings extra** (`python:3.13-slim` + `.[serve]`), so none
of this runs there: it is a *client* upgrade cost.

#### Version skew, both directions, real server + real `siftd db push`

| direction | result |
|---|---|
| 0.14.0 client → HEAD server | 200, `conversations: 1, owned: 1`; server created `derived_state` (both clean) and `planner_stats`; rollups 6 responses for 6 response events |
| HEAD client → 0.14.0 server | 200, `conversations: 1, owned: 1`; target has no derived-tier tables (0.14.0 does not know them) and its rollups still agree (6 for 6) |
| HEAD client → HEAD server (a slice carrying clean flags) | 200; target flags clean, rollups and conversation_stats agree, FTS has 12 docs for 12 content rows and matches the pushed text |

Two facts make this safe, both now pinned in `tests/test_version_skew.py`:
**a slice carries no `planner_stats`** and never ships a dirty flag; and **its
`derived_state` describes the sender**, so a merge must rebuild the receiver's
tier regardless of what arrived (the test asserts `conversation_stats` gained the
incoming conversation, which it would not if the clean flag had been believed).
A slice built by 0.14.0 has neither table (`_populate_slice` copies a whitelist);
`receive_database` merges it and leaves clean flags with a consistent tier.

Deployment shape this describes (from the infra repo): the server image is built
from `main` on every push that touches `src/`, `pyproject.toml` or `uv.lock` and
redeployed automatically, while clients `uv tool`-install release tags. So the
**server runs ahead of every client**, which is the direction above that merges
old slices; the reverse only appears after clients catch up.

#### SQLite 3.46.1 (the server's version)

The container links Debian trixie's libsqlite3 (3.46.1); everything the campaign
measured was on the venv's 3.53.1. Re-ran the plan-pinning and statement-count
lanes in a scratch venv built from `/usr/bin/python3` (3.13.5, SQLite 3.46.1):
`test_planner_stats`, `test_vector_loader`, `test_rollup_delta`,
`test_listing_plan`, `test_version_skew`, `test_stats_cache`, `test_merge`,
`test_derived_state` — **204 passed** — and the serve lane subset
(`test_serve_push_concurrency`, `test_serve_routes_stepup`, `test_migrations`,
`test_embeddings*`) — **196 passed, 1 skipped**.

`EXPLAIN QUERY PLAN` on the production-shaped databases, both versions:

| query | 3.53.1 | 3.46.1 |
|---|---|---|
| identity scan (`chunks WHERE embedding IS NOT NULL`) | `SCAN chunks USING INDEX idx_chunks_identity` | same |
| `_eligible_convs`, owner-scoped | conversations by primary-key index; owners LIST SUBQUERY + IN-operator index; +3.53's transparent `CREATE BLOOM FILTER` | same, no bloom line |
| `_eligible_convs`, unscoped | `SCAN conversations USING COVERING INDEX sqlite_autoindex_conversations_1` | same |

Bench rows (`bench/latency.py`, min of 3): `server.query.list` 6.5 vs 10.7 ms
(15 stmts both), `server.show.detail` 6.9 vs 11.9 ms (26 both), `server.stats`
947 vs 853 ms (26 both), `server.search.fts` 172 vs 163 ms (**6,352 both**),
`.cli` twins within 10%. Push (`server_scale.py servepush --runs 2`): first push
49.5 vs 47.7 s and second 14.3 vs 9.5 s, **identical statement counts (1335 /
1346)**; the second-push gap is page-cache state, not the version (the runs were
ordered 3.46, 3.53, so 3.53 read a page cache 3.46 had just filled).

A controlled cold `ANALYZE` of the same copy of the production database, run
interleaved: 3.46.1 38.0 s then 32.5 s, 3.53.1 32.0 s then 32.3 s. The 80 s that
appeared inside one cold push was page-cache state; the analyze itself is ~32 s
cold on this database, on either version.

**Conclusion: no plan, statement-count or structural difference.** Wall times
differ by whatever the page cache was doing, which is the campaign's standing
caveat rather than a version signal.

#### Deferrals from this turn

- `bench/release_rehearsal.py` covers `upgrade` only. A `skew` subcommand was run
  by hand (three servers, three pushes) and is described above; folding it into
  the script is not worth the fixture work until the next release gate.
- The rehearsal's v2 fixture is synthetic vectors. Without the `embed` extra no
  real embedding model can be loaded here, and the migration's cost is
  proportional to rows × `source_ids` width, not to values.
- `db remote add` cannot register an HTTP remote: its `host:path` heuristic reads
  `http://…` as host `http` (`siftd db remote add team http://127.0.0.1:8581`
  produces an SSH remote). HTTP remotes are configured in `config.toml` as the
  docs show (`[sync.remotes.team] path = "https://…"`). Documented behaviour, not
  a regression — but a sharp edge worth a one-line guard someday.

### S4 — quantization spike: measured, deferred (spike only; `src/` untouched)

`bench/quant_spike.py` (new; ~870 lines, `ruff`/`ty` clean) plus `bench/README.md`.
No production code changed, so no fidelity gate or sweep applies — the gate rule
gates *shipping* a score change, and the decision is not to ship one.

What it does: real anchor-A embeddings (12,708 × 384 `bge-small-en-v1.5`, cosine)
with 200 deterministic query rows (self-match masked), exact fp32 top-K as truth
for `K=10` (narrow) and `K=300` (the RRF pool), then variants — fp16, int8 per-row
symmetric, int8 with one global scale, and a ~70-line pure-NumPy 4-bit probe
(RHT + Lloyd-Max, data-oblivious codebook) — each alone and with exact fp32
rerank of the top 64/256 (K=10) and 600 (K=300). Throughput on anchor `b-power`
(200k × 1536, 1.2 GB fp32) measures scan, decode-only, rerank and whole-search
cost per dtype, in a fresh child per variant, warm and cold.

**Accuracy (anchor A, 200 queries).** R@K is recall of the fp32 top-K; order is the
fraction of queries whose *ordered* list matches exactly; error is cosine error
against the fp32 score.

| variant | B/vec | R@10 | order@10 | R@300 | order@300 | max err | p99 err |
|---|---|---|---|---|---|---|---|
| fp32 (S3, shipped) | 1536 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | — | — |
| fp16 | 768 | 0.8995 | 0.0000 | 0.9963 | 0.0000 | 0.0002 | 0.0001 |
| fp16 + rerank 64 / 600 | 768 | **1.0000** | **1.0000** | **1.0000** | 0.9500 | exact | exact |
| int8 per-row | 384 | 0.8925 | 0.0000 | 0.9807 | 0.0000 | 0.0057 | 0.0027 |
| int8 per-row + rerank 64 / 600 | 384 | **1.0000** | **1.0000** | **1.0000** | 0.9500 | exact | exact |
| int8 global scale | 384 | 0.8900 | 0.0000 | 0.9731 | 0.0000 | 0.0084 | 0.0040 |
| int8 global + rerank 64 / 600 | 384 | **1.0000** | **1.0000** | **1.0000** | 0.9600 | exact | exact |
| 4-bit (RHT+Lloyd-Max) | 192 | 0.8430 | 0.0000 | 0.9165 | 0.0000 | 0.0355 | 0.0176 |
| 4-bit + rerank 64 / 600 | 192 | **1.0000** | **1.0000** | 0.9998 | 0.9150 | exact | exact |

Reading it: **coarse-only quantization is not accurate enough, and exact rerank
fixes it completely.** A top-10 that lost 9–16 % of its members becomes
bit-identical to fp32 (recall and order both 1.0000) when 64 candidates are
rescored exactly — even for 4-bit. The RRF pool is the harder half: cutting 300
from 600 candidates restores int8's set but not 4-bit's. `order@300 = 0.95` with
`R@300 = 1.0000` is *not* quantization error: anchor A contains 12,079 distinct
vectors among 12,708 rows, 154 of 200 queries have an exact score tie inside the
fp32 top-300, and two rows with identical scores are interchangeable — the set
matches, the boundary representative differs.

**Throughput (anchor B, warm page cache, min of 3 runs in one sweep, load 4.8).**
`anon` is `RssAnon` — the process's own memory; peak RSS is dominated by clean,
reclaimable mapped pages and is reported in the JSON.

| variant | ms | anon MB | of which decode |
|---|---|---|---|
| **fp32 mmap GEMM (S3, shipped)** | **23.6** | 57 | — |
| fp32 mmap, BLAS 4 threads / 1 thread | 25.6 / 45.9 | 45 / 39 | — |
| fp16 native matmul | 719.2 | 39 | — |
| fp16 cast+GEMM (b2048) | 664.0 | 81 | 339.8 |
| int8 per-row cast+GEMM (b2048) | 485.2 | 73 | 162.8 |
| int8 global scale cast+GEMM (b2048) | **95.8** | 69 | 111.8 |
| int8 → int32 GEMM (b2048) | 178.9 | 51 | — |
| 4-bit unpack+GEMM (b2048) | 2233.5 | 120 | 1203.7 |
| whole search, int8 per-row + rerank 256 | 318.5 | 118 | |
| whole search, fp16 + rerank 256 | 395.7 | 88 | |
| whole search, 4-bit + rerank 256 | 1180.2 | 163 | |
| load fp32 sidecar (S3 `vector.load` shape) | 125.2 | 36 | — |
| rerank 64 / 256 / 600 rows from SQLite | 0.2 / 0.7 / 4.3 | — | — |
| rerank 64 / 256 / 600 rows from the fp32 file | 0.0 / 0.2 / 3.7 | — | — |

**Cold page cache** (files evicted in the parent before each child — an in-child
`fadvise` is a no-op on a file that process has mapped, which is why an earlier
attempt silently measured warm). Three runs, minima, box under load 6–14, so read
these as ranges: fp32 scan **407–560 ms**, int8 global **631 ms** (one outlier at
1189), int8 per-row **822–1030**, 4-bit **2104–3049**, `load.fp32` 270–380,
whole-search int8 global + rerank 600 451–1434.

The numbers say one thing four ways:

1. **Decode costs more than the GEMM it feeds.** The fp32 path hands 1.2 GB of
   mapped pages straight to a 10-thread BLAS GEMM (47 GB/s effective). Every
   quantized path must first *materialize* that same 1.2 GB of float32 in
   anonymous memory — 10–24 GB/s single-threaded, 112–170 ms for int8 alone. The
   smallest, cheapest int8 decode (one cast, no per-row multiply) is already 4.7×
   the entire fp32 scan, so no amount of smaller-read can pay for it. Cutting the
   matrix 4× cuts the *read* by 0.9 GB (~50 ms of bandwidth) and adds ~150 ms of
   write+read.
2. **There is no integer/fp16 GEMM to save you.** NumPy has no int8 BLAS: the
   int32 path is a scalar-ish loop (179 ms) and native fp16 matmul is slower than
   casting (719 vs 664 ms). A real win needs a fused C/SIMD kernel — that is the
   `sqlite-vec`-class dependency the audit put in Tier 2 for a reason.
3. **4-bit is not viable in pure NumPy at any size.** Unpacking a 154 MB file into
   float32 costs 1.2 s warm and 2.1–3.0 s cold — a fancy-index gather running at
   ~3 GB/s while the fp32 GEMM streams bytes 17× faster.
4. **Cold IO does not rescue it.** A cold fp32 scan (407–560 ms) still beats a cold
   int8 scan, because the decode's 1.2 GB materialization recurs in every
   process that runs a query; the page cache cannot hold it. Quantization would
   only win where the fp32 file's cold read exceeds that ~0.5 s materialization —
   `0.75·S/bw > 0.5 s`, i.e. > 2 GB at the measured 3 GB/s, or ~0.35 GB on a
   500 MB/s disk — and then only for the first query after the cache goes cold.

**Decision: DEFER quantization.** S3's lossless fp32 mmap is simultaneously exact
and the fastest scan on this hardware; quantization would trade a 4× smaller
*file* for a 4× slower *query* and more anonymous memory (69–120 MB vs 57 MB).
Nothing in `src/` changes, so nothing needs the gate or a sweep.

Revisit when either becomes true:

- **A native SIMD kernel exists** (sqlite-vec, a small C extension, or numpy with
  a fused int8 GEMM). Then the accuracy half is already solved: this spike proves
  int8 + exact rerank of 256 rows — 0.7 ms from SQLite — is bit-identical to fp32
  in R@10 *and* order, and that the RRF pool needs a 2× oversample (600 → 300).
  Ship it with `bench/stage1/sweep.py`, per the gate rule.
- **The corpus stops fitting in RAM on a slow disk.** The audit's own Tier-2
  trigger — `N·D` bytes > ~2 GB, i.e. ~1.3 M chunks at D=1536 — is also where
  brute-force scan itself must be replaced (filtered ANN), so quantization alone
  would not be the fix.

What this slice leaves behind: `bench/quant_spike.py` (deterministic, re-runnable
against any anchor; `--cold` implements the parent-side eviction), the result
JSONs under `bench/runs/quant-spike/` (gitignored), and the accuracy recipe above.
No `CHANGELOG.md` entry: user-visible behaviour is unchanged.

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
built by real ingest, `b-power` = 200k×1536 vectors, `server` = a local pull of
`siftd.gruel.network` (`bench/runs/anchor-server/{data,config}`, 7.8 GB — skipped
when absent, never rebuilt, never written; `./dev perf --only 'server.*'`). `--scale power --lines 200`
reproduces the audit's ~440k-event anchor; `--scale power --chunks 460000` builds
the server's shape (2.8 GB of vectors), which replaces the 200k anchor, so record
both rather than switching sizes mid-comparison. Record before/after in the
commit message; the JSON baselines are local-only.

Write-path scenarios: `vector.sidecar.growth` (one conversation grew, then
`refresh`) and `vector.load.after_growth` (the load right after) mutate a scratch
copy of `b-power`'s embeddings DB, under `bench/runs/scratch/vector-growth/`.
Both take one untimed pass first — a fresh copy's 3.9 GB chunks table is cold, so
the first scan reads from disk (~11 s at 460k) and would otherwise be reported as
the refresh cost. They also bypass `_vector_op`'s preamble on purpose: loading the
anchor's matrix first evicts the copy's pages and tripled the measured refresh.

`bench/server_scale.py` also covers the serve side: `servepush` (the blocking half
of an HTTP push, then the stats refresh it scheduled — `--inline-stats` restores
the pre-S6a shape so a before/after pair can be taken from one binary, `--cold`
evicts the copy's pages) and `stats` (the `get_stats` sweep statement by
statement, plus the read-through hit). `bench/serve_push.py` is the end-to-end
one: a real uvicorn on a copy of the production database, a push from one thread
and `/api/v1/health` polled from another, reporting the health distribution
during the push. It needs the serve extra, so run it with the serve venv:

```console
/tmp/siftd-serve-venv/bin/python bench/serve_push.py --runs 2 [--replace]
```

For "where does the time go" rather than "how long", `bench/server_scale.py`
classifies every statement a call executes into the audit's buckets
(`upgrade` / `noop` / `push`). The `push` numbers only live there: a harness
scenario repeats one prepared operation, and a second merge is a no-op.

Gate rules: bit-identical changes → `bench/stage1/fidelity_gate.py` only.
Candidate-selection or score changes → gate + determinism check. Quantization →
`bench/stage1/sweep.py`, not just the gate.

## Gotchas learned the hard way

- `_EmbeddingCache.invalidate()` did **not** free the matrix: a reload kept the old
  1.2 GB array referenced, which is why peak RSS measured 5.0–6.4 GB for a
  1.2 GB matrix. **Fixed by S3** (snapshot + real invalidation): 111–187 MB.
- `./dev perf --only 'search.*'` measures a peak RSS that can leak across scenarios
  when the *parent* has just touched a big anchor (one run reported 117.8 MB for
  every search scenario, including an fts search that peaks at 43 MB on its own).
  When a number looks wrong, run the single scenario.
- `./dev perf` scenarios are isolated on purpose: corpora are keyed by
  `(scale, lines)` and `ingest.noop` runs against a throwaway copy. Both were
  bugs that made early numbers lie (silent full re-ingest; mutated anchor).
- Two 460k anchors in one page cache is one too many. Running the `vector.*`
  scenarios at `--chunks 460000` *after* building that anchor made
  `vector.sidecar.growth` report 10.7 s instead of ~0.75 s: the scratch copy's
  pages were evicted by the anchor's own 6.7 GB of files, so the identity scan
  went to disk every pass (measured identically cold and warm in-process). The
  warm number comes from scanning the *anchor* (0.73 s at 460k). Check
  `uptime`/`free` before believing a 460k number, and prefer measuring one
  anchor's worth of files at a time.
- The identity scan (`SELECT rowid, id … WHERE embedding IS NOT NULL ORDER BY
  rowid`) reads the whole chunks table: 0.73 s warm, **11 s cold** at 460k ×
  1536. It is in every load *and* every `refresh`, so it is the number to attack
  next (see S3b "Not done").
- `read_manifest` must use positional row access: the bench builds a synthetic
  index on a plain `sqlite3.connect`, and `row["key"]` raises `TypeError` there
  (the indexer's connections set `row_factory`).
- `_ROW_DTYPE` is 40 bytes/row (rowid + 32-byte chunk id). A `S32` field means
  ids are compared as bytes: ids differing only past 32 bytes would look equal —
  chunk ids are 26-char ULIDs, so this is a documented bound, not a live risk.
- `./dev perf --only 'a,b'` does not split on commas: it is a glob/regex-ish
  match per argument. Use two `--only` flags or a wildcard.
- **`run_ingest(scan_paths=[])` scans the adapters' default locations**, which
  means the machine's real `~/.claude/projects` and `~/.pi/agent/sessions`. A
  first version of `bench/server_scale.py` did exactly that and "measured" a
  no-op run as 222 s and 2.1M statements while quietly ingesting the operator's
  own conversation logs into a scratch copy (the real database was never
  touched — the write target was the copy). Pass an explicit, existing, empty
  directory to measure "nothing to read".
- `run_ingest(adapter_names=[])` means **every** adapter, not none.
- `scan_paths=[<a file>]` discovers **nothing**: `discover_files` globs each
  location as a directory. Pass the corpus directory. (Both mistakes showed up
  as "0 conversations" in a slice/ingest scenario, which is at least loud.)
- `./dev perf` repeats one prepared operation, so a *writing* scenario that
  consumes its own work (a merge, a push) measures a no-op on runs 2..N. Pushes
  live in `bench/server_scale.py push`, which copies per run and pushes a
  different conversation each time.
- Two 460k anchors in one page cache is one too many. Running the `vector.*`
  scenarios at `--chunks 460000` *after* building that anchor made
  `vector.sidecar.growth` report 10.7 s instead of ~0.75 s: the scratch copy's
  pages were evicted by the anchor's own 6.7 GB of files, so the identity scan
  went to disk every pass (measured identically cold and warm in-process). The
  warm number comes from scanning the *anchor* (0.73 s at 460k). Check
  `uptime`/`free` before believing a 460k number, and prefer measuring one
  anchor's worth of files at a time.
- The identity scan (`SELECT rowid, id … WHERE embedding IS NOT NULL ORDER BY
  rowid`) reads the whole chunks table: 0.73 s warm, **11 s cold** at 460k ×
  1536. **S3c removed this** (covering index); the row is kept because the same
  mistake is one `ORDER BY` away — see the S3c section.
- `read_manifest` must use positional row access: the bench builds a synthetic
  index on a plain `sqlite3.connect`, and `row["key"]` raises `TypeError` there
  (the indexer's connections set `row_factory`).
- `_ROW_DTYPE` is 40 bytes/row (rowid + 32-byte chunk id). A `S32` field means
  ids are compared as bytes: ids differing only past 32 bytes would look equal —
  chunk ids are 26-char ULIDs, so this is a documented bound, not a live risk.
- `./dev perf --only 'a,b'` does not split on commas: it is a glob/regex-ish
  match per argument. Use two `--only` flags or a wildcard.
- **The box has other tenants.** For most of S6a the load average sat between 13
  and 29 (another worktree's pytest suite, a Lean `difftest`, chromium) and one
  command could report 199.8 s where the next reported 49.3 s for the identical
  operation. Take before/after pairs back to back, prefer counts (statements,
  health samples per push, presence of `ANALYZE`) over wall time, and write the
  load average next to any wall time that survives into a report.
- **`litestar.testing.AsyncTestClient` cannot show concurrency.** It drives the
  app through a blocking portal (`start_blocking_portal`), so `await
  client.post(...)` blocks the caller's loop for the whole request — a ticker
  started before the request does not tick until it returns, and
  `asyncio.to_thread` inside a handler looks synchronous from outside. Correctness
  tests are fine on it; anything about responsiveness needs a real server
  (`bench/serve_push.py`, or the uvicorn fixture in
  `tests/test_serve_push_concurrency.py`).
- **The serve lane needs its own venv.** `litestar`/`uvicorn` are the `serve`
  extra, and `./dev check` syncs the base extras, which uninstalls them. Create
  `/tmp/siftd-serve-venv` with `UV_PROJECT_ENVIRONMENT=… uv sync --extra dev
  --extra serve` and run `-m "serve and not embeddings"` there — the `embeddings`
  marker is what excludes the semantic-search tests that need `fastembed`.
- `bench/latency.py::push_slice(replace=True)` used to point the slice's
  conversation at the *target's* harness id without copying the harness row, so
  every `--replace` push died in preflight with an FK violation. Fixed; the fix
  is why `--replace` works at all now.
- The **first** push or ingest into an upgraded database still pays one bounded
  `ANALYZE` (8–12 s cold at 21k conversations): the new `planner_stats` marker
  does not exist yet. Only the first.
- The server's SQLite is **3.46.1** (Debian trixie, `python:3.13-slim`), not the
  venv's 3.53.1. The proxy on this host is `/usr/bin/python3` — verify with
  `python3 -c "import sqlite3; print(sqlite3.sqlite_version)"` — and a scratch
  venv costs one command:

  ```console
  uv venv /tmp/siftd-py313 --python /usr/bin/python3
  uv pip install --python /tmp/siftd-py313/bin/python -e '.[dev,serve]'
  /tmp/siftd-py313/bin/python -m pytest tests/test_vector_loader.py tests/test_planner_stats.py -q
  ```

  Running a bench under it is the same interpreter swap. No plan or statement
  count differed between the two versions; the wall-time gaps are page-cache
  state, so always interleave the two versions rather than running one after the
  other (the second run inherits the first's warm pages).
- `bench/release_rehearsal.py` starts uvicorn itself, so it needs the **serve
  venv**, and it must run with `XDG_*` pointing into its own workdir because the
  stats cache lives under `XDG_CACHE_HOME`. It deletes nothing on its own: point
  `--workdir` at a scratch directory and expect ~8 GB per copy of the anchor.
- **The help snapshots were comparing the wrong interpreter.** `run_siftd` shelled
  out to `uv run siftd`, which resolves the *project* environment, not the
  interpreter running pytest — so a 3.13 test run compared 3.14's argparse
  rendering (where a mutually exclusive group containing a positional moves to
  the end of the usage line) against the py313 snapshot, and every version's
  snapshot looked stale except the one the project venv happened to be. The
  snapshots were right; the harness was wrong. `run_siftd` now runs
  `sys.executable -c "from siftd.cli import main; …"`, and both lanes pass with
  the snapshots untouched. (This also corrects the release-gate note that said
  `main`'s 3.13 lane was red — it was this, and it was never red in CI, where the
  project environment *is* the matrix interpreter.)
- `siftd db remote add name http://…` does **not** create an HTTP remote: the
  `host:path` heuristic splits on the first colon and registers host `http`.
  Write `[sync.remotes.name] path = "http://…"` into `config.toml` directly.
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
- `POSIX_FADV_DONTNEED` from inside a process that has the file mapped is a no-op
  on Linux: a "cold" scan measures warm unless the *parent* evicts before the
  child opens its map. `bench/quant_spike.py --cold` does it in the parent for
  exactly that reason; an earlier in-child version reported cold fp32 at 25 ms,
  identical to warm.
- Bench anchors carry an embeddings schema too. After S3 bumped it to v3, every
  `search.*` scenario failed with "needs rebuilding" because the anchor's derived
  index predated `chunk_events` — and the migration a user runs
  (`siftd embed --rebuild`) needs the embedding model, which a bench box does not
  have. `ensure_anchor_bridge()` in `bench/latency.py` fixes the anchor in place
  (bridge rows from `source_ids` + the version stamp; vectors untouched) so the
  scenarios keep measuring the corpus they measured before.
- Cold page cache roughly doubles-to-quintuples every number here. State whether
  a measurement was warm; the 440k baseline records both.
