# siftd.doctor

The doctor runs a set of independent health checks over the database, config,
and adapter sources and reports `Finding`s (`siftd doctor`, or the
`siftd.api.doctor` wrapper). Each check is one module under `checks/`, exposing a
class that satisfies the `Check` protocol defined in [contract.py](contract.py). A
check declares its identity and lane as class attributes — `name`,
`description`, `cost` (`"fast" | "slow" | "deep"`), plus `has_fix`,
`requires_db`, and `requires_embed_db` — and implements
`run(ctx: CheckContext) -> list[Finding]`. The human-readable description in the
generated table below is the class attribute, and the class docstring is the
long-form explanation; keep both truthful when you edit a check.

Checks are registered by instance in the `BUILTIN_CHECKS` list in
`checks/__init__.py`. That list is the single source of truth — `runner.py`
enumerates it, and the table below is generated from it (never from a docstring
heuristic). `CheckContext` carries the read-only DB connections and a shared,
lazily-populated adapter discovery pass (`get_adapters` / `discover_sources`) so
the slow-lane checks that reconcile discovered files against the DB
(`ingest-pending`, `adapter-stale`) walk each adapter's log directories once per
run rather than once per check.

Checks run concurrently, so **`get_db_conn()` / `get_embed_conn()` return one
connection per calling thread, not one per run** — a check must not hand its
connection to another thread or cache it past its own `run()`. One shared
`sqlite3.Connection` is not safe across threads even at `threadsafety == 3`
(the prepared-statement cache is shared state), and this package contains a
check that opens its own *write* connection to the same file: `fts-integrity`.
That combination produced wrong query results rather than errors — `fts-stale`
under-reported drift in roughly one run in seven. A check that needs write
access opens its own connection and must assume it is racing the read
connections of every other check.

Those read connections see a **live** database, not a frozen snapshot. They are
opened with change detection on (`storage.sqlite.connect_read_only`, shared
with every other read-only open in siftd), falling back to
`immutable=1` only when the medium genuinely cannot be written — so a check
reads whatever is committed at the moment each of its statements runs, and two
statements in one `run()` can disagree if a writer lands between them. Where
that matters, read what you need in a single statement rather than assuming
consistency across several. The previous `immutable=1` open bought consistency
at a price doctor could not pay: it ignores the `-wal` file, so every check
silently answered from the last checkpoint whenever a live `serve` or `ingest`
held un-checkpointed commits.

Severity is a promise about actionability, because `--strict` is documented
for CI: a `warning` must be something a fix can actually move, and anything
kept deliberately (a queued tag whose target does not exist yet, a row only a
destructive opt-in would clear) is `info`. A check that warns about a
condition its own fix leaves untouched leaves `siftd doctor --strict` red
forever with no non-destructive way out — so where a check and its fix
classify the same rows, they should share the classifier rather than agree by
inspection (`checks/pending_tags.py` and
`storage.sessions.count_orphaned_pending_tags` are the worked example).

The same rule applies to the *remedy*, and harder: `fix_command` is the key
`cli/data.py`'s `_FIX_REGISTRY` looks up when `siftd doctor fix` runs, so a
check that invents its own command can make `fix` do expensive work the
condition never required. Where another surface reports the same condition, the
remedy comes from one function both read — `checks/embeddings_compat.py` is the
worked example: it renders `storage.embeddings.index_remedy`, which is also what
`siftd search` and `siftd embed --status` report, and which sends a v2 index to
the in-place `siftd embed` rather than a multi-hour re-embed. A remedy that is a
config decision carries no `fix_command` at all: `doctor fix` must not choose
between a one-line config change and hours of recomputation on the user's behalf.

`cost` is a lane, not a label: `runner.py` runs only `fast` checks under
`--fast`, includes `deep` checks (the expensive DB-integrity walks) only when
explicitly asked, and runs `fast` + `slow` by default. `view.py` renders
progress and `fixes.py` holds the advisory fix commands (findings carry a
`fix_command` but doctor never executes it).

To add a check: create `checks/<name>.py` with a class carrying the attributes
above and a `run()`, append an instance to `BUILTIN_CHECKS`, then run
`./dev docs` to refresh the table. Choose the smallest honest `cost` — a check
that only reads a cached count is `fast`; one that walks the filesystem is
`slow`; one that scans full tables for integrity is `deep`.

<!-- gen:begin checks -->
<sub>generated from the doctor check registry — run <code>./dev docs</code></sub>

| Check | Module | Cost | Description |
|-------|--------|------|-------------|
| `adapter-stale` | [checks/adapter_stale.py](checks/adapter_stale.py) | slow | Adapters with on-disk files newer than the last ingest |
| `config-valid` | [checks/config_valid.py](checks/config_valid.py) | fast | Configuration file syntax and values |
| `cost-coverage` | [checks/cost_coverage.py](checks/cost_coverage.py) | fast | Conversations with tokens but missing cost data |
| `db-blob-orphans` | [checks/db_blob_orphans.py](checks/db_blob_orphans.py) | deep | content_blobs with ref_count=0 not garbage-collected by triggers |
| `db-blob-refcount-drift` | [checks/db_blob_refcount_drift.py](checks/db_blob_refcount_drift.py) | deep | content_blobs ref_count out of sync with event_tool_call references |
| `db-fk-integrity` | [checks/db_fk_integrity.py](checks/db_fk_integrity.py) | deep | Foreign key constraint violations in the main database |
| `db-trigger-presence` | [checks/db_trigger_presence.py](checks/db_trigger_presence.py) | deep | Blob ref-count triggers present in sqlite_master |
| `derivative-tags` | [checks/derivative_tags.py](checks/derivative_tags.py) | fast | Missing exchange-level derivative tags or convertible legacy tags |
| `derived-rollups` | [checks/derived_rollups.py](checks/derived_rollups.py) | slow | Usage rollups out of sync with the event tables |
| `drop-ins-valid` | [checks/drop_ins_valid.py](checks/drop_ins_valid.py) | fast | Drop-in adapters, formatters, and queries load without errors |
| `embed-config` | [checks/embed_config.py](checks/embed_config.py) | fast | Embedding backend usability and pending egress disclosure |
| `embeddings-available` | [checks/embeddings_available.py](checks/embeddings_available.py) | fast | Embedding support installation status |
| `embeddings-compat` | [checks/embeddings_compat.py](checks/embeddings_compat.py) | fast | Embedding index matches current backend configuration |
| `embeddings-stale` | [checks/embeddings_stale.py](checks/embeddings_stale.py) | fast | Conversations not indexed in embeddings database |
| `freelist` | [checks/freelist.py](checks/freelist.py) | fast | SQLite freelist pages (reclaimable with VACUUM) |
| `fts-integrity` | [checks/fts_integrity.py](checks/fts_integrity.py) | fast | FTS5 search index integrity |
| `fts-stale` | [checks/fts_stale.py](checks/fts_stale.py) | fast | FTS5 search index out of sync with content tables |
| `fts-tripwire` | [checks/fts_tripwire.py](checks/fts_tripwire.py) | fast | FTS dirty flag and its event_content triggers are intact |
| `ingest-errors` | [checks/ingest_errors.py](checks/ingest_errors.py) | fast | Files that failed ingestion (recorded with error) |
| `ingest-pending` | [checks/ingest_pending.py](checks/ingest_pending.py) | slow | Files discovered by adapters but not yet ingested |
| `orphaned-chunks` | [checks/orphaned_chunks.py](checks/orphaned_chunks.py) | fast | Embedding chunks referencing deleted conversations |
| `pending-tags` | [checks/pending_tags.py](checks/pending_tags.py) | fast | Queued session tags waiting to be applied |
| `pricing-provenance` | [checks/pricing_provenance.py](checks/pricing_provenance.py) | fast | Priced models lacking version-controlled reference provenance |
| `schema-current` | [checks/schema_current.py](checks/schema_current.py) | fast | Database schema migrations are up to date |
| `tool-aliases` | [checks/tool_aliases.py](checks/tool_aliases.py) | fast | Stored tool aliases that don't follow an adapter's declared canonical name |
| `workspace-identity` | [checks/workspace_identity.py](checks/workspace_identity.py) | fast | Workspace identity via git remote (dedup detection) |
<!-- gen:end -->
