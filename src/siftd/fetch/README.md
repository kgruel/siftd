# siftd.fetch

Acquisition writes provider payloads into the local raw mirror; it never opens the database. Provider modules declare a registry NAME and KIND and implement sniff/explode for imports. Imports are explicit: `ingest --import PATH` checks files against the full registry and recursively offers every regular JSON/ZIP file in a directory to the same sniffers. Unrecognised files in directories are skipped with one count notice. Re-imports rely only on the mirror write rule; unchanged conversation files are left untouched. Supported archives validate each conversation while its member name is available: malformed entries are noticed with provenance, while valid entries in that member or later split members are kept. Gemini provider recognition is separate from row validation, so malformed Gemini rows are reported by member and index without discarding valid siblings. Pull/network and credential handling remain out of scope; the mirror is the durable source read by ordinary interface-v2 adapters.

The mirror owns the shared persistence rules: snapshots compare `updated_at` as instants and rank `api` above `export`/`takeout` on ties; log entries append unseen `(time, prompt digest)` records and never remove stored records. `write_entry()` dispatches by the provider's `KIND`, except that an `api`-origin copy is always a whole-conversation snapshot—even for Gemini's log provider—so it wins a tied Takeout window and cannot later be overwritten by one. IDs must be safe single path components before any mirror or lock path is accessed. Provider conversation mappings retain their insertion order in serialized JSON, since some payloads encode meaningful sequence that way. XDG mirror and state paths are resolved when used, not when modules are imported.

Gemini Takeout's unlinked activity has no provider conversation identity. It is appended to the stable `activity-no-thread` mirror log; the adapter emits one `Ignored("activity:no-thread")` disposition per row, keeping it countable without inventing a thread. The log records carry normalized `time` and `prompt` fields because those are the append-union identity inputs, alongside the original Takeout fields and HTML-parser text. Strip only recognized localized activity verbs from titles. The prefix table is case-insensitive; a match must be followed by whitespace or a colon (which is removed), and otherwise the title is user content:

| Language | Prefixes removed |
|----------|------------------|
| English | `Asked Gemini`, `Gemini asked`, `Prompted` |
| Russian | `Отправлен запрос` |

An unknown prefix is never guessed away. `safeHtmlItem` may be one HTML string or an array of `{html: ...}` blocks; keep each fragment verbatim and expose stdlib `html.parser` text for FTS.

<!-- gen:begin modules -->
<sub>generated from module docstrings — run <code>./dev docs</code></sub>

| Module | Summary |
|--------|---------|
| [chatgpt_web.py](chatgpt_web.py) | Import channel for official ChatGPT conversation exports; pull is out of scope. |
| [claude_web.py](claude_web.py) | Import channel for official Claude conversation exports; pull is out of scope. |
| [export_files.py](export_files.py) | Iterate JSON payloads in conversation export files and ZIP members. |
| [gemini_web.py](gemini_web.py) | Import Gemini Apps My Activity JSON as append-only conversation logs; pull is out of scope. |
| [mirror.py](mirror.py) | Local mirror envelopes and deterministic write rules for acquired conversations. |
<!-- gen:end -->

`tests/architecture/test_imports.py` ratchets the layer boundary through `ALLOWED_DEPS`: fetch depends only on its own modules plus domain/utilities, and adapters and ingestion cannot import fetch. A separate check forbids `httpx` imports in adapters and ingestion. The registry/location check pairs every fetch registry entry and its `NAME` with an adapter whose lazily resolved default location is exactly that provider's mirror directory.
