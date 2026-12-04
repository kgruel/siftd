# Installation

## Installing siftd

Install the CLI once with uv (recommended):

```bash
uv tool install siftd
```

Add only the features you need with `siftd install embed` (local embeddings), `siftd install serve` (HTTP server), or `siftd install mcp` (MCP SDK). To update the tool later, run `siftd upgrade` rather than installing it again.

### Alternative installs

Choose one instead of uv:

```bash
# Alternative isolated environment
pipx install siftd

# Into an existing virtual environment
pip install siftd

# macOS via Homebrew
brew tap kgruel/siftd
brew install siftd
```

With Homebrew, `siftd install embed` runs the formula reinstall with `--with-embed` for you. Adding `serve` or `mcp` later keeps your earlier selections. Brew records the options in its keg receipt, so both `siftd upgrade` and a direct `brew upgrade siftd` carry them forward. Adding a new feature rebuilds the formula environment; requesting a working, already-recorded feature is a no-op. The base install does not pull in those extras.

For Homebrew, uv and pipx installs, `siftd install EXTRA --dry-run` shows the package-manager command before it runs. Adding an extra to a standard install keeps the existing extras and version constraint. If the tool was installed with custom sources or options that siftd cannot safely replay, the command stops rather than replacing that configuration.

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

Use `search` to find a topic or `list_conversations` to browse recent sessions. Pass a hit's `conversation_id` and `turn_index` to `show` as `id` and `at_turn` to read the surrounding exchange. Pass its `event_id` as `id` to inspect that event. Large search results return short excerpts and IDs with `truncated: true`. Use `show` to read a smaller window. Keyword search works with the base index. Semantic search uses the configured database and embedding index. An alternate database selected with `--db` uses keyword search. To enable semantic search for that corpus, configure `db.path` and `embed.db_path` together and build its index.

### Optional: embeddings

Semantic search needs an embedding backend, and there are two ways to get one — pick based on whether you want data to stay on your machine:

**Remote (no extra install)** — set a provider and API key in config, then build the index:

```bash
siftd config set embed.backend voyage
siftd config set embed.api_key env:VOYAGE_API_KEY
siftd embed
```

This sends conversation content to the configured provider (Voyage, OpenAI, Gemini, Jina, Mistral, or a custom OpenAI-compatible endpoint) at index and query time — see [Search](../concepts/search.md#privacy-when-does-data-leave-your-machine) for exactly when.

**Local (extra dependencies, no data leaves the machine)** — fastembed, numpy, onnxruntime:

```bash
siftd install embed
```

This detects how siftd was installed and runs the right command. Use `--dry-run` to preview.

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
siftd install embed             # add local semantic search (or configure a remote backend instead)
siftd embed                     # build the embeddings index
siftd search "your query"       # search
```

## Updating

Run `siftd upgrade` to update directly through the package manager that installed siftd. Use `siftd upgrade --check` to compare against public PyPI without installing anything. A newer version on PyPI does not override a manager pin. For an editable install, update the source checkout and sync its dependencies instead.

If you installed the bundled plugin, re-run `siftd install plugin` after upgrading to refresh its files.

### Remove a uv version pin

uv respects the version constraint recorded at install time. For example, if the tool receipt specifies `siftd[embed,serve]==0.16.0`, an upgrade cannot move past 0.16.0. To deliberately remove the pin, replace the requirement once, naming **all** the extras you want to keep:

```bash
uv tool install 'siftd[embed,serve]'   # remove the pin; may leave the current version installed
uv tool upgrade siftd                 # upgrade using the new requirement and its extras
```

Adjust the extras to match your install. There is no need to uninstall first. Use `siftd upgrade` for subsequent releases.
