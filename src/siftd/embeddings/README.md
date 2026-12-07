# siftd.embeddings

This package holds the embedding backends behind semantic search. Backend
resolution is config-driven off `[embed].backend` (see `base.py` for the
deterministic resolver and `availability.py` for `embedding_status()`): either a
remote OpenAI-compatible provider, which needs only an API key, or the local
`fastembed` ONNX backend, which needs the optional `[embed-local]` extra
(`[embed]` kept as deprecated alias until 1.0.0; includes `fastembed`, `onnxruntime`, `tokenizers`, `huggingface-hub`).

The backend protocol, settings and shared exceptions live in [contract.py](contract.py).
The resolver and cheap status check construct remote clients through the same
preset factory in [remote.py](remote.py).

The indexer narrates through `on_progress` (a `ProgressEvent` sink) and the
`siftd` logger, never `print()` — what a build looks like is the calling
command's decision, and a stray write during a live frame tears it. A ratchet
in `tests/architecture/` keeps this package (and `storage/`, `ingestion/`,
`api/`) print-free.

Mind the dependency boundary. `numpy` — the vector math for cosine scoring and
MMR — is a *base* dependency, so hybrid search against a remote backend works
without the `[embed-local]` extra; only the local ONNX inference chain is extra-gated.
The package `__init__` re-exports only the light availability/status layer;
heavier backend and indexer symbols are imported from their concrete submodules
(`base.py`, `indexer.py`) so vector-math imports stay off the hot CLI paths.
`tests/architecture/test_hard_rules.py` enforces this lazy-import discipline.

`embed.backend` is strictly opt-in (unset or `"off"` = embeddings off, keyword-only FTS5 search). Because the local backend is optional, its tests carry
`pytestmark = pytest.mark.embeddings` and guard imports with
`pytest.importorskip("fastembed")` — they run only in the embeddings lane
(`./dev test-embed` / `./dev test-all`). The base-lane edge tests
(`test_embeddings_base_edges.py`, `test_embeddings_remote_edges.py`) exercise
resolution and the remote backend with fakes and no fastembed installed.
Local caching uses `fastembed_cache_dir()` (`~/.cache/siftd/fastembed`, honoring `FASTEMBED_CACHE_PATH`), and respects `embed.model_path` / `allow_download` (`local_files_only=True` on ingest, search, and doctor to prevent unexpected network calls).

An index that doesn't match this build or this config is reported, never
re-decided: `indexer` reads `storage.embeddings.index_compat_issues` for both
its own refusal (`IncrementalCompatError`) and the `EmbedIndexStatus.compat`
list `siftd embed --status` renders, so the remedy is the one `search` and
`doctor` give. `needs_rebuild` on that status means exactly "the remedy
re-embeds the corpus" — a v2 index, which `build_index` upgrades in place via
`migrate_schema`, is not one.

Provider presets are reference data, not code: `data/embed_presets.toml`
(loaded by `presets.py`) supplies per-provider model/dimension defaults for the
remote backend. For the conceptual model of hybrid search and the index
lifecycle see `docs/concepts/search.md`; the user-facing build/rebuild/status
flow is the `siftd embed` command.

<!-- gen:begin modules -->
<sub>generated from module docstrings — run <code>./dev docs</code></sub>

| Module | Summary |
|--------|---------|
| [atlas.py](atlas.py) | The atlas's maths: centred conversation vectors, neighbours, spherical k-means, the kNN force layout, place terms. |
| [availability.py](availability.py) | Embedding availability — is a backend *configured/installed*? |
| [base.py](base.py) | Embedding backend protocol, exception taxonomy, and deterministic resolution. |
| [chunker.py](chunker.py) | Token-aware text chunking for embeddings. |
| [contract.py](contract.py) | Backend protocol, validated selection settings and shared embedding failures. |
| [egress.py](egress.py) | Remote first-egress disclosure — text + shown-once persistence. |
| [fastembed_backend.py](fastembed_backend.py) | FastEmbed backend — local ONNX embeddings, no network required at query time. |
| [indexer.py](indexer.py) | Embeddings index builder — schema-v2 fingerprint lifecycle. |
| [presets.py](presets.py) | Embedding provider presets — reference data for the remote backend. |
| [remote.py](remote.py) | Generic OpenAI-compatible remote embedding backend. |
<!-- gen:end -->
