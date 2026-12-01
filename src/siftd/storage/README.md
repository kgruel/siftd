# siftd.storage

This is the only layer that talks to SQLite directly. Everything above it — `api/`, `cli/`, `serve/` — reaches data through the API layer and must not import `storage`; that boundary is what keeps the schema swappable. The modules here own connection management and migrations ([sqlite.py](sqlite.py)), the polymorphic events and attributes tables, FTS5 full-text search, the content-addressable blob store, and the derived rollup/stats tables.

Three invariants govern any change in this folder. First, write functions take `commit=False` by default: the caller controls the transaction, so batch operations stay atomic — don't sprinkle `conn.commit()` inside store helpers. Second, primary keys are ULIDs everywhere except `content_blobs`, which is keyed by the SHA256 hash of its content (that is what makes deduplication content-addressable). Third, schema changes follow a fixed process: bump `SCHEMA_VERSION` in [sqlite.py](sqlite.py) (currently 16), update [schema.sql](schema.sql), and register a function in the `MIGRATIONS` dict where version *N* migrates a database from *N-1* to *N*; migrations run automatically and idempotently on open. Note that derived-tier tables ([usage_rollup.py](usage_rollup.py), [conversation_stats.py](conversation_stats.py)) are rebuildable projections of the event facts, not sources of truth — treat them accordingly.

The statistics sweep reads the derived rollup tables only when the `rollups`
flag in `derived_state` is clean, and falls back to raw tables otherwise.
Write-open creates any missing rollup tables or columns and flags `rollups`
dirty so readers never see zero-defaulted rows before maintenance populates
them. The schema version stays at 16 so 0.14.0 sync clients can push and pull
slices against a current server; running an older 0.14.0 binary directly
against a locally upgraded database is unsupported (if that happens, run
`siftd doctor` / `siftd ingest --rebuild-rollups`). `doctor` compares the
projections against raw row counts independently of the dirty flag.

A fourth invariant governs reads: every read-only connection in siftd — here, in `embeddings.py`, and in `doctor/` — is opened by `connect_read_only()` in [sqlite.py](sqlite.py), which **derives** immutability from the medium instead of asserting it. Do not hand-roll a `mode=ro` URI. `immutable=1` tells SQLite the file cannot change and to skip all locking and change detection, which is a promise this codebase cannot make about its own database: a reader that asserted it silently answered from the last checkpoint whenever a writer held un-checkpointed commits, and reported corruption in healthy databases when a writer checkpointed mid-scan. The helper tries a plain `mode=ro` open, falls back to `immutable=1` only when the `-shm` sidecar cannot be created — a medium no writer can reach — and refuses even that when a `-wal` or hot `-journal` alongside the file holds state the fallback would silently drop, since `immutable=1` reads only the main file. That last check is deliberately conservative for the WAL and will occasionally refuse a database that would have read fine: whether a WAL's frames are already backfilled is recorded in the `-shm`, which is by definition the file that could not be created, so the bytes alone cannot distinguish a current database from one missing every commit. SQLite resolves the same ambiguity the same way. `tests/architecture/test_readonly_opens.py` enforces the routing rule directly: it enumerates every literal `mode=ro` or `immutable=1` URI under `src/siftd/` and fails on any that is not `connect_read_only` itself or the adapters-SDK carve-out, which stays hand-rolled so the adapter boundary holds. Backups route through the helper too — a backup is precisely the read that must not copy a stale snapshot.

A fifth governs the FTS index: `content_fts` is written only through [fts.py](fts.py), and "is this block indexable" is decided once, by `_INDEXABLE`, for every writer and for the drift check. Ingest's `index_conversations` is insert-only, so a caller that may re-index an existing conversation uses `rebuild_fts_index(conversation_ids=...)`. Every writer of `event_content` must name the function that indexes its rows; `tests/architecture/test_content_index_pairing.py` holds that population by equality. Partial writers use explicit content rowids only while the alignment claim is valid; otherwise FTS5 allocates free rowids until maintenance can establish alignment. Deletion verifies ownership and expected coverage at the scoped rowids before pruning, and scans only for unproven alignment or a mismatch. A nested mismatch bumps the FTS generation so an enclosing transaction cannot clear it as part of its own writes.

A sixth governs turns: a turn is an optional prompt plus the responses (and their tool calls) that follow it, and the fold from events to turns, the turn ordinal, and the exchange number live only in [turns.py](turns.py). Membership is the stored parent link (never position or timestamp), order is recorded order, and responses with no parent prompt form the preamble turn, always first. Readers that group events into turns, count them, or map an event to a turn number call it; `tests/architecture/test_turn_fold.py` holds the SQL sites that still ask "which events are prompts" by equality.

A seventh governs cost: siftd's cost is the model maker's list price for the tokens, and which price a response gets is decided once, by `price_provider_id_sql` in [sql_helpers.py](sql_helpers.py) — the price filed for the provider that served it (its `provider_id`, else the harness source), else the one filed for the model's maker (`models.creator`), else none. A price row prices a response only when both base rates are set (`price_is_complete_sql`; cost multiplies both, so a row missing one yields NULL), so an incomplete serving row does not shadow the maker's and an incomplete row nothing falls back to is reported unpriced. Ingest re-projects the pricing reference before it rebuilds the rollup, so a model a run creates is priced by that run. None means cost is NULL and rendered as an em dash, never $0; a local model has no maker and stays unpriced. The rollup rebuild joins through it ([usage_rollup.py](usage_rollup.py)), `get_models_without_pricing` joins through the same fragment so "unpriced" cannot disagree with `cost IS NULL`, and `builtin_queries/cost.sql` reads the rollup instead of copying the rule. A new reader of "what does this response cost" reads `usage_by_conv_model.cost` or goes through the helper; it does not write a second join on `pricing`. A copy of the data (the slice in `api/slice.py`) carries every input of the rule: the serving, harness-source and maker providers and their price rows.

An eighth governs the embeddings index, which is derived data in its own file ([embeddings.py](embeddings.py), [vector_sidecar.py](vector_sidecar.py)). Three rules. A chunk's derived rows move together: `store_chunk` writes its `chunk_events` bridge rows, and `delete_indexed_conversations` is the *only* deletion closure — it drops chunks, bridge rows, the `indexed_state` marker and the sidecar manifest's trust in one sweep, so `prune_orphaned_chunks` and the indexer cannot disagree about what "removed" means. The vector sidecar is lossless float32 of the same normalized matrix the SQLite decode would produce, and it is *never* a source of truth: every chunk mutation marks it stale, and any mismatch — stale, absent, truncated, wrong shape, a foreign database's files, read-only media — falls back to streaming the database. A sidecar can only make a load faster, never different. It is **append-only with tombstones**: a row belongs to a chunk's `rowid`, not to the corpus position, so a replaced conversation's rows stay behind as dead rows that the `.rows` position index (one record per row: `rowid` + chunk id) maps around, and only a reused `rowid` is rewritten in place. The loader's identity scan is the authority for "does every live chunk have a row": a live chunk with no row, or a row whose recorded chunk id disagrees, rejects the file rather than serving a matrix offset from its identities. The remaining cost of both a load and a refresh is that scan — `Θ(chunks)` read of `rowid, id` from SQLite (0.73 s at 460k warm, 11 s cold) — which is the number to attack next. Finally, the in-memory matrix is process-global and shared by `serve`'s thread pool: readers take a `_CacheSnapshot` under a lock and never touch the mutable cache fields, so an `invalidate()` from a concurrent write releases memory for the next load without freeing the matrix a running search is scanning. Every read of a vector goes through that matrix: the atlas and related conversations average it (`conversation_vectors`) rather than decoding the blobs a second way, and `tests/architecture/test_vector_decoding.py` holds the decoders to the loader and the sidecar's writer. [atlas_vectors.py](atlas_vectors.py) keeps only the atlas's cheap probes (identity, readability, a content fingerprint, chunk heads); they ask nothing of the schema version, so an index `siftd embed` has not yet upgraded still draws a sheet.

Vocabulary IDs belong to the caller's transaction. Named lookups use the
database's unique indexes. A single conversation write can reuse a resolved
tool alias while it holds the write lock. Across source files, only filesystem
workspace identity (remote and normalized path) is cached. A rolled-back
workspace or model is resolved again on the next write.

See [Storage](../../../docs/concepts/storage.md) for where data lives, deduplication, and backup/restore, and [Data Model](../../../docs/concepts/data-model.md) for the conversation hierarchy these tables persist.

<!-- gen:begin modules -->
<sub>generated from module docstrings — run <code>./dev docs</code></sub>

| Module | Summary |
|--------|---------|
| [_pi_identity_preflight.py](_pi_identity_preflight.py) | Private fixture-only Pi diagnostic snapshot; no writes or schema repair. |
| [atlas_vectors.py](atlas_vectors.py) | What the atlas and related conversations ask of the embeddings index besides its vectors. |
| [attributes.py](attributes.py) | Read/write operations for the polymorphic attributes table (schema v4). |
| [blobs.py](blobs.py) | Content-addressable blob storage for deduplication. |
| [conversation_stats.py](conversation_stats.py) | Materialized conversation stats table. |
| [derived_state.py](derived_state.py) | Dirty flags for the derived tier: which derived products an unindexed write has dated. |
| [economy.py](economy.py) | Usage priced by token class: per-class dollars, the cache dividend, and the scoped totals the economy reads. |
| [embeddings.py](embeddings.py) | Embeddings storage for semantic search. |
| [events.py](events.py) | Writer and reader functions for the polymorphic events schema (schema v4). |
| [file_touches.py](file_touches.py) | File touches: the one reading of which file a tool call read, edited or wrote, over every harness's spelling. |
| [filters.py](filters.py) | Dynamic WHERE clause builder for conversation filters. |
| [fts.py](fts.py) | FTS5 full-text search operations for siftd storage. |
| [links.py](links.py) | Conversation lineage edges: write parents, resolve parents and children at read time (schema v13). |
| [migrate_workspaces.py](migrate_workspaces.py) | Migration script for workspace git remote identity. |
| [push_receipts.py](push_receipts.py) | Sender-local record of the conversation revisions confirmed by each destination. |
| [queries.py](queries.py) | Centralized SQL read queries for siftd storage. |
| [replacement.py](replacement.py) | What a conversation replacement has to carry across delete-then-insert. |
| [search_log.py](search_log.py) | Search-log storage: capture executed searches and later 'opened' signals. |
| [sessions.py](sessions.py) | Live session tracking and pending tag storage. |
| [sql_helpers.py](sql_helpers.py) | SQL helper utilities for query building and result processing. |
| [sqlite.py](sqlite.py) | SQLite storage adapter for siftd. |
| [survey.py](survey.py) | Main-database reads the atlas survey needs: who may see what, where each conversation ran, its kin, the tool vocabulary. |
| [tags.py](tags.py) | Tag CRUD operations for siftd storage. |
| [tool_usage.py](tool_usage.py) | Per-conversation tool usage, maintained with the usage rollups. |
| [turn_metrics.py](turn_metrics.py) | Per-response and per-call facts a conversation's turn metrics are summed from: tokens, cost, model, times. |
| [turns.py](turns.py) | The one fold from stored events to turns, and the one turn ordinal. |
| [usage_rollup.py](usage_rollup.py) | Usage rollup — the keystone derived-tier fact table. |
| [vector_sidecar.py](vector_sidecar.py) | Lossless float32 sidecar for the embedding matrix (schema-independent). |
<!-- gen:end -->
