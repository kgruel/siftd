# v0.14.0.db — a real released database, for upgrade reads

`v0.14.0.db` was produced by the **released** 0.14.0 build, not by the current
code (which cannot create the absences that matter):

```console
./tests/fixtures/v014/make.sh          # needs network; fetches siftd==0.14.0 via uvx
```

3 conversations / 9 prompts / 9 responses / 9 tool calls over `corpus/`
(synthetic Claude Code logs, ~10 KB), schema `user_version` 16, then `VACUUM`ed
to ~460 kB.

One scrubbing step after generation: 0.14.0's shipped `schema.sql` carried an
example path in a *comment* (`path TEXT ..., -- /Users/<name>/Code/<project>`), which
SQLite stores verbatim in `sqlite_master`. It was rewritten to
`/Users/user/Code/tbd` through `PRAGMA writable_schema`, with the schema version
bumped and `PRAGMA integrity_check` re-run. Worth knowing twice over: a fixture
can carry a home path inside the schema text, and the released schema itself did.

What it lacks, and why each one is the point:

| absent | campaign slice that adds it | a read that arrives first |
|---|---|---|
| `derived_state` (the whole table) | S2a | every write path, which settles the flags it took |
| `planner_stats` | S6a | `opening a database for writing` |
| `conversation_stats.tool_call_count` | S7 | the statistics sweep's tool-call count |
| `tool_usage_by_conv` | S7 | the top-tools query |
| the fts-dirty triggers | S2a | the `fts-stale` caveat |

The tier is maintained *at the first write*, so `tests/test_upgrade_reads.py`
opens a copy **read-only** and drives the read surface before any write exists.
That is the case the S6a-gate rehearsal could not see: it ran before S7 landed,
and it rehearsed a *pull* of the server's data, which by then had already been
written by a newer build.
