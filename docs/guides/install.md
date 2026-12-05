# Installation

## Installing siftd

The CLI tool. Pick one method:

```bash
# Recommended — isolated environment, auto-managed
uv tool install siftd

# Alternative isolated environment
pipx install siftd

# Into an existing venv or system Python
pip install siftd

# macOS via Homebrew
brew tap kgruel/siftd
brew install siftd
```

### Connect an MCP client

Run `siftd install mcp` to install the SDK. Run `siftd ingest` to populate your local database.

Configure your client to launch `siftd mcp` over stdio. For clients that use an `mcpServers` configuration, add this entry:

```json
{
  "mcpServers": {
    "siftd": {
      "command": "siftd",
      "args": ["mcp"]
    }
  }
}
```

If the client cannot find `siftd`, set `command` to the executable's absolute path. To select a different database, use `["--db", "/path/to/siftd.db", "mcp"]` for `args`.

Use `search` to find a topic (`q` plus optional `workspace`, `since`/`before`, `tag`, `n`, and `view`) or `list_conversations` to browse recent sessions by `workspace`, `model`, `since`/`before`, or `tag`. Pass a hit's `conversation_id` and `turn_index` to `show` as `id` and `at_turn` to read the surrounding exchange, or pass its `event_id` as `id` to inspect that event. Large search results return short excerpts and IDs with `truncated: true`; follow up with `show` for a bounded turn window. Search automatically uses hybrid retrieval when the configured database has an embedding index and falls back to keyword search otherwise. An alternate database selected with `--db` uses keyword search; to enable hybrid search for that corpus, configure `db.path` and `embed.db_path` together and build its index.

Use `tag` to queue tags on the current live session (or a specific 1-based `exchange`) so they are applied when the session is ingested. This requires an active session registered by the session-start hook (`siftd install plugin` or `siftd register`); reserved system prefixes (`siftd:`, `shell:`) are refused.

Exchanges that retrieve from siftd via MCP (or `siftd search` / `siftd query`) are marked `siftd:derivative` at ingest and excluded from default search results so echoed results do not pollute future searches, while original work in other turns of the same session remains searchable. MCP `search` keeps them excluded with no override parameter; pass `--include-derivative` on the CLI (or `include_derivative=True` in the Python/HTTP API) to include them.

### Optional: embeddings

Semantic search is strictly opt-in via `embed.backend` (when unset, embeddings are off and search runs FTS5 keyword-only). There are two ways to get an embedding backend — pick based on whether you want data to stay on your machine:

**Remote (no extra install)** — set a provider and API key in config, then build the index:

```bash
siftd config set embed.backend voyage
siftd config set embed.api_key env:VOYAGE_API_KEY
siftd embed
```

This sends conversation content to the configured provider (Voyage, OpenAI, Gemini, Jina, Mistral, or a custom OpenAI-compatible endpoint) at index and query time — see [Search](../concepts/search.md#privacy-when-does-data-leave-your-machine) for exactly when.

**Local (the `[embed-local]` extra, no data leaves the machine)** — installs `fastembed`, `onnxruntime`, `tokenizers`, and `huggingface-hub`:

```bash
siftd install embed-local
siftd config set embed.backend fastembed
siftd embed
```

This downloads `BAAI/bge-small-en-v1.5` once into `~/.cache/siftd/fastembed` (honoring `FASTEMBED_CACHE_PATH`, `HF_ENDPOINT`, and `embed.model_path`), then builds the index locally. Use `--dry-run` to preview installation.

A local Ollama server is a third option that needs no extra: set `embed.backend = ollama` and `embed.model` to a pulled embedding model (e.g. `nomic-embed-text`) — it's a remote-style client talking to `localhost`, so it uses the same no-extra base install as the hosted providers, but nothing leaves the machine.

## Installing the Claude Code plugin

The plugin adds hooks, commands, and skills to Claude Code for tagging and searching past sessions.

### Method 1: Bundled (recommended)

The plugin ships inside the siftd wheel. Install it to your Claude Code plugins directory:

```bash
# User-scope (default) — all projects
siftd install plugin

# Project-scope — current project only
siftd install plugin --scope project
```

Use `--dry-run` to see source and target paths without writing.

### Method 2: Marketplace

```bash
claude plugin install siftd
```

### Method 3: Dev mode

Point Claude Code at the plugin directory directly:

```bash
claude --plugin-dir /path/to/siftd/plugin
```

Useful during plugin development.

## Getting started

After installing:

```bash
siftd ingest                    # import conversation logs
siftd query                     # list recent conversations
siftd install embed-local       # add local semantic search extra (or configure a remote backend)
siftd config set embed.backend fastembed # set local backend (or choose voyage, openai, etc.)
siftd embed                     # build the embeddings index
siftd search "your query"       # search
```

## Updating

| Install method | Update command |
|---|---|
| `uv tool` | `uv tool upgrade siftd` |
| `pipx` | `pipx upgrade siftd` |
| `pip` | `pip install --upgrade siftd` |
| Homebrew | `brew update && brew upgrade siftd` |

After upgrading siftd, re-run `siftd install plugin` to update the bundled plugin files.
