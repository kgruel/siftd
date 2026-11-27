# siftd.peek

This package deliberately bypasses the database and the ingestion pipeline. It
reads live and recent session files straight from disk so you can inspect a
session that has not been (or may never be) ingested — the "what am I doing right
now" surface behind `siftd peek`. [`scanner.py`](scanner.py) discovers active
session files and extracts metadata, [`reader.py`](reader.py) parses a full
session, and [`follow.py`](follow.py) tails one live, rendering turns as they
arrive.

To read those files it reuses the adapter registry (`load_all_adapters`) — the
same parsers ingestion uses — so peek stays faithful to how each tool writes its
logs without duplicating parse logic. Because it never goes through
[`api/`](../api/) or [`storage/`](../storage/), nothing here is subject to the
DB-backed query path; the tradeoff is that peek sees only what is on disk, not
the enriched, deduplicated view the database holds.

Token counts in follow mode are per-message deltas, not per-record values. A streamed message repeats its growing usage on every record that shares its `message.id`, so [`follow.py`](follow.py) charges each record only the change from what its message already charged (`charge_usage`). Summing a followed stream therefore gives the same totals `peek_exchanges` reports (#97). A record that carries usage but no visible text still emits an event with `shows_output` false, so its charge reaches JSON consumers and is hidden from the text view.

In `peek <session> --json`, each decoded exchange carries both native `input_tokens` and
`cache_inclusive_input_tokens`. The latter sums observed input contributions
across its responses. It is null without an input observation or a positive
cache contribution. Claude input adds cache reads and writes, and Codex's
native input already includes cache reads. The terminal exchange header and
live folio use the inclusive total when available. In Claude `--follow --json`,
the initial exchanges carry their totals and subsequent records carry the
change since the preceding usage snapshot. Antigravity's adapter adds cache
reads to reported native input. Its follow stream emits one usage observation
per planner step, including a step with only token counts. Tool counts come
from the planner's declarations. Codex's exchange totals are available through
peek detail.

Claude and Antigravity follow take the initial context from a fixed prefix of the open log.
Antigravity orders that prefix by step index, as it does for ingest. Appended
declarations appear as they reach disk, even when tool results arrive first.
The cursor records its device, inode and byte offset. Seeding reads only that
prefix. A message that continues during rendering or attachment then emits
its new usage and tool calls. An incomplete trailing line stays buffered
until the rest arrives. File replacement or observed truncation starts a new
stream with fresh charges.

<!-- gen:begin modules -->
<sub>generated from module docstrings — run <code>./dev docs</code></sub>

| Module | Summary |
|--------|---------|
| [follow.py](follow.py) | Follow mode: tail a live session file and render turns as they arrive. |
| [reader.py](reader.py) | Session reader: parse full session detail from JSONL files. |
| [scanner.py](scanner.py) | Session scanner: discover and extract metadata from active session files. |
| [types.py](types.py) | Shared types for peek module. |
<!-- gen:end -->
