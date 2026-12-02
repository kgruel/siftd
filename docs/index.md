# Documentation

## Concepts

How siftd works under the hood.

- [Data Model](concepts/data-model.md) — conversations, prompts, responses, tool calls
- [Adapters](concepts/adapters.md) — parsing logs from different tools
- [Search](concepts/search.md) — FTS5 keyword search, embeddings, hybrid mode
- [Tags](concepts/tags.md) — metadata, naming conventions, auto-tagging
- [Storage](concepts/storage.md) — SQLite, deduplication, backup/restore
- [Sync](concepts/sync.md) — moving conversations between machines over SSH
- [Serve](concepts/serve.md) — HTTP server, authentication, and team sync

## Guides

- [Installation](guides/install.md) — installing siftd and the Claude Code plugin
- [Writing Adapters](guides/writing-adapters.md) — build a custom log parser
- [Web Chat Imports](guides/web-ingest.md) — import official export files or folders, and mirror retention

## Reference

- [CLI](reference/cli.md) — all commands and flags
- [API](reference/api.md) — library usage
- [Schema](reference/schema.md) — database tables and columns
- [Config](reference/config.md) — all config keys and defaults
- [Exceptions](reference/exceptions.md) — the error taxonomy, wire statuses, exit codes
