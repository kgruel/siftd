<!-- Appendix to docs/dev/perf-audit-2026-11-29.md. Produced by a parallel sub-audit agent at commit 72e640a7. -->

# Domain A — vector / semantic search

Scope: `storage/embeddings.py`, `search.py`, `api/search.py`, `embeddings/*`, `math.py`,
`domain/search_types.py`, plus the bench fidelity contract. No tracked file was modified.

**How the numbers were produced** (scripts under `/tmp`, listed in §10):

| dataset | what | use |
|---|---|---|
| synthetic `/tmp/dom_a_emb.db`, N=200 000, D=1536, 858-char texts, 30 event ids/chunk, C=5000 | built in 4.8 s | cache load, memory, matmul, MMR, candidate copy |
| live `~/.local/share/siftd/{siftd,embeddings}.db` (C=548, E=94 371, N=12 708, D=384, 858-char chunks, 20 379 tag assignments) copied to `/tmp/dom_a_main.db` | real shapes | SQL statement census, per-phase wall clock, chunker/indexer |
| 10-core / 15 GB box, numpy 2.4.1, warm page cache unless stated | | |

Everything below is `[measured]` unless marked `[derived]` (arithmetic from the code) or
`[unverified]`.

---

## A1. `_EmbeddingCache.load` — the cold-start cliff

**entrypoint** `src/siftd/storage/embeddings.py:303 load()` ← `_ensure_cache_loaded():378`
← `search_similar():399` / `chunks_for_events():504` ← `api/search.py:1111
_build_vector_list()` ← `hybrid_search():1333` ← `search_view():1946` (`siftd search`,
`GET /api/v1/search`, htmx Find pane).
**work type** full-scan + in-memory materialization + re-normalize.
**inputs** N (rows of `chunks`), D (embedding width), text bytes B_text, `source_ids`
bytes. Not bounded by any cap.
**outputs** one `(N,D)` float32 matrix (unbounded), 5 Python lists of N, one dict of
C→[indices], lazily one dict of E_event→[indices].

| | complexity | measured at N=200k, D=1536 |
|---|---|---|
| compute | O(N·D) decode (memcpy) + O(N·D) norm/divide + O(N) list builds | SELECT fetchall 1.31 s; `b"".join` 0.65 s; `frombuffer.reshape.copy` 1.02 s; in-place normalize 2.11 s*; metadata lists 0.30 s; `conv_id_to_indices` 0.07 s; **`load()` total 3.85 s / 6.25–7.19 s / 24.4 s** (very warm / warm / cold page cache) |
| peak memory | 2× matrix + all blobs + one blob_buffer + texts/src | **RSS peak 5 202 MB**, RSS 1 s after return **3 014 MB** (glibc keeps the freed pages) |
| disk I/O | 1 statement, `SELECT … FROM chunks` (1.15 GB of blobs + 0.36 GB text/src) sequential | 1.31 s warm; ~24 s cold (≈68 MB/s effective: page-fault + zero-fill dominates) |
| network | none | — |

\* my staged replica computes `np.linalg.norm` twice (`where(norm==0,1,norm)`); the real
code computes it once (`embeddings.py:334-338`), so subtract ~1 s.

Dominant term **O(N·D) bytes touched twice** — `rows` (line 304-306) keeps every 6 KB
blob alive while `blob_buffer = b"".join(...)` (328) allocates a second full copy, and
`.copy()` (329-331) a third. Threshold: N·D·4 > ~1.5 GB ⇒ load > 5 s and process RSS > 5
GB, i.e. **N ≈ 150 000 at D=1536** (or N=100 000 at D=3072).

Three cheaper shapes exist in-code and are not used: `_decode_embedding_numpy` (zero-copy
`frombuffer`), a single `np.frombuffer(blob_buffer).reshape(...).copy()` without the
per-row `rows` retention (delete `rows` before the join → peak drops ~1.2 GB), and
`mmap`/np.memmap over a sidecar `.npy`.

## A2. `search_similar` — cosine scan, and the whole-matrix copy

**entrypoint** `src/siftd/storage/embeddings.py:399 search_similar()`.
**work type** in-memory brute force + top-k partition (+ fancy-index copy when scoped).
**inputs** N, D, and `conversation_ids` (set of C′ ≤ C). `limit` = 3n (narrow) or 300 (RRF).
**outputs** `limit` dicts (bounded by K), each with text + `json.loads(source_ids)`.

| | complexity | measured |
|---|---|---|
| compute | unfiltered: O(N·D) BLAS; filtered: O(idx build: N) Python + O(ΣC′ chunks·D) copy + O(C′·D) BLAS | matmul 200k×1536 **26 ms**; `argpartition` negligible (24.6–30.5 ms total with k=300); **fancy-index copy of all 200k rows: 439–528 ms**; 40-conv scope (1 600 rows): 3.9–4.1 ms |
| memory | filtered path allocates a second full matrix | +**1 229 MB transient** per query when C′ = C |
| disk I/O | 0 statements on the hot path; 1 `PRAGMA database_list` + (cold) the load of A1 | `PRAGMA database_list` 0.004 ms |
| network | none | — |

Two defects here:

1. **The copy is the steady-state cost, and it is the default path.** `api/search.py:432-443`
   materializes `indices.extend(conv_id_to_indices[cid])` over *every* scoped conversation
   and then `embeddings_normalized[indices_arr]`. `resolve_candidates()`
   (`search.py:408-440`) with the default `exclude_active=True` returns
   `all_ids - active_ids` whenever any live session file is found — verified live:
   `resolve_candidates()` → 538 of 548 conversations, `is None = False` `[measured]`.
   So on a machine with one active session, a plain unfiltered search takes the copy path.
   At N=200k that is **≈470 ms extra + 1.2 GB per query** versus 26 ms unfiltered.
   The RRF engine (`api/search.py:1482`) *always* passes the full candidate set (it has
   no FTS narrowing), so strong-embedder presets (voyage/openai/jina/mistral — the four
   `strength = "strong"` rows in `data/embed_presets.toml`) pay it on every search. The
   narrow engine only pays it when `fts5_recall_conversations` returns nothing
   (`_narrow_then_rank():1601-1607`) — i.e. exactly for the purely-semantic queries
   vector search exists for.
   `search_similar` already accepts `exclude_conversation_ids` and masks scores instead
   (`embeddings.py:457-461`, an O(n) Python loop), but the api wrapper (`api/search.py:143`)
   does not expose it, so the engine cannot use the cheap form.
2. **The `limit` results are built with `json.loads(raw_source)` per row**
   (`embeddings.py:487`).
   At `limit=300` that is 300 parses of ~900-char JSON per query `[derived]`.

## A3. `mmr_rerank` — O(M·K) Python-level dot products

**entrypoint** `src/siftd/search.py:117 mmr_rerank()` ← `_build_vector_list():1111`.
**work type** sort/partition + nested loop over vectors.
**inputs** M = min(limit, `MAX_MMR_CANDIDATES`=1000) candidates with `embedding` views;
K = `mmr_limit` = n (narrow) or 300 (RRF, `api/search.py:1482-1487`).
**outputs** K dicts, bounded.

| | complexity | measured (D=1536) |
|---|---|---|
| compute | `np.vstack` O(M·D) + normalize O(M·D) + selection loop **O(M·K) Python iterations, each one `np.dot(D)`** + M−K ≈ O(M·K) update dots ⇒ ≈ M·K/2 separate NumPy calls | M=300,K=300 (RRF, λ=1.0) **57 ms**; M=300,K=10 **3.7–9.3 ms**; M=1000,K=10 **13.5 ms**; M=1000,K=300 **292–310 ms** |
| memory | second M×D matrix (6 MB at M=1000, D=1536) + K dict copies | — |

The 57 ms is ~99.9 % call overhead: 45 000 `np.dot` calls × 1.26 µs; the same 6.9e7 flops
in one BLAS call is ~0.03 ms. **At λ=1.0 the entire similarity-update loop (`search.py:200-206`)
is dead work**: the selection score is `λ·rel − (1−λ)·pen` and the returned
`final_score` has the same `(1−λ)` factor (`search.py:234-237`), so with the shipped
`_RRF_LAMBDA = 1.0` (`api/search.py:1088`) no penalty can change any rank
`[derived from the code, corroborated by the 57 ms → the loop is the whole cost]`.
Same for the recompute at `search.py:209-220` (O(K²) set builds).
The RRF path could then be a `np.argsort` (≈2 ms).

## A4. `_fuse_hybrid` + the FTS→chunk bridge (`ensure_event_map`)

**entrypoint** `api/search.py:1243 _fuse_hybrid()` and
`storage/embeddings.py:359 ensure_event_map()` ← `chunks_for_events():504`.
**work type** dedupe/hash join in Python + sort.
**inputs** vector list (≤300), keyword hits (≤ max(pool,n)=300), `source_ids` of every
chunk (N × ids/chunk pairs).
**outputs** fusion dict of up to ~vector + 1–3× keyword items (measured `source_ids`
carries 28 ids/chunk on the live DB, 7.4 events/conversation ⇒ ~3.8 chunk-covers per
event), sorted `O(F log F)` then rolled up to n.

| | complexity | measured |
|---|---|---|
| `ensure_event_map` | O(Σ\|source_ids\|) `json.loads` + dict/list inserts | **1.33–1.41 s** at N=200k, 500 000 keys / ~6 M list slots, **+206 MB retained** |
| `_fuse_hybrid` | O(F log F), F ≲ 300 + Σ covering chunks | ≪ 1 ms at F≈300 `[derived]` |
| disk/network | none (bridge is pure memory) | — |

Rebuilt **once per process per cache load** (`event_id_to_indices = None` at
`embeddings.py:354`, rebuilt in `load()`); after any ingest, `store_chunk()` calls
`_embedding_cache.invalidate()` (`embeddings.py:127`) so the next search re-pays A1 *and*
A4. 206 MB + 1.3 s is also unbounded in E — it scales with ids-per-chunk, which the
exchange-window chunker sets to "all events in the window" (28/chunk measured).

## A5. `process_search_view` + enrichment — statement count is O(convs), not O(K)

**entrypoint** `api/search.py:813 process_search_view()` (recipe) and
`:641 _annotate_turn_positions()` (inside `hybrid_search`), with
`:544 enrich_file_refs()`, `:571 enrich_exchanges()`, `:605 enrich_context_window()`,
`:688 enrich_around_window()`.
**work type** N+1 query + reparse/re-fold of whole transcripts.

Live-DB census (read-only tracing, capture disabled; app-level statements only, FTS5's
internal shadow-table steps excluded):

| command shape | convs | app statements | wall |
|---|---|---|---|
| `n=10` chunks (steady) | 9 | **37** | 46–62 ms |
| `n=40` chunks | 23 | 78 | 140–148 ms |
| `n=10 view=thread` | 23 | **169** | 143–173 ms |
| `n=10 full=True` | 9 | 73 | 49 ms |
| `n=10 view=conversations` | 10 | 41 | 78 ms |
| `n=10 around=… turns=-1:+1` | 8–9 | 83 + 10 FTS MATCH | 116–122 ms |
| `n=10 mode=fts` | 3 | 14 | 7 ms |
| `enumerate_tagged()` (10 hits) | — | **6 + K** (one excerpt query per hit) | 54 ms |
| `search --capture` on | — | **+≈300** | +6–14 ms |

Fixed ≥9 statements per search: 4×`get_meta` + `SELECT COUNT(*) FROM chunks`
(`validate_index_compat`, 0.7–1 ms at N=200k) + `content_fts_config` + the AND and OR
FTS recall + the candidate-set `SELECT c.id FROM conversations …`. Then **3 statements
per distinct conversation**: `load_turns` twice
(`_annotate_turn_positions():654` via `_event_ordinals():600`, and `enrich_file_refs`'s
`_Folds:554`) plus one `fetch_turn_file_refs` (`api/file_refs.py:60`). Thread view adds
`enrich_exchanges` (3/conv) and duplicates: **four independent `_Folds(conn)` instances
(`:554, :579, :607`, plus `_event_ordinals` at `:637/:654`)** re-read the same
conversation's full `events` table each time.
`load_turns` (`storage/turns.py:113`) selects *every event row* of the conversation
(not just the hits' events) and folds in Python — O(E_conv) per hit-bearing
conversation, 2–3× over.

`enrich_around_window():688` runs `fts5_first_event_in_conversation` per chunk (measured
0.82 ms each on the live DB) — a genuine K-query N+1 on top of the folds.

Read connections opened per search: **8** (`PRAGMA main.user_version` appeared 8× in the
trace) at ~1 ms each (`open_database(read_only=True)`), plus 1 **write** connection for
the capture: `open_database(read_only=False)` runs the 16 `ensure_*` reference projections
(`storage/sqlite.py:405-411`; `ensure_pricing_table` does a SELECT+UPSERT *per pricing
entry*, `ensure_canonical_tools` ~30 `INSERT OR IGNORE`) inside a `BEGIN IMMEDIATE`
transaction — measured **6–14 ms** and it takes the database write lock on every captured
search. That is the "+≈300 statements" row above, unrelated to this domain's ranking but
sitting on its hot path.

### Wall-clock: repeat-query steady state vs cold process

Live DB (N=12.7k, D=384), stub backend, capture disabled:
`import 0.25 s; search1 0.67–0.70 s; search2 0.05 s` — cold process wall **1.0–1.2 s**.
Of `search1`, **0.55 s is `list_active_sessions`** reached from
`get_active_conversation_ids` (`search.py:350-390`): a filesystem scan with a **5 s
TTL** (`_ACTIVE_IDS_TTL = 5.0`, `:347`) — measured 536–562 ms on *every* call
(the TTL only saves repeats within 5 s), so any search spaced ≥5 s apart (every CLI
invocation, every serve request after a quiet 5 s) pays ~0.55 s. Cross-domain (peek
filesystem), but it is on the search critical path.

At N=200k, D=1536 **`[derived from the measured components]`**:

* cold process: 6–24 s cache load + 1.3 s bridge (RRF) + 0.55 s scan + 50–500 ms query;
* repeat query (<5 s, narrow engine, FTS recall non-empty): 26 ms matmul + ~2 ms
  argpartition + 4–9 ms MMR + 20–50 ms enrichment + 5–30 ms FTS + 8 ms connections +
  6–14 ms capture ≈ **70–130 ms**;
* repeat query on the RRF engine, or narrow with empty FTS recall: **≈470 ms copy**
  + 26 ms matmul + **57 ms MMR** + enrichment ≈ **550–620 ms**;
* plus 0.55 s every 5 s for the active-session scan.

## A6. Where more than K items are sorted / reranked / serialized

| site | items touched | amplification over K=10 |
|---|---|---|
| `search_similar(limit=pool)` → dicts (`embeddings.py:474-497`) | 300 (RRF) / 3n | 30× |
| `mmr_rerank` selects K = 300 (`api/search.py:1487`) | 300 of 300 | 30× |
| `_fuse_hybrid` `sorted(fusion.items())` (`:1303`) then dedup to n | up to ~300 + 1–3/keyword-hit | up to 120× |
| `_engine_limit` (`:1673`): thread → 40, `select=first`/`view=conversations` → max(10n,100), which then sets `search_limit = 3·100 = 300` and `mmr_limit = 100` on the narrow path | 300 candidates → 100 kept → **1** returned for `--select first` | 300× for a 1-row answer |
| `first_mention()` (`:743`): collects `source_ids` of all 100 kept chunks (≈3 000 ids), `fetch_prompt_timestamps` batched, sorts 100 | 100 | 10× |
| `aggregate_by_conversation()` (`:330`) over the 100-chunk pool, `best_excerpt = text[:500]` | 100 | 10× |
| `view=thread` → `to_render_dict()` three times over the same 40 chunks (results + tier1 + tier2, `:883-888`) | 3 × 40 | 12× serialization |
| `apply_temporal_weight()` (`search.py:19`) copies each dict and reparses ISO timestamps per result | M | — |
| `search_similar` masked-exclude loop (`embeddings.py:457-461`) | N Python iterations (unused by the engine) | — |

## A7. Build / rebuild path (chunker + indexer)

**entrypoint** `src/siftd/embeddings/indexer.py:121 build_embeddings_index()` ←
`siftd embed` / ingest auto-index hook.

| | complexity | measured (live DB: N=12 708, C=548, E=94 371) |
|---|---|---|
| fingerprint diff | O(E) `GROUP BY` over `events ⟕ event_content` | `fetch_conversation_fingerprints` **96.7 ms**; no-op incremental build **0.11 s** |
| changed-conv text load | `NOT IN` clauses of 500 ids each, ANDed (`storage/queries.py:153-164`) + full `events` scan | 547 excludes → **38 ms**; no exclude (full corpus text) → 200 ms |
| chunking | linear in text bytes: `chunk_text`/`_window_exchanges` measured **0.026–0.05 ms/KB** (1 KB→1 MB: 0.003→0.028 ms per KB; one-line 1 MB text 50 ms) | 200k chunks × 858 B ≈ 172 MB ⇒ **5–9 s** `[derived]` |
| token estimate | `len(text)//4` (`chunker.py:26`) — no tokenizer | — |
| embed + store | batch 64 (`_BATCH_SIZE`, indexer.py:55), **commit per batch**, `store_chunk` + `delete_indexed_conversations` on first chunk of a changed conv (`:270-276`) | full build 12 708 chunks **2.03 s** ⇒ ≈6.3k chunks/s of pure overhead; **200k chunks ≈ 32 s** `[derived]` |
| network | `ceil(N/64)` sequential `embed_documents` calls, no concurrency (RemoteBackend splits again by preset `max_batch` 64–512) | 200k/64 = **3 125 round trips**; 200 ms RTT ⇒ ~10 min, 500 ms ⇒ ~26 min `[derived]` |
| memory | `_order_by_conversation():327` materializes **every** chunk of every changed conversation before the first embed | O(B_changed) text, e.g. 200 MB for a 200k-chunk rebuild |
| tool summaries | one row per `tool_call` of all indexed conversations, `IN (?,…)` with one bind param per conversation (`chunker.py:383-393`), `ORDER BY` sort, `json.loads` per call, output capped at 20 paths/10 cmds | scales with tool calls; 30 000 bind params accepted by this SQLite build (tested) |

Re-embedding of unchanged conversations is correctly avoided (fingerprint in
`indexed_state`, `_validate_incremental_compat`). The cost that is *not* avoided is that
every build (and every `embed --status`) re-runs the O(E) fingerprint scan, and every
`store_chunk` invalidates the search cache (`embeddings.py:127`) so the first search
after any ingest pays A1 again.

## A8. Invariants, caps, and the re-gate contract

* `MAX_MMR_CANDIDATES = 1000` (`search.py:16`) — quote: *"1000 vectors * 1536 dims * 4
  bytes = ~6MB — safe for all systems."* Only the MMR vstack is capped; the cache itself
  is uncapped.
* Cache validity = path identity + `st_mtime` only, one `stat()` instead of a
  `COUNT(*)` (`embeddings.py:284-301`). `invalidate()` merely sets `_db_path = None`.
* `_embedding_cache` is a **process-global with no lock** (`embeddings.py:376`); serve
  runs sync route handlers in a thread pool, so N concurrent cold searches can each
  allocate the 5.2 GB load / 1.2 GB candidate copy.
* Determinism: `search_similar` iterates a `set` to build candidate indices
  (`embeddings.py:432-438`), so candidate order — and therefore tie order in
  `argpartition`/`argsort` — depends on `PYTHONHASHSEED`. `bench/stage1/fidelity_gate.py`
  pins `PYTHONHASHSEED=0` and re-execs for exactly this reason (`fidelity_gate.py:14-18,
  44-47`; "narrow-then-rank has a latent hash-seed-dependent tie order in the vector
  candidate set").
* Read-only connections + WAL everywhere on the search path; `commit=False` on storage
  helpers, indexer commits per 64-chunk batch; identity meta is committed before any
  chunk so an interrupted rebuild stays self-describing (`indexer.py:130-146`).
* **Bench re-gate policy** (`bench/README.md`): any change touching `hybrid_search`,
  fusion (RRF/narrow), rollup, or strategy/preset defaults must pass
  `bench/stage1/fidelity_gate.py` — it compares LIVE `hybrid_search` against the offline
  replica for ~40 queries, top-10 **conversation** ranking, position by position, for
  both `narrow` and `rrf` configs, and exits nonzero on any mismatch. A *material*
  ranking change needs a `bench/stage1/sweep.py` re-run, not just the gate. Both engines
  are reachable as engine knobs via `SIFTD_HYBRID_STRATEGY` (`api/search.py:1546-1565`).
* Shipped fusion constants `_RRF_W_KW=1.0, _RRF_K_KW=20, _RRF_K_VEC=20, _RRF_POOL=300,
  _RRF_LAMBDA=1.0` (`api/search.py:1083-1089`).
* `load_presets()` re-reads and re-parses `data/embed_presets.toml` **on every call**
  (no module cache, `embeddings/presets.py:118-121`); `_hybrid_strategy()` and
  `_preset_recall()` call it per search (0.22–2.2 ms each, 2–3× per search incl. capture).
* Doc drift: `domain/search_types.py:31` still says `fused_score` is "`Σ 1/(60 + rank)`"
  while the shipped `_RRF_K_KW/_RRF_K_VEC` are 20.

## A9. TOP 3 IN THIS DOMAIN

| rank | entrypoint | dominant complexity | why it hurts | confidence |
|---|---|---|---|---|
| 1 | `storage/embeddings.py:303 _EmbeddingCache.load` ← every semantic/hybrid search, once per process **and after every ingest** | O(N·D) decode ×3 copies; disk O(N·D) | **5.2 GB peak RSS, 3.0 GB resident, 6.3–7.2 s warm / 24 s cold at N=200k D=1536**; the `rows` list holds all blobs while `b"".join` + `.copy()` each add another full matrix. Scales linearly, unbounded, and is the whole cold-start latency of `siftd search` and of the first Find-pane request after any ingest. | high (measured) |
| 2 | `storage/embeddings.py:432-443` candidate copy, driven by `resolve_candidates(exclude_active=True)` and by the RRF engine's unscoped vector list | O(C′·D) copy + O(#indices) Python + O(Σ chunks·D) BLAS | **+439–528 ms and +1.2 GB per query** at N=200k whenever a positive conversation set is passed — which is the default on any machine with one live session, and always on the strong-embedder (RRF) default. Unfiltered scan is 26 ms. The `exclude_conversation_ids` mask (`:457-461`) already exists but is not wired to the engine. | high (measured) |
| 3 | `search.py:350-390 get_active_conversation_ids` ← `resolve_candidates` ← `hybrid_search` (cross-domain: peek filesystem) | O(F) scan, 5 s TTL | **0.55 s on the first search of every process and on every search spaced ≥5 s** — bigger than the entire vector stage (26 ms) and larger than any other single fixed cost on the path; invisibly re-arms every 5 s in serve. | high (measured) |

Runner-ups, in order: `mmr_rerank`'s O(M·K) Python dot loop being provably dead work at
the shipped λ=1.0 (57 ms/query on RRF, `search.py:200-206`); the 3-statements-×-convs
enrichment with four duplicate `_Folds` per search (37 statements for 10 results,
169 for thread view); the 300-statement write-open that record_search triggers on every
captured search (6–14 ms + write lock); and the indexer's 3 125 sequential embed round
trips with no concurrency on a 200k rebuild.

## A10. Reproduction scripts

`/tmp/dom_a_build_cache_db.py` (synthetic N=200k/D=1536 index, 4.8 s),
`/tmp/dom_a_cache_load.py` (staged attribution + real `load()`),
`/tmp/dom_a_query_cost.py` (matmul/argpartition/MMR/candidate copy),
`/tmp/dom_a_stmts2.py` (app-level statement census per view),
`/tmp/dom_a_capture.py` (capture-on/off statements),
`/tmp/dom_a_enum.py` (`enumerate_tagged` N+1), `/tmp/dom_a_index.py` (build throughput),
`/tmp/dom_a_chunker.py` (chunk_text linearity), `/tmp/dom_a_fts.py` (FTS recall/scan),
`/tmp/dom_a_cold2.py` (cold-process wall clock).
