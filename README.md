# siftd

You run AI coding sessions across Claude Code, Codex CLI, Antigravity CLI, OpenCode, and other tools. Each session leaves a log file on disk, and when the terminal closes, those decisions and fixes stay buried in tool-specific directories.

siftd ingests those logs into a local SQLite database and makes them searchable from your terminal, over SSH, or behind an HTTP server.

It ships built-in adapters for Claude Code, Codex CLI, Antigravity CLI, Pi Coding Agent, OpenCode, VS Code Chat, GitHub Copilot CLI, and Aider, plus explicit `--import` ingestion for official ChatGPT, Claude, and Gemini Apps web exports.

## Install

Install siftd in an isolated environment:

```bash
uv tool install siftd
```

Other supported install methods:

```bash
pipx install siftd
pip install siftd
brew tap kgruel/siftd && brew install siftd
```

See the [Installation guide](docs/guides/install.md) for optional semantic search dependencies and the Claude Code plugin.

## Ingest your existing sessions

Scan all discovered adapters and load conversations into `~/.local/share/siftd/siftd.db`:

```bash
siftd ingest
```

To import official web chat exports from Claude, ChatGPT, or Gemini Apps, pass `--import`:

```bash
siftd ingest --import ~/Downloads/conversations.json
```

See [Web Chat Imports](docs/guides/web-ingest.md) for export steps and local mirror retention.

Check what is in your database:

```bash
siftd db stats
```

```
  Database  /home/you/.local/share/siftd/siftd.db
  Size      41.4 MiB

Counts
------
  Conversations   448
  Prompts         6,241
  Responses       7,893
  Tool calls      52,107
  Adapters        5
  Workspaces      23
  Tools           18
  Models          5
  Ingested files  448
```

## Browse and read conversations

List recent conversations:

```bash
siftd query
```

```
id            started at        workspace     turns  tokens
────────────  ────────────────  ────────────  ─────  ──────
01JGK3M2P4Q5  2025-01-15 14:32  myproject        12    18.2k
01JGK2N1R3S4  2025-01-15 10:17  auth-service      8    12.5k
01JGK1P0Q2R3  2025-01-14 16:45  myproject         5     6.3k
```

Any unambiguous ID prefix matches the conversation. Read one conversation in detail with `siftd show`:

```bash
siftd show 01JGK3
```

Pass `--thinking`, `--tools`, or `-F` (`--full`) to inspect reasoning blocks, tool payloads, or untruncated text.

## Search by keyword or meaning

`siftd search` works out of the box using SQLite FTS5 keyword search:

```bash
siftd search "token refresh"
```

```
Results for: token refresh  [fts]

  01JGK3M2P4Q5  0.847  [RESPONSE]  2025-01-15  myproject
    The token refresh uses a sliding window approach. Store the refresh token in an httpOnly cookie...
```

Narrow results by workspace, time, or tag, or expand surrounding context:

```bash
siftd search -w myproject "auth"             # only myproject
siftd search --since 2025-01-01 "testing"    # recent conversations
siftd search --around "token refresh" --turns -2:+2
siftd search --view thread "architecture"    # expand top hits into full threads
```

To search by meaning as well as keywords, configure an embedding backend and build the index:

```bash
# API or local Ollama (built into base install — no extra dependencies)
siftd config set embed.backend voyage
siftd config set embed.api_key env:VOYAGE_API_KEY
siftd embed

# Or local CPU embeddings via fastembed (no data leaves your machine)
siftd install embed-local
siftd config set embed.backend fastembed
siftd embed
```

Other built-in presets include `openai`, `gemini`, `jina`, `mistral`, `ollama`, and `custom` (any OpenAI-compatible endpoint). Once an index is built, `siftd search` upgrades to hybrid mode (FTS5 recall plus semantic ranking and MMR diversification). See [Search](docs/concepts/search.md) for chunking, privacy rules, and score breakdowns.

## Tag, peek, export, and report

Tag conversations so you can find architectural decisions and patterns later:

```bash
siftd tag 01JGK3 decision:auth
siftd tag -n 1 pattern:testing
siftd query -l decision:
siftd tag list
```

Inspect active sessions on disk without waiting for ingest:

```bash
siftd peek                  # recent sessions
siftd peek c520 -n 10       # last 10 exchanges
siftd peek c520 --follow    # stream live exchanges
```

Export conversations as Markdown or JSON for PRs and reviews:

```bash
siftd export 01JGK3 -o context.md
siftd export -n 1
siftd export -l decision:auth
```

Run built-in or custom parameterized SQL reports stored in `~/.config/siftd/queries/` (deprecated, removed in 0.18.0):

```bash
siftd report
siftd report cost --var ws=myproject
```

## Sync across machines and teams

Run a siftd server on one machine. It needs the `[serve]` extra, and takes bearer tokens (`siftd auth login` on clients):

```bash
siftd install serve
siftd serve
```

Then push conversations to it from the others, or pull them back:

```bash
siftd db remote add homelab https://siftd.example.com
siftd db push homelab
siftd db pull homelab
```

> **Deprecated:** sync over SSH (a `host:path` remote) and to a local path is removed in 0.18.0.

See [Sync](docs/concepts/sync.md) and [Serve](docs/concepts/serve.md) for incremental push cursors, OIDC auth, and remote CLI delegation.

## Terminal output

siftd adapts its terminal output to your environment:

- **Day and Night palettes:** `ui.theme = "auto"` (the default) queries your terminal background and selects `day` or `night`, colouring models by lab. Set `ui.theme = "obsidian"` for the pre-0.16.0 palette.
- **Clean pipes:** Answers, including the settled `doctor` report, write to stdout. Live progress, notices, and terminal caveats write to stderr. A closed pipe exits `141` without a traceback, and `Ctrl+C` exits `130`.
- **Overrides:** Control formatting with `--color auto|always|never`, `NO_COLOR`, `SIFTD_ASCII`, and `COLUMNS`.

See [Terminal output](docs/reference/config.md#terminal-output) for all terminal settings.

## Custom adapters

> **Deprecated:** custom adapters, `siftd adapters` and `siftd copy` are removed in 0.18.0, when log formats move to the [harnesslog](https://github.com/kgruel/harnesslog) library.

Each adapter carries a support tier (`core`, `contrib`, or `frozen`) shown by `siftd adapters`. To support another tool or customize a built-in parser, copy the v2 template into `~/.config/siftd/adapters/`:

```bash
siftd copy adapter template
siftd copy adapter claude_code
```

A version 2 adapter sets `ADAPTER_INTERFACE_VERSION = 2`, `NAME`, and `DEFAULT_LOCATIONS`, and implements `discover()`, `can_handle()`, `read(source)`, and `decoder(source)`. Verify your adapter:

```bash
siftd adapters
siftd ingest -v
siftd doctor
```

See [Writing Adapters](docs/guides/writing-adapters.md) for the full v2 contract and peek derivation.

## Commands

| Command | Purpose |
|---------|---------|
| `query` | List and filter conversations by workspace, date, model, or tag |
| `search` | Search conversations (FTS5 keyword search, or hybrid with embeddings) |
| `show` | Read one conversation or event in detail |
| `report` | Run built-in or custom saved SQL reports (deprecated, removed in 0.18.0) |
| `peek` | Inspect or follow live sessions on disk without ingesting |
| `tag` | Apply, remove, list, rename, or delete tags |
| `export` | Export conversations as Markdown or JSON |
| `ingest` | Ingest logs from all adapters or `--import` web exports |
| `adapters` | List discovered adapters, tiers, and log locations (deprecated, removed in 0.18.0) |
| `doctor` | Run health checks and apply supported maintenance fixes |
| `db` | Manage the database (`stats`, `info`, `backup`, `restore`, `vacuum`, `slice`, `push`, `pull`, `remote`, `path`) |
| `embed` | Build, rebuild, and inspect the semantic search index |
| `mcp` | Expose search, list, and detail tools to a local [MCP client](docs/guides/install.md#connect-an-mcp-client) |
| `serve` | Start the HTTP team sync and query server |
| `auth` | Acquire and manage bearer tokens for a remote `siftd serve` |
| `install` | Install optional extras (`embed-local`, `serve`, `mcp`) |
| `config` | View and modify configuration keys (`get`, `set`, `append`, `remove`, `path`, `tag-prefixes`) |

Run `siftd <command> --help` for full options.

## Documentation

Start at the [Documentation index](docs/index.md), or jump directly to a section:

- [Concepts](docs/concepts/index.md): data model, adapters, search, tags, storage, sync, and serve
- [Installation](docs/guides/install.md), [Writing Adapters](docs/guides/writing-adapters.md), and [Web Chat Imports](docs/guides/web-ingest.md)
- Reference: [CLI](docs/reference/cli.md), [Config](docs/reference/config.md), [API](docs/reference/api.md), [Schema](docs/reference/schema.md), and [Exceptions](docs/reference/exceptions.md)

## License

MIT
