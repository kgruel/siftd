# Algorithmic complexity audit — 2026-11-29

Scope: every algorithmically heavy path in `src/siftd` (read, write, search, serve,
maintenance), the big-O of each per resource class, the five worst measured offenders,
fresh SOTA research for each, and a Pareto-ordered plan.

Method: static reading of the real code at `72e640a7` (v0.14.0) for every claim
(`file:line` cited), plus measurement. Nothing in this document is estimated unless it
says so. Four parallel sub-audits (vector, SQL/FTS, ingest, write/render/serve) produced
per-domain inventories; their full reports are in the four `perf-audit-domain-*.md`
siblings.

The numbers are reproducible from the worktree: `./dev perf` (`bench/latency.py`) builds
both anchors, runs each scenario in a fresh child process, and reports wall time, peak
RSS and SQL statement counts (`./dev perf --scale power` for the anchor-B shape; see
`bench/README.md`). Baselines captured at audit time: `bench/runs/perf-baseline-small.json`
and `perf-baseline-power.json` (gitignored). The original per-domain probe scripts also
remain under `/tmp/perf-research`, `/tmp/perf_b`, `/tmp/dbench`, `/tmp/bench`, `/tmp/dom_a_*`.

---

## 0. Two scale anchors

**Anchor A — this repo's real database** (`~/.local/share/siftd`):

| quantity | value |
|---|---|
| conversations C | 548 |
| events E | 94,371 (80,921 content blocks) |
| `content_blobs` bytes B | 254.8 MB in 42,825 rows (mean 5.9 KB) |
| `content_fts` rows / duplicate content pages | 12,557 / 16.3 MB (`content_fts_content`) |
| chunks N / dimension D | 12,708 / 384 (`bge-small-en-v1.5`) |
| chunk text / `source_ids` JSON | 10.9 MB / 10.5 MB |
| `embeddings.db` | 56.7 MB |
| main DB | 792 MB |

**Anchor B — power-user scale** used for the projections: C=5,000, E=500,000, B=2 GB,
N=200,000, D=1536, F=20,000 raw log files, K=10. Synthetic DBs were built from the real
`schema.sql` / embeddings schema at this shape (449 MB main DB, 1.65 GB embeddings DB).

Every measured constant below is labelled with its anchor; projections are marked *(proj.)*.

**Harness cross-check** (`./dev perf`, power anchor = 91 MB corpus / 80k events / 200k×1536
vectors, warm page cache unless noted — these are the regression numbers later slices are
measured against):

| scenario | wall | peak RSS | statements |
|---|---|---|---|
| `import` (cold `siftd.cli`) | 154 ms | — | — |
| `query.list` / `.cli` | 9.5 ms / 288 ms | — | 14 |
| `show.detail` / `.cli` | 21 ms / 283 ms | — | **340** (write-open capture) |
| `stats` | 49 ms | — | 25 |
| `search.fts` / `.cli` | 759 ms / 1,155 ms | — | 825 |
| `search.hybrid` (stub vectors) | 797 ms | — | 973 |
| `ingest.cold` (91 MB, 80k events) | 7.24 s | — | **586,523** |
| `ingest.noop` | 509 ms | — | 2,649 |
| `vector.load` (200k×1536) | 3.06 s | **5,036 MB** | 1 |
| `vector.scan` (k=10) / `.excluding` (default scope) | 22.5 ms / 237 ms | — | 1 / 1 |
| `vector.eventmap` | 607 ms | — | 0 |

At audit scale (`--scale power --lines 200`: 2020 files, ~440k events) the same harness
gives `ingest.cold` 32.3 s / **3,053,095** statements, `ingest.noop` **6.6 s**, and on a
cold page cache `search.fts.cli` **3.85 s** (the live-session scan re-reading 163 MB) and
`stats` 1.16 s. The spread between runs is page-cache state, not measurement noise — and
it is the point: every hot path here is I/O-bound once the cache is cold.

---

## 1. Inventory: every heavy path, and its complexity per resource class

Notation: `N` chunks, `D` dims, `C` conversations, `E` events, `B` blob bytes, `F` raw
files, `T_c` events of one conversation, `M` rerank candidates, `K` result limit,
`P` workspaces, `FTS` `content_fts` rows.

### 1.1 Search — vector / semantic

| # | entrypoint | work type | compute | memory | disk I/O | network |
|---|---|---|---|---|---|---|
| V1 | `storage/embeddings.py:303 _EmbeddingCache.load` | full scan + in-memory materialization | Θ(N·D) decode ×3 (rows→`b"".join`→`.copy()`) + Θ(N·D) norm | **Θ(3·N·D·4)** transient, Θ(N·D·4 + Σtext) resident | 1 statement, Θ(N·D·4 + text) bytes | — |
| V2 | `:432-443` candidate copy in `search_similar` | fancy-index copy | Θ(N) Python index build + Θ(C′·chunks·D) copy + Θ(C′·chunks·D) BLAS | Θ(C′·chunks·D·4) transient | — | — |
| V3 | `:399 search_similar` | in-memory brute force | Θ(N·D) BLAS + Θ(N) argpartition | Θ(K) | 0 statements | — |
| V4 | `:359 ensure_event_map` | dedupe join in Python | Θ(Σ\|source_ids\|) JSON+dict | Θ(E + Σ covers) | — | — |
| V5 | `search.py:117 mmr_rerank` | nested loop over vectors | Θ(M·K) Python-level `np.dot` calls (≈M·K/2 single-row BLAS calls) + Θ(M·D) vstack | Θ(M·D·4) second copy | — | — |
| V6 | `search.py:19 apply_temporal_weight` | per-result ISO parse + dict copy | Θ(M) | Θ(M) | — | — |
| V7 | `api/search.py:1243 _fuse_hybrid` | sort/dedupe | Θ(F log F), F ≲ 300 + covers | Θ(F) | — | — |
| V8 | `api/search.py:813 process_search_view` + `enrich_*` (`:544,:571,:605,:688`) | N+1-ish, per-conversation full re-folds | Θ(Σ_{k∈K} T_k) × 4 duplicate folds; 3 statements per distinct conversation | Θ(transcript of K convs) | 8 read connections + 1 **write** open per captured search | — |
| V9 | `embeddings/indexer.py:121 build_embeddings_index` | fingerprint diff + chunk + embed | Θ(E) fingerprint + Θ(B_changed) chunk @ 0.03–0.05 ms/KB + Θ(N/64) embed calls | Θ(B_changed) all chunks before first embed | per-batch commits | ⌈N/64⌉ sequential round trips |
| V10 | `search.py:350-390 get_active_conversation_ids` → `peek/scanner.py:29` | **full re-parse of live logs** | Θ(bytes_live) parse+JSON decode | Θ(largest live conversation) | Θ(bytes_live) reads | — |

### 1.2 Search — keyword / relational

| # | entrypoint | work type | compute | memory | disk I/O |
|---|---|---|---|---|---|
| K1 | `storage/fts.py:270 search_content` | tokenize + bm25 top-K | Θ(matches · tokens) bm25; snippet only for K | Θ(K) | Θ(match pages) |
| K2 | `storage/fts.py:326 _fts5_conversation_ids_ordered` | group-by an UNINDEXED column | Θ(matches) + temp B-tree Θ(matches log matches) | Θ(matches) | Θ(index) |
| K3 | `storage/fts.py:376 fts5_recall_details` | AND → OR fallback | Θ(matches_and) then Θ(matches_or) ≈ Θ(FTS) for common tokens | Θ(matches) | Θ(index) |
| K4 | `storage/fts.py:236 get_fts_sync_status` | **two full anti-joins + JSON parse** | Θ(E + FTS) with `json_valid`/`json_extract` per row | Θ(1) | Θ(db) |
| K5 | `api/conversations.py:399 _list_conversations_impl` | indexed top-K + correlated probes | Θ(FTS) with `--search`; Θ(C·T_c) worst case with `--model`; Θ(C) with `-n 0` | Θ(K) / Θ(C) | 1 + 5·⌈K/500⌉ statements |
| K6 | `storage/queries.py:1135 fetch_top_tools` | scan + per-row PK probe | Θ(E) | Θ(tools) | Θ(E) pages |
| K7 | `api/stats.py:423 get_stats` | full-scan aggregation | Θ(E) (3 kind counts + tool scan) | Θ(1) | Θ(E) |
| K8 | `storage/tags.py:471 list_tags` | 7 correlated count subqueries | Θ(A) + Θ(#tags · A_ws) for the workspace count | Θ(#tags) | Θ(assignments) |
| K9 | `storage/turns.py:113 load_turns` | full event fold | Θ(T_c) per call, called 2–4× per conversation per search | Θ(T_c) | Θ(E_c) |
| K10 | `backfill.py:335 backfill_binary_content` | 5× substring scan of all blobs | Θ(5·B) | Θ(largest blob) | Θ(B) |

### 1.3 Ingest

| # | entrypoint | work type | compute | memory | disk I/O |
|---|---|---|---|---|---|
| I1 | `ingestion/orchestration.py:741 ingest_all` | full scan of sources | Θ(F) × (scandir + stat + readlink + 1 indexed SELECT) | Θ(F) source list | Θ(F) metadata ops |
| I2 | `adapters/assembly.py:827 assemble` | streamed parse | Θ(bytes) @ 69–79 MB/s | Θ(conversation) ≈ 2.2× file | Θ(bytes), **twice** (hash pass + parse pass) |
| I3 | `storage/sqlite.py:3295 store_conversation` | row-by-row insert + JSON per block | Θ(E + blocks) at ~48 µs/event; **~7 statements/event, no `executemany`** | Θ(conversation) | Θ(1 statement per row) |
| I4 | `orchestration.py:1048 rebuild_rollups` | **full re-aggregation of the corpus** | Θ(C + E) + Θ(C·T_c) for stats | Θ(0.5 KB · E) transient (263 MB at E=495k) | DELETE+INSERT of C rows |
| I5 | `storage/sqlite.py:3535 delete_conversations` (replace/`--reparse`/merge) | full FTS scan | Θ(FTS) per replaced conversation (~0.13 µs/row) | Θ(1) | Θ(index) |
| I6 | `storage/blobs.py:33 store_content` | hash + upsert + RETURNING | 3 statements per blob, 29.8 µs vs 4.4 µs plain insert | Θ(blob) | Θ(blob) ×2 (bind + returning) |
| I7 | `ids.py:25 ulid` | pure-Python ULID | 1.77 µs × ~2.4 rows/event | — | — |

### 1.4 Writes, sync, render, serve

| # | entrypoint | work type | compute | memory | disk I/O | multiplier |
|---|---|---|---|---|---|---|
| W1 | `api/merge.py:23 merge_database` | cross-DB INSERT…SELECT + full validation + re-aggregation | Θ(Δ log C) + **Θ(C_target + E_target + FTS)** fixed per push | Θ(E_target) ephemeral index | Θ(B_src + E_target) | per push |
| W2 | `merge.py:346` blob copy | dedupe by PK | Θ(B_src) reads even when all rows conflict | Θ(largest blob) | Θ(B_src) | per push |
| W3 | `storage/sqlite.py:299 open_database` (write branch) | DDL + pricing projection on every open | **~301 statements**, 8.8–14 ms | small | dirties pages (header `user_version`) | per write command / per push window / per merge (×2) |
| W4 | `output/html_fmt.py:836 _md_to_html` | per-block markdown parse | Θ(B_conv) @ 3.4 MB/s, +13 % parser construction | Θ(B_conv) | — | per folio request |
| W5 | `output/painted_bridge.py` render | per-span word wrap | Θ(chars) @ ~118 µs/result | Θ(lines) | — | per detail render |
| W6 | `serve/routes.py:704 push`, `:398` tag, `html_routes.py:1688,1801,1843` | blocking work **on the event loop** | Θ(corpus) merge; 2×9 ms write-open | as W1 | — | × concurrency |
| W7 | `api/sync.py:210` filtered push | materialize all summaries to read `.id` | Θ(C) objects (101 ms at C=8k) | Θ(C) | Θ(C) | per push |
| W8 | `storage/usage_rollup.py:79` via merge/ingest | full rollup rebuild | Θ(C + E) | Θ(E) | Θ(C) rows | per push/ingest |

Everything read-side is linear in the table it touches; **no O(C·E) joins and no O(n²)
string building exist in the code base** (verified: every renderer joins a `parts` list
once; the only quadratic terms are V5's `K²` set rebuild, K8's `#tags × A_ws`, and
I5/W1's per-item full-index scans).

---

## 2. Top 5 offenders (ranked by measured cost × frequency)

### #1 — Search re-parses every live session log to compute a 19-element id set

* **entrypoint** `search.py:350-390 get_active_conversation_ids()` → `peek/scanner.py:29
  list_active_sessions()`; on every `siftd search` (both engines), every
  `GET /api/v1/search`, every `search_view`, and via
  `api/caveats.py:232-261` on any `query --workspace`.
* **work** full adapter assembly — `_scan_session_file` → `peek_scan` → `assembly.assemble`
  → `json.loads` per line — of **every** file under every adapter root with
  `mtime > now-7200s`, plus `git` subprocesses per file for branch/workspace.
  The caller then uses exactly one field: `s.file_path`.
* **inputs** bytes of "live" logs; `F_live` files. Not capped.
* **outputs** a set of conversation ids (19 in the measured case), obtained via one
  indexed `ingested_files` lookup.
* **complexity**

| resource | bound | measured |
|---|---|---|
| compute | Θ(Σ bytes_live · decode constant), ≈ 80 MB/s parse + JSON | **536–562 ms**, real corpus (19 files, 163 MB) |
| memory | Θ(largest live conversation) ≈ 2.2× file | ~11 MB per 5 MB file |
| disk I/O | Θ(bytes_live) sequential reads | 163 MB per search |
| network | — | — |

  Worse at scale: 7.3 s over 582 files of a synthetic corpus; **9.8 s over 564 files of a
  real `~/.claude` corpus**. A 5 s in-process TTL (`search.py:347`) is the only cache, so
  every CLI invocation (fresh process) and every serve request after a 5 s gap pays it.
* **invariants bought** live-session exclusion must reflect sessions *open now*, and it
  must resolve through `ingested_files.path` because a session file may map to a
  conversation that predates it (revisions). The 5 s TTL exists so a batch of searches in
  one process does not rescan.
* **why it is #1** it is 94 % of a 1.2 s keyword search, and 5–10× larger than the entire
  vector stage (26 ms) it precedes.

### #2 — Semantic index: 3 full copies on load, unbounded residency, full-matrix copy per query

* **entrypoints** `storage/embeddings.py:303 _EmbeddingCache.load()` (cold start, and again
  after every ingest because `store_chunk` invalidates the process-global cache) and
  `:432-443` candidate copy inside `search_similar`.
* **work** one `SELECT` of every chunk (vector + text + `source_ids` JSON) → `fetchall` →
  `b"".join` of all blobs → `np.frombuffer().reshape().copy()` → in-place normalize; per
  query, a Python loop over scoped conversation ids building an index list, then a
  fancy-index copy of the scoped matrix.
* **inputs** N, D, text bytes, `source_ids` bytes, and `C′` (scoped conversations).
* **outputs** `(N,D)` float32 matrix + 5 Python lists of N + `conv→indices` dict + lazy
  `event→indices` dict (206 MB at power scale).
* **complexity**

| resource | bound | measured (anchor B unless noted) |
|---|---|---|
| compute | load Θ(N·D) ×3 + Θ(N); query Θ(N·D) BLAS, filtered Θ(C′·chunks·D) copy | `./dev perf`: **load 2.4–5.8 s** with the file warm, **24–33 s** when the 1.65 GB build has just left the page cache cold; matmul **22–31 ms** (27 GFLOP/s); default-scope copy **237–243 ms** |
| memory | load Θ(3·N·D·4 + N·text); query Θ(C′·chunks·D·4) | **peak RSS 5.0–6.4 GB** for a 1,229 MB matrix (3.7–4.1× amplification; the higher figure is `invalidate()` leaving the old matrix referenced while the new one loads); copy +**1,229 MB/query**; `ensure_event_map` +206 MB |
| disk I/O | Θ(N·D·4 + N·(text+src)) | 1.15 GB vectors + 0.36 GB text/src; ~68 MB/s cold |
| network | only on rebuild (indexer): Θ(⌈N/64⌉) sequential embed calls | 3,125 round trips ⇒ ~10 min at 200 ms RTT |
| metadata | Θ(N) strings + `source_ids` JSON at 28 ids/chunk | `ensure_event_map` **1.33–1.41 s** at 28 ids/chunk; **0.61 s** at the harness's 4 ids/chunk |

  Anchor A (the real DB): load 163 ms, warm query 0.43 ms — i.e. the cliff starts around
  N·D·4 ≈ 0.5–1 GB.
* **invariants bought** cosine must stay exact and deterministic (ties break on chunk ULID;
  the bench fidelity gate pins `PYTHONHASHSEED=0` because the candidate set is a `set`);
  the cache validates on path+mtime only; `MAX_MMR_CANDIDATES=1000` bounds only the MMR
  stack, not the cache.
* **why it is #2** it is the *entire* cold-start latency of a semantic search, and the
  default query path (`exclude_active=True` ⇒ a positive candidate set whenever any live
  session exists, and the RRF engine always) takes the +470 ms/+1.2 GB copy path rather
  than the 26 ms unfiltered scan.

### #3 — A consistency audit runs on every search render

* **entrypoint** `storage/fts.py:236 get_fts_sync_status()` via
  `api/caveats.py:626-663` (`fts-stale` producer), executed after every `search_view`
  (`api/dispatch.py:153-168`, `serve/routes.py:190-211`).
* **work** two whole-database anti-joins: (a) orphaned FTS rows
  (`content_fts.event_content_id NOT IN (SELECT id FROM event_content)`), (b) missing rows
  (`SCAN event_content` with `json_valid`/`json_extract` per row, anti-joined to FTS).
* **inputs** E, FTS; outputs two integers.
* **complexity** compute Θ(E + FTS) with a JSON parse per `event_content` row; memory Θ(1)
  plus Bloom filter; disk Θ(db pages of both tables).

| | anchor A | anchor B |
|---|---|---|
| orphaned check | 8.8 ms | **96.8 ms** |
| missing check | 28 ms | **281–550 ms** |
| **per search** | ~37 ms | **~0.4–0.6 s** |

* **invariants bought** search must never silently answer from a stale index; the check is
  the single definition of drift (`_INDEXABLE` shared by writer and checker).
* **why it is #3** it is a *correctness diagnostic* on the hot path: it is comparable to the
  FTS match it guards (47 ms at anchor B) and 10–20× the vector stage it accompanies.

### #4 — Ingest: one statement per row, one commit per file, and a full rollup rebuild per run

* **entrypoints** `ingestion/orchestration.py:741 ingest_all` →
  `storage/sqlite.py:3295 store_conversation`; end of run → `orchestration.py:1048
  rebuild_rollups` (`storage/usage_rollup.py:79`, `conversation_stats.py:56`);
  replacement path → `sqlite.py:3535 delete_conversations`.
* **work** row-at-a-time `execute` (no `executemany` anywhere in the store path), a JSON
  round-trip per block, per-row `models` lookups, `BEGIN IMMEDIATE`/`COMMIT` per source,
  then a full delete+re-insert of the derived tier.
* **inputs** F, E_new, and — for the rollup — **all** C and E regardless of Δ.
* **complexity**

| resource | bound | measured |
|---|---|---|
| compute | store Θ(E_new · ~48 µs · ~7 stmt); parse Θ(bytes) @ 70 MB/s; hash pass Θ(bytes) @ 147 MB/s; rollup Θ(C + E) | 93 MB / 80k events: **6.93 s** cold (13.4 MB/s) for 2,020 files; store = 4.62 s (41 %); 390,974 `execute` = 2.50 s; 2,025 commits = 0.86 s |
| memory | Θ(largest conversation) ×2.2 + end-of-run Θ(0.5 KB·E) | 11.4 MB peak for a 5.25 MB file; **+263 MB** rollup at E=495k |
| disk I/O | Θ(bytes) ×2 (hash + parse) + Θ(1 statement/row) + Θ(C) rollup writes | WAL peak 12.1 MB |
| network | — | — |

  The no-op run is not free either: fold in `rebuild_rollups` (**1.62 s + 263 MB at
  C=5k/E=495k even when nothing was ingested**), discovery at 40–90 µs/file
  (1.2–1.8 s at F=20k), and one full-FTS scan (~100 ms at 750k rows) **per replaced
  conversation**, which makes `--reparse` over a corpus quadratic in corpus size.
* **invariants bought** errored rows are re-examined every run (`_stat_unchanged` refuses
  to skip them) so failures self-heal; a fresh ULID per conversation makes
  `index_conversations` insert-only; `commit=False` storage helpers leave transaction
  ownership with the caller; the rollup rebuild is a *rebuild* (not a delta) by design so a
  partial failure cannot leave a wrong tier.
* **why it is #4** 58 % of a cold ingest in the store loop, plus a corpus-sized tax on every
  run — including runs that ingest nothing.

### #5 — Every push re-does corpus-sized work, on the event loop

* **entrypoint** `api/merge.py:23 merge_database()` ← `POST /api/v1/push`
  (`serve/routes.py:704`, an `async def`), `db receive`, `db merge`, `db process`.
* **work** scoped cross-DB `INSERT…SELECT` (index-driven, not O(C·E)) **plus** per-push
  fixed work: `PRAGMA foreign_key_check` over the whole DB, six child inserts whose
  `WHERE fk IN (SELECT id FROM main.events …)` forces SQLite to materialize all of
  `main.events` into an ephemeral index, a full `content_fts` delete scan, `O(C)` temp-table
  diff, `O(B_src)` blob copy that discards every conflicting row, two write-opens
  (301 statements each), and a full rollup rebuild.
* **complexity** compute Θ(Δ log C) + **Θ(C_target + E_target + FTS)**; memory
  Θ(E_target) ephemeral index + Θ(replaced·assignments) carryovers; disk
  Θ(B_src + E_target) pages; and this runs *synchronously inside a coroutine*, so the
  server stalls for the whole duration (× concurrency).

| target C | delta | wall | per new conv |
|---|---|---|---|
| 2,000 | 1 | 0.11 s | 112 ms |
| 8,000 | 1 | **0.35 s** | 352 ms |
| 8,000 | 100 | 0.39 s | 3.9 ms |

  Isolated at C=8k: `foreign_key_check` 40.5 ms, `rebuild_rollups` 153 ms, six
  `_eligible_convs` statements 14–17 ms each, scoped FTS rebuild 12–14 ms, write-opens
  ~9 ms each. Δ=1 costs the same as Δ=100 — the cost is the corpus, not the delta.
* **invariants bought** FKs stay ON and deferred with `foreign_key_check` as the single
  violation channel; owner scoping (`_eligible_convs`) is the multi-tenant write-IDOR
  guard; the rollup rebuild is deliberately post-commit so a failure leaves a stale tier
  rather than aborting an accepted push.
* **why it is #5** it is the only path where a single user action (one conversation pushed)
  costs seconds at realistic corpus sizes, and it degrades every other request on the
  server while it runs.

---

## 3. Deferred offenders (kept for later, with the one-line reason)

Ranked; all measured, none dominant enough to be in the top 5.

| rk | path | cost | note |
|---|---|---|---|
| 6 | `search.py:200-206` MMR penalty loop | 57 ms/query on RRF; 292–310 ms at M=1000,K=300 | **provably dead work** at the shipped `_RRF_LAMBDA = 1.0`: `(1-λ)·penalty` is zero, and `search.py:209-220` rebuilds `set(selected[:rank])` per rank (Θ(K²)) |
| 7 | CLI import graph (`siftd.cli`, the console-script entry) | 226 ms import time / ~290 ms process; **80 ms is `siftd.api.sync` → asyncssh**, 57 ms `siftd.api.caveats` | ~75 % of `query -n 20` (287 ms end to end in `./dev perf`) |
| 8 | `api/conversations.py:1012 _capture_open` | +12 ms, **+320 statements**, `BEGIN IMMEDIATE` on a read command | 17 → 337 statements for `show`; `report` (`:1700`) and captured `search` pay the same write-open |
| 9 | read-only connections skip tuning | 2 MB page cache, `mmap_size=0`, `temp_store=FILE` (`sqlite.py:368-378` vs `:362-366`) | every query/search/serve read runs on defaults; write opens get 64 MB |
| 10 | `api/conversations.py:399` `--model` filter | 172 ms no-match at C=5k | per-conversation correlated probe + unindexable `LIKE '%x%'` on model names |
| 11 | `-n 0` list | 204 ms warm / 4.3 s cold at C=5k; 50 statements | unbounded materialization of all summaries |
| 12 | `api/stats.py:423 get_stats` / `queries.py:1135 fetch_top_tools` | 195 ms; **207 ms** for top tools | `events.kind` without a conversation filter has no usable index |
| 13 | `sqlite.py:3938 get_models_without_pricing` | 137 ms at E=500k | paid by `query -v` when one cost is NULL |
| 14 | `fts.py:326` recall `GROUP BY MIN(rank)` + OR fallback | 64 ms AND / 153 ms OR at 250k rows | `conversation_id` is FTS5 `UNINDEXED` |
| 15 | `html_fmt.py:836 _md_to_html` | 0.42 s per 200-turn folio; 90 % mistune; +13 % per-block parser | `GET /follow` redoes it every 2 s per open tab |
| 16 | `dbench`-measured renderers | 5–11 µs/result (md/html), 118 µs/result (painted) | linear; fine at K=10 |
| 17 | `migrate_workspaces.py:89` / `:200` | one `git` subprocess per NULL-remote workspace; per-assignment ULID loop | `migrate` only |
| 18 | `api/sync.py:210` filtered push | 101 ms at C=8k to read `.id` | materializes `ConversationSummary` objects |
| 19 | `tags.py:449-451` workspace tag count | Θ(#tags × A_ws) | only bites with many workspace tags |
| 20 | `embeddings/presets.py:118 load_presets` | 0.22–2.2 ms ×2–3 per search | re-parses TOML every call, no module cache |
| 21 | `content_fts` content duplication | 16.3 MB (anchor A) | regular FTS5 table stores a second copy of the text |

---

## 4. Fresh SOTA research (2024–2026), per finding

### For #2 — vector storage, residency, filtering

* **MonaVec** (arXiv 2606.19458, Jun 2026) — *training-free, data-oblivious 4-bit
  quantization for embedded vector search*: a Randomized Hadamard Transform conditions any
  distribution toward N(0,1), so fixed Lloyd-Max tables quantize to 4 bits (**8× smaller**)
  with no learned codebook and no data pass; single file, runtime SIMD dispatch
  (AVX-512/AVX2/NEON/scalar), byte-identical results. Reported: AG News, 45k×1024 BGE-M3,
  cosine, 4-bit brute force **R@10 = 0.960 in 27 MB**, beating float32 IVF and int8 usearch
  on recall. This is the closest published match to siftd's deployment profile
  ("one file, one call, runs anywhere").
* **RaBitQ** (arXiv 2405.12497, 2024) and **"Practical and Asymptotically Optimal
  Quantization"** (arXiv 2409.09913, 2024) — 1-bit/2-bit codes with a *theoretical error
  bound* plus a small exact-rerank step; the standard recipe for
  quantize-then-rerank without recall loss.
* **"Quantizing With Randomized Hadamard Transforms: Efficient Heuristic Now Proven"**
  (arXiv 2605.06014, May 2026) and **DASHQuant** (arXiv 2605.13810, May 2026) — proofs for
  a *single* RHT round, i.e. the transform cost is one pass, not iterative.
* **NVQ** (arXiv 2509.18471, 2025) — per-vector non-uniform quantizers, better
  high-fidelity accuracy at minimal cost; relevant if 4-bit recall proves marginal.
* **sqlite-vec** (asg017, current README) — a dependency-free C extension exposing `vec0`
  virtual tables storing **float, int8 and binary** vectors with partition keys; keeps the
  data in SQLite and gets SIMD brute force for free, at the cost of a native extension
  dependency (siftd is currently pure-Python + numpy).
* **Filtered / disk-resident search** (applies once N ≫ DRAM): **NemoANN** (arXiv
  2603.21466) tunnels through non-matching nodes using only in-memory routing metadata →
  ~10× fewer SSD reads, 8× throughput vs post-filtering at 10 % selectivity;
  **AiSAQ-in-Filtering / LiPQ** (arXiv 2610.17627) folds labels into the PQ code → up to
  1/78 DRAM; **TriVS** (arXiv 2611.29948) separates coarse approach from exact converge →
  63.7 % less I/O, 3.42× throughput vs PipeANN at R@10=0.9.
* **Matryoshka Representation Learning** (arXiv 2205.13147) — if the preset ever allows it,
  truncating 1536→256 dims cuts the scan 6× for a small recall cost; no re-embedding of the
  corpus by siftd, it is a property of the embedding model.

### For #1 — live-session discovery

* The SOTA primitive is **event-driven change notification instead of content re-reading**:
  `inotify`/`fanotify` report mutations in O(events) and are the basis of every modern file
  watcher (watchdog/inotify-tools; see `man 7 inotify`). A crawl that re-parses to *derive*
  state is what those APIs exist to replace.
* SQLite provides the invalidation primitive for a cross-process cache:
  **`PRAGMA data_version`** changes whenever *any other connection* commits (sqlite.org
  pragma docs) — the correct key for "did the ledger change" as opposed to an mtime stat.
* The existing schema already carries a write-through index for this (`active_sessions`,
  written by `api/sessions.py:49`), which is the "materialized state" half of the pattern;
  the search path simply does not read it.

### For #3 — consistency audits on the hot path

* Replace *verify-by-recompute* with *maintain-by-construction*: incremental view/derived-
  state maintenance. **Enzyme** (arXiv 2603.27775, 2026) — IVM for data-engineering
  pipelines; **DBSP** (arXiv 2203.16684) — a general delta calculus for IVM; **F-IVM**
  (arXiv 2303.08583) — maintaining group-by aggregates under updates. Applied here: keep
  the drift signal as an O(1) counter/flag updated in the same transaction as the FTS
  write, and make the Θ(E) audit a `doctor` job.
* Where a check must stay, scope it: SQLite's `PRAGMA foreign_key_check(table)` accepts a
  table argument, and triggers/`sqlite_stat1` can carry the dirty marker (SQLite docs).

### For #4 — bulk ingest

* **Batching amortizes the two fixed costs** — statement dispatch and the durable flush:
  `executemany` (CPython sqlite3 docs) removes per-row Python→C dispatch; WAL group commit
  amortizes one fsync over many commits ("Group Commit Self-Clocks", arXiv 2606.18187,
  2026: *group commit amortizes the fixed cost of a durable log flush across many committing
  transactions*).
* **JSON codec**: `orjson` — dumps ~10× and loads ~2× stdlib `json` (upstream README,
  current), with native datetime/UUID/numpy types; it would cut the 0.60 s `json.dumps` and
  0.52 s `json.loads` shares of the cold ingest and the 255 ms/GB JSON work in the FTS path.
* **Bound the transaction**: SQLite's own WAL guidance — *"WAL works best with smaller
  transactions … transactions larger than about 100 MB: traditional rollback modes will
  likely be faster"* (sqlite.org/wal.html) — so the fix is a batched transaction of tens of
  MB, **not** one transaction per run.
* **Skip redundant passes**: hash-once / parse-once, and avoid the
  `json.loads → json.dumps → json.loads → json.dumps` round-trip for tool results measured
  at 4 full copies + 2 parses per result (domain C §0).

### For #5 — per-push corpus work and event-loop blocking

* **Delta maintenance of derived tables** (Enzyme/DBSP/F-IVM, above) replaces the full
  rollup rebuild with work proportional to the touched conversations.
* **Scope the integrity check**: `PRAGMA foreign_key_check(<table>)` (SQLite docs) plus
  checking only rows the push touched; a whole-DB audit belongs to `doctor`.
* **Get blocking work off the event loop**: `asyncio.to_thread()` exists precisely for
  "IO-bound functions that would otherwise block the event loop" (CPython asyncio docs);
  alternatively make the handler a threadpool handler (`sync_to_thread`), which the other
  routes already use.

---

## 5. Pareto-optimal proposals

Pareto rule applied: an option is on the frontier if no other option is better on *all* of
{user-visible latency/memory saved, change cost, risk to correctness/ranking, new
dependencies}. Tiers are ordered by benefit ÷ cost.

### Tier 0 — do now (hours each, no ranking change, no new deps)

| # | change | expected effect (measured basis) | cost | risk |
|---|---|---|---|---|
| T0-1 | Add a metadata-only path to live-session discovery: `active_session_paths()` returns `(path, mtime)` from `_discover_files()` and `get_active_conversation_ids` uses it (it only needs paths); keep the 5 s TTL but key it on `PRAGMA data_version` | **−0.5 s/search (anchor A), −5…−9.8 s on large live corpora**; removes 94 % of keyword-search latency | ~40 LOC + test; `list_active_sessions` stays for `peek` | low — same file selection, only skips projection it never reads |
| T0-2 | Lazy-import `asyncssh` (module `__getattr__` in `api/sync.py`) and `api/caveats` producers | **−80 ms and −57 ms per CLI invocation** (226 ms import → ~90 ms); `query -n 20` 287 → ~150 ms | ~30 LOC | low — import-graph test already exists in the architecture suite |
| T0-3 | Apply `cache_size=-64000`, `mmap_size=256 MB`, `temp_store=MEMORY` on **read-only** opens too | removes 2 MB cache thrash and file-backed temp B-trees from every read path (all FTS group-bys, tag unions, rollups) | ~4 LOC in `connect_read_only` | low; `mmap_size` on a read-only WAL DB is safe (docs) |
| T0-4 | Skip the MMR penalty loop when `λ == 1.0`; replace the remaining loop with one GEMM over the candidate matrix + lazy-greedy selection; drop the Θ(K²) `set(selected[:rank])` rebuild | **−57 ms/search on RRF**, −10 ms at M=1000/K=10, same ranking at λ=1 (it is provably zero-weighted) | ~60 LOC | low at λ==1 (exact); at λ<1 lazy greedy is exact for greedy MMR (submodular) — verify with the fidelity gate |
| T0-5 | Stop write-opening for capture: reuse the caller's connection / defer the open-signal to a cheap append, and stop `open_database(read_only=False)` in `run_query_file` | **`show` 337 → ~17 statements, −12 ms, no write lock**; `report` −12 ms | ~80 LOC | medium-low; assert capture still records |
| T0-6 | Cache `load_presets()` at module level | −0.5–6 ms/search | ~5 LOC | none |

Cumulative Tier 0 at anchor A: **keyword search 1.2 s → ~0.1 s**, `query -n 20` 0.40 s →
0.26 s, `show` −12 ms with no write lock.

### Tier 1 — the structural fixes (days each; the real asymptotics)

| # | change | effect | cost | risk |
|---|---|---|---|---|
| T1-1 | **Rebuild the vector cache load**: stream rows in blocks into a preallocated `(N,D)` array (no `fetchall`, no `b"".join`, no `.copy()`); drop `rows` before the join; keep text/`source_ids` out of the hot loader (fetch by chunk id on demand); store `source_ids` as packed binary instead of JSON text | **peak RSS 5.2 GB → ~0.4 GB, cold load 24 s → 1–3 s**, `ensure_event_map` 1.3 s/+206 MB → ~0 | ~300 LOC + index format migration (v3, derived data ⇒ rebuild) | medium; cache-validity and determinism invariants must be preserved; emb DB is derived, so a rebuild is acceptable |
| T1-2 | **Quantize + mmap the matrix**: store L2-normalized int8 (4×) with a float32 rerank of the top-64; optionally 4-bit RHT+Lloyd-Max (8×, MonaVec) for the coarse pass. Persist as one `.npy`-like sidecar written at build time and `np.memmap` it | RSS → **150–300 MB at N=200k/D=1536**; scan 26 ms → **6–9 ms** (int8 BLAS) and I/O 1.15 GB → 0.3 GB; keeps brute force (no ANN maintenance) | ~400 LOC + bench sweep | medium: recall must clear the bench sweep, not just the fidelity gate; this *is* a ranking change, so it needs `bench/stage1/sweep.py` |
| T1-3 | **Never build candidate index lists**: wire `exclude_conversation_ids` (already implemented at `embeddings.py:457-461`, masked in numpy) through `api/search.py:143`, and use a boolean mask + `np.flatnonzero` for positive scopes; keep a CSR `(conv→row range)` only if profiling still shows list-building cost | **−440…−530 ms and −1.2 GB per scoped query** at anchor B, which is the default path today | ~80 LOC | low — same set semantics, and it removes a `PYTHONHASHSEED`-dependent iteration (determinism win) |
| T1-4 | **Batch the ingest store**: `executemany` per table per file; per-run memo caches for models/harnesses/workspaces/tags; one commit per N files sized to ≤64 MB WAL; single JSON pass per tool result (hash the bytes, don't re-serialize); drop `RETURNING content` | **statements 390k → ~40k**; store 4.62 s → ~1.5 s; cold ingest 6.9 s → **~2.5–3.5 s** (2–2.5×) | ~350 LOC across `sqlite.py`/`events.py`/`blobs.py` | medium — transaction boundaries interact with the replacement path and the errored-row self-heal invariant; needs an ingest-crash test |
| T1-5 | **Delta rollups**: pass the touched conversation ids from `ingest_all`/`merge` into `rebuild_rollups`, delete+insert only those; keep the full rebuild behind `doctor --rebuild-rollups` and as the recovery path when the delta path is unavailable | **−1.6 s and −263 MB per run at anchor B, including no-op runs**; turns Θ(C+E) into Θ(Δ) | ~250 LOC (usage_rollup + conversation_stats + two call sites) | medium — "rebuild not delta" is a deliberate invariant; mitigation: delta path + verified full-rebuild fallback on mismatch (cheap: count comparison) |
| T1-6 | **Scope the FTS drift check**: maintain a `fts_dirty` marker/counter transactionally in `index_conversations`/`delete_conversations`; run the Θ(E) audit only when dirty or in `doctor`; make the caveat read O(1) | **−0.4–0.6 s per search at anchor B**, −37 ms at anchor A | ~120 LOC + a schema column/meta key | low-medium: the check is a correctness guard, so the dirty marker must be written in the same transaction (and covered by a test that deletes an FTS row behind its back) |
| T1-7 | **Scope merge**: `foreign_key_check` on the delta's tables, skip the `_eligible_convs` subquery materialization by selecting ids into a temp table once (or `WHERE conversation_id IN (SELECT …)` with a covering index on `events(conversation_id)`), copy only non-conflicting blobs (`INSERT … SELECT … WHERE NOT EXISTS`), delta rollups (T1-5), then run the whole merge via `asyncio.to_thread` on the push route | **0.35 s → <50 ms per 1-conv push at C=8k**; 2–4 s → ~0.2 s at anchor B; no event-loop stall | ~300 LOC | medium; IDOR scoping and FK-test invariants must be preserved (they are the reason this is scoped, not removed) |

Tier 1 Pareto picks at anchor B, cold semantic search: 6–24 s load + 470 ms copy + 26 ms
scan ⇒ **~1–2 s load (mmap+stream) and ~10 ms scan (int8) with <500 MB RSS**.

### Tier 2 — deliberately deferred (and why)

| option | why not now |
|---|---|
| HNSW / IVF / DiskANN in-process | At N=200k, int8 brute force is ~6–9 ms with zero build/maintenance cost; ANN adds non-determinism (the fidelity gate compares top-10 exactly), filter-during-graph-navigation complexity (NemoANN/TriVS-class work), and a new dependency. Revisit when N·D·1 byte exceeds ~2 GB, then use the filtered-ANN literature above rather than a naive graph. |
| `sqlite-vec` as the vector store | It would cut RSS and get SIMD for free, but adds a native extension to a pure-Python package and moves the vector table into the main DB (today embeddings are a rebuildable sidecar). Keep as the fallback if T1-1/2 prove harder than expected. |
| Contentless FTS5 (`content=''` / external content) | 16 MB at anchor A (2 % of the DB); it would also lose `snippet()` unless external-content is used. Fold into the next FTS schema change, not a slice of its own. |
| Folio rendering cache / SSE for `/follow` | Serve-only, and the cost (0.42 s per 200-turn folio, every 2 s per tab) is a product decision about polling. Cheap fix (shared mistune parser) is already in the same slice as T0 if touched. |
| Index additions for `events.kind`, `conversations.external_id`, tag workspace counts | Real (9–17 ms per kind count, Θ(#tags·A_ws)), but they are additive index migrations; schedule with the next schema bump. |
| Rewriting ranking (fusion constants, chunking) | Out of scope: the bench policy requires a fidelity gate and a sweep for any ranking change. T1-2 is the one exception because quantization changes scores; it must ship with a sweep, not just the gate. |

### Sequencing (each step green before the next)

1. **S1 (Tier 0, one slice)**: T0-1…T0-6. Acceptance: `siftd search` p50 < 150 ms on anchor
   A for both engines; `query -n 20` < 280 ms; `./dev check`; bench fidelity gate unchanged
   (no ranking inputs touched).
2. **S2 (T1-3 + T1-6)**: candidate masking + drift marker. Acceptance: scoped-query RSS
   delta < 50 MB at anchor B; keyword search p50 < 60 ms at anchor B; gate passes.
3. **S3 (T1-1)**: streaming loader. Acceptance: cold load < 3 s and peak RSS < 1 GB at
   anchor B; warm query unchanged; gate passes byte-identically.
4. **S4 (T1-4 + T1-5)**: ingest batching + delta rollups. Acceptance: anchor-B ingest
   export 2× faster; no-op run < 400 ms and < 50 MB transient; crash-after-commit test;
   rollup reconstruction equality test.
5. **S5 (T1-2)**: quantization + mmap, behind bench sweep. Acceptance: R@10 within 1 pp of
   float32 on the sweep query set, scan < 10 ms, RSS < 500 MB; rollback by deleting the
   sidecar (derived data).
6. **S6 (T1-7)**: merge scoping + `to_thread`. Acceptance: 1-conv push < 100 ms at C=8k,
   IDOR and FK tests green, push no longer blocks a concurrent health check.

---

## 6. What would falsify this plan

* If anchor-A `search` latency is already dominated by something other than #1 once T0-1
  lands, re-rank before S2 (the measurement is cheap: `cProfile` on `search_view`).
* If the fidelity gate shows the masked-candidate path (T1-3) changes tie order, keep the
  copy but fix it to a stable order — determinism outranks the 470 ms.
* If quantized recall (T1-2) fails the sweep at 4-bit, stop at int8 (4× memory, ~4× I/O)
  and do not pursue 4-bit.
* If `rebuild_rollups` delta maintenance cannot be made to provably equal a full rebuild on
  a sample, keep the full rebuild but gate it on `files_ingested > 0` (removes the no-op
  tax, keeps the invariant) — a strictly smaller win than T1-5 but with no new invariant.
