# siftd.serialization

The REST handlers use this package to turn typed results into JSON. The CLI
JSON formatter uses the same row projections. Each surface supplies its own
envelope. For search, [search.py](search.py) also carries the extra fields
needed to reconstruct a delegated thread or context view. The public renderers
are exercised together in [the search serializer tests](../../../tests/test_search_serializer_drift.py).

HTML routes render fragments through the output formatters. JSON serialization
can run independently of those formatters.

<!-- gen:begin modules -->
<sub>generated from module docstrings — run <code>./dev docs</code></sub>

| Module | Summary |
|--------|---------|
| [atlas.py](atlas.py) | JSON for the atlas survey sheet (``GET /api/v1/atlas``) and a conversation's related neighbours. |
| [backfill.py](backfill.py) | Backfill result serialization helpers. |
| [conversations.py](conversations.py) | Canonical JSON serialization for conversation objects. |
| [events.py](events.py) | JSON serialization for event detail. |
| [files.py](files.py) | JSON for a conversation's files (``GET /api/v1/conversations/{id}/files``). |
| [health.py](health.py) | Canonical JSON serialization for serve health status. |
| [ingest.py](ingest.py) | Ingest result serialization helpers. |
| [narrative.py](narrative.py) | Narrative walker and JSON emitter — shared decision logic for serializing narratives. |
| [search.py](search.py) | Shared JSON projections for search results and delegated search views. |
| [serve_fmt.py](serve_fmt.py) | Serve format — JSON serialization for serve route dispatch. |
| [stats.py](stats.py) | Public JSON encoder for database statistics. |
| [tags.py](tags.py) | Tag mutation serialization helpers for serve routes. |
<!-- gen:end -->
