# Architecture governance

Audit base `03d1daa0` (0.13.1 plus the unreleased alias repair and dev deploy).
Use the [tracked project map](../../.loops/data/project-map.jsonl) for capabilities,
components and their dependencies, interfaces, data owners and flow stages. Its
[schema](../../.loops/project-map.vertex) defines how to fold the JSONL by key.
This log records findings against that map. Release scope belongs in the project
roadmap. Historical entries here are observations at the audit base.

## Ownership and constraints verified in the audit

| Area | Authoritative source and consumer | Important distinction |
|---|---|---|
| Ingestion and domain | Adapter validation and assembly construct domain conversations from external log sources. Orchestration persists them through storage. | Live peek reads the sources directly. Third-party v1 adapters still have a published removal version in api/compat.py. |
| Storage | SQLite schema, migrations, events, content-addressed blobs and tag assignments live under storage. The caller owns commit. | FTS, usage rollups, stats caches and embedding indexes are derived. Historical schema fixtures cover upgrades. |
| Search | search.py and embeddings provide retrieval. API search constructs the SearchView for consumers. | Local and remote embedding backends implement different transport requirements. Lexical search also works offline. |
| API and transport | api/op_spec.py and dispatch.py describe and execute operations. serve/delegation.py encodes the remote call and api/deserialize.py rebuilds the result. | CLI output and REST share row projections. Transport reconstruction needs extra fields. |
| Presentation | output format registry, painted terminal renderers, HTML fragments and serve assets implement the views. serialization owns reusable JSON shapes. | Serve HTML imports output. The separate REST serializer can run without importing a renderer. |
| Configuration | config.py validates TOML and paths.py resolves XDG locations. config_sync.py edits sync settings. data/ holds packaged reference values. | Credential acquisition and token storage on the client have a different lifecycle from server-side authentication and owner scoping. |
| Operations | errors.py maps failures to process and HTTP outcomes. safecall.py handles exceptions. doctor runs checks against thread-local connections and shared discovery. | Progress events, log records, stderr notices and JSON results have distinct consumers. Sync retry and DB transaction boundaries belong to their operations. |
| Delivery | pyproject.toml and uv.lock define Python dependencies and optional extras. scripts/ drives lint, architecture tests, base/serve/embed/slow lanes and generated docs. | CI tests multiple Python versions. Browser smoke is a separate manual UI check. |

## Audit pool

| Finding | Disposition and verification target |
|---|---|
| Stats cache encoder duplicates the full CLI/REST encoder | Migrate the writer and compare persisted payload and restored stats. |
| Peek follow calls the backend through an import exception | Route through the API. Remove the whole exception. Preserve ambiguous-session diagnostics and NDJSON. |
| Doctor registry and 23 checks eagerly import each other | Separate check contract and context from ordered registry. Keep old import paths and test import direction. |
| Search chunk, conversation, and tier projections copied between formatters | Share projection in serialization and exercise local and wire entry points. Preserve wire-only reconstruction data. |
| Layer manifest ignores relative and root imports | Resolve package imports and check actual eager cycles. Publish a reproducible module graph. |
| Read-only URI guard has a private copy of the source walker | Compare nested-scope and combined-marker counts before consolidating. |
| Config sync forwarding API | Preserve named functions while their callers and compatibility commitments remain. |
| Similar adapter integer coercions and table-existence predicates | Same syntax can encode different source-field and table contracts. Inspect underlying owners before changing them. |
| Delegated file reference lengths and tag reconstruction | Investigate separately with transport fixtures before changing observable output. |
| Runtime package split | Historical proposal in package-split-plan-2026-06-22.md. Packaging and install boundaries require a product decision. |

## Verification history

The baseline scan covered all 203 Python modules under src/siftd. It compared
nontrivial function bodies with Python ASTs and reviewed the layer manifest,
package guides, schema and adapter compatibility contracts, test lanes,
dependency declarations, existing project-map records and recent changes.
Static scans do not resolve arbitrary runtime plugin loading or prove semantic
equivalence. Audit decisions and verification results are appended per batch.

### 1. Statistics payload

The base harness passed on Python 3.14. The targeted Python 3.12 baseline
passed 535 tests with 15 skips. CI generates reference docs on 3.12, so the
subsequent batches use that interpreter. The migrated cache tests passed (12).
The compatibility assertion for the explicitly supported decoder alias stays.

### 2. Peek

All peek modes now enter through the API. The file-wide exception that allowed
any peek import by this command is gone. CLI, streaming handoff, follow and
import-boundary tests passed (85).

### 3. Doctor registration and dependency graph

The scan found 23 import-order suppressions in one registry. All 23 built-ins
now consume the contract. Doctor, embeddings-availability and caveat cases
passed (288). The layer and cycle checks passed. Run the following from the
worktree to emit the complete graph of explicit runtime imports, including
function-local edges. Add `--eager` to examine the acyclic import-time subset.

```sh
PYTHONPATH=tests .venv/bin/python -m architecture.import_graph > /tmp/siftd.dot
```

The remaining function-local cycles involve config sync compatibility, storage
pending-tag recovery, terminal warnings, HTML tag controls and embedding backend
selection. Each needs a caller-level decision. Type-only and dynamically loaded
plugins are outside the static graph.

The full architecture gate caught a forbidden API-to-serialization dependency
that the older manifest allowed. The stats batch was corrected to place the
encoder with the shared values in domain/stats.py. Existing API imports and
old pickle globals resolve. New pickles and reflection use the domain module
name. The supported cache and wire formats are JSON. The layer manifest now
agrees with the stricter rule, including the existing type-only check.

Verification after the stats correction and doctor migration passed all four
steps of `./dev check` on Python 3.12, including the generated documentation.

### 4. Search JSON

The two public formatters now share their row projection and tier counts.
Independent comparison matched the JSON values of 64 old/new payloads after
excluding generated timestamps. REST object member order changed for display
labels and tags. The targeted suite passed all 208 tests with serve and embed
extras installed, including the real HTTP search-mode tests.

### 5. Sync cursor configuration

Three copies of the TOML cursor write collapsed into one operation. Configuration
tests passed before (168) and after (172), including distinct signatures on the
same remote and error-path coverage for the sent cursor.

### 6. Vocabulary and workspace state

Five new transaction regressions failed before migration. Interleaved databases,
rollback and synchronized two-writer creation now pass. The targeted storage,
ingestion, merge, receive, inbox, readonly and architecture suites passed 434
tests (15 skipped). Independent review identified model and tag insertion races
and the workspace cache rollback path. The migration covers all three.

A synthetic write of 500 conversations with 40 identical shell calls each
had median times of 0.523/0.525 seconds before and 0.546/0.560 after in two
alternating three-run samples. The initial unscoped lookup implementation took
0.604 seconds in its first sample. These measurements motivate keeping the
conversation-local tool cache and quantify the remaining 4–7% cost in this
microbenchmark. Actual end-to-end ingest includes parsing and I/O.

### 7. Stats refresh

All four producers now use the API refresh protocol. Ingest, serve dashboard,
cache and HTTP mutation tests passed (141). A new focused test pins pre-sweep
stamp capture, tenant identity, and returning computed stats on cache-write
failure. The file-mtime freshness policy has a separate open decision below.

**Pending confirmation — cache freshness with a live WAL.** A real uncheckpointed
commit left the main database mtime unchanged. The existing strict read returned
zero harnesses where a live query returned one. Refusing cache hits whenever a
nonempty WAL exists would preserve freshness but could make every dashboard
request pay a full statistics sweep (documented at roughly 10s cold). A persisted
revision needs all mutation paths, including external SQLite writers, considered.
Decide the required freshness and latency under a long-lived writer before
changing that contract. Relaxed CLI reads intentionally allow stale results.

### 8. Architecture test mechanics

The read-only URI guard now uses the shared source traversal. Old and new
counts matched on every production file and on synthetic nested f-strings and
docstrings. A regression covers both URI markers together inside an async
nested function. All three URI tests passed.

### 9. HTML tag controls

The trace and HTML formatter no longer depend on each other. The targeted HTML,
CSP, narrative and rendering tests passed (244). Local Chromium passed all
56 browser smoke checks, including both CSP observers.

### 10. Database diagnostics

Removed the last SQL execution sites in CLI and the two historical function
exceptions. The architecture gate now checks CLI and serve for SQL literals,
including VACUUM. Database, receive and planner tests passed before (78).
The expanded suite passed 114 tests. Independent review checked all shipped
schema fixtures against raw counts and unchanged file bytes. A regression
covers a partial historical database with only one of the preview tables.

### 11. SQLite schema inspection

Main and attached-database table-presence checks now use one parameterized
query. Named compatibility functions still expose each feature's predicate.
DDL, trigger and index readers inspect different information. The architecture
test checks recognized table-presence SQL at its owner. Migration, merge,
statistics, doctor, caveats and rollup tests passed (443), as did 48 focused
architecture and SQL-helper tests. Independent review checked historical
fixtures and merge errors. Tests also cover a view shadowing an attached table
and a quoted schema name.

### 12. Session tag targets

The CLI options, target parser and storage validator now derive their marker
names from the pending-tag resolver. All 507 targeted tests passed. Tag help
was byte-identical before and after, including the tool_call spelling.

### 13. Tag rename and deletion

Tag mutations own changes to both stored assignments and queued names. The
sessions module continues to expose the two pending-name operations and
depends on tags in one direction. Session, storage, target, CLI, doctor and
import tests passed (396).

### 14. Configuration file ownership

One TOML reader handles missing and malformed documents. Interactive reads
retain their stderr warning and tolerant writes retain their quiet fallback.
The strict remote-auth edit still propagates missing or malformed input.
All ten old config names now export the canonical sync functions with identical
signatures. Their introspection points to config_sync. Independent review
checked signatures and documentation consumers. All 486 focused tests passed,
including config file permissions and sync operations.

### 15. Terminal capability policy

Moved the four stream and terminal capability functions to output/terminal.py.
Callers import them there and their existing public names remain available.
Doctor and live progress now share the same TTY and glyph check. The targeted
suite passed 577 tests with 15 skips. Independent review verified the four
function bodies and import identities, and 26 existing help snapshots.

### 16. Embedding selection contracts and cycle gate

Remote construction now lives with the provider client. Cheap availability
checks and actual backend selection consume the same validated settings and
errors. The pre-change baseline passed 102 tests. The expanded selection and
architecture suite passed 293 with 15 skips. Independent fresh-process probes
matched eight configurations, with networking forbidden and no ONNX load.
Existing exception imports and old pickles resolve. New pickles and class
reflection use embeddings.contract. Persisted embedding data uses SQLite.

Every explicit runtime module dependency, including function-local imports,
now participates in a topological sort in CI. There are no cycle exceptions.

### 17. Hermetic post-ingest cache test

The no-op ingest integration test previously searched the user's installed
harness logs and accepted any conversation count above zero. It now scans an
explicit empty fixture with one real adapter, runs the full CLI and reads back
exactly the seeded conversation. The base lane covers this contract on every
run. All 14 cache tests passed. Independent review checked the selected adapter,
path override and actual file read, and ran the base marker selection.

### 18. Adapter numeric fields

Three identical integer checks now use the SDK's JSON integer reader.
OpenCode previously used its timestamp-named helper for token counts too.
Its SQLite bounds, epoch conversion, Pi accounting and VSCode missing-field
behavior remain with their respective decoders. The three-adapter baseline
passed 124 tests. The expanded suite passed 702 with 15 skips. Independent
comparison matched 64 old/new results across booleans, floats, negative
values and signed integer boundaries.
