"""Embeddings index builder — schema-v2 fingerprint lifecycle.

The index is derived data (rebuildable from the main DB), stored in a separate SQLite
file. v2 fixes the v1 append bug (any chunk row marked a conversation permanently
"indexed", so later appends were invisible): each conversation carries a cheap
fingerprint in ``indexed_state``, and a new/changed fingerprint re-chunks + re-embeds
that conversation. Conversations removed from the main DB are pruned on the same diff.

Durability: chunks are embedded and stored in fixed batches, committed per batch, so an
interrupt loses only the in-flight batch. Identity metadata (backend/model/dimension/
schema_version) is stamped once up front, in its own commit before any chunk — so the
index is self-describing even after a zero-chunk build, and a later run can always tell
it apart from a compatible index. A *changed* conversation's old chunks are replaced in
the same transaction that stores its new chunks (never bulk-deleted up front), so an
interrupt keeps the prior coverage of every conversation whose replacement hasn't
committed yet. Removed conversations carry nothing to reinsert, so they are pruned up
front.
"""

import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from siftd.domain.progress import ProgressEvent, ProgressSink
from siftd.embeddings.base import get_backend
from siftd.embeddings.chunker import (
    estimate_tokens,
    extract_exchange_window_chunks,
    extract_tool_summary_chunks,
)
from siftd.errors import DriftError, UserInputError
from siftd.paths import db_path as default_db_path
from siftd.paths import resolve_embed_db
from siftd.storage.embeddings import (
    IndexCompatIssue,
    IndexSchemaTooOld,
    chunk_count,
    chunk_counts_by_type,
    clear_all,
    config_backend_name,
    delete_indexed_conversations,
    get_indexed_conversation_ids,
    get_indexed_state,
    get_meta,
    index_compat_issues,
    migrate_schema,
    open_embeddings_db,
    read_index_identity,
    set_meta,
    store_chunk,
    upsert_indexed_state,
)
from siftd.storage.queries import fetch_conversation_fingerprints
from siftd.storage.sqlite import open_database

SCHEMA_VERSION = 3

_BATCH_SIZE = 64

_logger = logging.getLogger(__name__)


class _IndexProgress:
    def __init__(self, sink: ProgressSink | None, group: str = "embed") -> None:
        self._sink = sink
        self._group = group
        self._phase: str | None = None
        self._total: int | None = None
        self._done = 0
        self._chunks = 0
        self._conversations = 0

    def _emit(self, *, terminal: bool, status: str = "progress") -> None:
        if self._sink is None:
            return
        try:
            self._sink(ProgressEvent(
                group=self._group,
                index=self._done,
                total=self._total,
                tally={"chunks": self._chunks, "conversations": self._conversations},
                status=status,
                terminal=terminal,
                message=self._phase if status == "progress" else None,
            ))
        except Exception:
            self._sink = None

    def phase(self, text: str | None, *, terminal: bool = False) -> None:
        self._phase = text
        self._emit(terminal=terminal)

    def sizing(self, total_chunks: int) -> None:
        self._total = total_chunks
        self._emit(terminal=True)

    def advance(self, *, chunks: int, conversations: int) -> None:
        self._done = chunks
        self._chunks = chunks
        self._conversations = conversations
        self._emit(terminal=False)

    def done(self) -> None:
        if self._total is None:
            self._total = self._done or None
        self._emit(terminal=True, status="done")

    def failed(self) -> None:
        self._emit(terminal=True, status="error")


class IncrementalCompatError(DriftError):
    """Raised when an incremental build cannot proceed against the existing index.

    Covers a stale schema (v1), a partial/undescribed index (chunks with no identity
    metadata), and a backend/model mismatch — each remediated by config change or a
    rebuild, never a silent mix.
    """

    def __init__(self, message: str, *, hint: str | None = None, kind: str | None = None):
        super().__init__(message)
        self.hint = hint
        self.kind = kind

    @classmethod
    def from_issue(cls, issue) -> "IncrementalCompatError":
        return cls(issue.message, hint=issue.remedy.hint, kind=issue.kind)


@dataclass
class IndexStats:
    """Result of an index build."""

    chunks_added: int
    total_chunks: int
    backend_name: str
    dimension: int
    model: str = ""
    chunks_removed: int = 0
    conversations_indexed: int = 0
    conversations_pruned: int = 0


@dataclass
class EmbedIndexStatus:
    """Snapshot for ``siftd embed --status`` — configured backend + built-index stats."""

    configured_backend: str | None
    configured_usable: bool
    configured_reason: str
    index_exists: bool
    needs_rebuild: bool
    stored_backend: str | None
    stored_model: str | None
    stored_dimension: int | None
    schema_version: int | None
    strategy: str | None
    built_at: str | None
    total_chunks: int
    # True when the built index carries chunks whose backend/model differs from the
    # configured one — the next incremental build would raise IncrementalCompatError.
    backend_mismatch: bool = False
    # The ``embed.backend`` config token for the stored backend (``remote:`` stripped),
    # so a mismatch hint can name the exact value to restore.
    stored_backend_config: str | None = None
    compat: list[IndexCompatIssue] = field(default_factory=list)
    chunk_counts: dict[str, int] = field(default_factory=dict)
    conversations_indexed: int = 0
    conversations_total: int = 0
    conversations_stale: int = 0
    db_size_bytes: int = 0


def _chunk_bounds(backend) -> tuple[int, int, int]:
    """(target, max, overlap) estimator-token bounds for the active backend.

    fastembed (bge) has a hard 512-token ceiling and the char-based estimator errs on
    token-dense content, so the max is pulled in to 384 for margin. Remote backends have
    much larger ceilings (8k–32k) and enable provider-side truncation, so 256/512 is safe.
    """
    if backend.name == "fastembed":
        return 256, 384, 25
    return 256, 512, 25


def _resolve_paired_dbs(
    db_path: Path | None,
    embed_db_path: Path | None,
) -> tuple[Path, Path]:
    """Resolve ``(db, embed_db)``, rejecting unpaired alternate DBs or self-aliased paths."""
    db = Path(db_path).expanduser() if db_path is not None else default_db_path()
    embed_db = resolve_embed_db(db, embed_db_path)
    if embed_db is None:
        err = UserInputError(
            f"Alternate database {db} has no paired embeddings database."
        )
        err.hint = (
            "Pass --embed-db PATH (or embed_db_path=...), or configure db.path and embed.db_path."
        )
        raise err
    if _same_path(embed_db, db):
        raise UserInputError(
            f"Embeddings database path {embed_db} must not resolve to the conversation database."
        )
    return db, embed_db


def build_embeddings_index(
    *,
    db_path: Path | None = None,
    embed_db_path: Path | None = None,
    rebuild: bool = False,
    verbose: bool = False,
    on_progress: ProgressSink | None = None,
    allow_download: bool = False,
) -> IndexStats:
    db, embed_db = _resolve_paired_dbs(db_path, embed_db_path)

    if not db.exists():
        raise FileNotFoundError(f"Database not found: {db}")

    progress = _IndexProgress(on_progress)
    progress.phase("starting", terminal=True)
    backend = (
        get_backend(verbose=verbose, allow_download=True)
        if allow_download
        else get_backend(verbose=verbose)
    )
    target_tokens, max_tokens, overlap_tokens = _chunk_bounds(backend)

    embed_conn = open_embeddings_db(embed_db)
    seeded_dimension = False
    try:
        if rebuild:
            progress.phase("clearing index", terminal=True)
            clear_all(embed_conn)
        else:
            upgrade = _validate_incremental_compat(embed_conn, backend)
            if upgrade:
                _logger.info(
                    "Upgraded the embeddings index in place (schema %s); no re-embedding.",
                    upgrade,
                )
            # Incremental on an existing index — the index's stored dimension IS the
            # expectation. A remote backend that hasn't learned its width yet (None) is
            # seeded from it, so the RemoteBackend's own response validation enforces the
            # index's width end-to-end and dimension_known stays True below (no re-stamp).
            # Chunks-present guard: a zero-chunk index passes validation unconditionally
            # (nothing to mix), so its meta may describe a PRIOR backend — that stale
            # width must not be enforced on this one.
            if backend.dimension is None and chunk_count(embed_conn) > 0:
                stored_dim = get_meta(embed_conn, "dimension")
                if stored_dim is not None:
                    backend.dimension = int(stored_dim)
                    seeded_dimension = True

        # Identity-meta-first: stamp the index's self-description once, up front, in its own
        # commit — before any chunk. A zero-chunk build (all conversations contentless) is
        # still fully self-describing, and the validators' chunk_count==0 early-outs keep a
        # stamped-but-empty index safe. A remote backend's dimension is unknown until the
        # first embed call, so it is filled in with the first batch below; re-stamping on an
        # incremental run is idempotent and never overwrites a known dimension with None.
        _stamp_identity_meta(embed_conn, backend, target_tokens, max_tokens, overlap_tokens)
        embed_conn.commit()

        # --- Diff main-DB fingerprints against recorded index state ---
        progress.phase("scanning conversations", terminal=True)
        main_conn = open_database(db, read_only=True)
        try:
            fingerprints = fetch_conversation_fingerprints(main_conn)
            stored_state = get_indexed_state(embed_conn)
            main_ids = set(fingerprints)

            to_index = {
                cid for cid, fp in fingerprints.items()
                if stored_state.get(cid, (None, 0))[0] != fp
            }
            to_prune = (stored_state.keys() | get_indexed_conversation_ids(embed_conn)) - main_ids

            # Prune removed conversations up front: nothing is reinserted for them, so an
            # early sweep only frees space and cannot lose coverage. Changed conversations
            # are NOT swept here — each one's old chunks are replaced inside the same batch
            # transaction that stores its new chunks (below), so an interrupt keeps the
            # prior coverage of every conversation whose replacement hasn't committed.
            n_removed = delete_indexed_conversations(embed_conn, to_prune)
            embed_conn.commit()

            if not to_index:
                if n_removed or rebuild:
                    from siftd.storage.vector_sidecar import refresh as refresh_vector_sidecar

                    progress.phase("writing vectors", terminal=True)
                    refresh_vector_sidecar(embed_conn, embed_db)
                total = chunk_count(embed_conn)
                if n_removed:
                    _logger.info(
                        "Pruned %d chunk(s) from %d removed conversation(s).",
                        n_removed, len(to_prune),
                    )
                progress.done()
                return IndexStats(
                    chunks_added=0, total_chunks=total, backend_name=backend.name,
                    dimension=backend.dimension or 0, model=backend.model,
                    chunks_removed=n_removed, conversations_indexed=0,
                    conversations_pruned=len(to_prune),
                )

            exclude = main_ids - to_index
            progress.phase("chunking", terminal=True)
            exchange_chunks = extract_exchange_window_chunks(
                main_conn,
                target_tokens=target_tokens,
                max_tokens=max_tokens,
                overlap_tokens=overlap_tokens,
                exclude_conversation_ids=exclude,
            )
            tool_targets = _filter_conversations_with_tool_calls(main_conn, to_index)
            tool_chunks: list[dict] = []
            if tool_targets:
                tool_chunks = extract_tool_summary_chunks(main_conn, conversation_ids=tool_targets)
                for c in tool_chunks:
                    c["token_count"] = estimate_tokens(c["text"])
        finally:
            main_conn.close()

        # Group each conversation's chunks contiguously so a conversation's indexed_state
        # is written exactly when its last chunk is committed, and so its old chunks are
        # replaced in the same transaction as its first new one.
        ordered, expected = _order_by_conversation(exchange_chunks, tool_chunks)

        progress.phase("embedding")
        progress.sizing(len(ordered))

        dimension_known = backend.dimension is not None
        stored_counts: dict[str, int] = defaultdict(int)
        replaced: set[str] = set()  # changed convs whose prior chunks we've swept
        upserted: set[str] = set()
        n_added = 0

        for i in range(0, len(ordered), _BATCH_SIZE):
            batch = ordered[i : i + _BATCH_SIZE]
            embeddings = backend.embed_documents([c["text"] for c in batch])
            # A remote backend only reveals its dimension once embed_documents returns;
            # fill it in with (atomically inside) this batch's commit.
            if not dimension_known and backend.dimension is not None:
                embed_conn.execute(
                    "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('dimension', ?)",
                    (str(backend.dimension),),
                )
                dimension_known = True
            # strict=True: a short embeddings response must never silently truncate — the
            # post-loop sweep would then stamp the shorted conversation's fingerprint as
            # current, hiding the gap permanently (RemoteBackend already guards this at the
            # response boundary; this is the belt for any backend that doesn't).
            for c, emb in zip(batch, embeddings, strict=True):
                cid = c["conversation_id"]
                # Replace this conversation's prior chunks in the SAME transaction as its
                # first new chunk — an interrupt before this commit leaves the old chunks
                # (and coverage) intact rather than wiping every stale conversation up front.
                if cid not in replaced:
                    n_removed += delete_indexed_conversations(embed_conn, {cid})
                    replaced.add(cid)
                store_chunk(
                    embed_conn,
                    conversation_id=cid,
                    chunk_type=c["chunk_type"],
                    text=c["text"],
                    embedding=emb,
                    token_count=c["token_count"],
                    source_ids=c.get("source_ids"),
                )
                stored_counts[cid] += 1
                n_added += 1
            for cid, cnt in stored_counts.items():
                if cid not in upserted and cnt == expected[cid]:
                    upsert_indexed_state(embed_conn, cid, fingerprints[cid], cnt)
                    upserted.add(cid)
            embed_conn.commit()
            progress.advance(chunks=n_added, conversations=len(upserted))

        # Changed conversations that now yield zero chunks (content emptied) were never
        # reached in the loop, so their stale chunks still linger — sweep them now. Then
        # mark every remaining to_index conversation indexed so it isn't rescanned. These
        # rides the built_at commit below.
        zero_chunk = to_index - replaced
        n_removed += delete_indexed_conversations(embed_conn, zero_chunk)
        for cid in to_index:
            if cid not in upserted:
                upsert_indexed_state(embed_conn, cid, fingerprints[cid], stored_counts.get(cid, 0))
                upserted.add(cid)
        set_meta(embed_conn, "built_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))

        # The float32 vector sidecar (see storage/vector_sidecar.py): appends the
        # rows this run added when the file's prefix survived, rewrites otherwise.
        # A replaced conversation shifts every later row, and leaving the file
        # stale would charge every search the streamed SQLite load until a
        # rebuild, so there is no third outcome.
        from siftd.storage.vector_sidecar import refresh as refresh_vector_sidecar

        progress.phase("writing vectors", terminal=True)
        sidecar = refresh_vector_sidecar(embed_conn, embed_db)

        total = chunk_count(embed_conn)
        _logger.debug(
            "Index has %d chunks (%s, dim=%s); vector sidecar: %s",
            total, backend.name, backend.dimension, sidecar,
        )
        progress.done()

        return IndexStats(
            chunks_added=n_added,
            total_chunks=total,
            backend_name=backend.name,
            dimension=backend.dimension or 0,
            model=backend.model,
            chunks_removed=n_removed,
            conversations_indexed=len(upserted),
            conversations_pruned=len(to_prune),
        )
    except BaseException:
        progress.failed()
        raise
    finally:
        # The seed is this RUN's expectation, not the backend's own knowledge: the backend
        # object is process-cached (base.get_backend), so a stale seeded width would leak
        # into a later build in the same process (e.g. a rebuild under serve after a
        # width-mismatch failure) and keep failing it.
        if seeded_dimension:
            backend.dimension = None
        embed_conn.close()


def _order_by_conversation(
    exchange_chunks: list[dict], tool_chunks: list[dict]
) -> tuple[list[dict], dict[str, int]]:
    """Interleave chunks so each conversation's chunks are contiguous.

    Returns (ordered_chunks, expected_count_by_conversation). Contiguity lets the builder
    upsert a conversation's indexed_state precisely when its final chunk commits.
    """
    by_conv: dict[str, list[dict]] = defaultdict(list)
    for c in exchange_chunks:
        by_conv[c["conversation_id"]].append(c)
    for c in tool_chunks:
        by_conv[c["conversation_id"]].append(c)

    ordered: list[dict] = []
    expected: dict[str, int] = {}
    for cid, cchunks in by_conv.items():
        expected[cid] = len(cchunks)
        ordered.extend(cchunks)
    return ordered, expected


def _stamp_identity_meta(conn, backend, target_tokens: int, max_tokens: int, overlap_tokens: int) -> None:
    """Stamp backend identity + strategy metadata (no commit — caller commits).

    Called once up front so the index describes itself before any chunk is written. The
    ``dimension`` key is written only when already known: a remote backend reports None
    until its first embed call, and on an incremental run the stored dimension must not be
    clobbered with None — the batch loop fills it in once the first embed reveals it.
    """
    rows = {
        "schema_version": str(SCHEMA_VERSION),
        "backend": backend.name,
        "model": backend.model,
        "strategy": "exchange-window",
        "include_tool_summaries": "1",
        "target_tokens": str(target_tokens),
        "max_tokens": str(max_tokens),
        "overlap_tokens": str(overlap_tokens),
    }
    if backend.dimension is not None:
        rows["dimension"] = str(backend.dimension)
    conn.executemany(
        "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)", list(rows.items())
    )


def _filter_conversations_with_tool_calls(conn, conversation_ids: set[str]) -> set[str]:
    """Return only conversation_ids that have at least one tool_call row."""
    if not conversation_ids:
        return set()

    keep: set[str] = set()
    ids = list(conversation_ids)
    batch_size = 900  # stay under SQLite variable limits
    for i in range(0, len(ids), batch_size):
        batch = ids[i : i + batch_size]
        ph = ",".join("?" * len(batch))
        rows = conn.execute(
            f"SELECT DISTINCT conversation_id FROM events"
            f" WHERE kind = 'tool_call' AND conversation_id IN ({ph})",
            batch,
        ).fetchall()
        keep.update(r[0] for r in rows)

    return keep


def _validate_incremental_compat(conn, backend) -> str | None:
    """Guard an incremental build against a stale/undescribed/mismatched index.

    Empty indexes (first build) always pass. An *older but described* index is
    upgraded in place when a step exists (v2 → v3 adds the `chunk_events` bridge,
    which is derived from data already in the file — no re-embedding); a v1 or
    version-less index is derived data with no derivable identity, so it still
    needs ``--rebuild``. Chunks present with no identity metadata, or a
    backend/model that differs from the stored one, are rebuild/config
    situations, never a silent mix.

    Returns the upgrade it performed (``"2→3"``), or None.
    """
    if chunk_count(conn) == 0:
        return None

    stored_schema = get_meta(conn, "schema_version")

    upgrade: str | None = None
    if stored_schema is not None and int(stored_schema) < SCHEMA_VERSION:
        try:
            upgrade = migrate_schema(conn, current=SCHEMA_VERSION)
        except IndexSchemaTooOld as exc:
            raise IncrementalCompatError.from_issue(
                index_compat_issues(
                    current_schema_version=SCHEMA_VERSION, stored_schema=stored_schema
                )[0]
            ) from exc

    identity = read_index_identity(conn)
    identity.pop("chunk_count")
    issues = index_compat_issues(
        current_schema_version=SCHEMA_VERSION,
        backend_name=backend.name,
        backend_model=backend.model,
        backend_dimension=backend.dimension,
        **identity,
    )
    if issues:
        raise IncrementalCompatError.from_issue(issues[0])

    return upgrade


def embed_index_status(
    *,
    db_path: Path | None = None,
    embed_db_path: Path | None = None,
) -> EmbedIndexStatus:
    """Report configured-backend + built-index state for ``siftd embed --status``.

    Cheap by construction: the configured backend comes from ``embedding_status()`` (no
    ONNX model load), and index model/dimension are read from stored metadata rather than
    by resolving the live backend. Staleness is the fingerprint diff against indexed_state.
    """
    from siftd.embeddings.availability import embedding_status

    db, embed_db = _resolve_paired_dbs(db_path, embed_db_path)

    st = embedding_status()

    fingerprints: dict[str, str] = {}
    if db.exists():
        main_conn = open_database(db, read_only=True)
        try:
            fingerprints = fetch_conversation_fingerprints(main_conn)
        finally:
            main_conn.close()
    conversations_total = len(fingerprints)

    if not embed_db.exists():
        return EmbedIndexStatus(
            configured_backend=st.backend,
            configured_usable=st.usable,
            configured_reason=st.reason,
            index_exists=False,
            needs_rebuild=False,
            stored_backend=None,
            stored_model=None,
            stored_dimension=None,
            schema_version=None,
            strategy=None,
            built_at=None,
            total_chunks=0,
            backend_mismatch=False,
            chunk_counts={},
            conversations_indexed=0,
            conversations_total=conversations_total,
            conversations_stale=conversations_total,
            db_size_bytes=0,
        )

    embed_conn = open_embeddings_db(embed_db, read_only=True)
    try:
        total_chunks = chunk_count(embed_conn)
        populated = total_chunks > 0
        stored_schema = get_meta(embed_conn, "schema_version")
        schema_version = int(stored_schema) if stored_schema is not None else None
        stored_backend = get_meta(embed_conn, "backend")
        stored_model = get_meta(embed_conn, "model")
        stored_dim = get_meta(embed_conn, "dimension")
        indexed_state = get_indexed_state(embed_conn)

        compat = (
            index_compat_issues(
                current_schema_version=SCHEMA_VERSION,
                stored_schema=stored_schema,
                stored_backend=stored_backend,
                stored_model=stored_model,
                backend_name=st.backend,
                backend_model=st.model,
            )
            if populated
            else []
        )
        needs_rebuild = any(issue.remedy.rebuilds for issue in compat)
        backend_mismatch = any(
            issue.kind in ("backend-mismatch", "model-mismatch") for issue in compat
        )
        # Staleness is the fingerprint diff against indexed_state — this stays correct for
        # a built-but-empty index (contentless conversations carry an indexed_state row and
        # so read as indexed, not stale). A pending rebuild is the one override: it
        # invalidates the whole index, so every conversation is outstanding.
        stale = sum(
            1 for cid, fp in fingerprints.items()
            if indexed_state.get(cid, (None, 0))[0] != fp
        )
        if needs_rebuild:
            stale = conversations_total
        from siftd.storage.vector_sidecar import rows_path, sidecar_path

        size_paths = [
            embed_db,
            Path(f"{embed_db}-wal"),
            sidecar_path(embed_db),
            rows_path(embed_db),
        ]
        db_size_bytes = sum(p.stat().st_size for p in size_paths if p.exists())
        status = EmbedIndexStatus(
            configured_backend=st.backend,
            configured_usable=st.usable,
            configured_reason=st.reason,
            index_exists=True,
            needs_rebuild=needs_rebuild,
            stored_backend=stored_backend,
            stored_model=stored_model,
            stored_dimension=int(stored_dim) if stored_dim is not None else None,
            schema_version=schema_version,
            strategy=get_meta(embed_conn, "strategy"),
            built_at=get_meta(embed_conn, "built_at"),
            total_chunks=total_chunks,
            backend_mismatch=backend_mismatch,
            compat=compat,
            stored_backend_config=config_backend_name(stored_backend) if stored_backend else None,
            chunk_counts=chunk_counts_by_type(embed_conn),
            conversations_indexed=len(indexed_state),
            conversations_total=conversations_total,
            conversations_stale=stale,
            db_size_bytes=db_size_bytes,
        )
    finally:
        embed_conn.close()
    return status


def _same_path(a: Path, b: Path) -> bool:
    """True when ``a`` and ``b`` refer to the same filesystem target."""
    a_exp = Path(a).expanduser()
    b_exp = Path(b).expanduser()
    if a_exp.exists() and b_exp.exists():
        return a_exp.samefile(b_exp)
    return a_exp.resolve() == b_exp.resolve()


def _validate_clear_target(embed_db: Path, *, db: Path) -> None:
    """Refuse to unlink a main conversation database, symlink alias, or non-embeddings file."""
    import sqlite3

    from siftd.storage.sqlite import connect_read_only

    if _same_path(embed_db, default_db_path()):
        raise UserInputError(
            f"Embeddings database path {embed_db} must not resolve to the conversation database."
        )

    if embed_db.is_symlink():
        if embed_db.exists():
            real_target = embed_db.resolve()
            err = UserInputError(
                f"Refusing to clear symlink {embed_db}; target the real index path {real_target} instead."
            )
            err.hint = f"Pass --embed-db {real_target} (or embed_db_path={str(real_target)!r})."
            raise err
        raise UserInputError(
            f"Refusing to clear {embed_db}: target is a broken symlink, not an embeddings database."
        )

    if not embed_db.exists():
        return

    if not embed_db.is_file():
        raise UserInputError(
            f"Refusing to clear {embed_db}: target is not a regular file."
        )

    try:
        conn = connect_read_only(embed_db)
    except (sqlite3.Error, OSError) as exc:
        raise UserInputError(
            f"Refusing to clear {embed_db}: file is not a readable SQLite embeddings database ({exc})."
        ) from None

    try:
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if tables & {"conversations", "events", "harnesses"}:
                raise UserInputError(
                    f"Refusing to clear {embed_db}: file contains conversation tables, not an embeddings index."
                )
            if "chunks" not in tables:
                raise UserInputError(
                    f"Refusing to clear {embed_db}: file does not contain an embeddings index schema."
                )
            cols = {
                row[1]
                for row in conn.execute("PRAGMA table_info(chunks)").fetchall()
            }
        except sqlite3.Error as exc:
            raise UserInputError(
                f"Refusing to clear {embed_db}: file is not a valid SQLite embeddings database ({exc})."
            ) from None
    finally:
        conn.close()

    required_cols = {"id", "conversation_id", "chunk_type", "text", "embedding"}
    if not required_cols <= cols:
        raise UserInputError(
            f"Refusing to clear {embed_db}: 'chunks' table does not match the embeddings schema."
        )


def clear_embeddings_index(
    *,
    embed_db_path: Path | None = None,
    db_path: Path | None = None,
) -> dict:
    """Remove the embeddings database, WAL/SHM files, and vector sidecar."""
    from siftd.storage.embeddings import _embedding_cache
    from siftd.storage.vector_sidecar import discard, rows_path, sidecar_path

    db, embed_db = _resolve_paired_dbs(db_path, embed_db_path)
    _validate_clear_target(embed_db, db=db)

    targets = [
        embed_db,
        Path(f"{embed_db}-wal"),
        Path(f"{embed_db}-shm"),
        sidecar_path(embed_db),
        rows_path(embed_db),
    ]
    for p in targets:
        if p.is_symlink():
            raise UserInputError(
                f"Refusing to clear symlink sidecar {p}; target the real index path instead."
            )
    existed = any(p.exists() for p in targets)
    total_bytes = sum(p.stat().st_size for p in targets if p.exists())

    for p in (embed_db, Path(f"{embed_db}-wal"), Path(f"{embed_db}-shm")):
        p.unlink(missing_ok=True)
    discard(embed_db)
    _embedding_cache.invalidate()

    return {
        "cleared": existed,
        "bytes_freed": total_bytes,
        "path": str(embed_db),
    }
