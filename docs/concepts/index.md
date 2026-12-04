# Concepts

These docs explain how siftd works under the hood. Understanding these concepts helps you query effectively, extend siftd, and debug issues.

## Start here

1. **[Data Model](data-model.md)** — The core hierarchy: conversations contain prompts, prompts have responses, responses include tool calls. Understanding this structure tells you what you can query.

2. **[Adapters](adapters.md)** — How log files from different tools become conversations. Covers discovery, parsing, normalization, and writing custom adapters.

3. **[Search](search.md)** — Two search mechanisms: FTS5 for keywords, embeddings for meaning. How hybrid search combines them, plus tuning diversity and recency.

4. **[Tags](tags.md)** — Lightweight metadata for marking what matters. Naming conventions, auto-applied tags, and building institutional memory.

5. **[Storage](storage.md)** — Where data lives, why SQLite, content deduplication, backup/restore, and direct SQL access.

6. **[Sync](sync.md)** — Moving conversations between machines. Remotes, push/pull, delta tracking, SSH transport, and the send/receive pipe primitives.

7. **[Serve](serve.md)** — Running `siftd serve` over a shared database with bearer token auth, push attribution, and remote search or query endpoints.

## The flow

```
Log files (Claude Code, Aider, Codex, ...)
    │
    ▼
Adapters parse → Conversations (data model)
    │
    ▼
Storage writes → SQLite (siftd.db)
    │
    ├─► FTS5 index (keyword search)
    ├─► Embeddings (semantic search, optional)
    └─► Sync (push/pull to remote databases)

Tags annotate conversations for retrieval
```

## Reference docs

For complete specifications, see:

- [CLI Reference](../reference/cli.md) — all commands and flags
- [API Reference](../reference/api.md) — library usage
- [Schema Reference](../reference/schema.md) — database tables and columns
- [Config Reference](../reference/config.md) — all config keys, defaults, and terminal settings
- [Exceptions Reference](../reference/exceptions.md) — the error taxonomy, wire statuses, and exit codes
- [Writing Adapters](../guides/writing-adapters.md) — full adapter implementation guide
- [Web Chat Imports](../guides/web-ingest.md) — import official export files or folders and understand mirror retention
