# tests

The suite mirrors `src/siftd/`: a test file lives beside the layer it exercises
(`test_storage.py`, `tests/adapters/`, `tests/cli/`) and most tests are unit or
behavioral tests that run in the default lane. Optional-dependency and
long-running tests are gated by pytest markers so the base lane stays fast and
dependency-light. The generated per-directory rollup and file tables are below
the markers; this preamble is the map of *lanes* — which tests run where, and
under which command.

## Responsibility map

Lanes are defined by three markers (declared in `pyproject.toml`): `embeddings`,
`serve`, and `slow`. "Base" means unmarked — the default run. A marked test is
usually tagged at module scope with `pytestmark = pytest.mark.<lane>` and guards
its optional import with `pytest.importorskip(...)`. **A lane no CI job runs is a
test that doesn't exist**, so the CI column below is load-bearing: it is the
truth from `.github/workflows/ci.yml`, not an aspiration.

| Area | Covers | Lane / marker | Local command | CI job |
|------|--------|---------------|---------------|--------|
| `tests/` root (`test_*.py`) | Unit + behavioral tests for api, storage, output, domain, search, sync, peek, ingestion, serialization, config, cost/rollup | base (unmarked) | `./dev test` | `test` (3.12/3.13/3.14) |
| `tests/adapters/` | Per-adapter `can_handle` / `parse` / `discover` contracts + golden-fixture parity | base | `./dev test` | `test` |
| `tests/cli/` | Argparse-layer parsing and command behavior (exercise the parser, not `_command(_args(...))`) | base | `./dev test` | `test` |
| `tests/architecture/` | Boundary + fitness rules: import layering, hard-rule static analysis, CLI contracts, CSP fitness (T1/T2) | base | `./dev test` | `test` |
| `tests/snapshots/` | syrupy snapshots of `--help` output, stored per Python version | base | `./dev test` | `test` |
| `tests/acceptance/` (`*.t`) | End-to-end CLI transcripts via pytest-prysk (cram-style) | base | `./dev test` | `test` |
| Embeddings tests (across `tests/`, `mark.embeddings`) | Semantic search against a real fastembed/remote backend; the local ONNX stack | `embeddings` | `./dev test-embed`, `./dev test-all` | `test-with-embeddings` (3.12) |
| Serve tests (across `tests/`, `mark.serve`) | HTTP routes, auth, delegation wire parity, Swiss UI renderers, e2e TestClient smoke | `serve` | `./dev test-serve`, `./dev test-all` | `test-with-serve` (3.12) |
| Slow tests (`mark.slow`) | Tests >10s: real-subprocess sync e2e and similar | `slow` | `./dev test-slow` | `test-slow` (3.12) |
| `tests/browser_smoke/` (`smoke.py`) | T3 real-browser CSP smoke: headless Chromium over CDP | none — standalone script | `./dev browser-smoke` | **none** — no CI job runs it |
| `tests/browser_smoke/` (`signin.py`) | Browser sign-in through both web UIs against a fake OIDC issuer on loopback; needs a built Sieve | none — standalone script | `./dev browser-smoke --signin` | **none** — no CI job runs it |

Two caveats worth internalizing. First, every pytest lane job in `ci.yml` is
unconditional — it runs on pull requests, main pushes, and the publish call
alike. The `slow` lane was once gated on `github.event_name ==
'workflow_call'`, which a called workflow never sees (it gets the caller's
event), so it silently never ran. `tests/test_ci_lanes.py` keeps lane jobs
unconditional and each CI `-m` expression equal to its `./dev test*` script's
marker. Second, the browser smoke and the sign-in check are standalone Python
scripts, not pytest markers, and nothing in `ci.yml` invokes them; they are
manual pre-merge checks for serve UI / CSP / sign-in work
(`docs/dev/serve-browser-testing.md`). The sign-in check's contract half (one
flow for both UIs, wired in each, public where it must be) is pytest:
`test_serve_browser_login.py`, in the serve lane. `tests/architecture/test_csp_fitness.py`
holds the T1/T2 CSP fitness functions that *do* run in CI (they `importorskip`
litestar, so they execute in the serve/embed installs and skip in the base
lane).

`./dev check` (the CI equivalent) runs lint plus the base lane and, as its last
step, `./dev docs --check`. It does **not** run the embeddings, serve, slow, or
browser lanes — run those explicitly (or `./dev test-all` for embeddings +
serve) when your change touches them.

## Where a new test goes

Mirror the source. A change to `src/siftd/storage/` gets a case in
`test_storage.py`; a new adapter gets `tests/adapters/test_<adapter>.py` plus a
golden fixture; a CLI flag gets a test in `tests/cli/` that goes through the
argparse layer. Cross-cutting rules that must hold regardless of feature —
import direction, layer boundaries, "no direct storage import from the CLI" —
belong in `tests/architecture/` as a fitness function, not scattered across unit
tests. Genuinely end-to-end flows that drive the built binary or a real
subprocess go in `tests/acceptance/` (prysk `.t` transcripts) or an
`e2e`-flavored module. If your test needs an optional dependency
(fastembed, litestar) tag the module with the matching marker and
`importorskip` the import, so the base lane stays green without it.

## Load-bearing conventions

- **Fakes over mocks.** Shared test doubles live in `tests/fakes/` (e.g.
  `FakeSSH` for the sync transport); fixtures — golden adapter payloads, schema
  snapshots, minimal per-adapter logs — live in `tests/fixtures/`. Prefer a fake
  and a behavioral assertion over patching internals; the architecture lane
  guards the direction of dependencies, not the shape of your mocks.
- **Snapshot policy.** Help-output snapshots are stored per Python version
  (`__snapshots__/pyXY/`) because argparse wraps text differently across
  versions, and CI runs the full 3.12/3.13/3.14 matrix — so every version's
  snapshot must be present. Update them deliberately after intentional help
  changes; see [docs/dev/snapshot-policy.md](../docs/dev/snapshot-policy.md).
- **xdist safety.** The suite runs under `pytest-xdist` (`-n auto`). Never
  `monkeypatch` `sys.stdout` / `sys.stderr` — workers share process stdio and it
  races capture. Use `capsys`/`capfd` or a callback/`file=` parameter instead
  (see the note at the top of `conftest.py`). Every test is hard-isolated from
  the real database by the autouse `_sandbox_db_home` fixture.
- **Passive update checks are off per test.** The autouse `_disable_update_check`
  fixture prevents routine `main()` calls (and inherited subprocesses) from
  starting PyPI daemons that can write into later tests' state directories
  ([#40](https://github.com/kgruel/siftd/issues/40)). Dedicated notice/check tests
  request `enable_update_check` and fake network IO/thread creation; install
  those fakes before exercising any branch. Do not rely on a caller-global
  `SIFTD_NO_UPDATE_CHECK`: the suite owns isolation and explicit enabled coverage.
  Prysk `.t` items do not run pytest fixtures, so each acceptance transcript
  explicitly exports the same disable setting for its subprocesses.
- **Architecture ratchets are self-contained in their *invariant*, not in their
  mechanics.** Each module in `tests/architecture/` keeps its own property, its
  shrink-only allowlist or stated permanent carve-outs, and the docstring
  arguing for both — that is what makes it reviewable alone. `ALLOWED_DEPS`
  limits fetch to its own layer plus domain/utilities and forbids adapters/ingestion
  from importing fetch. Separate checks forbid `httpx` imports in adapters/ingestion
  and pair every fetch registry entry with an adapter reading its exact mirror root.
  The neutral parts (`SRC`, `REPO_ROOT`, `source_files`,
  `literal_text`) live in `architecture/support.py` and are imported.
  `test_shared_mechanics.py` holds the line so this bullet does not have to —
  its docstring carries the measurement that settled it
  ([#45](https://github.com/kgruel/siftd/issues/45)).
- **Exercise the real edge.** CLI tests should go through argparse, not call the
  command function directly; route tests that must catch wire-contract drift use
  Litestar's `TestClient` end-to-end rather than calling handlers via `.fn()` —
  the pattern in `test_serve_e2e_smoke.py`. Unit tests catch logic bugs; these
  catch contract bugs.

The tables below are generated by `./dev docs` from test file docstrings and
counts — do not edit them by hand, and give each test module a one-line
docstring so its row is meaningful.

<!-- gen:begin tests -->
<sub>generated from test file docstrings — run <code>./dev docs</code></sub>

### Rollup

| Directory | Test files | Test functions |
|-----------|------------|----------------|
| `tests/` | 245 | 4233 |
| `tests/adapters/` | 24 | 509 |
| `tests/architecture/` | 28 | 128 |
| `tests/cli/` | 32 | 716 |
| `tests/fetch/` | 4 | 41 |
| `tests/snapshots/` | 1 | 5 |

### `tests/`

| File | Tests | Summary |
|------|-------|---------|
| [test_adapter_deprecation.py](test_adapter_deprecation.py) | 9 | A deprecated adapter's notice reaches users where they meet the adapter. |
| [test_adapter_health.py](test_adapter_health.py) | 22 | Tests for adapter-health warnings: zero-discovery and drop-in import failures. |
| [test_anchor_guard.py](test_anchor_guard.py) | 5 | The harness must not let a scenario modify the production anchor. |
| [test_api.py](test_api.py) | 114 | Tests for the public API module. |
| [test_api_adapters_edges.py](test_api_adapters_edges.py) | 4 | — |
| [test_api_backfill.py](test_api_backfill.py) | 5 | Tests for siftd.api.backfill. |
| [test_api_conversations_edges.py](test_api_conversations_edges.py) | 2 | — |
| [test_api_doctor.py](test_api_doctor.py) | 6 | Tests for siftd.api.doctor — wrapper re-exports from siftd.doctor. |
| [test_api_events.py](test_api_events.py) | 24 | Phase 4: tests for the event detail surface. |
| [test_api_export_edges.py](test_api_export_edges.py) | 1 | — |
| [test_api_ingest.py](test_api_ingest.py) | 16 | Tests for siftd.api.ingest. |
| [test_api_init_edges.py](test_api_init_edges.py) | 1 | — |
| [test_api_merge_edges.py](test_api_merge_edges.py) | 2 | — |
| [test_api_migrations_edges.py](test_api_migrations_edges.py) | 2 | — |
| [test_api_search_capture.py](test_api_search_capture.py) | 10 | Search-log capture at the api/search.py::search_view Operation (S2). |
| [test_api_search_edges.py](test_api_search_edges.py) | 12 | — |
| [test_api_search_opens.py](test_api_search_opens.py) | 11 | Opened-signal linkage at api/conversations.py::get_conversation (S3). |
| [test_api_sessions_edges.py](test_api_sessions_edges.py) | 1 | — |
| [test_api_slice_edges.py](test_api_slice_edges.py) | 2 | — |
| [test_api_stats_edges.py](test_api_stats_edges.py) | 2 | — |
| [test_api_tags_edges.py](test_api_tags_edges.py) | 2 | — |
| [test_api_tags_mutation.py](test_api_tags_mutation.py) | 14 | — |
| [test_assembled_storage.py](test_assembled_storage.py) | 4 | What the assembler produces is what storage can keep, in the order it arrived. |
| [test_atlas.py](test_atlas.py) | 36 | The atlas survey and related conversations over a tiny embeddings index: statuses, shape, kin, names, caches, owners. |
| [test_attributes.py](test_attributes.py) | 6 | Tests for storage/attributes.py — set_attribute / get_attributes and downstream consumers. |
| [test_auth.py](test_auth.py) | 4 | Tests for siftd.api.auth — token acquisition. |
| [test_auto_index_hook.py](test_auto_index_hook.py) | 25 | Tests for the post-ingest auto-index hook (base lane — collaborators stubbed). |
| [test_auto_index_integration.py](test_auto_index_integration.py) | 2 | Real-backend integration for the post-ingest auto-index hook (embed lane — fastembed). |
| [test_backfill.py](test_backfill.py) | 31 | Tests for siftd.backfill module. |
| [test_blobs.py](test_blobs.py) | 0 | Blob storage tests — now in test_storage.py. |
| [test_browser_smoke_remote.py](test_browser_smoke_remote.py) | 13 | Unit coverage for the opt-in Browserless T3 transport and containment. |
| [test_browser_smoke_waits.py](test_browser_smoke_waits.py) | 15 | Unit coverage for the T3 smoke's condition waits, driven by a scripted CDP wire. |
| [test_builtin_harness_stats.py](test_builtin_harness_stats.py) | 1 | Correctness guard for the harness-stats builtin query (I20). |
| [test_caveats.py](test_caveats.py) | 118 | Tests for the caveats producer registry and dispatch threading. |
| [test_caveats_wire.py](test_caveats_wire.py) | 6 | I5 — caveat round-trip across the delegation wire. |
| [test_changelog.py](test_changelog.py) | 3 | CHANGELOG.md's link references stay in step with its version headings. |
| [test_chunker.py](test_chunker.py) | 16 | Tests for token-aware chunking (schema-v2: estimator-decoupled, widened source_ids). |
| [test_ci_lanes.py](test_ci_lanes.py) | 5 | CI runs every local pytest lane, unconditionally, with the same marker. |
| [test_cli_query.py](test_cli_query.py) | 6 | Tests for siftd query CLI error handling. |
| [test_compat_ledger.py](test_compat_ledger.py) | 4 | The compat ledger's removal versions are enforced by the release that reaches them. |
| [test_config.py](test_config.py) | 70 | Tests for config module. |
| [test_content_filters.py](test_content_filters.py) | 38 | Tests for binary content filtering. |
| [test_conversation_links.py](test_conversation_links.py) | 35 | conversation_links: lineage as a first-class edge, resolved at read time. |
| [test_credentials.py](test_credentials.py) | 31 | Tests for client-side token acquisition (src/siftd/credentials.py). |
| [test_date_parsing.py](test_date_parsing.py) | 27 | Tests for date and timestamp parsing in CLI filters. |
| [test_debug_ids.py](test_debug_ids.py) | 8 | Chunk IDs are always on in JSON. |
| [test_derivative.py](test_derivative.py) | 22 | Tests for derivative conversation detection, tagging, and backfill. |
| [test_derived_state.py](test_derived_state.py) | 32 | The FTS tripwire: a write sets it, a covering indexer clears it, nobody forgets. |
| [test_derived_tier_write_paths.py](test_derived_tier_write_paths.py) | 4 | The derived tier (usage_by_conv_model / conversation_stats) is an invariant: |
| [test_detail_tokens.py](test_detail_tokens.py) | 7 | The conversation detail reports tokens the way the listing (the usage rollup) does. |
| [test_dispatch.py](test_dispatch.py) | 6 | Tests for siftd.api.dispatch — Operation IR and execution. |
| [test_doctor.py](test_doctor.py) | 125 | Tests for the doctor module. |
| [test_doctor_freelist_edges.py](test_doctor_freelist_edges.py) | 1 | Doctor reports space callers could reclaim from a real SQLite freelist. |
| [test_doctor_view.py](test_doctor_view.py) | 13 | Tests for the painted doctor progress view (siftd/doctor/view.py). |
| [test_domain_conversation.py](test_domain_conversation.py) | 3 | ``Conversation`` keeps the positional constructor v1 adapters were written against. |
| [test_embeddings.py](test_embeddings.py) | 20 | Tests for the embeddings subsystem. |
| [test_embeddings_availability.py](test_embeddings_availability.py) | 16 | Embedding availability — status-driven (config/installed), not reachability. |
| [test_embeddings_base_edges.py](test_embeddings_base_edges.py) | 22 | Deterministic, config-driven backend resolution (base lane — no fastembed). |
| [test_embeddings_fastembed_backend_edges.py](test_embeddings_fastembed_backend_edges.py) | 5 | — |
| [test_embeddings_indexer_edges.py](test_embeddings_indexer_edges.py) | 30 | Edge tests for the schema-v2 index lifecycle (base lane — fake backend, no fastembed). |
| [test_embeddings_presets.py](test_embeddings_presets.py) | 12 | Embedding preset reference data — loading, per-provider fields, validation. |
| [test_embeddings_remote_edges.py](test_embeddings_remote_edges.py) | 21 | RemoteBackend edge cases — fake httpx transport, no network (base lane). |
| [test_embeddings_storage.py](test_embeddings_storage.py) | 15 | Tests for embeddings storage. |
| [test_event_sequence.py](test_event_sequence.py) | 23 | events.sequence: the recorded order of a conversation, and every reader that follows it. |
| [test_event_tool_call_triggers.py](test_event_tool_call_triggers.py) | 8 | Tests for tr_event_tool_call_* blob reference-count triggers. |
| [test_events_roundtrip.py](test_events_roundtrip.py) | 13 | Roundtrip tests for the polymorphic events writers and readers (schema v4). |
| [test_exclude_active.py](test_exclude_active.py) | 6 | Tests for active session exclusion from search results. |
| [test_export.py](test_export.py) | 40 | Tests for the export API and formatter-driven rendering. |
| [test_export_elements.py](test_export_elements.py) | 7 | WS6: element export (siftd export --view elements --tag X). |
| [test_file_refs.py](test_file_refs.py) | 4 | — |
| [test_files.py](test_files.py) | 14 | A conversation's files: the three path spellings, turns, coverage per harness, the shared list and its path index. |
| [test_findability_review.py](test_findability_review.py) | 6 | — |
| [test_fixture_redaction.py](test_fixture_redaction.py) | 2 | Adapter fixtures carry no personal data, so captured transcripts can be committed. |
| [test_follow.py](test_follow.py) | 23 | Tests for siftd.peek.follow — live session following utilities. |
| [test_formatters.py](test_formatters.py) | 43 | Tests for output formatters and format registry. |
| [test_fts_h1.py](test_fts_h1.py) | 37 | Tests for H1: R9 (FTS5 sanitization), H11 (short tokens), H28 (exception narrowing). |
| [test_fts_prune.py](test_fts_prune.py) | 16 | The rowid-addressed FTS prune: fast, and incapable of deleting a stranger. |
| [test_fts_rebuild_on_push.py](test_fts_rebuild_on_push.py) | 9 | Merged content is searchable, on every path and at every setting. |
| [test_gen_docs_cli.py](test_gen_docs_cli.py) | 4 | Tests for the cli target of scripts/gen_docs.py (parser-introspection generator). |
| [test_gen_docs_exceptions.py](test_gen_docs_exceptions.py) | 4 | Tests for the exceptions target of scripts/gen_docs.py (taxonomy reference). |
| [test_gen_docs_readmes.py](test_gen_docs_readmes.py) | 12 | Tests for the readmes target of scripts/gen_docs.py (marker engine + strict mode). |
| [test_git.py](test_git.py) | 35 | Tests for git utilities and workspace identity. |
| [test_gutter.py](test_gutter.py) | 10 | Tests for siftd.output.gutter — the grain-gutter taxonomy + the rail it draws. |
| [test_html_dashboard.py](test_html_dashboard.py) | 11 | Unit tests for the Swiss Stats dashboard renderer (output/html_fmt.render_dashboard). |
| [test_html_folio.py](test_html_folio.py) | 46 | Unit tests for the Swiss transcript folio renderer (output/html_fmt.render_folio). |
| [test_html_sessions.py](test_html_sessions.py) | 9 | Unit tests for the Swiss Sessions renderer (output/html_fmt.render_sessions). |
| [test_html_tags.py](test_html_tags.py) | 3 | Unit tests for the Swiss Tags renderer (output/html_fmt.render_tags). |
| [test_html_workspaces.py](test_html_workspaces.py) | 7 | Unit tests for the Swiss Workspaces renderer (output/html_fmt.render_workspaces). |
| [test_id_resolution.py](test_id_resolution.py) | 26 | Tests for converged ID resolver (AmbiguousPrefix detection) and short_id bump. |
| [test_inbox.py](test_inbox.py) | 17 | Tests for siftd.api.inbox — staged receive and inbox processing. |
| [test_index_remedy.py](test_index_remedy.py) | 5 | Index compatibility advice and recovery, through the search, embed, and doctor commands. |
| [test_ingest_aider_multi_session.py](test_ingest_aider_multi_session.py) | 16 | Regression tests for #36: aider history files with more than one session. |
| [test_ingest_codex_identity.py](test_ingest_codex_identity.py) | 15 | Regression tests for codex_cli file identity under a legacy collision (ar/codex-port, #93). |
| [test_ingest_lookups.py](test_ingest_lookups.py) | 4 | The per-run lookup memo: what it saves, and what a rollback does to it. |
| [test_ingest_session_multi.py](test_ingest_session_multi.py) | 5 | Regression tests for C01 (comprehensive-review 2026-05-28). |
| [test_ingest_superseded_file_key.py](test_ingest_superseded_file_key.py) | 13 | Superseded-key adoption on the ``"file"`` dedup branch. |
| [test_ingest_vocab_cache_rollback.py](test_ingest_vocab_cache_rollback.py) | 1 | A failed source can roll back newly created vocabulary and workspace rows. |
| [test_ingestion.py](test_ingestion.py) | 53 | Tests for ingestion orchestration utility functions. |
| [test_integration.py](test_integration.py) | 14 | End-to-end integration tests. |
| [test_lazy_imports.py](test_lazy_imports.py) | 4 | Import-budget assertions: the CLI start path must stay cheap. |
| [test_listing.py](test_listing.py) | 26 | Tests for siftd.output.listing — the aligned key:value report atom. |
| [test_listing_plan.py](test_listing_plan.py) | 2 | The listing's per-row preamble check stays a per-conversation lookup. |
| [test_live.py](test_live.py) | 22 | Terminal motion, cursor safety, and notices as seen on an in-memory screen. |
| [test_live_tagging.py](test_live_tagging.py) | 29 | Integration tests for live session tagging flow. |
| [test_maker_pricing.py](test_maker_pricing.py) | 14 | A response is priced at its serving provider's rate, else at its model maker's. |
| [test_markdown_render.py](test_markdown_render.py) | 21 | Tests for terminal markdown rendering of transcript bodies. |
| [test_math.py](test_math.py) | 9 | Tests for siftd.math module. |
| [test_mcp_e2e.py](test_mcp_e2e.py) | 1 | Drive the MCP retrieval tools over the CLI's real stdio transport. |
| [test_merge.py](test_merge.py) | 41 | Tests for siftd db merge — importing a slice into the main database. |
| [test_merge_blob_gc.py](test_merge_blob_gc.py) | 2 | D2 — orphan content_blob GC on merge. |
| [test_merge_owner_scope.py](test_merge_owner_scope.py) | 3 | Multi-tenant write-IDOR guard for the merge path (S0/S1/D1). |
| [test_merge_scope.py](test_merge_scope.py) | 13 | A push must cost what the slice costs, not what the database costs. |
| [test_migrations.py](test_migrations.py) | 74 | Tests for siftd storage migration paths. |
| [test_mmr.py](test_mmr.py) | 12 | Tests for MMR diversity reranking in search.py. |
| [test_mmr_focus.py](test_mmr_focus.py) | 1 | — |
| [test_model_names.py](test_model_names.py) | 7 | Tests for model name parsing. |
| [test_model_names_edges.py](test_model_names_edges.py) | 1 | — |
| [test_narrative.py](test_narrative.py) | 13 | Tests for siftd.serialization.narrative + conversations + json_fmt + format_registry. |
| [test_normalizers.py](test_normalizers.py) | 2 | Cross-format normalizer validation tests. |
| [test_op_route_parity.py](test_op_route_parity.py) | 7 | Contract tests: CLI Operation params must be accepted by their serve route. |
| [test_opencode_ingest.py](test_opencode_ingest.py) | 14 | OpenCode change detection through real ingest: what a re-run must notice. |
| [test_opening.py](test_opening.py) | 13 | The listing's opening: a harness's wrapping comes off before the cut (siftd.api.opening). |
| [test_output_common.py](test_output_common.py) | 36 | Tests for siftd.output.common — pure formatting helpers. |
| [test_output_format_registry.py](test_output_format_registry.py) | 1 | — |
| [test_output_formats.py](test_output_formats.py) | 133 | Tests for output format rendering: lists, search, detail, narrative. |
| [test_output_help.py](test_output_help.py) | 24 | Unit tests for siftd.output.help — the one help grammar. |
| [test_output_narrative.py](test_output_narrative.py) | 9 | — |
| [test_output_painted_bridge_edges.py](test_output_painted_bridge_edges.py) | 2 | — |
| [test_output_terminal.py](test_output_terminal.py) | 4 | Terminal policy as observed by help readers and stream-dimension callers. |
| [test_output_terminal_fmt.py](test_output_terminal_fmt.py) | 1 | — |
| [test_painted_bridge.py](test_painted_bridge.py) | 1 | — |
| [test_peek.py](test_peek.py) | 48 | Tests for the peek module. |
| [test_peek_follow.py](test_peek_follow.py) | 46 | Tests for peek follow mode: parsing, rendering, and hint extraction. |
| [test_pi_identity_preflight.py](test_pi_identity_preflight.py) | 57 | Disposable P1–P4 fixtures for the private Pi identity diagnostic. |
| [test_planner_stats.py](test_planner_stats.py) | 13 | Planner statistics are a maintained state, not something a user has to ask for (#80). |
| [test_plugin_discovery.py](test_plugin_discovery.py) | 30 | Tests for siftd.plugin_discovery module. |
| [test_portable_filenames.py](test_portable_filenames.py) | 1 | Every tracked path is a legal filename on every platform siftd ships to. |
| [test_preflight.py](test_preflight.py) | 12 | Unit tests for siftd.api.database preflight functions. |
| [test_pricing.py](test_pricing.py) | 11 | v11 pricing-as-reference: the pricing table is a projection of the version-controlled |
| [test_pricing_scope.py](test_pricing_scope.py) | 8 | The pricing caveat asks about the page, not the corpus. |
| [test_pricing_sync.py](test_pricing_sync.py) | 26 | Pricing sync (scripts/pricing_sync.py): models.dev -> src/siftd/data/pricing.toml. |
| [test_probe.py](test_probe.py) | 33 | Conservation probe (scripts/probe.py): native raw-file counts vs parse() output. |
| [test_progress.py](test_progress.py) | 5 | Tests for the ProgressEvent contract (domain/progress.py). |
| [test_progress_producers.py](test_progress_producers.py) | 7 | Public ingest, index, and pull progress streams against local fixtures. |
| [test_progress_view.py](test_progress_view.py) | 22 | What progress events leave on interactive terminals and plain streams. |
| [test_push_error_mapping.py](test_push_error_mapping.py) | 5 | I1 — push failures surface a structured, actionable error (client side). |
| [test_push_windowing.py](test_push_windowing.py) | 22 | HTTP push batching, progress, retry and capability negotiation. |
| [test_queries.py](test_queries.py) | 30 | Tests for storage/queries.py correctness and efficiency. |
| [test_query_files.py](test_query_files.py) | 25 | Tests for user-defined SQL query files with dual variable syntax. |
| [test_reader.py](test_reader.py) | 34 | Tests for siftd.peek.reader — session file reading utilities. |
| [test_reader_edges.py](test_reader_edges.py) | 3 | — |
| [test_readonly.py](test_readonly.py) | 21 | Tests for read-only database mode. |
| [test_receive.py](test_receive.py) | 18 | Tests for siftd db receive — create-or-merge from a source database. |
| [test_render_width.py](test_render_width.py) | 1 | Width-budgeted CLI listings must fit the terminal, even with wide data. |
| [test_resources.py](test_resources.py) | 16 | Tests for siftd.api.resources — adapter/query/formatter copy operations. |
| [test_rollup_delta.py](test_rollup_delta.py) | 45 | Delta-maintained rollups must equal what a full rebuild derives, row for row. |
| [test_row.py](test_row.py) | 14 | Tests for siftd.output.row — the shared row atom. |
| [test_safecall.py](test_safecall.py) | 6 | Tests for siftd.safecall — safe operations with structured error handling. |
| [test_scanner.py](test_scanner.py) | 30 | Tests for siftd.peek.scanner — session discovery utilities. |
| [test_schema_fixtures.py](test_schema_fixtures.py) | 7 | Parametrized upgrade tests: load every checked-in schema fixture, run open_database(), |
| [test_search.py](test_search.py) | 34 | Tests for search module. |
| [test_search_element_tags.py](test_search_element_tags.py) | 10 | WS2: filter-only search enumerates tagged elements; ranked hits carry tags. |
| [test_search_log.py](test_search_log.py) | 14 | Tests for search-log storage: search_events + search_opens side tables. |
| [test_search_render.py](test_search_render.py) | 12 | Tests for the painted search renderer (painted_bridge.render_search_block). |
| [test_search_rrf.py](test_search_rrf.py) | 26 | Slice-4 RRF hybrid engine: fusion, threshold rewire, fts normalization, degrade. |
| [test_search_scale.py](test_search_scale.py) | 8 | What a search costs, and what it must not start costing. |
| [test_search_serializer_drift.py](test_search_serializer_drift.py) | 5 | Anti-drift tests for search dataclass serialization. |
| [test_serialization_ingest_backfill.py](test_serialization_ingest_backfill.py) | 3 | Anti-drift tests for ingest/backfill result serialization. |
| [test_serialization_tags.py](test_serialization_tags.py) | 3 | — |
| [test_serve.py](test_serve.py) | 51 | Tests for siftd serve — HTTP team sync server. |
| [test_serve_app_edges.py](test_serve_app_edges.py) | 3 | — |
| [test_serve_auth_edges.py](test_serve_auth_edges.py) | 69 | — |
| [test_serve_auth_focus.py](test_serve_auth_focus.py) | 1 | — |
| [test_serve_auth_scopes.py](test_serve_auth_scopes.py) | 34 | Who reads, tags, pushes and pulls what under `[serve.auth]`'s scope lists, in every auth mode. |
| [test_serve_browser_login.py](test_serve_browser_login.py) | 11 | Browser auth-code+PKCE login surface. |
| [test_serve_client.py](test_serve_client.py) | 2 | Tests for the stdlib-only siftd-serve HTTP client. |
| [test_serve_client_auth.py](test_serve_client_auth.py) | 9 | Client-side auth wiring in serve/client.py. |
| [test_serve_client_edges.py](test_serve_client_edges.py) | 16 | — |
| [test_serve_compression.py](test_serve_compression.py) | 1 | The server gzips a large JSON body for a client that accepts it, and says so. |
| [test_serve_delegation.py](test_serve_delegation.py) | 19 | Tests for serve/delegation.py — generalized CLI-to-serve delegation policy. |
| [test_serve_delegation_edges.py](test_serve_delegation_edges.py) | 21 | — |
| [test_serve_delegation_wire.py](test_serve_delegation_wire.py) | 15 | Tests for wire-format expansion + parity between CLI op params and serve routes. |
| [test_serve_e2e_smoke.py](test_serve_e2e_smoke.py) | 50 | E2E smoke tests for the serve HTTP path. |
| [test_serve_fmt.py](test_serve_fmt.py) | 8 | Tests for siftd.serialization.serve_fmt — serve-side JSON renderers. |
| [test_serve_html_routes_edges.py](test_serve_html_routes_edges.py) | 8 | — |
| [test_serve_html_routes_stepup.py](test_serve_html_routes_stepup.py) | 9 | — |
| [test_serve_list_fields.py](test_serve_list_fields.py) | 8 | ``fields=id`` answers the conversation list with ids alone; ``omit=token_coverage`` drops that field and its read. |
| [test_serve_origin.py](test_serve_origin.py) | 10 | A server without sign-in answers its own pages and programs, not the page of another site. |
| [test_serve_push_concurrency.py](test_serve_push_concurrency.py) | 6 | A push must not own the server's event loop, and must not queue behind itself. |
| [test_serve_routes_edges.py](test_serve_routes_edges.py) | 24 | — |
| [test_serve_routes_stepup.py](test_serve_routes_stepup.py) | 8 | — |
| [test_serve_swiss_shell.py](test_serve_swiss_shell.py) | 85 | Serve-lane tests for the Swiss shell + folio/stub routes (Phase B slice 1). |
| [test_serve_tags_visible.py](test_serve_tags_visible.py) | 2 | Route test: GET /api/v1/tags?visible=activity enriches with the activity spark. |
| [test_serve_ui.py](test_serve_ui.py) | 36 | Tests for the prebuilt web UI: its static host and the row data it asks for. |
| [test_serve_wave2.py](test_serve_wave2.py) | 15 | Routes the web UI's atlas and X-Ray read: per-turn metrics, the atlas, related, files and an unlogged search. |
| [test_serve_workspace_detail_route.py](test_serve_workspace_detail_route.py) | 3 | Route test for GET /api/v1/workspaces/{id} (workspace-detail Operation). |
| [test_serve_workspaces_view.py](test_serve_workspaces_view.py) | 7 | Serve-lane smoke for the Swiss Workspaces view (master ledger + detail). |
| [test_sessions.py](test_sessions.py) | 28 | Tests for live session tracking and pending tag storage. |
| [test_shell_categorization.py](test_shell_categorization.py) | 7 | Tests for categorize_shell_command — pure function with 15 categories. |
| [test_slice.py](test_slice.py) | 16 | Tests for siftd db slice — filtered database export. |
| [test_sql_helper_hygiene.py](test_sql_helper_hygiene.py) | 16 | H4: SQL helper hygiene — table and column allowlist tests. |
| [test_stats_cache.py](test_stats_cache.py) | 11 | Tests for stats serialization and the process-local stats cache. |
| [test_stats_tier.py](test_stats_tier.py) | 12 | The statistics sweep reads the derived tier; these pin what that must not change. |
| [test_stats_usage_owner_scope.py](test_stats_usage_owner_scope.py) | 5 | Owner-scoping regression tests for the /stats usage breakdowns. |
| [test_status.py](test_status.py) | 17 | Contract tests for the status vocabulary (output/status.py). |
| [test_storage.py](test_storage.py) | 99 | Tests for siftd storage layer coverage. |
| [test_store_preamble.py](test_store_preamble.py) | 3 | A response that precedes every prompt is stored with no parent, not dropped. |
| [test_surface_deprecations.py](test_surface_deprecations.py) | 13 | What 0.18.0 removes says so where it is used, and what stays says nothing. |
| [test_sync.py](test_sync.py) | 82 | Tests for siftd.api.sync — sync protocol utilities. |
| [test_sync_e2e.py](test_sync_e2e.py) | 12 | End-to-end sync tests: db send → db receive with real subprocesses. |
| [test_sync_http_streaming.py](test_sync_http_streaming.py) | 20 | Tests for Y3: HTTP streaming for sync push and pull. |
| [test_sync_progress.py](test_sync_progress.py) | 11 | Progress events from push and pull, including real HTTP request bodies sent to a fake peer. |
| [test_sync_transport.py](test_sync_transport.py) | 15 | Tests for SSH transport in siftd.api.sync using FakeSSH. |
| [test_table.py](test_table.py) | 17 | Tests for siftd.output.table — the one width-budgeted painted table. |
| [test_tag_activity_enrichment.py](test_tag_activity_enrichment.py) | 3 | Fidelity-gated tag activity enrichment (api.tags.list_tags + 'activity' tag). |
| [test_tag_pins.py](test_tag_pins.py) | 8 | Tag pins: owner-scoped pin state, idempotent writes, the pinned flag surfaced |
| [test_tags_index_kinds.py](test_tags_index_kinds.py) | 7 | WS5: web tags index surfaces element-kind breakdown, quiet for conv-only tags. |
| [test_tags_temporal.py](test_tags_temporal.py) | 5 | Tests for list_tags temporal filtering. |
| [test_target_ref.py](test_target_ref.py) | 27 | Tests for TargetRef — the unified parse → resolve → alias tag-target layer. |
| [test_temporal_weighting.py](test_temporal_weighting.py) | 17 | Tests for temporal weighting in search.py. |
| [test_terminal_bg.py](test_terminal_bg.py) | 11 | OSC 11 coverage at the parser, tty exchange, and real CLI help boundaries. |
| [test_theme.py](test_theme.py) | 4 | Palette role invariants and the selectable Day, Night, Obsidian and Nord identities. |
| [test_theme_contrast.py](test_theme_contrast.py) | 3 | Contrast ratchet for the bath palettes — APCA Lc, not WCAG. |
| [test_theme_tokens.py](test_theme_tokens.py) | 1 | The terminal's copied tokens track the Sieve UI's light/dark colours. |
| [test_tool_alias_upgrade.py](test_tool_alias_upgrade.py) | 4 | A declared tool alias takes over from the self-alias an earlier ingest created. |
| [test_tool_presenters.py](test_tool_presenters.py) | 39 | Tests for painted bridge tool-specific presenters and fidelity integration. |
| [test_transcript_tags.py](test_transcript_tags.py) | 3 | WS3: element tag chips in CLI conversation-detail transcripts. |
| [test_turn_fold.py](test_turn_fold.py) | 40 | One fold from stored events to turns, and the preamble made visible on every read surface. |
| [test_turn_metrics.py](test_turn_metrics.py) | 9 | Per-turn metrics on the conversation detail (``visible=metrics``): time, context, cost and calls per turn. |
| [test_unified_search.py](test_unified_search.py) | 20 | Tests for unified search command with auto-selection. |
| [test_upgrade_reads.py](test_upgrade_reads.py) | 18 | Reads must work on a database the current build has never written. |
| [test_usage_read_sites.py](test_usage_read_sites.py) | 7 | Read-site regressions for the S2 rollup re-point (api.stats). |
| [test_usage_rollup.py](test_usage_rollup.py) | 10 | Tests for the usage_by_conv_model rollup — the keystone derived tier. |
| [test_usage_rollup_cache.py](test_usage_rollup_cache.py) | 6 | v10 cache-coherence: the rollup folds Anthropic cache tokens into the usage |
| [test_usage_tool_lifecycle.py](test_usage_tool_lifecycle.py) | 12 | Raw harness fixture answers through the CLI's storage lifecycle. |
| [test_vector_loader.py](test_vector_loader.py) | 45 | S3 — vector loader, candidate masking, cache safety, determinism. |
| [test_version_skew.py](test_version_skew.py) | 4 | Slices travel between releases, so a merge may not assume anything about them. |
| [test_whole_archive_reads.py](test_whole_archive_reads.py) | 5 | A whole-archive ask reads each table once, and gives the answer the per-row reads give. |
| [test_wire_form_roundtrip.py](test_wire_form_roundtrip.py) | 32 | Round-trip tests for the wire-form deserializers. |
| [test_workspace_detail.py](test_workspace_detail.py) | 7 | Behavioral tests for the workspace-detail Operation (api.stats.workspace_detail). |
| [test_workspace_detail_idor.py](test_workspace_detail_idor.py) | 4 | COMMIT-A correctness/security tests for workspace_detail. |
| [test_workspace_identity.py](test_workspace_identity.py) | 12 | Tests for workspace identity via git remote. |
| [test_workspace_pins.py](test_workspace_pins.py) | 9 | Workspace pins + list sort: owner-scoped pin state, idempotent writes, the |
| [test_workspaces_master.py](test_workspaces_master.py) | 5 | Base-lane tests for the Workspaces master list + detail cost honesty. |
| [test_workspaces_ulid_identity.py](test_workspaces_ulid_identity.py) | 2 | Workspaces are ULID-first in the read API. |

### `tests/adapters/`

| File | Tests | Summary |
|------|-------|---------|
| [adapters/test_aider.py](adapters/test_aider.py) | 23 | Tests for Aider adapter. |
| [adapters/test_aider_edges.py](adapters/test_aider_edges.py) | 1 | — |
| [adapters/test_antigravity_cli.py](adapters/test_antigravity_cli.py) | 54 | Tests for Antigravity CLI adapter. |
| [adapters/test_assembly.py](adapters/test_assembly.py) | 62 | The shared assembler places every record and accounts for every one. |
| [adapters/test_chatgpt_web.py](adapters/test_chatgpt_web.py) | 4 | Web adapter contracts, ChatGPT tree order, and named loss accounting. |
| [adapters/test_claude_code.py](adapters/test_claude_code.py) | 45 | Tests for Claude Code adapter. |
| [adapters/test_claude_code_edges.py](adapters/test_claude_code_edges.py) | 1 | — |
| [adapters/test_claude_web.py](adapters/test_claude_web.py) | 7 | Claude web mirror decoding, branch selection, and loss accounting. |
| [adapters/test_codex_cli.py](adapters/test_codex_cli.py) | 62 | Tests for the Codex CLI adapter. |
| [adapters/test_contract.py](adapters/test_contract.py) | 42 | The adapter contract: versions, optional hooks, derivation, drop-ins, template. |
| [adapters/test_copilot_cli.py](adapters/test_copilot_cli.py) | 33 | Tests for Copilot CLI adapter. |
| [adapters/test_gemini_web.py](adapters/test_gemini_web.py) | 4 | Gemini mirror decoding preserves searchable text and counts unlinked activity. |
| [adapters/test_golden.py](adapters/test_golden.py) | 1 | Parametrized golden-fixture tests for adapter parse() contracts. |
| [adapters/test_infra.py](adapters/test_infra.py) | 13 | Tests for adapter infrastructure: validation, registry, SDK utilities. |
| [adapters/test_jsonl_edges.py](adapters/test_jsonl_edges.py) | 3 | — |
| [adapters/test_opencode.py](adapters/test_opencode.py) | 28 | Tests for the OpenCode adapter: the decoder, the row reader, the content revision, and peek's deferral. |
| [adapters/test_peek_projection.py](adapters/test_peek_projection.py) | 22 | Peek built from the assembler: the projection's own contract, and claude_code's hooks over it. |
| [adapters/test_pi_agent.py](adapters/test_pi_agent.py) | 3 | Tests for Pi Agent adapter. |
| [adapters/test_pi_agent_decoding.py](adapters/test_pi_agent_decoding.py) | 34 | Pi Agent decoding: each test names the placement or conversion it pins, and the defect it replaces. |
| [adapters/test_pi_agent_edges.py](adapters/test_pi_agent_edges.py) | 2 | — |
| [adapters/test_registry_edges.py](adapters/test_registry_edges.py) | 5 | — |
| [adapters/test_sdk_edges.py](adapters/test_sdk_edges.py) | 8 | — |
| [adapters/test_validation.py](adapters/test_validation.py) | 15 | Tests for adapter signature validation (H16). |
| [adapters/test_vscode.py](adapters/test_vscode.py) | 37 | Tests for VSCode adapter. |

### `tests/architecture/`

| File | Tests | Summary |
|------|-------|---------|
| [architecture/test_acceptance_collected.py](architecture/test_acceptance_collected.py) | 1 | Every prysk acceptance file is collected, wherever the checkout lives. |
| [architecture/test_byte_formatting.py](architecture/test_byte_formatting.py) | 2 | Detect literal power-of-1024 divisors in CLI and doctor code. |
| [architecture/test_content_index_pairing.py](architecture/test_content_index_pairing.py) | 5 | Every writer of ``event_content`` is declared, and each names the function that writes its index. |
| [architecture/test_contracts.py](architecture/test_contracts.py) | 9 | CLI behavior contract tests. |
| [architecture/test_csp_fitness.py](architecture/test_csp_fitness.py) | 6 | CSP fitness functions (T1 + T2 of docs/dev/serve-browser-testing.md). |
| [architecture/test_dedup_cardinality.py](architecture/test_dedup_cardinality.py) | 2 | A `"file"`-strategy adapter yields at most one conversation per source. |
| [architecture/test_default_index_resolution.py](architecture/test_default_index_resolution.py) | 3 | The configured embeddings index is reached through the pairing resolver; the sites that name it are enumerated. |
| [architecture/test_docs_surface.py](architecture/test_docs_surface.py) | 4 | User-facing documentation surface stays indexed, link-valid, and faithful to the CLI. |
| [architecture/test_doctor_imports.py](architecture/test_doctor_imports.py) | 2 | Doctor checks reach what siftd.embeddings re-exports through the package. |
| [architecture/test_event_order.py](architecture/test_event_order.py) | 3 | One definition of event order; every reader that orders events asks it. |
| [architecture/test_exceptions.py](architecture/test_exceptions.py) | 4 | Every custom exception joins the taxonomy or is explicitly allowlisted. |
| [architecture/test_hard_rules.py](architecture/test_hard_rules.py) | 32 | Static code analysis tests for architectural invariants. |
| [architecture/test_imports.py](architecture/test_imports.py) | 6 | Test import dependency rules to enforce layered architecture. |
| [architecture/test_lower_layers_dont_print.py](architecture/test_lower_layers_dont_print.py) | 2 | Detect direct `print(...)` calls in non-presentation packages. |
| [architecture/test_prefix_resolution.py](architecture/test_prefix_resolution.py) | 2 | One function spells the id-prefix predicate; every resolver asks it. |
| [architecture/test_price_resolution.py](architecture/test_price_resolution.py) | 5 | Which price a response gets is decided in one place; the sites that read `pricing` are enumerated. |
| [architecture/test_readonly_opens.py](architecture/test_readonly_opens.py) | 3 | A read-only open derives immutability from the medium. It does not assert it. |
| [architecture/test_replacement_carry.py](architecture/test_replacement_carry.py) | 10 | A conversation replacement is answerable to one list of what it must carry. |
| [architecture/test_rollback_is_one_door.py](architecture/test_rollback_is_one_door.py) | 2 | Every rollback in the ingest loop goes through `_rollback`. |
| [architecture/test_serve_config_declared.py](architecture/test_serve_config_declared.py) | 2 | Every `serve.*` config key the code reads is declared in the config schema. |
| [architecture/test_serve_route_access.py](architecture/test_serve_route_access.py) | 6 | Every serve route is classed, and every data read it makes goes through the one owner door. |
| [architecture/test_shared_mechanics.py](architecture/test_shared_mechanics.py) | 2 | One module in `tests/architecture/` locates the source tree; the rest import it. |
| [architecture/test_status_vocabulary.py](architecture/test_status_vocabulary.py) | 2 | Detect direct print calls whose leading literal spells a status prefix. |
| [architecture/test_timestamp_converters.py](architecture/test_timestamp_converters.py) | 2 | `dateparse` is the only module that turns a timestamp string into a datetime. |
| [architecture/test_timestamps.py](architecture/test_timestamps.py) | 2 | Every timestamp an adapter emits carries a UTC designator. |
| [architecture/test_tool_aliases.py](architecture/test_tool_aliases.py) | 3 | Raw tool names reach canonical `category.action` forms, or are listed as not doing so. |
| [architecture/test_turn_fold.py](architecture/test_turn_fold.py) | 5 | One fold from events to turns; the places that ask "which events are prompts" are enumerated. |
| [architecture/test_vector_decoding.py](architecture/test_vector_decoding.py) | 1 | The embeddings index's vectors are decoded in one place: the loader, and the sidecar that mirrors it. |

### `tests/cli/`

| File | Tests | Summary |
|------|-------|---------|
| [cli/test_cli.py](cli/test_cli.py) | 31 | CLI smoke tests — verify commands parse and run without import errors. |
| [cli/test_cli_errors.py](cli/test_cli_errors.py) | 8 | The main() taxonomy backstop: SiftdError renders clean, never a traceback. |
| [cli/test_cli_pipe.py](cli/test_cli_pipe.py) | 4 | Exercise the CLI's real EPIPE and interruption backstops. |
| [cli/test_cmd_embed.py](cli/test_cmd_embed.py) | 15 | CLI tests for 'siftd embed' — build / rebuild / status / error surfaces. |
| [cli/test_cmd_peek.py](cli/test_cmd_peek.py) | 41 | Tests for siftd peek command (cmd_peek). |
| [cli/test_cmd_search.py](cli/test_cmd_search.py) | 30 | Integration tests for 'siftd search' semantic search CLI. |
| [cli/test_data.py](cli/test_data.py) | 105 | Tests for siftd data CLI commands (ingest, backfill, migrate, doctor, copy). |
| [cli/test_db.py](cli/test_db.py) | 58 | Tests for siftd db namespace commands. |
| [cli/test_embed_status_render.py](cli/test_embed_status_render.py) | 3 | Rendering tests for 'siftd embed --status' without loading an embedding model. |
| [cli/test_export_cli.py](cli/test_export_cli.py) | 15 | Tests for siftd cli export — cmd_export and build_export_parser. |
| [cli/test_filter_args.py](cli/test_filter_args.py) | 4 | Tests for the shared CLI filter argument group. |
| [cli/test_id_cmd.py](cli/test_id_cmd.py) | 19 | Tests for 'siftd id' command - ULID classification. |
| [cli/test_ingest_ledger.py](cli/test_ingest_ledger.py) | 15 | The ledger at ingest: counts reach IngestStats, and `siftd ingest` says so only when nonzero. |
| [cli/test_ingest_reparse.py](cli/test_ingest_reparse.py) | 38 | ``siftd ingest --reparse`` through the argparse layer. |
| [cli/test_install.py](cli/test_install.py) | 33 | Tests for 'siftd install plugin' and 'siftd install skill' commands. |
| [cli/test_lane_grouping.py](cli/test_lane_grouping.py) | 7 | Tests for the lane-grouped top-level help (CLI UX audit, presentation slice). |
| [cli/test_meta.py](cli/test_meta.py) | 18 | Tests for siftd.cli.meta command handlers. |
| [cli/test_query_anchor_window.py](cli/test_query_anchor_window.py) | 37 | Tests for anchor + window axes on siftd show <id>. |
| [cli/test_query_noembed.py](cli/test_query_noembed.py) | 6 | Additional no-embed tests for siftd.cli.query branches. |
| [cli/test_report.py](cli/test_report.py) | 6 | Tests for `siftd report` — the canonical named-SQL runner. |
| [cli/test_search_around_argparse.py](cli/test_search_around_argparse.py) | 25 | Argparse-layer tests for siftd search --around and --turns flags. |
| [cli/test_search_history_argparse.py](cli/test_search_history_argparse.py) | 14 | Argparse-layer + behavior tests for siftd search --history. |
| [cli/test_search_noembed.py](cli/test_search_noembed.py) | 27 | Non-embeddings tests for siftd.cli.search command paths. |
| [cli/test_serve_cli.py](cli/test_serve_cli.py) | 15 | Tests for siftd cli serve — cmd_serve startup logic and build_serve_parser. |
| [cli/test_sessions_cli.py](cli/test_sessions_cli.py) | 4 | Tests for siftd.cli.sessions handlers. |
| [cli/test_show.py](cli/test_show.py) | 6 | Tests for `siftd show` — the canonical conversation reader. |
| [cli/test_show_argparse.py](cli/test_show_argparse.py) | 21 | CLI-layer argparse tests for anchor + window flags on siftd show <id>. |
| [cli/test_show_smart_routing.py](cli/test_show_smart_routing.py) | 7 | Phase 4: smart-routing of `siftd show <id>` between conversations and events. |
| [cli/test_show_tools.py](cli/test_show_tools.py) | 6 | — |
| [cli/test_tags.py](cli/test_tags.py) | 76 | Tests for siftd tag CLI command (apply, remove, list, rename, delete). |
| [cli/test_update_check_isolation.py](cli/test_update_check_isolation.py) | 1 | Routine CLI calls must not start background update checks in the test suite. |
| [cli/test_upgrade.py](cli/test_upgrade.py) | 21 | Tests for siftd upgrade command and version check. |

### `tests/fetch/`

| File | Tests | Summary |
|------|-------|---------|
| [fetch/test_claude_import.py](fetch/test_claude_import.py) | 4 | Claude export recognition, mirror writes, and CLI-to-database replacement. |
| [fetch/test_gemini_import.py](fetch/test_gemini_import.py) | 10 | Synthetic Gemini import, prompt normalization, HTML responses, and log ordering. |
| [fetch/test_import.py](fetch/test_import.py) | 15 | Explicit export recognition, provider dispatch, and CLI-to-database import. |
| [fetch/test_mirror.py](fetch/test_mirror.py) | 12 | Mirror snapshot ordering, log union, path safety, and lazy paths. |

### `tests/snapshots/`

| File | Tests | Summary |
|------|-------|---------|
| [snapshots/test_help.py](snapshots/test_help.py) | 5 | Snapshot tests for CLI help output stability. |
<!-- gen:end -->
