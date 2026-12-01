<!-- Appendix to docs/dev/perf-audit-2026-11-29.md. Produced by a parallel sub-audit agent at commit 72e640a7. -->

# Domain B — keyword search (FTS5) + relational query layer

Scope: `storage/{fts,queries,filters,sessions,sqlite,tags,attributes,conversation_stats,turns,events,search_log,usage_rollup,sql_helpers}.py`,
`schema.sql`, `api/{stats,conversations,tags,caveats}.py`, `cli/{data,query,tags}.py`,
`builtin_queries/*.sql`, read side of `serve/routes.py`. All claims cite `file:line`;
all numbers are measured (see *Method*).

## Method

Synthetic DB built from the **real** `schema.sql` via `siftd.storage.sqlite.create_empty_database`,
then rows inserted directly (`/tmp/perf_b/make.py`). Both sizes are exactly 10× apart:

| size | C | events E | event_content | content_fts rows | attributes | tag_assignments | DB |
|---|---|---|---|---|---|---|---|
| small | 500 | 50,000 (5k prompt / 20k response / 25k tool_call) | 45,000 | 25,000 | 10,000 | 600 | 45 MB |
| large | 5,000 | 500,000 (50k / 200k / 250k) | 450,000 | 250,000 | 100,000 | 6,000 | 449 MB |

Large **is** the brief's "power user" scale (C=5,000, E=500,000). `ANALYZE` was run once.
Timings are warm-cache medians of 3–5 runs against a plain `sqlite3.connect` (what the
read-only path gives you, see §1). Plans from `EXPLAIN QUERY PLAN`
(`/tmp/perf_b/bench.py`). Statement counts from `Connection.set_trace_callback` around the
real API functions (`/tmp/perf_b/count.py`, `show_cost.py`, `stats_cost.py`, `other_cost.py`).

---

## 1. Connection setup — the biggest single lever

`siftd.storage.sqlite.open_database` applies tuning **only on write opens**:

| pragma | write open | read-only open | effect on the queries below |
|---|---|---|---|
| `journal_mode=WAL` | yes (`sqlite.py:362`) | inherited from file | WAL marks give readers a snapshot without `immutable=1` (`sqlite.py:97-158`) |
| `synchronous=NORMAL` | yes (`:363`) | n/a | write cost only |
| `cache_size=-64000` (64 MB) | yes (`:364`) | **no → 2 MB default** | every index scan (§4) re-reads pages after ~2 MB |
| `mmap_size=268435456` (256 MB) | yes (`:365`) | **no → 0** | all reads `pread` into the page cache instead of mapping |
| `temp_store=MEMORY` | yes (`:366`) | **no → FILE** | the many `USE TEMP B-TREE FOR GROUP BY/ORDER BY` sorts (FTS recall, tag union, usage rollups) spill to a temp file |
| `foreign_keys=ON` | yes | yes (`:360`) | — |

`connect_read_only` (`sqlite.py:91-159`) issues one `PRAGMA schema_version` probe and nothing
else. So **`query`, `show`, `search`, `peek`, `doctor` and every serve request run with a 2 MB
cache, no mmap and file-backed temp b-trees**, while `report` and `show`'s open-signal capture
(§3) pay a *write* open instead. Write-open cost is a measurable constant:
`open_database(read_only=False)` = **~12 ms / ~300 statements** (27 `CREATE TABLE IF NOT EXISTS`,
24 `INSERT OR IGNORE`/UPSERT from the pricing reference projection, 244 `SELECT`, `BEGIN
IMMEDIATE` + `COMMIT`) — only ~2 ms of it scales with the file (0.1 ms read-only vs 11.9 ms
write on both sizes: it is statement-count bound, not data bound).

---

## 2. Index inventory vs the predicates actually used

`schema.sql` has no index for these read predicates (plans in §4 confirm `SCAN`):

| predicate | sites | consequence |
|---|---|---|
| `events.kind = ?` with no conversation_id | `queries.py:707-713` (3 stats counts), `builtin tool-usage`, `get_models_without_pricing` | only `idx_events_conversation_kind` exists (`schema.sql:248`); SQLite runs `SEARCH … (ANY(conversation_id) AND kind=?)` = **full index scan of E** (9–17 ms per count at 500k) |
| `conversations.external_id` alone | `sessions.py:472-483`, `sessions.py:510-513` | matched by `substr()` suffix rule → `SCAN conversations` (2.7 ms/C=5k) |
| `content_fts.conversation_id` | `fts.py:229`, `:296`, `:332`, `:445` | FTS5 `UNINDEXED` column (`schema.sql:228`); any predicate/`GROUP BY`/`DELETE` on it scans the whole index (`fts.py:202-218` documents 34 batches = 6–10 s vs one pass = 0.2 s) |
| `json_extract(ec.content,'$.text')` | `fts.py:115-119`, `:250-254` | expression, unindexable → `SCAN event_content` + JSON parse per row |
| `ingested_files.error IS NOT NULL` | `sqlite.py:3929-3934` | no index; full scan of F per `query` invocation, via the ingest-status caveat |
| workspace tag count | `tags.py:451-467` | `ta.target_kind='workspace'` uses only the leading column of `UNIQUE(target_kind,target_id,tag_id)` → for **each tag** it scans **all** workspace assignments: O(#tags × A_ws) |
| `conversations(id) = ? OR (id) LIKE ?` | `queries.py:382-387` (`fetch_conversation_by_id_or_prefix`) | OR with LIKE → `SCAN conversations USING COVERING INDEX` (small: 0.008 ms; the range-scan twin `prefix_predicate` (`conversations.py:1760-1787`) exists and is used by the resolver) |

Good news: `prefix_candidates` already uses a half-open range instead of `LIKE`
(`api/conversations.py:1760-1787`, comment cites 42 ms → 0.3 ms on 1.36 M events).
`+parent_id` (unary plus, `turns.py:38-51`) deliberately defeats `idx_events_parent` so the
per-row preamble probe uses `idx_events_conversation_kind` instead of walking every parentless
event in the corpus (the comment records ~20 ms/row on a 20k-session server).

---

## 3. Per-family records

### 3.1 Conversation list — `query`, `/api/v1/conversations`

1. **entrypoint** `api/conversations.py:399 _list_conversations_impl()` ← `cli/query.py:372 cmd_query()` / `serve/routes.py:1016`.
2. **work type** indexed top-K + per-row correlated probes + f(K/500) bulk re-fetch.
3. **inputs** C (phase-1 candidate scan), K (=`--limit`, default 10/20), P (workspaces).
4. **outputs** K `ConversationSummary`; unbounded when `-n 0` (all C).
5. **complexity** (measured, warm):

| step | plan | time small → large | complexity |
|---|---|---|---|
| phase 1 ids (`:469-476`) | `SCAN c USING INDEX idx_conversations_started` (`SEARCH …started_at>?` with `--since`) | 0.01 → 0.01 ms | O(1) index seek + O(K); **worst case O(C)** when a filter matches nothing |
| phase 1 `--model` (`filters.py:127-145`) | SCAN c + correlated `SEARCH e_m (conversation_id,kind)` + `er` PK | 1.7 → 1.5 ms (match on 1/10 rows); **17 → 172 ms** when nothing matches | O(C·T_c) probes worst case |
| phase 1 `--workspace` substring (`filters.py:110-113`) | SCAN started-index + `SEARCH w` PK; `LIKE '%x%'` on w.path | 0.03 → 0.04 ms; 0.7 → 2.3 ms no-match | O(C) worst case |
| phase 1 tag filters (`filters.py:195-261`) | `SEARCH c` PK via `IN (subquery)`; tag `SEARCH tg(name)` → `SEARCH ta(tag_id)` → PK event/content probes | 0.01 → 0.01 ms | O(#assignments of matched tags) |
| phase 1 `--search` (`conversations.py:431-436`) | `SCAN content_fts VIRTUAL TABLE 0:M4` + temp B-tree for ORDER BY started_at | 3.0 → **35.9 ms** | **O(FTS matches)** before LIMIT; raw user string passed unsanitized (unlike `search`) |
| phase 2 stats (`:520-537`) | PK `SEARCH c`; `SEARCH cs`; 3 correlated probes into `idx_events_conversation_kind` (`_HAS_PREAMBLE_SQL`, fallback counts) | 0.13 → 0.13 ms | O(Σ_{k∈K} T_k); bounded by K·max(T_c) |
| coverage/tags/owners/agent-types/parents (`:580-590`; `sql_helpers.py:105-140`) | 5 × `IN (K ids)` batches | 0.33+0.03+… → same | K-bound, **statements = 5·⌈K/500⌉** |
| `-n 0` (unlimited) | same, repeated per 500-row batch | 19 → **204 ms** (cold 4.3 s), **50 statements at C=5k** | O(C), statements = 1 + 5·⌈C/500⌉ → at C=50k ≈ 2 s + 500 statements + all C summaries resident |

6. **invariants** cost is read from the materialized `conversation_stats` (`:533-537`) — the
   fallback branch (`:551-569`) re-derives live per row and is only for DBs without the derived
   tier; missing stats rows are `COALESCE`d to live subqueries, so a stale tier degrades to O(K·T)
   not to a wrong number. Ordering invariant lives in `sql_helpers.event_order` (`:480-490`)
   (`sequence, timestamp, id`); `conversations` ordering is `started_at` + `idx_conversations_started`.
7. **caveats (the hidden second half of `query`)** — run after execute (`api/dispatch.py:153-168`),
   one extra connection, all inside the same command:
   - `ingest-status` (`caveats.py:526-580`): `SCAN ingested_files` for errors + `MAX(ingested_at)` → 2 SELECTs, every run.
   - `pending-tags` (`:493-518`): `COUNT(*) pending_tags` → 1 SELECT.
   - `fresh-corpus` (`:384-413`): `COUNT(*) conversations` only when the result is <10 rows.
   - depth ≥3 and any NULL cost (`:180-210`): `get_models_without_pricing` (`sqlite.py:3938-3974`)
     = `SCAN event_response` + PK lookup per response + `DISTINCT` b-trees: **137 ms at 500k events**,
     paid on `query -v` for one unpriced row.
   - depth ≥2 (`:283-370`): 2 workspace-identity SELECTs (`IN (K ids)` ×2) + `find_duplicate_workspaces`
     (`migrate_workspaces.py:118-150`, `GROUP BY git_remote`) → 3 SELECTs.
   - `--workspace` and any depth (`:232-261`): `peek.list_active_sessions()` — a **filesystem walk of
     the adapter log roots**, no SQL cap; a `query` command pays F files.

### 3.2 Show — `show <id>`, `/api/v1/conversations/{id}`

1. **entrypoint** `api/conversations.py:744 get_conversation()` ← `cli/show.py:16`.
2. **work type** N+1-shaped per-conversation bulk reads — but batched, plus a **write-open**.
3. **inputs** T_c, E_c, B_c (blobs only with `--tools`), C.
4. **outputs** all turns of one conversation (unbounded by design; window slicing happens after
   the full fetch, `:940-954`).
5. **complexity**:

| step | plan | time |
|---|---|---|
| prefix resolve (`:885`) | `prefix_candidates` range scan on PK (`conversations.py:1789-1836`) | ~0.01 ms |
| `fetch_conversation_by_id_or_prefix` (`queries.py:369-388`) | **SCAN conversations** (OR+LIKE) | 0.008 ms at C=5k |
| model (`queries.py:391-404`) | `SEARCH e (conv,kind=response)` → `SEARCH er` PK → temp B-tree GROUP BY | O(T_c) |
| usage (`queries.py:461-483`) | 1 flatten of `T_c` responses + 2 attributes probes/response | 0.005 ms (40 responses) |
| prompts / prompt text / responses / blocks / tool calls (`queries.py:484-645`) | all `SEARCH idx_events_conversation_kind` / `idx_event_content_event` | 0.004–0.005 ms each |
| tags: conversation (`queries.py:631-645`), element (`:1074-1097`), block (`:1102-1123`) | 3 queries, indexed | small |
| cost (`conversation_stats.py:41-53`) | PK | small |
| `_capture_open` (`:985-1069`) | **`open_database(db, read_only=False)` (`:1012`)** even when it records nothing | **+12 ms / +320 statements / `BEGIN IMMEDIATE`+`COMMIT`** |

6. **invariants** the open-signal is best-effort and swallows every exception (`:1062-1069`), so
   the write-open is invisible when it fails — which is why it is easy to miss. Default capture is
   **on** (`config.py:638-648`), so the common CLI path pays it. Exact statement counts
   (`/tmp/perf_b/show_cost.py`): **17 statements (13 SELECT + 4 PRAGMA) with capture off, 337
   with capture on** — a *write* transaction on a read command. The whole conversation is
   materialized (incl. tool results with `--tools`): ~Σ its content bytes, not O(B).

### 3.3 Stats — `status` / `db stats`, `/api/v1/stats`, dashboard

1. **entrypoint** `api/stats.py:423 get_stats()` ← `cli/meta.py:13 cmd_status` (`db stats` delegates, `cli/db.py:146`).
2. **work type** full-scan aggregation (a "sweep"), plus 3 cache/tier paths.
3. **inputs** E for 3 kind counts, C for time window/workspace rollup, rollup rows R_rollup.
4. **outputs** one `DatabaseStats`, O(1) size.
5. **complexity** (25 statements: 21 SELECT + 4 PRAGMA; **21.3 ms small → 195 ms large**):

| statement | plan | large |
|---|---|---|
| `COUNT(*) conversations` (`queries.py:704-715`) | covering `SCAN idx_conversations_ended` | 0.3 ms |
| `COUNT(*) events WHERE kind='prompt'/'response'/'tool_call'` | `SEARCH idx_events_conversation_kind (ANY(conversation_id) AND kind=?)` = full index scan | 9.7 / 17.4 / 15.0 ms |
| `fetch_top_tools` (`queries.py:1135-1170`) | `SCAN e` + `SEARCH etc` PK per event + temp B-tree GROUP BY; `kind='tool_call'` cannot seek | **207 ms** |
| `fetch_top_workspaces` (`queries.py:916-1003`) | `SCAN c USING idx_conversations_workspace` + temp B-tree ORDER BY | 1.3 ms |
| usage coverage (`queries.py:1172`, `:1195`) | `SCAN usage_by_conv_model` (+ harness join) | 0.2 / 0.4 ms |
| model names (`:1110-1133`) | `SCAN models` + DISTINCT | 1.4 ms |
| time window (`:1005-1021`) | `SCAN idx_conversations_started` | 0.26 ms |
| `fetch_harness_conversation_counts` (`:1023-1052`) | `SCAN h` + `SEARCH c(idx_conversations_harness)` per harness | 0.9 ms |
| top tags (`:1054-1082`) | `SCAN t` + `SEARCH ta(idx_tag_assignments_tag)` | 0.13 ms |

6. **caching / tiers** `cli/meta.py:39-60`: serve → `read_stats_cache` → `get_stats`.
   The cache is a per-owner JSON keyed by db path + (only in serve) db mtime
   (`api/stats.py:243-358`, `:360-395`; `html_routes.py:683-685` passes `require_fresh=True`).
   The **CLI tier-2 read does not check mtime** (`cli/meta.py:50-52` calls
   `read_stats_cache(db_path=db)` with the default `require_fresh=False`), so after any
   out-of-band write (sync receive, a second machine, a manual `db` command) `siftd status`
   can answer from an arbitrarily old snapshot. Cache is only pre-warmed by ingest
   (`api/ingest.py:328-330`) and serve.
   `serve/routes.py:316-322` **does not read the cache** — every `/api/v1/stats` request pays the
   whole 195 ms sweep per request, on a `sync_to_thread` route (multiplies by concurrency).
7. `get_usage*` aggregates (`stats.py:612/669/720/907/838`) are all `GROUP BY` over the rollup:
   **0.2–2.6 ms per group-by at 5k rollup rows** vs 195 ms for `get_stats`; the dashboard reads
   those on every HTML request *plus* the mtime-checked stats cache (`html_routes.py:660-700`).

### 3.4 Tag facets — `tag list`, `/api/v1/tags`

1. **entrypoint** `storage/tags.py:471 list_tags()` ← `api/tags.py:168` ← `cli/tags.py:246`.
2. **work type** correlated-subquery fan-out (7 count columns).
3. **inputs** #tags, A (assignments); C only if a time window is set.
4. **outputs** one row per tag.
5. **complexity** `_tag_count_subquery` (`tags.py:434-468`) emits **one correlated subquery per
   target kind** — 7 for the default (conversation, workspace, tool_call, exchange, prompt,
   response, block). Each is `SEARCH ta USING idx_tag_assignments_tag(tag_id=?)`, so
   **O(#tags × assignments per tag) ≈ O(A)** — measured 0.10 → 0.64 ms with 7 tags, and
   **7.0 ms with 801 tags / 3,100 assignments** (`other_cost.py`). Two structural exceptions:
   - `workspace_count` (`tags.py:449-451`) scans **all** `target_kind='workspace'` rows for every
     tag (only the first column of the unique index is bound) → **O(#tags × A_ws)**; unverified at
     scale (my corpus had none) but quadratic in the number of workspace tags.
   - `block_count` (`tags.py:462-466`) descends 3 hops per assignment (ec → e → c).
   `since`/`before` add a `conversations` PK probe per assignment (`tags.py:458-461`).
   `tag_activity_series` (`:549-618`) = 3-way `UNION` over assignments + `GROUP BY tag, weeks_ago`
   with a temp B-tree: **0.23 → 4.2 ms**. `list_tags_by_workspace` (`:620-712`) joins
   assignments→events→conversations→workspaces and GROUP BYs: **0.18 → 3.8 ms**.
6. **invariants** `tag_pins` is lazily created and reads guard on its presence
   (`tags.py:492-516`); owner-scoped results drop unused tags *except pinned ones* (`:540-546`).
   Exact cost: **6 statements (2 SELECT + 4 PRAGMA)**, 0.7 → 1.3 ms end-to-end. The `activity`
   sparkline is fidelity-gated (`api/tags.py:217-221`), so the default list is one statement.

### 3.5 Search log — `recent_searches`, open-signal

1. **entrypoint** `storage/search_log.py:147 recent_searches()` / `:202 find_open_link()`.
2. **work type** indexed range scan + Python `json.loads` per candidate row.
3. **inputs** S = searches for the owner in the window (≤30 min), K≤`MAX_RESULT_IDS`=50.
4. **outputs** ≤ limit rows / one `(search_event_id, rank)`.
5. **complexity** `recent_searches`: `SEARCH search_events USING idx_search_events_owner_time`
   + one `EXISTS` probe into `idx_search_opens_event` per row: **0.004 ms at both sizes**
   (`schema.sql`-less tables live in `search_log.py:48-101`). `find_open_link` (`:202-245`)
   fetches every search in the window then `json.loads` each `result_ids` and scans the list:
   **O(S·K)** Python string/JSON work, no index can help; S is wall-clock bounded.
6. **invariants** `result_ids` is truncated to 50 on write (`:25-27`, `:139`) — the cap is what
   keeps this bounded; `search_events` is per-owner (`:76-78`) so the scan is tenant-sized.

### 3.6 FTS5 — build, match, snippet, sync

1. **entrypoint** `storage/fts.py:270 search_content()` / `:376 fts5_recall_details()` ← `api/search.py` (`search_view`/`hybrid_search`).
2. **work type** tokenize + bm25 over every match.
3. **inputs** FTS rows (≈ event_content blocks with JSON `text`), M = **matching rows**, K.
4. **outputs** K rows + snippet (bounded); recall returns 80 **distinct conversation ids**.
5. **complexity**

   - **Tokenizer** (`schema.sql:224-233`, `fts.py:79-86`): `porter unicode61 remove_diacritics 1`
     on `text_content`; `event_content_id/event_id/conversation_id` are `UNINDEXED` (so the index
     cannot answer "which conversations", it can only return payload).
   - **MATCH string** (`fts.py:30-67`): `re.findall(r"\w+", query)`, each token double-quoted,
     joined by a space (implicit AND) or ` OR ` (`operator="or"`), **no prefix `*`, no NEAR, no
     user phrases**; `raw_fts=True` (CLI `--raw-fts`) passes the string through untouched.
     `fts5_recall_details` runs **phase 1 AND**, and if fewer than `min_and_hits=10` conversations
     come back, **phase 2 rewrites to OR** (`:404-426`) — that is the expensive branch: an OR of
     common words matches most of the index.
   - **rank** is `content_fts.rank` = default `bm25()`. `ORDER BY rank LIMIT K` is a top-K heap
     (no temp B-tree in the plan) but **bm25 is computed for every match**; `snippet()` is only
     evaluated for the rows that survive the limit (measured below).
   - **snippet cost**: for 50,000 matches of `"flaky" AND "test"` on 250k docs → **39.6 ms rank
     only vs 41.4 ms with snippet** (snippet ≈ 0.06 ms for the 20 emitted rows; LIMIT 1000 →
     2.7 ms). So the discarded rows pay scoring, not snippet. Full numbers
     (`/tmp/perf_b/fts_cost.py`): common AND `LIMIT 20` 41 ms; common **OR** 153 ms; a term that
     matches nothing 0.03 ms.
   - **`GROUP BY conversation_id ORDER BY MIN(rank)`** (`fts.py:326-340`): the group key is
     `UNINDEXED`, so all matches are materialized into a temp B-tree: **6.0 → 63.9 ms** for 200k
     matches. This is the recall phase used by every hybrid search (`api/search.py:1597`).
   - **`snippet` is not computed before LIMIT** in `search_content` (`fts.py:298-313`), but the
     JOIN to `events` for `kind` is (PK probe per emitted row only).
   - **scope push-down** (`fts.py:262-297`): a candidate set ≤900 ids is inlined as
     `conversation_id IN (…)` inside the FTS query so LIMIT selects top-N *in scope*; larger sets
     fall back to an unscoped match + caller post-filter.
   - **`get_fts_sync_status`** (`fts.py:236-259`) is the single worst keyword-path cost:
     `SELECT COUNT(*) FROM content_fts WHERE event_content_id NOT IN (SELECT id FROM event_content)`
     = **8.8 → 96.8 ms**, and
     `SELECT COUNT(*) FROM event_content WHERE json_valid/json_extract … AND ec.id NOT IN (SELECT
     event_content_id FROM content_fts)` = **28 → 281–550 ms** (full `SCAN ec` + JSON parse + full
     FTS scan + Bloom filter). Both run on **every search render**, because the `fts-stale`
     caveat producer is gated only on `op.fn is search_view` (`caveats.py:626-663`) and
     `run_producers` executes after execute (`dispatch.py:153-168`, `serve/routes.py:190-211`).
     At power scale that is **~0.4 s of pure drift-check per search**, on top of the match itself.
6. **invariants** `_INDEXABLE` (`fts.py:106-119`) is the one definition of "indexable block"
   shared by writer and drift check; ingest is **insert-only** per conversation because deleting
   by the unindexed `conversation_id` scans the index (`fts.py:168-233`); scoped rebuilds ride a
   temp table, not an `IN` list (`:137-154`, measured 34×500 vs one pass in the comment).
7. **evidence** `sqlite_stat1` and the plans are in §4.

### 3.7 Rollups / aggregation paths

| path | entrypoint | invocation boundary | measured | caching |
|---|---|---|---|---|
| `usage_by_conv_model` rebuild | `usage_rollup.py:79 rebuild_usage_by_conv_model()` via `:256 rebuild_rollups()` | **per ingest / backfill / merge / slice** (`ingestion/orchestration.py:1046-1048`, `api/merge.py:214-216`, `api/backfill.py:97-98`, `api/slice.py:136-139`) | **75 → 758 ms** (full `event_response` scan + 2 `attributes GROUP BY target_id` CTEs + `GROUP BY conv,model,provider`) | none — delete-all + reinsert, O(E + A) every time |
| `conversation_stats` rebuild | `conversation_stats.py:56` | same call as above | **14.5 → 180 ms** | none; derived from the rollup |
| fingerprints | `queries.py:323 fetch_conversation_fingerprints()` | once per embedding build (`embeddings/indexer.py:189,488`) | **33.7 → 299 ms** | none; `SCAN events` + `LEFT JOIN event_content` + 2 `COUNT(DISTINCT)` B-trees |
| feed for chunker | `queries.py:113 fetch_exchanges()` / `:266 fetch_conversation_exchanges()` | embedding build / export | `-n 0`-class: full `events` scan ×2 + `⌈E/500⌉` text batches | none |
| read-side spend | `api/stats.py:612/669/720/907/838`, `queries.py:1172/1195`, `builtin cost.sql` | per request | 0.2–7 ms | none, but O(rollup rows) not O(E) |

`conversation_stats` is a **correlated per-conversation rebuild** (`conversation_stats.py:80-100`):
3 rollup PK probes + 1 prompt-count probe + a per-conversation `GROUP BY m.name` over its
responses (temp B-tree each). That is O(C·(1 + T_c)) = O(E) overall but with C temp B-trees;
measured 180 ms at C=5k. Rollup reads have no cache between requests except the materialized
tables themselves.

### 3.8 Builtin reports (`run_query_file`, `siftd report`)

`api/conversations.py:1617 run_query_file()` opens **`open_database(db, read_only=False)`**
(`:1700`) then `PRAGMA query_only=ON` (`:1701`) — every report pays the ~12 ms / ~300-statement
write-open (§1) even though it only reads. Report bodies (large, 500k events):

| report | plan shape | time |
|---|---|---|
| `overview` | 3 × full `events` kind scan + `UNION` of `event_response`/`conversation_model_usage` | **7.7 → 119 ms** |
| `harness-stats` | `SCAN c(idx_conversations_harness)` → `SEARCH e(conversation_id)` per conversation; 4 `COUNT(DISTINCT)` temp B-trees | **31 → 305 ms** |
| `tool-usage` | `SCAN e` + `SEARCH etc` PK + temp B-tree `GROUP BY t.id` | **17 → 189 ms** |
| `model-usage` | live `events`+`event_response`+`attributes` CTEs, `GROUP BY target_id` over all cache attributes | **472 ms** |
| `daily-activity` / `cost` / `session-tools` | `SCAN c` + per-conversation correlated counts / rollup FK probes / one indexed conversation | 0.3→3.5 / 0.6→5.8 / 9.3 ms |
| `shell-analysis` | 5 statements, each `LIKE '%git %'` over tagged tool inputs (full scan of tagged tool calls) | invoking it is **broken**: the `(?<!:):(\w+)` param extractor (`:1653-1656`) treats `'shell:vcs'`/`'shell:test'` as `:vcs`/`:test` params |

---

## 4. EXPLAIN QUERY PLAN table (small → large)

`SCAN` = every row visited; `SEARCH` = index/rowid seek. `SCAN … VIRTUAL TABLE 0:M4` is FTS5's `MATCH` iterator (cost = matches, not rows).

| query | plan | ms small → large |
|---|---|---|
| list phase1, no filter | `SCAN c USING INDEX idx_conversations_started` | 0.01 → 0.01 |
| list phase1, `--model` (match) / (no match) | `SCAN c` + `SEARCH e_m (conversation_id,kind)` + `SEARCH er_m` PK | 1.7 → 1.5 / **17 → 172** |
| list phase1, `--workspace` substring | `SCAN c idx_started` + `SEARCH w` PK | 0.03 → 0.04 |
| list phase1, `--tag` | `SEARCH tg(name)` → `SEARCH ta(tag_id)` → PK probes | 0.01 → 0.01 |
| list phase1, `--search` | `SCAN content_fts VIRTUAL TABLE 0:M4` + TEMP B-TREE | 3.0 → **35.9** |
| list phase2 (K=20, stats tier) | `SEARCH c` PK + `SEARCH cs` + 3 × `SEARCH idx_events_conversation_kind` | 0.13 → 0.13 |
| list phase2 (no stats tier) | + per-row `GROUP BY m.name` TEMP B-TREE | 0.68 → 0.60 |
| stats `COUNT(*) events kind=?` ×3 | `SEARCH idx_events_conversation_kind (ANY(conversation_id) AND kind=?)` — full index scan | 1.0/1.6/1.8 → **9.7/17.4/15.0** |
| stats `top_tools` | **`SCAN e`** + `SEARCH event_tool_call` PK + TEMP B-TREE | 15 → **207** |
| stats `top_workspaces` | `SCAN idx_conversations_workspace` + TEMP B-TREE | 0.11 → 1.3 |
| stats `models_without_pricing` | **`SCAN er`** (all event_response) + PK probes + TEMP B-TREE DISTINCT | 14.5 → **137** |
| usage summary / by_model | `SCAN c` + `SEARCH u` PK / `SCAN u` + TEMP B-TREE | 0.23/0.24 → 2.5/2.6 |
| usage distributions | `SCAN u` + `SEARCH c` PK + TEMP B-TREE GROUP BY | 0.82 → 7.0 |
| tag list (7 counts) | `SCAN t` + 7 × `SEARCH ta(tag_id)` (+ workspace-count `SEARCH ta(target_kind=?)`) | 0.10 → 0.64 |
| tag activity | 3-way `MERGE (UNION)` of `SEARCH ta(target_kind=?)` + TEMP B-TREE | 0.23 → 4.2 |
| search log recent | `SEARCH idx_search_events_owner_time` + `EXISTS idx_search_opens_event` | 0.004 → 0.004 |
| FTS match K=20 | `SCAN content_fts VIRTUAL TABLE 32:M4` + `SEARCH events` PK | 3.9 → **47.7** |
| FTS recall group-by | `SCAN content_fts VIRTUAL TABLE 0:M4` + TEMP B-TREE ×2 | 6.0 → **63.9** |
| FTS sync orphaned | `SCAN content_fts` + `…FOR IN-OPERATOR` | 8.8 → **96.8** |
| FTS sync missing | `SCAN event_content` + `SCAN content_fts` + Bloom | 28 → **281–550** |
| fingerprints | `SCAN events idx_conversation_sequence` + `SEARCH event_content` + 2 TEMP B-TREE | 33.7 → **299** |
| conv_stats rebuild | `SCAN c` + per-conv `SEARCH events/usage` + TEMP B-TREE GROUP BY | 14.5 → **180** |
| builtin overview | 3 × full events index scan + UNION scans | 7.7 → 119 |
| builtin harness-stats | `SCAN h` + `SEARCH c(idx_harness)` + `SEARCH e(idx_conv_seq)` + 4 TEMP B-TREE | 31 → 305 |
| builtin tool-usage | **`SCAN e`** + `SEARCH etc` PK + TEMP B-TREE | 17 → 189 |

Everything that scales is 10× from small to large — the asymptotes are confirmed linear, with
different constants. The outliers vs. C are all in **event** space, not conversation space.

---

## 5. Statement counts per command (exact, traced)

| command | statements | composition |
|---|---|---|
| `query --last 20` | **14** | 4 PRAGMA + 10 SELECT (1 phase-1, 1 phase-2, 5 bulk K-batches, 4 `table_exists` probes) |
| `query --last 20` with caveats (`execute_for_render`, what `cmd_query` runs) | **24** | + a second connection (4 PRAGMA) + 5 caveat SELECTs |
| `query -v --last 20` | **27** | + 2 workspace-identity + 1 duplicate-remotes (+1 `get_models_without_pricing` iff a NULL cost is present) |
| `show <id>` | **17** (13 SELECT + 4 PRAGMA) | + **320** for the open-signal write-open (`BEGIN IMMEDIATE`, 27 CREATE, 24 INSERT, 244 SELECT, COMMIT) = **337** |
| `status` / `db stats` | **25** (21 SELECT + 4 PRAGMA) | cache hit = 0 SQL |
| `tag list` | **6** (2 SELECT + 4 PRAGMA) | 1 tag query + 1 `table_exists` |
| `report <name>` | write-open ~300 + report's own statements | 5 for `cost`, 1 for `overview`, 5 for `shell-analysis` |
| `hash` per-row query | **none found** in these families | the N+1s are batched at 500 (`sql_helpers.py:105-140`); the true counts are `f(⌈C/500⌉)` for `-n 0` and `f(⌈K/500⌉)`=1 for a page |

`query -n 0` is the only O(C)-statement read path: 50 statements at C=5k, 204 ms warm, 4.3 s cold.

---

## TOP 3 IN THIS DOMAIN

| rank | entrypoint | dominant complexity | why it hurts | confidence |
|---|---|---|---|---|
| 1 | `storage/fts.py:236 get_fts_sync_status()` via `api/caveats.py:632 _fts_stale_caveats` on **every** `search` / `search_view` | O(E + FTS row) two full scans + JSON parse per block: **8.8+28 ms (small) → 97+281–550 ms (large) per search** | a correctness *drift check* runs on the hot query path; it is the single largest constant on keyword search and is trivially cacheable (mtime/count) or moved to `doctor` | high (measured, plans in §4) |
| 2 | `storage/fts.py:326 _fts5_conversation_ids_ordered()` + OR fallback (`:418-422`) | O(M) bm25 over every match, then `GROUP BY` an UNINDEXED column into a temp B-tree; OR phase can match ~the whole index | **64 ms** for a common AND query, **153 ms** for OR at 250k rows; cost is match-set size, not K, and the 2 MB read-only page cache + file temp store are what make it worse | high (measured: 50k matches → 39.6 ms rank, 41.4 ms with snippet) |
| 3 | `api/conversations.py:399 _list_conversations_impl()` `--model` / `-n 0` + `api/caveats.py:526` ingest-status | `--model`: O(C·T_c) correlated probes (**172 ms** no-match at C=5k); `-n 0`: O(C) rows, 5·⌈C/500⌉ statements, all summaries resident; `query` also pays `get_models_without_pricing` **O(event_response)=137 ms** on `-v` when one cost is NULL | the WHERE-clause model filter drives an `EXISTS` for **every** conversation and its inner `m.raw_name LIKE '%x%' OR m.name LIKE '%x%'` is unindexable, so each candidate response's model row is fetched and tested; the caveat sweep re-scans `ingested_files` (F) and — at depth 3 with a single unpriced row — all `event_response`; `query` is the most-run command | high for `--model`/`-n 0`/`-v` pricing; medium for the workspace-tag quadratic (`tags.py:449-451`, unmeasured at scale) |
