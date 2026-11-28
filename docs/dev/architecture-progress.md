# Architecture governance

Audit base `03d1daa0` (0.13.1 plus the unreleased alias repair and dev deploy).
Implementation head `470e70a5` on `architecture/governance`.
Use the [tracked project map](../../.loops/data/project-map.jsonl) for capabilities,
components and their dependencies, interfaces, data owners and flow stages. Its
[schema](../../.loops/project-map.vertex) defines how to fold the JSONL by key.
This log records findings against that map. Release scope belongs in the project
roadmap. Each numbered entry below describes the tree at that round.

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

## Architecture and state inventory

The project map folds to 17 product capabilities, 17 components, 17 interfaces,
11 architectural patterns, 30 state and data entries, nine flows with 49 stages,
and 18 invariants. Use the map's `owned_by` and `derived_from` fields to trace
durable and derived data. Each entry has a repository evidence path.
The generated [schema reference](../reference/schema.md) inventories physical
tables and columns. The [architecture decisions](architecture-decisions.md)
record alternatives and compatibility constraints for the changes below.

| Surface | Ownership and dependency direction |
|---|---|
| CLI and HTTP | Commands and routes consume API operations. CLI JSON and HTTP wire projections use serialization. HTTP authentication and owner scoping are enforced on requests. Client token storage and refresh live in credentials.py. |
| Persisted state | Storage owns schema migrations, vocabulary identity, content blobs, the event ledger, FTS and usage rollups. The write transaction owns new IDs. Session hooks register active sessions. Ingest resolves queued targets. |
| Cached state | Statistics use owner-scoped JSON files. SQLite owns the data they summarize. The embedding index and its in-memory vectors are derived from conversation data. Backend instances are cached per settings snapshot. |
| Display and extension code | Painted and the output theme own terminal rendering. HTML fragments and CSS own the browser presentation. Serve loads its vendored htmx and syntax-highlighting assets. The adapter and formatter registries own discovery. Plugin hooks use the installed CLI. |
| Diagnostics and failure handling | The exception taxonomy maps CLI and HTTP results. Doctor owns a check context per run and connections per worker. Sync, credential refresh and remote inference have different retry conditions and user-visible outcomes. |
| Tooling and deployment | The dev dispatcher delegates to scripts. GitHub runs the Python matrix and optional lanes, and its publish workflow handles releases. GitLab builds the container and updates the dev deployment. The homelab smoke setup and bench corpora are separate consumers. |

### Dependency graph

The executable [layer manifest](../../tests/architecture/test_imports.py)
covers 15 runtime layers. Using the same resolver on each revision gave the
following counts. A cycle group is a maximal set of mutually reachable
modules. Dynamic plugin imports and type-checking-only edges are outside
this static graph.

| Measurement | Audit base | Implementation head |
|---|---:|---:|
| Production Python modules | 203 | 210 |
| Explicit runtime import edges | 887 | 914 |
| Import-time edges | 476 | 505 |
| Runtime cycle groups | 6 (35 modules) | 0 |
| Import-time cycle groups | 1 (24 modules) | 0 |

Generate the complete graph in Graphviz DOT from the worktree. The command
derives the artifact from the same resolver used by the tests.

```sh
PYTHONPATH=tests .venv/bin/python -m architecture.import_graph > docs/dev/architecture-dependencies.dot
```

### Optimization task pool

| Disposition | Finding and evidence |
|---|---|
| Closed | Statistics value types, JSON projection and cache refresh, rounds 1 and 7. |
| Closed | Peek API access, doctor import direction, and module graph enforcement, rounds 2, 3 and 16. |
| Closed | Search row and tier projections, round 4. |
| Closed | Remote cursor persistence, config file I/O and ten named compatibility exports, rounds 5 and 14. |
| Closed | Process-wide vocabulary IDs and workspace rollback, round 6. |
| Closed | Read-only architecture walker and SQL boundary exceptions, rounds 8 and 10. |
| Closed | Shared HTML tag controls and terminal policy, rounds 9 and 15. |
| Closed | SQLite table presence across migrations, reports and merge, round 11. |
| Closed | Session marker vocabulary and queued-name transactions, rounds 12 and 13. |
| Closed | Ambient source discovery in the no-op ingest cache test, round 17. |
| Closed | Pi, VSCode and OpenCode JSON integer checks, round 18. Field-specific units, ranges and failure handling remain with the decoders. |
| Retain | The two package-level lazy search exports populate different module globals. A shared dispatcher would still require both Python module hooks and their public export sets. |
| Retain | Adapter v1 and the legacy agent-parent lookup have removal versions in api/compat.py. Historical SQLite fixtures exercise migrations. |
| Pending product decision | Strict dashboard cache freshness during an uncheckpointed write. Round 7 records the observed stale read and the cost of a full recomputation. |
| Pending product decision | Delegated file-reference lengths and tags. A wire reference with length 27 becomes a content-free FileRef and renders length 0. The chunk deserializer omits wire tags. Decide what a remote CLI client should expose before altering its output. |
| Pending product decision | The historical package-split proposal changes installation and distribution contracts. The existing optional extras already have separate CI lanes. |
| Pending contract clarification | Ingest help describes `--path` as additional directories. A location override supplies replacement roots, and nested per-adapter overrides have their own precedence. Pin the intended precedence before changing discovery. |
| Pending map signature | The canonical map includes this audit. The existing signing key was unavailable. Deep store verification matched all 176 facts and re-derived the previous signed tick. The latest 17 facts await a new seal. |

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

## Integration verification

The final implementation passed `./dev check --all -v` on Python 3.12. The
architecture lane passed 191 tests with 15 skips, the base lane passed 5,243
with one skip, serve passed 358 with four skips, embeddings passed 111 and the
slow lane passed one. Type checking, lint and generated documentation passed.
The HTML migration also passed all 56 Chromium browser smoke checks.

The final map review checked all 15 layer records against the executable
manifest, resolved the new typed references and evidence links, and regenerated
the full DOT graph. `sl store verify .loops/project-map.vertex --deep`
verified the canonical store line by line and re-derived its signed history.

## Conversation accounting verification

The base-lane test in `tests/test_usage_tool_lifecycle.py` uses two existing
golden inputs. The expected values come from the raw JSONL and the aggregate
conventions documented in the 0.9 changelog and `storage/sql_helpers.py`.

| Raw fixture | Input calculation | Output | Canonical calls |
|---|---|---:|---|
| Claude Code `streamed_message` | One message ID, final snapshot. 2 uncached + 41,215 read + 3,301 creation = 44,518. The 5-minute write count describes those same 3,301 tokens. | 176 | Two distinct `WebSearch` IDs → `search.web` ×2 |
| Codex CLI `multi_call_usage` | Last cumulative input is 102,011, including 82,304 cached. Each of seven increasing counters is repeated after the corresponding tool result. | 1,797 | Seven `exec_command` IDs → `shell.execute` ×7 |

The decoders in `adapters/claude_code.py` and `codex_cli.py` own source fields
and alias declarations. Assembly keeps the final Claude snapshot and attaches
Codex usage increments after the decoder discards repeated cumulative counts.
The goldens and the two adapter test modules already exercise these steps.
Storage's `sqlite._store_response` writes native usage, provider attributes
and resolved tool IDs. The six Codex reasoning responses have NULL usage.
The other seven carry the measured counts. `test_usage_rollup.py` separately
checks that a measured zero counts toward coverage.

The storage queries for detail and the usage rollup use `true_input_sql`.
`usage_by_conv_model` feeds `conversation_stats` for the listing. Existing
`test_detail_tokens.py` covers rolled and live reads, including the fallback
for a missing stats table. Tool detail joins the stored calls to the vocabulary.
`storage/filters.py` uses the canonical name to select a conversation.
`test_tool_alias_upgrade.py` covers an earlier stored self-alias.

Fresh ingest, the unchanged skip, explicit replacement and a pricing backfill
after clearing both derived tables returned 44,694 and 103,808 total tokens in
both `show` and `query`. Expanded tool detail and the two canonical filters
returned the expected calls and exactly their respective conversation.

The packaged `report model-usage --var limit=2` was the first incorrect step
for the Claude fixture. With one conversation per model its Claude input
rounded to 0.00 Mtok because the report summed the native 2. The live report
now gives 0.04 Mtok while preserving nullable input and output at model grain. Independent review also interrupted ingest after its
first source commit. A first revision reading the rollup lost that model
until the batch rebuild. The shipped SQL reads committed events and groups
cache attributes once per response, applying the documented input convention.
The lifecycle test queries the report with both derived tables emptied.

The event-level inspection exposed a second difference.
`show <response-id> --json` preserves provider-native values, including null. Its plain-text
renderer converted null to zero, printing `0 in / 5 out` for (null, 5)
and hiding the line for (0, 0). The renderer now prints only reported
directions, including measured zeroes. The CLI regression exercises four
nullable pairs against stored response events.

Historical Claude databases can store one response per streamed chunk.
Independent review reproduced a stale listing when `siftd backfill` recovered
cache attributes on the final chunk. The existing legacy-carrier test in
`tests/test_backfill.py` now also drives the CLI. Two streamed chunks carry
one final usage of 2 input, 500 writes, 1,200 reads and 10 output. Before
the fix the backfill made detail show 1,702 input while the listing still gave
12 total. The backfill now rebuilds both projections before committing the
attributes. The listing gives 1,712 immediately.

### Product decisions identified in the initial verification

- A Codex response can have no usage observation. Reducing the selected file
  to its header, model, one user prompt and one call without a token count
  gives null input and output in event JSON. Conversation JSON and the
  listing each give a numeric total of zero. The rollup records zero covered
  responses out of one. Exposing that coverage alongside conversation totals
  would let callers distinguish an unknown total from a measured zero while
  retaining the integer fields.
- Live `peek --json` exposes provider-native exchange usage. For the same
  Claude message it gives 2 input and 176 output. The stored conversation
  gives 44,518 input and 176 output. The native field already has explicit
  coverage in `test_peek_counts_streamed_message_once`. Exposing an additional
  cache-inclusive live field would be a product choice.

Independent review at `a1c8e067` verified the raw arithmetic and canonical
filters, reran both historical and interrupted-ingest reproductions and passed
all 66 focused tests.

`./dev check --all` passed on Python 3.12.16, including lint, architecture,
base, serve, embeddings, slow tests and generated documentation.


### Contract extensions

Conversation listing and detail expose whole-conversation `token_coverage`.
It counts responses and how many supplied native input, output or either field.
Stored NULLs and measured zeroes remain distinguishable in each direction. The
selected Claude conversation gives 1 of 1 in both directions. The selected
Codex conversation gives 7 of 13 in both directions because six reasoning
responses carry no usage observations. Its cumulative source counter still
accounts for all 102,011 input tokens. Counts come from response events at
read time, including in historical databases and before a rollup rebuild.

Detail JSON carries full input and output totals through a windowed CLI or
HTTP read. An HTTP regression checks that a three-turn window into six turns
retains the full 60 input and 30 output. An older server can omit coverage,
in which case a current client leaves coverage unknown.

`peek <session> --json` now includes `cache_inclusive_input_tokens` for each
exchange. The Claude fixture gives 2 native and 44,518 inclusive input tokens.
Codex gives 102,011 in both fields. A prompt-only exchange has null inclusive
input. The terminal token total and the HTML live folio use inclusive input.
Legacy adapters can continue supplying native counts alone.

Independent review reproduced one further loss at the Claude follow handoff.
Appending the five remaining fixture records between the initial context read
and tail attachment lost both calls and all measured usage. At `744a01f0`
both phases use the same byte boundary. The reviewer verified append, a
partial record and file replacement through the CLI. Each emitted 44,518
inclusive input, 176 output and two `search.web` calls. All 110 focused
follow tests passed. Incremental follow consumes Claude message records.
For Codex the contract extension applies to live exchange detail.

The final `./dev check --all` passed on Python 3.12.16, including architecture,
base, serve, embeddings, slow tests and the generated documentation check.

### Antigravity CLI token and tool verification

The existing `antigravity_cli/tokens/input.jsonl` fixture has four planner
steps. The adapter documents Antigravity input as exclusive of cache reads.
Each planner declaration counts as one call even when its execution fails.

| Step | Native input | Cache reads | Known input | Output | Declared tool |
| --- | ---: | ---: | ---: | ---: | --- |
| 1 | 15,814 | 0 | 15,814 | 122 | `view_file` → `file.read` |
| 3 | 2,110 | 16,282 | 18,392 | 122 | `view_file` → `file.read` |
| 5 | 22,630 | 20,381 | 43,011 | 222 | `run_command` → `shell.execute` |
| 7 | 2,486 | 20,312 | 22,798 | 107 | |
| **Total** | **43,040** | **56,975** | **100,015** | **573** | **3 calls** |

The adapter's existing tests cover step ordering, call/result pairing, and the
inclusive storage convention used to price Google-source rows. The extended
`tests/test_usage_tool_lifecycle.py` drives the public CLI on this transcript
alongside Claude and Codex. The detail and listing give 100,588 combined
tokens after fresh ingest, unchanged ingest, explicit reparse, and a rebuild
from empty projection tables. All four responses have input and output.
The rollup retains the 56,975 reads even without a model sidecar.
The `file.read` filter finds Antigravity alone. The `shell.execute` filter
finds Antigravity and Codex.

A variant changes only the four planners' usage fields. One reports null
input, zero reads and 7 output. One reports exactly zero input. One reports
11 reads alone. The last reports exactly zero output. Before `e41eb16f`,
`peek` gave 0 known input. The decoder defaulted missing directions to zero
and dropped counts on steps without an input key. It now stores absent
directions as NULL and retains each reported cache attribute. The CLI gives
11 known input and 7 output. Native coverage is 1 of 4 for input, 2 of 4
for output, and 3 of 4 for either. The test checks the stored columns and
attributes as well as both CLI read paths through the four operations.

A separate upgrade probe created a database with `49cc69b8` from a planner
with null input, zero reads and 122 output. The older database reported one
input observation. Rebuilding projections preserved that stored observation.
Reparsing the original transcript with `siftd ingest -a antigravity_cli --reparse`
corrected it to zero observations. The combined count remained 122 throughout.

Previously `peek --follow` showed the initial Antigravity exchanges and
missed appended turns. At `d728eeee` follow takes a fixed prefix, sorts it
by the adapter's step-order rule, and resumes at the same byte boundary.
The tail decodes each prompt or planner declaration through the adapter.
A tool result contributes no additional call. The CLI regression splits
a planner line across attachment and appends an output-only planner with
no visible text. Independent review also replayed file replacement and a
result arriving before its declaration.

Review found the text view labeled the shell call successful both at
declaration and after its recorded error. At `8e79f16a` the shared peek
projection carries the decoded status into the narrative. The text CLI
regression verifies two successful reads, the pending shell declaration
and its error in the subsequent snapshot. Independent review confirmed all
three outcomes. The existing follow output announces declarations once.
No product decision is outstanding for these token and tool-count questions.

All 180 focused adapter, lifecycle and follow tests passed. The final
`./dev check --all` passed lint, architecture, base, serve, embeddings, slow
tests and the generated documentation check on Python 3.12.16.

### Pi Coding Agent upstream tracking

Pi is a core adapter. The reviewed release is Pi 1.7.0, commit
`fb0fe823539f6d04850f6e34748c01f01f212e1f`, with JSONL session header version 3.
The weekly workflow compares the latest stable release against this baseline,
including message types and tool definitions that can change between header
version bumps. The default local check passed against v1.7.0. A comparison
with v1.5.0 returned exit 1 and identified changes including individual tool definitions.
[Session format](https://github.com/earendil-works/pi/blob/v1.7.0/packages/coding-agent/docs/session-format.md)
and [message types](https://github.com/earendil-works/pi/blob/v1.7.0/packages/coding-agent/docs/message-types.md).

The existing `pi_agent/empty_result` fixture contains two assistant messages.
The first used 191 uncached input, 30,336 cache reads, and 95 output. It called
`read` once. The second used 173 uncached input, 30,464 cache reads, and 60
output. It called `bash` once. Both reported zero cache writes. That gives
61,164 input, 155 output, and 61,319 combined. Snapshot peek, stored detail,
listing, rollup and the canonical tool filters were exercised through the
lifecycle. The CLI initially failed to read the live session because Codex's
generic session path predicate ran before Pi's declared location. Peek now
checks declared locations before fallback predicates. A second CLI test covers
all eight upstream built-in tool names and one extension-defined name.
[Pi built-in tool definitions](https://github.com/earendil-works/pi/blob/v1.7.0/packages/coding-agent/src/core/tools/index.ts).

The fixture verifies assistant usage. Pi also permits usage on compaction,
branch summaries and tool results that perform nested model work. Those costs
are outside siftd's current Pi response totals. Attributing them would require
a decision about representing work with no separate assistant response. Pi
incremental follow remains outside this tier promotion.

### Scheduled upstream checks for all core adapters

The weekly workflow runs an independent job for every core adapter. A base
test compares the matrix to the built-in adapter registry. Pi and Codex use
source comparisons. For Codex the reviewed CLI release is `rust-v0.172.0`,
commit `3d86e43b075adeba2193ec5c22ac92f55afd82e6`. Comparing v0.171.0
flagged the rollout recorder, persistence policy and protocol definitions.
The Claude Code check tracks Anthropic's published CLI release tag
(`v2.1.332`). The Antigravity check reads the stable Linux CLI updater
manifest identified by Google's installer (`1.5.18`). Both require review
on every version change. All four default comparisons passed locally.
Explicit earlier release values exercised the review-required exit on each.

Independent review replayed all four current and earlier comparisons and
verified that the Codex change list includes both the provider usage decoder
and the token-count event producer. The final `./dev check --all` passed,
including the regression for the schedule, tracker command and core matrix.

### Copilot CLI, OpenCode and VS Code Chat

Each adapter now has a weekly upstream check. Copilot CLI v1.0.117 emits a
private durable receipt outside the SDK's published event union. Its check
flags every new stable release. The two OpenCode npm channels are compared
separately (v1.19.6 and v2.4.2). The VS Code baseline is stable 1.148.0,
including its bundled Copilot Chat extension. All current versions passed.
Comparisons against Copilot v1.0.116, OpenCode v1.19.0/v2.4.0 and VS Code
1.147.0 each reported a review-required change.

- **Copilot CLI.** An independent reviewer ran the released binary against a
  local model endpoint. In the reduced two-call transcript the receipts are
  13 + 9 = 22 input (including 8 + 4 cache reads) and 3 + 0 = 3 output. The
  shutdown repeats these totals. One request calls `grep`, which is searchable
  as `search.grep`. Before the change default discovery missed the new directory,
  an explicitly ingested transcript reported zero measured responses, and the
  canonical filter missed the call. The decoder correlates durable receipts by
  agent, turn and API call ID, with replay protection by source session and
  sequence. Another actual provider returned 5 uncached + 8 read + 3 written =
  16 input; the multi-provider storage representation carries 13 plus 3 writes.
  A resumed run reused the provider ID for a genuinely new charge. Historical
  transcripts without receipts still have zero measured responses. An ID-less
  model response can have a billed receipt with no provable message association.
  Historical checkpoint/shutdown-only usage is cumulative. The subsequent
  session-accounting decision and its verification are recorded below.
  [Copilot CLI release](https://github.com/github/copilot-cli/releases/tag/v1.0.117).
- **OpenCode 1.x.** The existing SQLite tool fixture has 500 uncached input,
  50 cache reads, 10 cache writes, 120 output and a single `bash` request
  (`shell.execute`). The correct totals are 560 input and 680 combined.
  The adapter already preserved these raw counters; the shared multi-provider
  read rule previously returned 510 input. Detail, listing, model usage, costs
  and rollup rebuilds now apply the OpenCode convention. A v14 database test
  opens an existing database after deleting the source and verifies the rebuilt
  totals. An independent, separately priced upgrade verified 50 + 12 + 5 =
  67 input and $0.000342 on its OpenCode row and $0.000318 on its inclusive
  control harness. The independently distributed OpenCode 2.x
  session_message/session_part schema has its own tracker baseline.
  [OpenCode 1.x producer](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/opencode/src/session/session.ts).
- **VS Code Chat.** An initial response contains a read and a shell call, with
  interim usage 30/8. A kind-3 patch removes that usage, and a kind-2 patch
  replaces the array suffix with a file search. The final model totals give
  57 input (including 11 cached) and 19 output. The saved history therefore
  contains one `file.read`, one `file.glob` and zero `shell.execute`.
  Previously the deleted values survived replay. Registered tool IDs now
  reach canonical filters. When whole-turn modelTotals are absent, the local
  writer may expose only the latest call's promptTokens plus whole-turn
  completionTokens. Earlier calls' input cannot be reconstructed from that
  snapshot. Older result.usage records remain readable.
  [VS Code session model](https://github.com/microsoft/vscode/tree/1.148.0/src/vs/workbench/contrib/chat/common/model).

The CLI lifecycle tests run unchanged ingest, explicit reparse and a pricing
backfill after clearing derived rows. They check raw expected totals, listing
and detail coverage, displayed tool multiplicity and the matched conversation
IDs for each canonical filter. File-based sessions also exercise snapshot peek.
OpenCode's session-based SQLite adapter has no peek surface.

Each harness received a separate Codex review. The Copilot reviewer reproduced
all eight correlatable cases using v1.0.117, including an explicit API ID and a
resumed session with a replayed receipt. The VS Code and OpenCode implementers
cross-reviewed each other's changes against the release sources and database
behavior. Review caught a migration test typo and a test which left the Windows
discovery roots active on Linux. Both corrections passed targeted reruns.
Copilot incremental follow has no dedicated tail decoder; the file-based checks
above establish snapshot peek only.

### Full-branch review and the accounting and reader extensions

Claude Fable 5.2 reviewed the full diff from `dec7b57a` to `d1a31478` at
high effort in the requested right-hand Rex pane. It independently checked
all seven current upstream signals and the existence of all 49 paths watched
at that revision. It exercised cumulative counts, canonical filters, follow
handoffs, partial detail windows, and model-report SQL. Its conditional approval
called out OpenCode reasoning output and missing tool aliases, a Copilot
correlation edge, and the loss of the selected model on multi-model VS Code
requests. Each received an implementation change and a regression check.

- **OpenCode 1.x reasoning and tools.** Two real captures establish different
  output conventions. A v1.18.5 row has 6,866 uncached + 1,792 read + 5 visible
  + 13 reasoning = 8,676 total. Its 18 billed output tokens produce an Opus
  cost of $0.107028 at the fixture's rates. A v1.2.0 row's 111 output already
  includes 29 reasoning. The decoder uses the recorded per-message total to
  distinguish them. If the old raw total was never stored, reparse with the
  original source. The canonical filter matrix now includes the verified 1.x
  tool registry and a third-party control.
- **Copilot.** If the first join misses its turn boundary siftd can still use a
  unique API-call match. The delegated, replayed and resumed tests use records
  from the released binary. Source session and sequence identify a billed
  receipt independently of the API call ID. The canonical filter matrix uses
  the built-ins observed in the binary's published tool descriptions.
- **VS Code.** A selected model remains visible and searchable when another
  model supplies the usage. A single separately identified billed model gets
  its own price. The original and rebuilt sliced database both report $0.195
  for 0.8M uncached + 0.2M cached + 0.1M output on the test rates. A mixed
  response retains the complete per-model rows, its measured token totals,
  and a response count of one. Allocating that single response across priced
  model report rows remains a product decision. The local editor's latest-call
  input counter remains the only available input when whole-turn totals are absent.

The user approved two further changes on this branch.

1. **Session-level accounting.** The adapter SDK accepts `SessionUsageRec`;
   schema v16 stores nullable source counters by conversation and billed model.
   A known model total replaces overlapping response sums for that direction.
   Splitting, merging, reparsing and rebuilding preserve the separate evidence.
   A real Copilot v1.0.117 shutdown reports 22 input (12 reads) and 3 output.
   Removing both per-message receipts leaves 25 billed tokens, two responses
   and zero responses with measurements. A resumed call adds 13 input (8
   reads) and 3 output without a message API ID. With the final shutdown
   removed, the expected session is 35 input, 6 output and 20 cache reads,
   with only two of three responses carrying usage. Tests compare stored
   `show`, listing, static peek and canonical tool matches through the lifecycle.
2. **OpenCode 2.x.** The released 2.4.2 binary imported an isolated session.
   After moving three inline parts into native `session_part` rows, its own
   `session export` reconstructed the original order, including the remaining
   inline suffix. Raw input 7 + 11 reads + 5 writes gives 23. Visible output
   3 + 2 reasoning gives 5. The three calls are `shell.execute`, `file.read`,
   `shell.execute`. The CLI lifecycle test checks these facts in a database
   containing a native session, a stale 1.x copy with the same ID and a
   distinct surviving 1.x session. Editing a part without advancing the
   timestamp updates the canonical matches. Upstream tracking includes the
   history reader, database selection and compatibility conversions.
   [OpenCode session history](https://github.com/anomalyco/opencode/blob/v2.4.2/packages/core/src/session/history.ts).

At `e8f57560`, `./dev check --all` passed lint, architecture, base, serve,
embeddings, slow and generated-document checks. Independent OpenCode review
also found that the 2.4.2 migrator copies older output fields while dropping
the original message total. Siftd checks a retained, matching 1.x message
before adding reasoning and recovers a uniquely matched migrated compaction
summary's model, cost and usage. Native edits take precedence. A 2.x-only
archive cannot establish a lost older convention. The discovery tests cover
absolute and relative `OPENCODE_DB` overrides.

After the quota reset, Fable 5.2 (high) completed its independent review of
`dec7b57a..e8f57560` in the right-hand Rex pane and **approved** the branch.
It considered the eight first-round findings addressed. It checked 60 generated
conversations across five harnesses against report, rollup, detail and listing
results, exercised v15 upgrade and slice/merge paths, and checked a separate
native OpenCode 2.x database against the 2.4.2 sources. Its focused run passed
441 tests with 16 skips. It identified two issues to fix before tagging and
several smaller follow-ups.

- **Copilot snapshot overlap (N1).** Changing a receipt model name or removing
  it from a copy of the released resumed fixture produced 57 input and 9
  output. The messages had contributed 22/3 a second time. The authoritative
  shutdown gives 35/6, and the two measured responses still show 22/3. The
  model-name mismatch is synthetic. With two billed models, A reporting 2
  output, B omitting output and receipts proving 6, the rollup retains 2 on
  A and an unpriced 4 without a model. Two measured zeroes override the
  receipts. A receipt with only 8 cached input adds a floor of 8 to the 22
  measured by separate calls. The conversation shows at least 30 across the
  shutdown/resume boundary, and a wholly absent native input field remains
  null in storage. Fourteen fixture variants check ingest, unchanged ingest,
  reparse, deletion of derived tables and pricing/rollup rebuild through the CLI.
- **Workspace cost (N2).** With both message receipts removed, the Copilot
  shutdown still bills 22 input (12 reads) and 3 output. At the test model's
  rates, (10 × $2.50 + 12 × $1.25 + 3 × $10) / 1M = $0.000070.
  `report cost` previously returned no row. It now displays $0.0001 at its
  four-decimal precision. A shutdown with measured zero returns a $0 row.
- **VS Code model filter (N3, N5).** A response selecting A and billing B now
  matches either model in listings and text search. A third model does not
  match. For a turn billed to both B and C, siftd preserves the component
  records and counts one response. Pricing the components and representing
  that single response in per-model reports and filters remain a product decision.
- **OpenCode 1.x reasoning (N4).** When the source cannot establish whether
  output already includes nonzero reasoning, siftd retains the original counts
  and names the ambiguity in the ingest ledger as
  `message:tokens.reasoning-ambiguous`. Both established conventions retain
  their previous accounting and produce no warning.
- **Adapter SDK (N6).** The assembler rejects duplicate model entries within
  one session snapshot with a model-specific error. The regression test
  exercises the adapter boundary, ahead of SQLite's uniqueness constraint.
- **Release tracker (N7).** On GNU Bash 3.2.0 an anonymous Copilot check failed
  with an unbound header array before reading release metadata. The same
  `./dev upstream-format copilot_cli` now accepts the reviewed release and
  returns 0. The CLI test also checks unauthenticated requests and token scope.

**Final verification at `62145041`.** Fable signed off on N1 and N2 with no
blocking reproduction. It reran 25 Copilot cases through the CLI, removed and
rebuilt the projections, reparsed the source, and checked the priced and
unpriced portions of a two-model slice. Its five cost-report controls included
a billed shutdown, a measured-zero shutdown, and a shutdown with no counters.
The focused module run passed 150 tests. Separately, `./dev check --all`
passed lint, architecture, base, serve, embeddings, slow and generated docs.

Two limits matter when interpreting the results. The multi-model Copilot
cases are mutations of the real single-model capture. Their unallocated
usage makes the price a lower bound. Also, the existing conversation listing
shows a cost of 0.0 for a priced model with no measured usage. The cost report
omits that row, and session counters and response coverage preserve the
difference from a measured zero. Changing the listing's cost convention
would be a separate product decision.
