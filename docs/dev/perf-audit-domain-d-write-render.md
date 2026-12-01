<!-- Appendix to docs/dev/perf-audit-2026-11-29.md. Produced by a parallel sub-audit agent at commit 72e640a7. -->

# Domain D — writes, merge/sync, rendering, serve

Scale assumed: **C=5,000, E=500,000, B=2 GB, N=200,000, K=10** (K unbounded in two
serve routes, noted there). Measurements: this box, `.venv` py3.14, synthetic DBs from
`/tmp/dbench/build_db.py` (6 events/conv, 1 tool_call + 1 blob each, `{"text": …}`
content), benches `/tmp/dbench/*.py` and `/tmp/bench_*.py`. Baselines measured at
C=500/2,000/8,000 ⇒ E=3k/12k/48k, B≈0.9/3.7/15 MB, N_fts=0/0/48k.

Headline: **rendering is linear and cheap; the write/sync path is the problem.**
One push of *one* conversation to a server holding 8,000 conversations costs **0.33 s**
(`merge_database`), of which **≈85 % is O(corpus), not O(delta)**: full-corpus rollup
rebuild (153 ms), `PRAGMA foreign_key_check` (40 ms), six statements that each
materialize the entire eligible-events set (≈5 ms each + 14–17 ms/statement), a
full-scan FTS delete (12 ms), and two write-mode opens (9 ms each).

---

## 1. `merge_database` — the push/receive path

1. **entrypoint** — `src/siftd/api/merge.py:23 merge_database()`; reached by
   `siftd db merge` (`cli/db.py:344`), `siftd db receive` (`cli/db.py:405`),
   `POST /api/v1/push` (`serve/routes.py:704`), `db process` (`cli/db.py:539`),
   local/ssh push (`api/sync.py:641`).
2. **work type** — nested-loop join (cross-DB `INSERT…SELECT`), dedupe/hash
   (`INSERT OR IGNORE` on natural keys), full-scan validation, re-aggregation.
3. **inputs** — C_src/E_src/B_src (delta, bounded by the slice) **plus
   C_target, E_target, N_fts_target** (unbounded, same DB). Nothing is capped.
4. **outputs** — delta rows for the core tables; **unbounded** derived work: a
   full-corpus `usage_by_conv_model` + `conversation_stats` rebuild, a whole-DB FK
   audit, a whole-index FTS delete scan.
5. **complexity**

| axis | cost | dominant term |
|---|---|---|
| compute | `O(C_src·log C + E_src·log E + N_fts + C_target + E_target)` | `O(E_target)` in six statements + FK check; `O(C_target)` in rollups |
| peak memory | `O(E_target)` ephemeral index per eligible-events subquery + `O(E_src)` rows in flight | `O(E_target)` |
| disk I/O | source read for every inserted table; **all** source blob bytes (§2–3); full-table reads for `foreign_key_check`; full `content_fts` read for the scoped delete | `O(B_src + E_target)` pages |
| network | none (transport is separate: SSH stdin / HTTP body) | — |

**Is it O(C·E)?** No. Every join is index-driven: the vocab map is one temp table
`_id_map` keyed `(table_name, source_id)` (`merge.py:706`/`:718`) probed by PK at each
cross-DB insert; `_replace_stale_conversations` joins on
`UNIQUE(harness_id, external_id)` (`merge.py:583`) = `O(C_src·log C)`. The only nested
loop is the carryover restore (`merge.py:515`), `O(replaced · tag assignments)`.

**Measured** (`/tmp/dbench/bench_merge.py`, target holds n convs):

| n | delta | wall | ms per new conv |
|---|---|---|---|
| 500 | 1 / 100 | 0.05 / 0.06 s | 54 / 0.6 |
| 2,000 | 1 / 100 | 0.11 / 0.14 s | 112 / 1.4 |
| 8,000 | 1 / 100 | 0.35 / 0.39 s | 352 / 3.9 |

`delta=1` ≈ `delta=100`: fixed corpus-sized terms dominate. Isolated at n=8,000:
`foreign_key_check` **40.5 ms**, `rebuild_rollups` **153 ms**, bounded `ANALYZE` 1.7 ms
(`_ANALYSIS_LIMIT=400`, `storage/sqlite.py:2678`), scoped FTS rebuild **12–14 ms** (§4).
Projected to E=500k: **1.5–3 s per push**.

**The `_eligible_convs` pattern is the `O(E)`/`O(C)` amplifier.** `merge.py:332`/`:340`
builds one temp table of conversation ids, then six child inserts filter with
`WHERE <fk> IN (SELECT id FROM main.events WHERE conversation_id IN (SELECT
conversation_id FROM _eligible_convs))` (`event_response` `:366`, `event_tool_call`
`:384`, `conversation_links` `:418`, `event_content` `:427`, `attributes` `:446`,
`tag_assignments` `:478`). `EXPLAIN QUERY PLAN` (`/tmp/dbench/plan.py`) shows
`LIST SUBQUERY 2` + `SCAN _eligible_convs` + `CREATE BLOOM FILTER`: SQLite
materializes **all of main's events** into an ephemeral index before scanning the
tiny source table. Measured 14.2–16.7 ms per statement at E=48k, where the
events-in-eligible subquery alone is 5.0 ms.

6. **invariants** — FKs stay ON and are *deferred* (`:141` `BEGIN` +
   `defer_foreign_keys`); `PRAGMA foreign_key_check` is the single violation channel
   (*"it does not weaken the check … foreign_key_check catches it first; COMMIT is the
   backstop"*, `:107-120`). Merge owns `BEGIN`/`COMMIT` (no `commit=False` here).
   `_eligible_convs` is the multi-tenant write-IDOR guard (`:325`). The rollup rebuild
   sits outside the transaction on purpose (`:205-215`). Search *ranking* is untouched,
   but the **FTS scope merge writes is search-visible** (`:160`, #49).
7. **evidence** — `:78` ATTACH, `:160-170` FTS scope, `:174` FK check, `:205-219`
   rollups + planner stats, `:292` (`CREATE TEMP TABLE _pre_merge_conv_ids AS SELECT
   id FROM conversations` — an `O(C)` copy purely for a diff, `:305` an `O(C)` `NOT
   IN` for the diff), `usage_rollup.py:79-104` (DELETE + INSERT…SELECT over the corpus
   with per-conversation correlated subqueries).

---

## 2–3. Blobs: merge's copy-through, hashing, and the binary backfill re-scan

1. **entrypoints** — `merge.py:346 INSERT OR IGNORE INTO content_blobs SELECT * FROM
   src.content_blobs`; `storage/blobs.py:33 store_content()` (ingest hashing);
   `backfill.py:335 backfill_binary_content()` (re-hash).
2. **work type** — dedupe/hash by precomputed PK (**merge never re-hashes**), string scan.
3. **inputs** — merge: B_src (capped only by the slice); store_content: bytes per tool
   result; backfill: **B (all blob content)** via five `content LIKE '%…%'` predicates.
4. **outputs** — merge: new rows only, the rest discarded; store_content: one hash +
   upsert; backfill: one rewritten blob per match.
5. **complexity** — merge `O(B_src)` row materialization + `O(B_src·log R)` PK probes,
   disk `O(B_src)` source pages. Measured (`/tmp/dbench/blob_copy.py`), 5,000 rows
   **all duplicating the target**: 100 B/row → 1.7 ms, 20 KB/row → 19.4 ms — same row
   count, 200× bytes, 11× time, i.e. the content column is read and thrown away on
   conflict. A 2 GB full-corpus slice ⇒ ≈2–3 s of page reads. `ref_count` is then one
   correlated `COUNT(*)` per *source* hash (`merge.py:523`, index
   `idx_event_tool_call_result_hash`) — `O(B_src_hashes·log E)`. `store_content` is
   `O(b)` SHA256 + `O(b)` memory (whole string encoded, `blobs.py:54`). Backfill is
   `O(5·B)` substring scan + `O(matched·b)` JSON round-trip + re-hash, disk `O(5·B)`
   (a leading-wildcard LIKE uses no index); measured 40 MB in 46 ms (867 MB/s warm,
   `/tmp/dbench/bench_blob_scan.py`) ⇒ **B=2 GB ≈ 2.5–7 s**.
6. **invariants** — content-addressing makes the copy safe to drop (*"a future push
   that needs the blob re-supplies it"*, `merge.py:541`) and the `ref_count=0` GC
   (`:548`) stops orphan growth on re-push (D2); `store_content` wraps its upsert in a
   `SAVEPOINT` so a collision rolls back the increment (`blobs.py:60-62`, H17); ref
   counting is trigger-driven (`storage/events.py:32`), so backfill's
   `UPDATE … SET result_hash` loop is the intended path.
7. **evidence** — `merge.py:346,523,531-549`; `blobs.py:20,30,54`; `backfill.py:328-390`.

## 4. FTS write half — sane for ingest, `O(index)` per merge

1. **entrypoint** — `storage/fts.py:195 rebuild_fts_index()`, called at `merge.py:160`
   with `conversation_ids=` the merged set.
2. **work type** — tokenize/serialize.
3. **inputs** — N_fts for the **delete** half even when scoped to one conversation; the
   **insert** half is bounded to the delta.
4. **outputs** — index rows for the delta only.
5. **complexity** — `O(N_fts)` delete scan + `O(delta·json)` insert. The property is
   stated in code (*"`content_fts.conversation_id` is an FTS5 `UNINDEXED` column, so
   any predicate on it scans the whole index"*, `fts.py:206-218`). Measured on a 48k-row
   index with real content: **full rebuild 294 ms** (6 µs/row, dominated by
   `json_valid`/`json_extract`, `fts.py:115-119`); **scoped rebuild for one
   conversation 12–14 ms**, the bare
   `DELETE … WHERE conversation_id IN (1 conv)` being 12 ms. At N=200k ⇒ ≈50–60 ms per
   push. Ingest avoids this with insert-only `index_conversations` (`fts.py:169-186`) —
   the asymmetry is deliberate (per-push, not per-conversation).
6. **invariants** — merge indexes the *content* the source carried, not
   `new_conversation_ids` (`merge.py:146-158`), inside the merge transaction, so search
   never sees neither version.
7. **evidence** — `merge.py:160`, `fts.py:115`, `:150`, `:195-234`.

## 5. Replacement / carryover (the "predecessor chain")

1. **entrypoints** — `api/merge.py:565 _replace_stale_conversations()`,
   `storage/replacement.py:181 snapshot_conversation()` / `:280 restore_conversation()`.
2. **work type** — dedupe/graph traversal (natural-key match), then per-row re-attach.
3. **inputs** — replaced conversations R, their assignments A.
4. **outputs** — one carryover list `O(A)` per replaced conversation, held **in memory
   for the whole merge** (`carryovers`, `merge.py:610`) — unbounded in R·A.
5. **complexity** — stale match `O(C_src·log C)`; snapshot `O(log E + log A + A)` (the
   `CROSS JOIN` pins the events-first plan, `replacement.py:196`); restore
   `O(A·find_event)` with a `json_each` fallback per merged-chunk miss
   (`replacement.py:311-320`); delete `O(children)` via `delete_conversations`. **No
   union-find, no recursive CTE** — the chain is a single-level rejoin on `external_id`
   plus a legacy `:N`-suffix regex (`_LEGACY_DUPLICATE_SUFFIX`, `replacement.py:73`,
   module-level, applied per tool-call tag). Measured (`/tmp/dbench/bench_replace.py`,
   200 tagged conversations, 2 event tags each): snapshot **50 µs**, restore (3
   assignments) **27 µs**, `unrestorable_user_tags` **10 µs**, but
   `delete_conversations` for one conversation **1.25 ms** (cascade + blob triggers) —
   a 100-conversation re-ingest pays ~125 ms in deletes alone.
6. **invariants** — snapshot **must** precede the delete (*"the
   `tr_polymorphic_*_cleanup` triggers are AFTER DELETE … a post-delete read finds
   nothing to carry"*, `replacement.py:44-49`); one primitive, not two halves
   (#54/#77); merge restores at step 4b, after events and tag vocabulary land
   (`merge.py:487-500`).
7. **evidence** — `merge.py:565-640`, `replacement.py:181-260`, `:280-350`.

## 6. Sync (push/pull) orchestration

**entrypoint** `api/sync.py:163 sync_push()` / `:920 sync_pull()` (`siftd db push|pull`).
Work type: full-scan (pending set), serialize (slice), transaction churn (one slice DB
per window). Inputs: C, D_delivered. Outputs: `pending: list[str]`, **`O(C)` unbounded**,
plus one temp slice DB per window.

| path | cost |
|---|---|
| no filters (`sync.py:219`) | `O(C)` ids + `O(C)` membership tests |
| any filter (`sync.py:210`) | `list_conversations(..., n=0)` materializes **full `ConversationSummary` objects for all matches** — measured **101 ms at C=8,000** (2.4 ms at n=50) — to read `.id` alone |
| receipts (`push_receipts.py:19`) | loads the **entire delivered set** for the scope: `O(D_delivered)` strings + a `sqlite3.connect` per push |
| windowing (`sync.py:832-836`) | `max_body·0.8 / (db_size / count)`; **one new slice DB per window** (`create_empty_database` → full write-open, §7) |
| bisection (`sync.py:700-760`) | HTTP 413 ⇒ recursive halving, `O(log w)` extra slices re-derived from the DB |

**Invariants** — the cursor advances only on confirmed processing (`:290-305`); a filter
change resets it (`_filter_signature`, `:330`); 1 MiB stream chunks (`:45`); window target
= 80 % of the server's advertised body cap (`:46`).
**Evidence** — `sync.py:203-220`, `:832-836`, `:700-760`; `push_receipts.py:19-41`.

---

## 7. `open_database` in write mode: a 9–14 ms constant on every write

1. **entrypoint** — `storage/sqlite.py:299 open_database()` write branch: every write
   command, every merge (**twice** — `merge.py:71`, rollup open `merge.py:211`), every
   serve write route, `create_empty_database` once per push window.
2. **work type** — transaction/journal churn + redundant DDL.
3. **inputs** — constant (schema objects, not rows).
4. **outputs** — nothing new on an up-to-date DB, but pages are dirtied.
5. **complexity** — measured **301 statements per write open**
   (`/tmp/dbench/bench_open3.py`): 113 `SELECT 1` schema probes, 112 model/provider
   lookups + 24 `INSERT`s from the pricing projection
   (`_project_pricing_reference`, `sqlite.py:2322-2370`, run **on every open** at
   `:2419`), 12 `CREATE TABLE IF NOT EXISTS`, 9 `CREATE INDEX`, 6 `CREATE TRIGGER`,
   plus a toml re-parse. Cost: **open 8.8–14 ms, close 6.6 ms** (WAL checkpoint of the
   pages the projector dirtied) vs **0.07–0.18 ms** read-only.
   `PRAGMA user_version = SCHEMA_VERSION` runs unconditionally (`sqlite.py:441`),
   dirtying the header page every open.
6. **invariants** — `BEGIN IMMEDIATE` before reading `user_version` serializes
   concurrent migration startups (`sqlite.py:392-397`, R2 dispatch race); `ensure_*`
   are idempotent by contract; pricing is a *projection*, never frozen (`:2376-2391`).
7. **evidence** — `sqlite.py:299-460`, `:2322`, `:2376`, `:2419`; `api/merge.py:71,211`.

**Read-only opens skip the perf pragmas.** `open_database(read_only=True)` does not set
`cache_size`/`mmap_size`/`temp_store` (`sqlite.py:368-378`), so every serve request runs
on SQLite defaults (2 MB page cache, no mmap) while the write path gets 64 MB. Serve is
the least cache-privileged reader of the same file (not measured in isolation).

---

## 8. Rendering — linear in results and blocks; two real constants

Measured per-result constants (`/tmp/bench_render.py`, default `Fidelity()`, 1k vs 10k
rows; growth 10.0× = perfectly linear):

| renderer | 1k | 10k | µs/result | growth |
|---|---|---|---|---|
| `html_fmt.render_list` | 6.2 ms | 71.3 ms | 6.2–7.1 | 11.5× |
| `markdown_fmt.render_list` | 5.4 ms | 58.1 ms | 5.4–5.8 | 10.8× |
| `html_fmt.render_search` (chunks) | 6.2 ms | 62.1 ms | 6.2 | 10.1× |
| `markdown_fmt.render_search` | 9.8 ms | 111.2 ms | 9.8–11.1 | 11.4× |
| `painted_bridge.render_search_block` | 104 ms | 1,314 ms | **104–131** | 12.6× |

`painted` doubling test (`/tmp/bench_render2.py`): 500→1k→2k→4k→8k =
50/118/203/475/949 ms, 2.0–2.3× per doubling ⇒ **linear**, ~118 µs/result (allocation
noise, not an algorithmic term). At K=10 that is **1.2 ms**; it only matters at K in the
hundreds.

**String building is fine.** Every renderer appends to `parts: list[str]` and does one
`"\n".join(parts)` (`html_fmt.py:527`, `:750`; `markdown_fmt.py:340`;
`painted_bridge.py:1425`). No `+=` on a growing string, no repeated join of a growing
list; the `+=` sites in `output/` are small fixed accumulators (`html_fmt.py:177-180`,
`:1090`, `help.py:496`).

**Regexes** — `_MATCH_RE` is module-level (`output/common.py:18`); `help.py:514`
compiles inside `_style_help` but `re.compile` is internally cached (dict lookup per
flag); `row.py:69` `re.findall(r"\S+|\s+", …)` is the per-span hot loop of the styled
wrapper (cache hit per call).

**ANSI re-scan**: none. `painted_bridge.print_block` (`:76`) hands the Block to
`painted.print_block(use_ansi=…)`; nothing re-parses painted strings with ANSI regexes.
`help.py:243 _AnsiBuffer` is a one-pass write-through wrapper.

**The one real rendering constant: `_md_to_html` builds a mistune parser per block.**

1. **entrypoint** — `output/html_fmt.py:836 _md_to_html()`; called once per narrative
   text block from `_FolioEmitter.text` (`:875`) during `render_folio` (`:1188`) — i.e.
   `serve/ui_folio` (`html_routes.py:553`) and `html_fmt.render_detail`.
2. **work type** — reparse + serialize.
3. **inputs** — B_conv (all prose of **one** conversation; unbounded, ~2 KB/block).
4. **outputs** — folio HTML, **unbounded** (2.9 MB for a 400-turn conversation).
5. **complexity** — `O(B_conv)` at ~3.4 MB/s. Measured (`/tmp/bench_render2.py`):
   **117.7 µs/block to create the parser** vs 102.9 µs/block with a shared instance ⇒
   **13 % pure setup overhead**, recoverable with one module-level/`lru_cache` instance —
   which is what the terminal path already does (`markdown_render.py:37`). Full folio
   (`/tmp/bench_folio.py`, 3 narrative blocks/turn):

| turns | blocks | folio | KB | ms/turn | µs/block |
|---|---|---|---|---|---|
| 10 | 40 | 24.8 ms | 74 | 2.5 | 620 |
| 50 | 200 | 99.5 ms | 365 | 2.0 | 497 |
| 200 | 800 | 418 ms | 1,460 | 2.1 | 523 |
| 400 | 1,600 | 894 ms | 2,923 | 2.2 | 559 |

`cProfile` on the 200-turn folio: **0.470 s of 0.522 s (90 %) inside mistune**
(`markdown.py:71` → `re.Pattern.search`), all via `_md_to_html` (800 calls). Growth is
linear in blocks; the constant is the renderer. The same objects through
`markdown_fmt.render_detail` cost **15 µs/turn** (3.0 ms at 200 turns); the painted
terminal detail **10.4 ms/turn** (2.09 s at 200 turns — per-span word wrap, `row.py:50`).

6. **invariants** — `escape=True` is load-bearing (XSS, `html_fmt.py:848-853`); block
   boundaries matter (one block = one `<p>`), so only the *parser instance* is free to
   share, not the calls.
7. **evidence** — `html_fmt.py:836-861`, `:875`, `:1188`; `markdown_render.py:37`.

---

## 9. Serve — per-request cost, no result caching, blocking work on the event loop

Everything below **multiplies by concurrency**. `sync_to_thread=True` handlers run in
the threadpool (bounded workers); `async def` handlers run their SQLite work **on the
event loop**.

| route | per-request work | measured / class |
|---|---|---|
| `GET /` (`html_routes.py:490`) | `_shell_footer` → `get_health_status` (`:108`): read-only open + `COUNT(*) FROM conversations` + `schema_version` | 0.4–0.5 ms, `O(C)`; plus 3 `stat()` via `_asset_v` |
| `GET /meta` (`:999`) | **4 API calls → 4 read-only connections**: `list_models`, `list_workspaces(n=200)`, `list_tags`, `list_tools` | 0.4+0.4+0.5+0.7 = **2 ms** at C=500 → 0.4+1.3+0.5+5.7 = **7.9 ms at C=8,000** (`list_tools` is `O(E)`); fires on *every* facet change |
| `GET /dashboard` (`:643`) | mtime-keyed `read_stats_cache`, else `refresh_stats_cache`; then **6 more API calls, each its own read-only connection** | 8k: model 3.5 + workspace 5.9 + summary 4.5 + coverage 1.0 + distributions 31.4 + economy 1.0 = **47 ms + render**; `get_stats` cold 17.6 ms |
| `GET /view/tags` (`:764`) | `list_tags` live (six correlated count subqueries, per its docstring) | 0.4–0.5 ms here; scales with tag vocabulary × C |
| `GET /query` (`:1382`) | browse: `list_conversations` + `render_list`; content query: **the full hybrid search** (`search_view`) | render 6.2 µs/row; **`n` client-controlled and unclamped** (`n=0` ⇒ no `LIMIT`, `conversations.py:469`) ⇒ one request can render all of C |
| `GET /find`, `/find/context` | full search per request; context re-fetches `get_conversation(window=±w)` per ring | engine cost per debounced keystroke; **no cache** |
| `GET /follow` (`:1628`) | re-reads/re-parses the session file (`peek/reader.py:33`) and re-renders the whole folio; fragment self-refreshes `hx-trigger="every 2s"` (`html_fmt.py:1341`) | 0.5 ms/block × blocks, **per open tab every 2 s** |
| `POST /api/v1/push` (`routes.py:704`) | `async def`: streams body, then `receive_database` → `merge_database` **synchronously**, then `warm_stats_cache` (`get_stats` sweep) and `_record_push_log` (another write open) | **0.35 s of O(corpus) work blocking the loop per push**, 2–4 s projected; nothing else dispatches meanwhile |
| `POST /api/v1/tag` (`routes.py:398`) | `async def`: `apply_tags` (write open) + `record_audit_event` (write open) + serialize | **2 × 9 ms write-open overhead on the loop** per tag click (§7) |
| `POST /tag`, `/tag/pin`, `/workspace/pin` (`html_routes.py:1688,1801,1843`) | `async def`, same shape | same |

**No template compilation** — all HTML is f-string/list-append (`_page_shell`,
`html_routes.py:331`; every `render_*`). The cost is that expensive model objects are
re-fetched and re-rendered per request; the only cache in the path is the mtime-keyed
`stats_cache` (`api/stats.py:360`).

**Auth on the event loop** — `serve/auth.py:190 authenticate_request` is `async` but
calls `jwt.decode` (RSA verify) **synchronously** (`:238-300`): per-request CPU on the
loop, multiplicative. JWKS is TTL-cached (`:375`), introspection bodies ≤60 s (`:339`),
static-token compare is `hmac.compare_digest` but re-reads `os.environ` per request
(`:216-222`). Rate limiting keys on the real client IP (`app.py:215`).

**Aggregates recomputed per request**: `/dashboard`'s six `usage_*` reads are uncached
(only `get_stats` has a cache); `/view/tags` and `/meta` re-derive the tag/tool
vocabularies every time. No per-query result cache exists anywhere.

**Evidence** — `serve/html_routes.py:108,331,490,643,999,1382,1628`;
`serve/routes.py:145` (`_dispatch`: producers + serialize per request), `:398`, `:704`;
`serve/app.py:203-232`; `api/stats.py:360,414`; `api/serve_status.py:32`;
`storage/sqlite.py:299`.

---

## 10. DB maintenance paths

| path | trigger | cost | evidence |
|---|---|---|---|
| `db vacuum` | manual | full file rewrite (`VACUUM`) + **unbounded** `ANALYZE` (`full=True`) | `cli/db.py:167`, `storage/sqlite.py:623-627` |
| `ANALYZE` after every write | ingest/merge/receive | bounded `analysis_limit=400` → **1.4–1.7 ms** at 8k convs | `storage/sqlite.py:2681-2703`, `api/database.py:173` |
| `PRAGMA foreign_key_check` | every merge | `O(rows with FK)` ≈ **0.8 µs/row**; 8/17/18 ms at 12k `event_content` rows for 0.2/2/20 KB content (`/tmp/dbench/fk_blob.py`) ⇒ **row-count bound, not bytes** | `merge.py:174` |
| rollup rebuild | every merge/ingest | `O(C)` DELETE + INSERT…SELECT, 3 correlated subqueries per conversation; **153 ms at C=8,000** | `usage_rollup.py:79`, `conversation_stats.py:56` |
| blob refcount repair | doctor `--fix` | `UPDATE … WHERE ref_count != (correlated COUNT)` = **two** indexed `COUNT(*)` per blob | `sqlite.py:2706-2724` |
| binary-blob backfill | maintenance | 5× full blob scan, `O(B)`; 2.5–7 s at 2 GB | `backfill.py:335` |
| `backfill_git_remotes` | `migrate` | **one `git` subprocess per workspace with NULL remote** + `Path.exists()` per row, `O(P)` × 5–20 ms | `migrate_workspaces.py:89-120` |
| `merge_duplicate_workspaces` | `migrate` | per group: count + UPDATE + **one ULID insert + delete per tag assignment in a Python loop** | `migrate_workspaces.py:200-250` |
| `db backup`/`restore` | manual | `Connection.backup()` page copy, `O(file bytes)`, plus `samefile`/`stat` guards | `storage/sqlite.py:574-621` |

---

## 11. Answers to the specific questions

- **Merge join/dedupe**: temp `_id_map(table_name, source_id → target_id)` for six
  vocabulary tables (natural key: harness/model/provider/tool/tag `name`; workspace
  `git_remote` then `path`; `tool_aliases` `(raw_name, harness_id)`); core rows dedupe
  via `INSERT OR IGNORE` against existing UNIQUE/PK constraints (`conversations.id`,
  `events.id`, SHA256 blob PK, `(event_id, block_index)`). Cost: `O(C_src·log C) +
  O(E_src·log E)` for the join half **plus `O(C_target + E_target + N_fts)` fixed per
  merge** — never `O(C·E)`. It materializes the delta plus a `O(C)` temp id table and
  `O(replaced·assignments)` carryovers, and post-commit a full-corpus rollup.
- **Blobs**: merge never re-hashes (hashes arrive in the PK) but **does read every
  source blob's content** (200× bytes → 11× time). Hashing happens only in
  `store_content` (ingest) and `backfill_binary_content`. "Predecessor/chain
  resolution" is single-level: rejoin on `external_id` (+ `:N` legacy regex), no
  union-find, no recursive CTE, no path compression.
- **Rendering**: `f(K)` (or `f(K·chars)`) everywhere, linear: 5–11 µs/result
  markdown/HTML, 118 µs/result painted. `f(T_conv)` for detail: 2.1 ms/turn (HTML
  folio, 90 % mistune), 15 µs/turn (markdown), 10.4 ms/turn (terminal). No O(n²)
  joins/concats, no ANSI re-scan, one avoidable 13 % mistune setup tax per block.
- **Serve**: per request 1–7 read-only opens (0.07–0.2 ms each) plus the underlying
  queries; `O(C)`/`O(E)` aggregates on `/dashboard` and `/meta` with the single
  `stats_cache` exception; no template compile; two `async def` handlers put merge and
  tag-write work on the event loop; `n` unclamped on the browse/search fragment routes.

---

## TOP 3 IN THIS DOMAIN

| # | entrypoint | dominant complexity | why it hurts | confidence |
|---|---|---|---|---|
| 1 | `api/merge.py:23 merge_database()` → `POST /api/v1/push`, `db receive` | `O(C_target) + O(E_target) + O(N_fts) + O(B_src)`, **per push regardless of delta** | 0.35 s for a 1-conversation push at C=8k; 2–4 s projected at C=5k/E=500k/B=2GB — and `/push` runs it **on the event loop**, stalling the whole server for that window (× concurrency). Fixed terms: rollup rebuild 153 ms, `foreign_key_check` 40 ms, six `_eligible_convs` statements each materializing all of main's events, 12 ms FTS delete scan, 2 write-opens. | high (measured + `EXPLAIN QUERY PLAN`) |
| 2 | `serve/routes.py:704 push` / `:398 tag_write_route`, `html_routes.py:1688,1801,1843` | `async def` + synchronous SQLite (`O(corpus)` merge; 2× 9 ms write-open) | Blocking calls in coroutines serialize every other request on the loop; the 9–14 ms write-open (§7: 301 statements incl. a full pricing projection) is paid per write request even for one tag. | high (code + measured open cost) |
| 3 | `output/html_fmt.py:836 _md_to_html()` → `render_folio` → `GET /folio`, `/follow` | `O(B_conv)` at 3.4 MB/s, +13 % per-block mistune construction | 0.5 ms per text block: 0.42 s for a 200-turn conversation, 1.5–2.9 MB of HTML per request; `/follow` redoes it every 2 s per open tab. One-line fix for the 13 % (module-level `create_markdown`, as `markdown_render.py:37` does); the `O(B_conv)` term needs a cap or a rendered-folio cache. | high (measured + profile) |

**Runner-up**: `sync.py:210` — a filtered push calls `list_conversations(n=0)` and builds
full `ConversationSummary` objects (100 ms at C=8,000) only to read `.id`;
`push_receipts.delivered()` materializes the whole delivered-revision set per push.
