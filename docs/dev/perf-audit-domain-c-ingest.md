<!-- Appendix to docs/dev/perf-audit-2026-11-29.md. Produced by a parallel sub-audit agent at commit 72e640a7. -->

# Domain C — ingestion, adapters, blob store

Audited at `72e640a7` (v0.14.0). Env: `.venv` Python 3.14, numpy present, repo unmodified.
All measurements: `/tmp/bench/gen_logs.py` (corpus), `/tmp/bench/bench.py` (phase-instrumented
`ingest_all`), synthetic DBs under `/tmp/siftd-ingest-bench/`.

**Corpus (F/files):** 2,020 Claude-Code-shaped JSONL files, 112,154,820 B total = 2,000 small
(3,622 B, 4 records, 4 events each) + 20 large (5,245,541 B, ~4,204 records, 4,205 events each),
5 distinct workspaces, unique session id per file. Cold ingest: **C=2,020, E=92,081**
(23,020 prompts / 46,040 responses / 23,020 tool calls), 23,020 tool results → 158 MB DB.

Constants below are *measured* unless marked (est.). Symbol vocabulary per `common.md`.

---

## 0. Direct answers to the brief

| Question | Answer |
|---|---|
| Files stat'd/opened/read per run | **discover**: 1 `is_file()` stat + 1 `Path.resolve()` (readlink chain) per matched file, plus directory `scandir` per glob (`sdk.py:70-96`). **Loop**: 1 `stat` + 1 indexed `SELECT` on `ingested_files.path` + 1 `os.path.realpath` per file (`orchestration.py:881-889`). **Changed files are opened twice and read twice in full**: once by `compute_file_hash` (SHA-256, `sqlite.py:3605`), once by `read_jsonl` (`assembly.py:770`). Unchanged files are opened **zero** times. |
| Bytes read | Streamed, never slurped, for JSONL (`read_jsonl` → `jsonl_units`, one line at a time, `assembly.py:770-800`). `hashlib.file_digest` streams in 64 KB blocks. **Whole-file** `read_text()` for `aider`, `vscode`, and the three web adapters. `opencode` streams SQLite rows but `fetchall()`s per session. |
| JSON encode/decode passes over the same text | Tool result of size S: ① `raw.decode()` → ② `json.loads` → ③ `json.dumps` at `store_conversation` (`sqlite.py:3479`) → ④ `json.loads` again inside `insert_event_tool_call` (`events.py:187`) → ⑤ `json.dumps` after filtering → ⑥ `content.encode()` + SHA-256 → ⑦ SQLite binds S (copy) → ⑧ `RETURNING content` hands S back to Python (`blobs.py:66`). **≥4 full copies, 2 JSON parses, 2 string scans** (base64 + magic-bytes). Response/prompt blocks: `json.dumps` in Python (`sqlite.py:3390,3461`) then SQLite `json_valid()`+`json_extract()` re-parses the same JSON inside the FTS insert (`fts.py:112-127`), then FTS tokenizes. |
| SQL statements per conversation / per event | Small file, first sight of the harness: **49** statements; steady state **33**. Per event ≈ **7.1** all-in (measured 29,825 statements for one 5 MB file / 4,205 events): 1 `events` INSERT + 1 `event_content` INSERT + 1 `attributes` upsert + ~1.5 FTS rows-and-internals + 1 `models` SELECT per response + (tool results) 6. **One `execute` per row — no `executemany` anywhere in the store path** (grep: none in `storage/` store functions). |
| Ledger / dedupe keys | `ingested_files.path` UNIQUE (1 indexed SELECT/file); `file_hash` = SHA-256 over the **whole file bytes**; session strategy: `(file_mtime, file_size)` marker + per-conversation `UNIQUE(harness_id, external_id)`; adapters may add a **content revision** attribute per conversation (a digest of the source's own rows, compared with 2 indexed `attributes` reads per candidate, `orchestration.py:283-331`). |
| O(F·C) / O(C²) step | Yes — four: (a) `rebuild_rollups` at the end of *every* run is O(C+E) (`orchestration.py:1048`); (b) `resolve_session_conversation` `SCAN conversations` per orphan subagent (`sessions.py:453`, plan verified); (c) FTS delete of a replaced conversation scans the whole index (`sqlite.py:3576-3584`); (d) `_claimant_conversations` re-parses every other path claiming the row (`orchestration.py:542`). Details in §3. |
| Memory | One **whole conversation** is materialized (streamed file → full object tree). Peak **11.4 MB for a 5.25 MB file** (2.2× file, ~3.6 KB/event, `tracemalloc`). Discovery materializes **all F sources** (`orchestration.py:797`). Process RSS plateaus at 138 MB (SQLite 64 MB page cache + mmap) regardless of F; the end-of-run rollup spikes **+263 MB at E=495k**. |
| Idempotence fast path | Exists and **does skip reading the file**: `_stat_unchanged` compares mtime+size only (`orchestration.py:212-240, 888`). Second run over 2,020 files = **395 ms** (20 µs/file, zero opens). Invariant: an **errored row is never skipped** ("re-examined every run, whatever its stat says" — self-healing, `orchestration.py:220-240`), so every failed file costs a full read+hash+parse on every run. |
| Transaction scope | **Not one run transaction**: `BEGIN IMMEDIATE` per source, `COMMIT` per source (`orchestration.py:1270, 1500-1540`). Plus small commits for alias registration and stat-only updates, then one final transaction for pricing + full rollup rebuild. Measured WAL peak **12.1 MB** for this corpus; the rollup transaction writes C rows of both derived tables per run, so WAL chunk ∝ C. |

---

## 1. `ingest_all` source loop — full scan + per-source transaction

1. **entrypoint** — `src/siftd/ingestion/orchestration.py:741 ingest_all()`, reached by
   `siftd ingest` → `api/ingest.py:run_ingest` → `_run_ingest_locked`.
2. **work type** — full-scan (files) + transaction/journal churn (one txn per source).
3. **inputs** — F sources, materialized as a list (`:797`); `_Run.spellings` loads
   `SELECT path FROM ingested_files WHERE harness_id = ?` once per harness, O(F) rows in RAM.
4. **outputs** — `IngestStats`, per-harness counters; nothing O(F) beyond the source list.
5. **complexity** — time Θ(F·(discover + stat + select)) + Σ parse + Σ store; no cap.
   Disk: 1 `scandir`/dir, 1 stat + 1 readlink-chain + 1 SELECT per file.
6. **invariants** — `PRAGMA synchronous = OFF`, `defer_foreign_keys = ON` for the run (`:794-795`);
   an ingest lock (`api/ingest.py:_ingest_lock`) excludes other ingests but not `siftd tag`, hence
   the `BEGIN IMMEDIATE` before any read in `_find_target` (`:1270`).
7. **evidence** — `orchestration.py:797, 881-899`; `sdk.py:70-96`; measured discover
   **40-90 µs/file** (90 ms for 2,020 files warm, 160 ms cold), i.e. ~1.2-1.8 s at F=20,000.

---

## 2. `store_conversation` — the dominant term (58% of cold ingest)

1. **entrypoint** — `src/siftd/storage/sqlite.py:3295 store_conversation()`, called per
   conversation from `_execute` (`orchestration.py:1399`).
2. **work type** — N+1-shaped row-by-row insert; serialize (JSON per block).
3. **inputs** — T prompts, E events, per-response model/provider lookups; one `events` INSERT per
   event, one `event_content` INSERT per block, one `attributes` upsert per attribute.
4. **outputs** — rows; no unbounded materialization beyond the conversation object itself.
5. **complexity** — time Θ(E + blocks + attrs) with ~48 µs/event and ~7 statements/event
   (measured). Disk: 1 statement/row (no batching). Per-response `SELECT id FROM models
   WHERE raw_name = ?` — **one per response, no run-scoped cache** (`sqlite.py:2988, 3436`);
   per-conversation `harnesses` SELECT ×2, `workspaces` SELECT ×1, `providers` SELECT ×1,
   `tool_aliases` lookup ×1 per distinct tool name.
6. **invariants** — `commit=False` by default; the caller owns the transaction. `store_conversation`
   *always* mints a fresh ULID, so `index_conversations` may be insert-only (see `fts.py:168-190`).
   `set_attribute` is an upsert so re-ingest is idempotent.
7. **evidence** — measured: 4.45 s of a 7.65 s cold ingest (58%); small file 252 µs (4 events,
   63 µs/event), 5.25 MB file 206 ms (4,205 events, 49 µs/event). ULID generation alone is
   **1.77 µs/row** (`ids.py:25`) ⇒ ~250k ULIDs ≈ 0.44 s of that 4.45 s.

**Tool-call tagging is per-call SQL**: `tag_shell_command` does `SELECT id FROM tags` +
`INSERT OR IGNORE tag_assignments` for *every* shell tool call (`tags.py:715-750`) — measured
1,051 + 1,051 statements for 1,051 tool calls in one file; and `tag_derivative_conversation`
runs per call too (`tags.py:816`).

---

## 3. The O(C + E) rebuild that every ingest run pays

1. **entrypoint** — `orchestration.py:1048 rebuild_rollups(conn, commit=True)` →
   `storage/usage_rollup.py:256` → `rebuild_usage_by_conv_model` (`DELETE FROM usage_by_conv_model`
   + one `GROUP BY` insert) then `rebuild_conversation_stats` (`DELETE FROM conversation_stats`
   + `INSERT ... SELECT FROM conversations` with 4 correlated subqueries per conversation,
   `conversation_stats.py:80-100`).
2. **work type** — full-scan + re-aggregation; transaction/journal churn (one big txn).
3. **inputs** — **all** C conversations and **all** E events/attributes, not this run's.
4. **outputs** — C rows in each derived table; unbounded, independent of what was ingested.
5. **complexity / measured** —

   | C | E | responses | `rebuild_rollups` | transient RSS |
   |---|---|---|---|---|
   | 1,000 | 12,000 | 8,000 | 42 ms | — |
   | 4,000 | 48,000 | 32,000 | 134 ms | +20 MB |
   | 16,000 | 192,000 | 128,000 | 572 ms | +94 MB |
   | **5,000** | **495,000** | **330,000** | **1,623 ms** | **+263 MB** |

   Dominant term: **O(E) scan of `events`+`event_response`+`attributes`**, ~3 µs/event + ~35 µs/
   conversation; `temp_store = MEMORY` (`sqlite.py:366`) makes the sort spill into the heap, hence
   ~0.5 KB/event of transient RSS. At the power-user scale in `common.md` this is **~1.6 s per
   ingest run, on ~0 work done** — it was 57% of the measured no-op run (227 ms of 395 ms).
6. **invariants** — `cost` stored unrounded here, rounded once in `conversation_stats`; the
   provider→price join must stay 1:1 (the "290x fan-out class" comment, `usage_rollup.py:94-100`).
   Full delete+insert is deliberate (a *rebuild*, not a delta) — but nothing keys it on
   `stats.files_ingested > 0`, and there is no dirty-conversation path.
7. **evidence** — `orchestration.py:1042-1048`; measured tables above; WAL carries the whole
   rebuild (`wal_peak 12.1 MB` after a 2,020-conversation run).

---

## 4. Blob store — `store_content` is 6.7× a plain insert

1. **entrypoint** — `src/siftd/storage/blobs.py:33 store_content()`, from
   `events.py:162 insert_event_tool_call` (one call per tool result).
2. **work type** — dedupe/hash + serialize; extra statement churn.
3. **inputs** — S bytes per tool result; B total.
4. **outputs** — one `content_blobs` row, `RETURNING content` (the whole blob back into Python).
5. **complexity** — 3 statements per blob (`SAVEPOINT` / upsert+`RETURNING` / `RELEASE`) plus
   `encode()`+SHA-256 and, upstream, a full `json.loads`→filter→`json.dumps` round trip.
   **Measured 29.8 µs per 1.4 KB blob vs 4.4 µs for the same row as a plain INSERT** (6.7×);
   SHA-256 alone is 1.1 µs. At 23,020 blobs that is ~0.68 s (~9% of cold ingest); at B=2 GB it is
   ~25 s if the run is blob-heavy.
6. **invariants** — fail-closed on SHA-256 collision (rollback to savepoint, `blobs.py:56-79`);
   `ref_count` maintained by triggers only (`events.py:18-50`); `_batch_timestamp` shares one
   ISO timestamp per batch, reset on rollback/open.
7. **evidence** — `/tmp/bench` micro run; `blobs.py:33-82`; `events.py:178-201`.

---

## 5. FTS index insert and delete

1. **entrypoint** — `storage/fts.py:168 index_conversations()` (from `sqlite.py:3400`) for insert;
   `sqlite.py:3535 delete_conversations()` for the delete half.
2. **work type** — tokenize; full-scan (delete half).
3. **inputs** — indexable blocks of one conversation (insert); **the entire index** (delete).
4. **outputs** — one `content_fts` row per text/thinking block; C×~1.5 rows total.
5. **complexity** — insert is conversation-scoped via `idx_events_conversation_kind` (good, quote:
   *"Paying that scan once per ingested conversation would make bulk ingest cost conversations ×
   index size"*, `fts.py:180-188`). **The delete half cannot be scoped**: `conversation_id` is an
   FTS5 `UNINDEXED` column, so `DELETE FROM content_fts WHERE conversation_id IN (…)` scans every
   row. Measured: 23,020 rows → 4.2 ms; 66,666 → 9.2 ms; 200,000 → **30.9 ms** (~0.13 µs/row).
   Extrapolated to ~750k rows (E=500k): **~100 ms per replaced conversation**. `--reparse` over
   20,000 files then costs ~33 min of pure FTS scan; a merge slice pays it per conversation too.
6. **invariants** — insert-only for a fresh conversation id (precondition documented at `fts.py:170`);
   every writer shares `_INDEX_INSERT` so index and drift check cannot disagree (`fts.py:107-116`).
   Bench re-gate policy: ranking is not touched by ingest, but `content_fts` content is.
7. **evidence** — measured FTS micro-bench; `sqlite.py:3535-3584`.

---

## 6. Replace path (re-ingest of a changed file)

1. **entrypoint** — `orchestration.py:1399 _execute()` → `:1445 _take_conversation_for_replacement`
   → `snapshot_conversation` + `delete_conversation`.
2. **work type** — dedupe/hash + graph-traversal (tag carry) + full-scan (FTS delete) + re-serialize.
3. **inputs** — 1 conversation, its events, its tag assignments.
4. **outputs** — carryover snapshot (bounded by tags on that conversation).
5. **complexity** — Θ(events of conversation) for the cascade + Θ(FTS rows) for the delete +
   Θ(tags) via the CROSS JOIN-pinned queries (`replacement.py:166-226, 438-522`, both pinned to the
   events-first plan because *"without it the plan … seeks every event-kind assignment in the whole
   database, per call"*). Measured on the 2,020-conversation / 69,061-FTS-row DB: replacing one
   5.25 MB file = **405 ms in the file path** (parse 74 ms + `snapshot+delete` 118 ms + re-store
   195 ms) **+ 223 ms rollups + 91 ms discover** = 773 ms wall.
6. **invariants** — delete-then-insert is forced by `UNIQUE(harness_id, external_id)`
   (`replacement.py`/`_take_conversation_for_replacement` docstring); `--reparse` declines a replace
   that would lose user tags (`_declined_for_tags`, `orchestration.py:1365`).
7. **evidence** — measured `replace` run; `orchestration.py:1430-1470`.

---

## 7. Adapter read/decode/assemble (per file)

1. **entrypoint** — `contract.py:DecodingAdapter.assemble` → `assembly.py:826 assemble()` →
   `read_jsonl` + `jsonl_units` + `decode` + `Assembler.feed`.
2. **work type** — string scan (line split, UTF-8 decode, `json.loads`) + in-memory tree build.
3. **inputs** — bytes of one file; blocks/records per line.
4. **outputs** — one `Assembly` = conversations + `Ledger`; **the whole conversation is
   materialized** (prompts/responses/tool calls/timeline) before storage.
5. **complexity** — Θ(bytes) + Θ(records); measured **69-79 MB/s** for Claude-Code shapes
   (5.25 MB file: 74 ms parse, of which 22 ms I/O read and 52 ms decode+assemble); 3.6 KB file:
   150 µs (read 33 µs). Ledger bookkeeping is O(records): `Ledger.dispositions` is a `Counter` over
   `(record type, disposition)` and `Ledger.count()` **sums the whole Counter** — called 3× per
   source (`orchestration.py:196-206, 848`), fine at ~6 buckets but O(distinct types).
   `Assembler.call_identity` loops on `call_id`, `call_id:2`, … while the id is taken
   (`assembly.py:379-386`) — O(k²) in duplicate call ids within one conversation (bounded: k is
   duplicate tool ids, normally ≤ 2).
6. **invariants** — "no unit can vanish between the reader and the ledger" (`assembly.py:1-30`);
   decoding is total; parsing never reads the wall clock; `_fill_timestamps` is O(records).
7. **evidence** — `assembly.py:770-845`; measured parse benchmarks.

---

## 8. Peek — every invocation re-parses whole files

1. **entrypoint** — `peek/scanner.py:29 list_active_sessions()` → `:160 _scan_session_file()` →
   the adapter's `peek_scan`; `peek/reader.py:read_session_detail` calls `peek_scan` **and**
   `peek_exchanges`; `peek/follow.py:325 read_follow_context` assembles the whole file and
   `:498 _seed_charges` makes a **second** full pass for usage accounting.
2. **work type** — full-scan (bytes) + reparse, per invocation, with **no cache and no tail-only
   mode**.
3. **inputs** — every file under the adapter locations whose mtime is inside the threshold
   (`_discover_files`, `scanner.py:83-140`), then the whole file.
4. **outputs** — `SessionInfo` per file; sorted list (bounded by `limit` *after* all scans).
5. **complexity** — Θ(Σ bytes of candidate files). Measured via the derived hooks:
   **0.10 ms per 3.6 KB file, 66 ms per 5.25 MB file** (79 MB/s); `peek_exchanges` on the same
   5.25 MB file **73 ms** (a second full parse). `list_active_sessions` over the 2,020-file corpus
   (582 files discovered by the adapters that expose `peek_scan`) took **7.3 s**; against a real
   `~/.claude` corpus it took **9.8 s for 564 files**. Each session then pays
   `get_worktree_branch` (filesystem walk, uncached) and `get_canonical_workspace_path`
   (`lru_cache(256)`, `git.py:165`).
6. **invariants** — peek must agree with ingest classification, hence the shared decoder
   (`peek_projection.py:1-30`) — this is the design cost being paid. Subagent sidecar enrichment
   adds one extra `read_text` per subagent file (`claude_code.py:109-124`).
7. **evidence** — measured; `scanner.py:83-190`; `follow.py:325-360, 498-520`.

---

## 9. Backfill (maintenance paths)

1. **entrypoint** — `backfill.py:162 backfill_response_attributes`, `:312 backfill_filter_binary`,
   `:73 backfill_shell_tags`, `:246 backfill_derivative_tags`.
2. **work type** — reparse + N+1-ish per-row updates + string scan.
3. **inputs** — every `ingested_files` row for claude_code (bytes B); every `content_blobs` row (B).
4. **outputs** — attribute upserts (`set_attribute` per cache field) or new blobs.
5. **complexity** — `backfill_response_attributes`: full `load_jsonl` per file **plus** one SELECT
   per record (index-backed: `UNIQUE(conversation_id, kind, external_id)` gives
   `SEARCH events USING INDEX sqlite_autoindex_events_2`, verified by `EXPLAIN QUERY PLAN`) **plus**
   up to 2 upserts per record; O(bytes + records) with ~3 statements per usage carrier, then a
   full `rebuild_rollups`. `backfill_filter_binary` filters with 5 `LIKE '%…%'` predicates over
   `content_blobs.content` (`backfill.py:333-343`) → **full scan of all B bytes, no index possible**.
   `backfill_derivative_tags` scans every `tool_call` of two tools and `parse_json`s each input.
6. **invariants** — dry-run mode; blob refcounts maintained only by triggers (`backfill.py:378-395`).
7. **evidence** — code cited; EXPLAIN plan captured in `/tmp/bench`.

---

## 10. Small-scope items (measured, low weight)

| item | cost | note |
|---|---|---|
| `ids.ulid()` (`ids.py:25`) | **1.77 µs** | per row; ~250k ULIDs per cold run ≈ 0.44 s |
| `pricing.load_pricing_reference()` (`pricing.py:79`) | 2.4-4.2 ms, 112 entries | TOML re-parsed per call; no cache |
| `ensure_pricing_table` (`sqlite.py:2388`) | 3.2-7.2 ms/run | ~3 statements **per pricing entry** (~300 statements/run) |
| `refresh_planner_stats_after_write` (bounded ANALYZE) | 7.5 ms @ C=2k/E=92k | after every CLI ingest |
| `warm_stats_cache` → `get_stats` | 33 ms @ C=2k/E=92k (est. ~160 ms at C=5k/E=500k) | `COUNT(*)` sweep over every table, after every ingest |
| `get_canonical_workspace_identity` (`git.py:273`) | **1.3 ms** per new workspace path per run | one `git remote get-url` subprocess; cached only in `_Run.workspace_cache` |
| `get_worktree_branch` when the log states no branch | 0.05 ms (git) / fs walk | **no cache**; per conversation (`sqlite.py:3327`) |
| `content.filters.has_large_base64` (`filters.py:89`) | 166 µs per 200 KB string | scans the whole string (~1.2 GB/s) on every tool result |
| `storage/turns.load_turns` (`turns.py:113`) | Θ(events of conv) | read path; `event_turn_ordinal` folds per call — callers must fold once |

---

## 11. Memory model

```
peak RSS  ≈ 54 MB (interpreter+libs+numpy-free)
          + 64 MB SQLite page cache   (PRAGMA cache_size=-64000)
          + transient: 2.2 × largest_conversation_bytes      (11.4 MB for a 5.25 MB file)
          + end-of-run: ~0.5 KB × E                          (263 MB at E=495k, temp_store=MEMORY)
```
- **Per file**: streamed read (O(longest line)), then the whole conversation object tree
  (`_Build.timeline` holds a tuple per record; blocks hold their text) held until the store and the
  per-file commit finish. So f(largest file) ≈ 2.2 × size, **not** f(F).
- **Discovery** is the one f(F): `list(discover_all(...))` (`orchestration.py:797`) + `_Run.spellings`
  (every `ingested_files.path` per harness) + `totals`/`seen` dicts. Measured RSS plateau at
  138 MB by file ~1,000 of 2,020 and flat afterwards, i.e. the f(F) part is small (a `Source` is
  a wrapper over a `Path`, tens of bytes); the 85 MB of growth is SQLite cache + heap, not sources.
- **Never materialized**: the whole directory, the whole corpus, the whole file (JSONL path).

---

## 12. String / regex / binary filtering

- Per line: `line.strip()` **and** `raw.decode("utf-8")` then `.strip()` (two strip passes,
  `assembly.py:787`); `json.loads` on every non-blank line.
- `parse_block(block)` runs `filter_binary_block` on **every** content block at decode time
  (`claude_code.py:_user/_assistant` → `_jsonl.parse_block`), and tool *results* are filtered
  **again** at store time (`events.py:186-193`). So binary detection runs twice for the same
  block/result.
- `is_binary_content` inspects only `content[:1000]` (`filters.py:68-86`); `has_large_base64`
  scans the whole string with `[A-Za-z0-9+/]{500,}` after a length gate (`filters.py:89-101`).
- `BASE64_PATTERN.search` is the only unbounded regex; measured 1.2 GB/s.

---

## 13. Ranked at power-user scale (F=20,000, C=5,000, E=500,000, B=2 GB)

| # | path | dominant cost | projected |
|---|---|---|---|
| 1 | Cold first ingest (`ingest_all`) | 58% `store_conversation` (48 µs/event) + 23% parse (70 MB/s) + 15% hash (147 MB/s cold) | **~110-140 s for 2 GB** |
| 2 | `rebuild_rollups` on every run | O(C+E) full re-aggregation + ~0.5 KB/event RSS | **1.6 s + 263 MB every run, incl. no-op** |
| 3 | FTS delete per replaced conversation | O(total FTS rows) because `conversation_id` is UNINDEXED | **~100 ms × replaced conversations** (`--reparse` of 20k files ≈ 33 min of scan alone) |
| 4 | discover + skip sweep | 40-90 µs/file discover + 20 µs/file skip | **1.2-2.2 s** per run at F=20k |
| 5 | Peak over the recent set | full parse of every candidate file, twice for the detail view | **~80 MB/s of recent bytes per invocation** |
| 6 | `resolve_session_conversation` miss | `SCAN conversations` per orphan subagent | est. 1-2 ms × orphan subagents (F_sub·C) |
| 7 | blob store `store_content` | 6.7× a plain insert + full `RETURNING` round trip | ~25 s over 2 GB of tool output |

---

## TOP 3 IN THIS DOMAIN

| rank | entrypoint | dominant complexity | why it hurts | confidence |
|---|---|---|---|---|
| 1 | `orchestration.py:1048 rebuild_rollups` (every `siftd ingest`) | Θ(C + E) full delete+re-insert of the derived tier, +~0.5 KB/event RSS | measured 1.62 s and +263 MB at C=5k/E=495k **even when nothing was ingested**; 57% of a no-op run; scales with the corpus, not the delta | high (measured) |
| 2 | `sqlite.py:3295 store_conversation` (per-changed-file) | Θ(E + blocks + attrs) at ~48 µs and ~7 statements per event, one `execute` per row, `models`/`harnesses`/`workspaces`/`tags` SELECTs per row or per conversation | 58% of cold-ingest wall; the reason a 2 GB backfill is ~2 min; no `executemany`, no per-run entity cache | high (measured) |
| 3 | `sqlite.py:3535 delete_conversations` ← `orchestration.py:1445` (replace / `--reparse` / merge) | Θ(total FTS rows) per replaced conversation (UNINDEXED `conversation_id`), ~0.13 µs/row | measured 31 ms at 200k FTS rows, ~100 ms at 750k; makes `--reparse` over a real corpus quadratic in corpus size | high (measured) |

*Runner-up:* `sessions.py:453 resolve_session_conversation` — an unindexable suffix match that
`SCAN conversations`, reached once per subagent conversation whose parent row is missing
(`orchestration.py:1706 _parent_conversation_exists`); every rotated-away parent turns a subagent
ingest into a full conversations scan.
