# siftd (clean rebuild)

Personal LLM session capture and analytics built on 6 standalone libraries:
`rawcask` (raw capture vault), `harnesslog` (9 log decoders + `Follower`),
`ftsvec` (SQLite FTS5 + CAS vectors), `platmap` (2-D atlas + incremental neighbours),
`faceplate` (typed CLI/HTTP/MCP surface), and `archpin` (architecture tests).

## Architecture

Durable state is separated from the disposable SQLite index:
- **Durable:** `vault/` (`rawcask`), `annotations/<device>.jsonl` (per-device append-only edge log), `vectors/` (`ftsvec.VectorStore`), and until `siftd db import` has taken it in, a read-only legacy v16 `siftd.db` with its `embeddings.db`. On a server, `accounts/<account>/{vault,annotations}`: one folder a person.
- **Disposable:** `index.db` — SQLite catalog + pure folds + `ftsvec` `searchidx_*` + `platmap` `atlas_cache`. A full rebuild goes through a staging DB + atomic swap (`finalize_and_swap_index`, `DELETE` journal mode, `index.db.lock` + pre-swap annotation replay); `siftd ingest` updates it in place for changed sources (`update_index`, same lock, hot-journal recovery, modelled in `specs/index_inplace.spock`) and must equal a full rebuild.

```
src/siftd/
├── ids.py          # Deterministic URL-safe slash-free IDs (s_/e_/w_) + canonical sln refs
├── paths.py        # XDG paths (vault, annotations, vectors, index.db, legacy siftd.db and embeddings.db)
├── config.py       # ~/.config/siftd/config.toml loader/writer
├── keys.py         # Every key of config.toml, with its kind, meaning and default: the one list
├── pricing.py      # pricing.toml loader + exact (model, serving) -> (model, creator) -> None rules
├── annotations.py  # Per-device append-only annotations.jsonl (tags, and what is in which project) + commutative LWW fold
├── data/           # pricing.toml (lifted verbatim)
├── capture/        # rawcask + harnesslog collector envelope, host.py (what git says of the folder), flock -s vault.json sync, erase
├── legacy/         # Read-only v16 siftd.db, or its rows in the vault -> harnesslog models (exact pre-v13 NULL-sequence order); embeddings.db -> vectors by content
├── index/          # schema.py (locked), pure folds and rules (projects.py: which project a conversation is in), reading.py (logs, in a process of its own), rebuild/swap, in-place update, read-only query API
├── peek/           # Live session introspection via public harnesslog.Follower / Cursor ONLY
├── surface/        # faceplate.Op / Faces catalog, painted>=0.15.0 renderers, MCP stdio
├── cli/            # Thin CLI entrypoint (`siftd = "siftd.cli:main"`)
└── serve/          # Litestar JSON API (what the web UI reads, tags, projects, erasures, push and pull, health, /auth/config) + auth.py + ui_static.py + static/oidc.js
ui/                 # Sieve web frontend (Exact); `./dev ui` builds it into src/siftd/serve/page (git ignores it), which `siftd serve` serves
specs/              # Spock formal protocol specs (`./dev spec`)
```

## Non-negotiable invariants (enforced by `tests/architecture/` + `specs/`)

- **Acyclic 8-layer DAG** (`archpin.layers`): `core` <- `capture`/`legacy`/`peek` <- `index` <- `surface` <- `serve`/`cli`.
- **Single-door SQLite opens:** only `siftd.index.schema` (and read-only `siftd.legacy.reader`) call `sqlite3.connect`. `cli`, `serve`, `surface`, `peek`, and `capture` never import `sqlite3`.
- **Single-door auth:** only `siftd.serve.auth` reads `request.user`/`caller()`. A server is one pool: `owner_filter(request, Access.READ | ANNOTATE | PROJECT | ERASE | SYNC)` refuses who may not, and hands back an owner: the one the client asked to filter by, the caller (`SYNC`, and `PROJECT`, an admin too), or whose conversations the caller may erase (`ERASE`, None for an admin). Without sign-in, `serve/origin.py` turns away what another site's page sends, in front of every route. Every data route in `serve/` calls it and stays in `tests/architecture/test_serve_routes.py`.
- **Accounts never meet:** the index of a server is the disjoint union of what each account's would be (`test_accounts_are_a_disjoint_union`). Every rule about sessions, tags, erasures, folders and lineage is asked within one account.
- **A log that cannot be read costs only itself, and is said each time:** whoever makes the index reads logs through `siftd.index.reading.LogReader`, a process of its own with a limit of time and memory, never with `decode_vault_source`. What becomes of a log is a row of `source_ledger`. If something was erased from it, nothing else stands in for it: another copy could still say that. What says something of all logs (tags, erasures) hides the account, or stops the run; so does what ails the machine.
- **One rule says which project a conversation is in:** `siftd.index.projects.place_all`, for a rebuild, an update, a word said on the spot, what runs now, and a push. `project_by` says by what it is known; only what is `KNOWN` is more than a guess, and the name of a path alone never makes it that. No tag decides it, nor what a server is sent.
- **Zero decoder internals in `peek`:** use only public `harnesslog` (`Follower`, `Cursor`, `discover`, `open_file`, `assemble`, `harnesslog.decoders.HARNESSES`).
- **`painted>=0.15.0` color discipline:** print only via `siftd.surface.render.print_rendered()`, which passes explicit `no_color=not use_ansi` to `painted.print_block`.
- **Dropped for good** (`siftd.api.compat` on 0.17 tells users): the HTMX/HTML UI (`--format html`, `html_*`, `siftd.css`, `auth.js`, `enhance.js`); sync over SSH and to a local path (`asyncssh`, inbox, `db send`/`receive`/`process`/`sync-status`); `db merge`/`slice`; drop-in adapters and formatters, v1 `parse()`; `report`, `adapters`, `copy`, `backfill`, `id`, `register`, `session-id`; the plugin, with its hooks and slash commands, and the generator of both; search tuning knobs (`--recall`, `--mmr-lambda`, `--recency*`, `--threshold`, `--select first`).

## Push and pull

`capture/exchange.py` compares two copies of each log, sends what the other side lacks, and stages the chunks it is read with first; `capture/wire.py` is its JSON. `surface/remote.py` is a server seen from a machine, `surface/sync_desk.py` and `serve/sync_routes.py` the server's end. Modelled in `specs/multi_device_sync.spock`, `specs/chosen_push.spock`, `specs/said_projects.spock` and `specs/whose_word.spock`, and held by `ExchangeMachine`.

- **A log about one session grows at its end; the tag and erasure logs are sets of lines.** A server may hold some of the lines, so no copy of these is compared by its length.
- **What is said of a session goes where its log goes, and where it already is.** Never decide what to send of an erasure by the index: an erased session is not in it.
- **A push sends nothing on a guess:** without `push` in the config, or for a session whose project is not known (`KNOWN`), it says so.
- **A server for some projects hears the name of no other,** not in a rule, nor in a line that takes back, nor of a conversation that moved (`Chosen.may_hear`). Of what it knows and is in another by now it hears just that. A machine says it itself, in its own log and as of the word that it goes by, whoever's that is (`_words_for`), so the server derives the project that a conversation is in here, or none.
- **Nor has it a say in what it is sent** (`test_a_server_never_widens_what_it_is_sent`): what it says of projects is not taken in, nor anything in this machine's name once this machine has a log of its own, nor more of a log that is here from elsewhere.
- **Whose word a log is, is noted, and what is noted is pushed to nobody** (`vault/devices/<device>/received.jsonl`, `received_logs`). What a server for some projects gave is no witness, comes after every other copy, and does not count with one. It erases only what it was sent, and nobody erases what a machine has yet to capture. Its words are kept by the name that config.toml gives it (`words_of`), never by what it calls itself.
- **Take nothing on trust that comes in.** What a store takes in, it can read afterwards, or it refuses (`test_no_parcel_leaves_a_store_that_cannot_be_read`).

## Erasing

`surface/erase.py`, for the command and the server alike: every copy of a conversation's log, and those that come in later. On a server its owner may, and whoever has one of the `admin_scopes`; the head of the record's reason says who (`by "ada": …`).

## Not carried over yet (returning in a new shape)

Cut to get the rebuild small; these come back later, not in 0.18, as thin compositions of the libraries, not as the old subsystems:

- **Web chat imports** (Claude, ChatGPT, Gemini Apps), from export files; the design is `docs/dev/web-chats.md` on the branch `web-chats`. Reading the sites with the browser's cookies through `jarlift` breaks the terms of Claude's and ChatGPT's.
- **The search log:** which searches ran and which results were opened. With no tuning knobs, it is how the default ranking is judged.
- **Prices that update themselves** from models.dev; before that, a new price has to work out anew only the costs it changes, and a conversation keeps the price of its day.
- Decoders that users add themselves, through `harnesslog`.

## Size is advisory

There is no line-count limit. `./dev hygiene` reports code lines per layer and the largest files as information. Never shorten code to hit a number: lines stay within 120 columns (`ruff format`, E501 enforced), and a function that is hard to read gets split, not packed.

## Tests

The suite grows by kind, never by accretion. `tests/architecture/test_test_shape.py` blocks on kinds, never on counts or sizes.

- **Kinds:** Hypothesis properties for pure logic, one `RuleBasedStateMachine` per durable subsystem (`STATEFUL`), wire and edge examples, and the `tests/verify/` gates. Prefer a property, or a new rule on the existing model, over another example.
- **Where a test goes:** into the existing file of its kind. The file set is pinned (`ROSTER`); a new file is a reviewed edit there.
- **New module:** the owner classifies it `PURE` or `SHELL` (until then it is pending); say which you would pick and why. A `PURE` module names its property in `PROPERTY_FOR`; `NO_PROPERTY_YET` lists the properties still owed.
- **Public names only:** tests never import, reach, or patch a private siftd module or name (`_x`). Existing exceptions are pinned in `PRIVATE_REACH`.
- **Allowlists only shrink:** growing one is a reviewed edit with a `why`; an entry that no longer matches anything (a paid debt) is pending until the owner deletes it.
- **A found defect is a strict xfail:** record it as `@pytest.mark.xfail(strict=True, reason=...)` on the property that finds it; never weaken the property or skip it. `KNOWN_FAILURES` pins each by test with its reason as the `why`, and `SKIPS` every skip. The fix turns it into an XPASS, which fails until the mark goes.
- **Mutation testing judges the tests:** `./dev mutate` (mutmut, PURE modules only) is the judge of whether a property really tests its module.
- **Survivors are a worklist, never a percentage target:** a surviving mutant names a behaviour no test pins; never chase a score.
- **Slow, on demand:** it is not part of `./dev check`; run it after changing a PURE module or its property.
- **Perf budgets are on scaling shape, never on time:** `./dev perf` builds a seeded corpus at two sizes and bounds how each cost (SQL statements, peak allocation, index bytes) grows between them (`scripts/perf_budgets.toml`). A budget that fails is a finding, never a threshold to loosen; a `known_failure` mark records a gap, and the owner removes it once the budget is met. About two minutes, not part of `./dev check`; run it after changing capture, rebuild or a read path.
- **`tests/architecture/` is a gate, and only the owner edits it:** feature work never touches it, not even to shrink a list after paying a debt. Surface the change you need (which entry, why) and leave the edit to review. Every architecture rule ships with a planted violation (`PLANTED`) that proves it bites.
- **Two lanes:** what you can fix without touching the gate fails `./dev check`. What only the owner's edit can settle (a paid debt, a new module, a new known failure or skip) is pending: a `PENDING OWNER EDIT` warning in `./dev check` (`-v` shows it), a failure in the review lane (`SIFTD_GATE_REVIEW=1`), which is the merge gate. `./dev review` lists the pending items, one line each, for the owner.
- **Gate paths are the owner's:** `tests/architecture/`, `dev`, the check, lint, test, review, mutate and perf scripts, `scripts/lib/`, `AGENTS.md`, `CLAUDE.md`, any `conftest.py`, and the pytest, ruff, ty, mutmut and hypothesis tables of `pyproject.toml` (`GATE_PATHS` and `GATE_TABLES` in `scripts/review.sh`). `./dev review` lists every one your branch changes.

## Development

```bash
./dev lint           # ty + ruff check + ruff format --check
./dev test           # Base pytest lane (incl. Hypothesis)
./dev test-serve     # Serve lane (Litestar + auth + routes)
./dev test-embed     # Embeddings lane
./dev spec           # Spock formal specs in specs/
./dev hygiene        # Advisory size report + structural readability scan (non-blocking)
./dev mutate         # Slow, on-demand mutation testing of the PURE modules (not part of check)
./dev perf [--full]  # Scaling-shape budgets on a seeded synthetic corpus (not part of check)
./dev check          # Lint + archpin arch (default lane) + tests + Spock specs
./dev check --all    # ...plus serve, embed, slow lanes
./dev review [base]  # Gate-path changes since base (default: rebuild) + pending owner edits (review lane)
./dev ui             # Build the Sieve web UI of ui/ into the package
./dev exact DIR      # Fetch Exact at ui/exact.rev, with what `./dev ui` needs
./dev package        # Build sdist and wheel, and refuse them without the web UI
./dev formula        # Write the Homebrew formula of an sdist
```

## Before you're done

1. Run `./dev check` (and `./dev test-serve` when touching `serve/`).
2. Commit all changes cleanly on your branch/workspace.
