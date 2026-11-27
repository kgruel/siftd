# Architecture decisions

## 1. Persist the statistics projection used by JSON consumers

The cache writer and serialization.stats.serialize_stats built the same nested
object field for field. The writer now adds only its freshness envelope. The value types and encoder live in domain/stats.py so the cache writer and
public JSON formatter can import them independently. Existing API and serializer
import paths retain the same objects. A new cache schema or generic dataclass
converter would add a second contract to cover. The cache test reads the file
and compares its payload with the public projection.

## 2. Route live follow through the existing peek API

The CLI used the API for detail mode but reached through to the backend for the
same read in follow mode. The API now exports the backend's event, encoder and
follow function directly. It already exports the error type. Keeping their
identity preserves exception handling and event callbacks. A second streaming
interface would give callers another event representation to translate.

## 3. Invert the doctor registry dependency

Every built-in check previously imported its runtime context and result types
from the registry that imported the check. Moving those types and their
connection lifecycle to doctor/contract.py removes the only cycle of explicit
eager module imports. Lazy-loading the registry instead would preserve the
dependency and make import order harder to exercise. The existing module paths
still export identical class objects, and the registry still defines order and
membership. The import manifest now resolves relative and package-root imports.
A topological sort checks eager modules and permitted layer directions.

## 4. Share search rows while keeping each envelope with its consumer

Both JSON surfaces format scores, identifiers, file metadata, conversations and
thread tiers alike. The REST response additionally carries reconstruction data,
while CLI JSON adds the query, execution time and caveats. A single row
projection with a delegation option keeps field selection in one place.
Making CLI JSON reuse the entire HTTP response would change its public shape.

## 5. Persist a sync cursor together with its filter signature

Push, pull and sent cursors have independent values. All three use the same
read, edit and write protocol for a named remote. The public functions retain
their names and signatures, and a private writer takes the field name and
updates both fields in the existing TOML document. Replacing all callers with
a string-key API would make transposed directions easier to introduce.

## 6. Resolve vocabulary IDs within the caller's transaction

A process-global name map could return a ULID inserted on another database or
discarded by rollback. Keying it by file path still mixes transactions on that
file. Six process-wide maps were removed. Name constraints and indexes already
exist in SQLite. Simultaneous creators can return the winning row. One tool
alias lookup returns both ID and canonical name. Repeated tool calls share that
answer during a single conversation write, while the caller has the write lock.
The per-run workspace cache retains only filesystem identity. The blob batch
timestamp keeps its separate lifecycle, including its earlier reset entry point.

## 7. Own the statistics sweep and its pre-read stamp in the API

Ingest, HTTP tag edits, HTTP receive and the dashboard each implemented
capture/sweep/write. The API now owns the sequence. A dashboard refresh returns
the requested owner's result if writing the file fails. A successful database
mutation uses a best-effort warmup and retains its success result even if the
statistics query fails. Moving all failure handling into one broad catch would
hide a dashboard query failure.

## 8. Use the shared scoped AST traversal for read-only URI enforcement

The URI guard had copied the walker's nested-function attribution and
outermost-match rule. The guard now supplies the matching URI as the label
and counts each marker in that URI independently. This keeps the specific
rule local and avoids changing the callback contract of the other guards.

## 9. Give HTML tag controls one renderer independent of the surrounding view

Rendering a trace block imported the top-level HTML formatter, which in turn
imported the narrative emitter. The shared fragment now owns its escaping,
swap target IDs, form fields and entity kinds in output/html_tags.py. Detail
and trace callers choose interactivity explicitly. The existing public
html_fmt.render_tag_section entry still defaults to interactive rendering.
The CSP source check now scans the full output package as well as serve.

## 10. Put physical database diagnostics and maintenance with SQLite

The CLI consumed four connections to count physical rows for restore and
receive previews. One operation now opens a diagnostic connection, preserves
the on-disk schema version and counts the known tables present. Tenant-aware
business statistics count different things, including logical model names.
File metadata and vacuum likewise have database operations. The API exports
them directly. The command handlers retain presentation and confirmation.

## 11. Ask for table presence in a named SQLite schema

Migrations, merge preflight, statistics and health checks all need a boolean
answer from SQLite's catalog. Storage owns the catalog query and binds the
table name. Merge explicitly selects the attached source schema. A cached
catalog would outlive DDL on the connection. Named public feature predicates
continue to express their caller's intent through the same underlying query.

## 12. Derive session tag markers from their resolution rules

The stored marker names determine which event to find at ingest. The target
kind for an exchange is distinct from its anchor prompt. Deriving the API's
ordered marker-to-kind view and argparse flags from this table preserves that
distinction in every path. The private Pi v1 exposure report has fixed output
buckets that intentionally collapse unrecognized persisted strings to "other".

## 13. Keep queued tag renames with their transaction

Renaming or deleting a tag updates queued names on the same connection.
Grouping the two existing queued-name operations with the tag CRUD operation
removes a circular dependency without splitting the transaction or changing
deduplication. Queue recovery still owns deciding which event gets a tag.

## 14. Separate configuration file I/O from sync settings

Both settings APIs need the same tolerant read and atomic comment-preserving
write. The shared document functions accept a path and each consumer retains
its path selection. Strict editing and syntax diagnostics continue to parse
directly where the error itself is part of the contract. Config can therefore
re-export the ten sync accessors without wrappers or a reverse dependency.

## 15. Give renderers a terminal capability module

Status messages and file content rendering previously depended on each other
through output/common.py. Terminal width, glyph encoding, stream interactivity
and color policy describe the terminal itself. Keeping those checks together
lets status renderers depend directly on them. File-content output can still
emit a status notice. The compatibility exports use the same function objects.

## 16. Decouple backend contracts from availability and client construction

The availability probe needs normalized settings and remote client validation.
Building a backend also needs these capabilities, plus the cache and local
inference loader. The protocol, settings and shared exceptions now have a
common module with no provider imports. Remote construction sits with the
client, and the resolver retains its cache. This avoids loading a local model
or contacting a provider to answer an availability query. Existing public
protocol and exception imports are direct exports of the same objects. Removing
the last reverse edge lets CI check the entire explicit import graph.

## 17. Bound the no-op ingest test's source corpus

The test verifies that an ordinary ingest with zero new records writes statistics.
Its source corpus can therefore be an empty temporary directory. Using the normal
CLI path and its built-in Codex adapter keeps discovery and ingestion real, makes
the expected count exact and removes the reason for a separate slow lane here.

## 18. Share the JSON integer check at the adapter boundary

Each affected decoder accepts actual integer fields and rejects JSON booleans.
The SDK owns this rule. Token units, source fields, overflow handling and
conversion from epoch milliseconds still belong to their source adapters.
