# siftd (clean rebuild)

Personal LLM session capture and analytics built on 6 standalone libraries:
`capvault` (raw capture vault), `harnesslog` (8 log decoders + `Follower`),
`ftsvec` (SQLite FTS5 + CAS vectors), `surveysheet` (2-D atlas + incremental neighbours),
`faces` (typed CLI/HTTP/MCP surface), and `ratchets` (architecture tests).

## Architecture

Durable state is separated from the disposable SQLite index:
- **Durable:** `vault/` (`capvault`), `annotations/<device>.jsonl` (per-device append-only edge log), `vectors/` (`ftsvec.VectorStore`), optional read-only legacy v16 `siftd.db`.
- **Disposable:** `index.db` — SQLite catalog + pure folds + `ftsvec` `searchidx_*` + `surveysheet` `atlas_cache`. Rebuilt cleanly via staging DB + atomic swap (`finalize_and_swap_index`, `DELETE` journal mode, `index.db.lock` + pre-swap annotation replay).

```
src/siftd/
├── ids.py          # Deterministic URL-safe slash-free IDs (s_/e_/w_) + canonical sln refs
├── paths.py        # XDG paths (vault, annotations, vectors, index.db, legacy siftd.db)
├── config.py       # ~/.config/siftd/config.toml loader/writer
├── pricing.py      # pricing.toml loader + exact (model, serving) -> (model, creator) -> None rules
├── annotations.py  # Per-device append-only annotations.jsonl + commutative LWW fold
├── data/           # pricing.toml (lifted verbatim)
├── capture/        # capvault + harnesslog collector envelope, flock -s vault.json sync, erase
├── legacy/         # Read-only v16 siftd.db -> harnesslog models (exact pre-v13 NULL-sequence order)
├── index/          # schema.py (locked), pure folds, rebuild/swap, read-only query API
├── peek/           # Live session introspection via public harnesslog.Follower / Cursor ONLY
├── surface/        # faces.Op / Faces catalog, painted>=0.15.0 renderers, MCP stdio
├── cli/            # Thin CLI entrypoint (`siftd = "siftd.cli:main"`)
└── serve/          # Litestar JSON API (13 Sieve routes + health + /auth/config) + auth.py + ui_static.py + static/oidc.js
ui/                 # Sieve web frontend (Exact, untouched); served via `siftd serve --ui ui/dist`
specs/              # Spock formal protocol specs (`./dev spec`)
```

## Non-negotiable invariants (enforced by `tests/architecture/` + `specs/`)

- **Acyclic 8-layer DAG** (`ratchets.layers`): `core` <- `capture`/`legacy`/`peek` <- `index` <- `surface` <- `serve`/`cli`.
- **Single-door SQLite opens:** only `siftd.index.schema` (and read-only `siftd.legacy.reader`) call `sqlite3.connect`. `cli`, `serve`, `surface`, `peek`, and `capture` never import `sqlite3`.
- **Single-door auth:** `siftd.serve.auth` is lifted verbatim; only it reads `request.user`/`caller()`. Every data route in `serve/routes.py` calls `owner_filter(request, Access.READ | Access.ANNOTATE)` and stays in `tests/architecture/test_serve_routes.py`.
- **Zero decoder internals in `peek`:** use only public `harnesslog` (`Follower`, `Cursor`, `discover`, `open_file`, `assemble`, `harnesslog.decoders.HARNESSES`).
- **`painted>=0.15.0` color discipline:** print only via `siftd.surface.render.print_rendered()`, which passes explicit `no_color=not use_ansi` to `painted.print_block`.
- **Size ceilings:** <= 650 code lines/file, <= 6,500 total `src/siftd/` code lines.
- **Dropped permanently in this rebuild:** htmx/HTML UI (`--format html`, `html_*`, `siftd.css`, `auth.js`, `enhance.js`), SSH/inbox/push/pull/merge/slice sync (`asyncssh`), drop-in adapters/formatters, v1 `parse()`, web fetch/imports, `install`/`upgrade`/`skill_gen`/`plugin/`/`backfill`/`id`/`register`/`session-id`, legacy search tuning knobs (`--recall`, `--mmr-lambda`, `--recency*`, `--threshold`, `--select first`).

## Development

```bash
./dev lint           # ty + ruff
./dev test           # Base pytest lane (incl. Hypothesis)
./dev test-serve     # Serve lane (Litestar + auth + routes)
./dev test-embed     # Embeddings lane
./dev spec           # Spock formal specs in specs/
./dev hygiene        # Advisory structural readability scan (codehygiene, non-blocking)
./dev check          # Lint + ratchets arch + tests + Spock specs
./dev check --all    # ...plus serve, embed, slow lanes
./dev ui             # Build Sieve web UI in ui/
```

## Before you're done

1. Run `./dev check` (and `./dev test-serve` when touching `serve/`).
2. Commit all changes cleanly on your branch/workspace.
