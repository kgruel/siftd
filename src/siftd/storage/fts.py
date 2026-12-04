"""FTS5 full-text search operations for siftd storage."""

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from siftd.domain.search_types import MATCH_CLOSE, MATCH_ELLIPSIS, MATCH_OPEN
from siftd.storage.derived_state import FTS, DirtyScope, generation, is_dirty, mark_clean, mark_dirty
from siftd.storage.sql_helpers import table_exists

log = logging.getLogger(__name__)

# The snippet() expression wrapping matched terms in the shared marker pair. Built
# from the canonical domain constants so the producer agrees with the output-layer
# parsers (split_match_segments) on one definition of the delimiters.
_SNIPPET_EXPR = f"snippet(content_fts, 0, '{MATCH_OPEN}', '{MATCH_CLOSE}', '{MATCH_ELLIPSIS}', 64)"


@dataclass(frozen=True)
class SanitizedFts5Query:
    """Result of sanitizing a user-supplied FTS5 query."""

    fts_query: str | None
    tokens: list[str]
    raw: bool = False


def sanitize_fts5_query(
    query: str,
    *,
    raw: bool = False,
    operator: Literal["and", "or"] = "and",
) -> SanitizedFts5Query:
    """Tokenize and quote a user query for safe FTS5 MATCH use.

    Default (raw=False): extract word tokens, quote each, join with implicit AND
    or OR. FTS5 control operators (NOT/AND/OR) become quoted terms. Short tokens
    (one or two letters) are preserved.

    Raw mode (raw=True): return the query unchanged. Phase-2 OR fallback is
    the caller's responsibility to skip.

    Returns SanitizedFts5Query with fts_query=None for empty or punctuation-only
    input (no word tokens found).
    """
    import re

    if raw:
        stripped = query.strip()
        return SanitizedFts5Query(
            fts_query=stripped if stripped else None,
            tokens=[],
            raw=True,
        )

    tokens = re.findall(r"\w+", query)
    if not tokens:
        return SanitizedFts5Query(fts_query=None, tokens=[], raw=False)

    quoted = [f'"{t}"' for t in tokens]
    if operator == "or":
        fts_query = " OR ".join(quoted)
    else:
        fts_query = " ".join(quoted)
    return SanitizedFts5Query(fts_query=fts_query, tokens=tokens, raw=False)


def ensure_fts_table(conn: sqlite3.Connection) -> None:
    """Ensure the main content FTS5 table exists with the expected tokenizer.

    Notes:
      - SQLite does not support altering an existing FTS5 virtual table's tokenizer.
      - If an existing DB has a non-Porter tokenizer, we drop and rebuild the FTS
        index to apply stemming. This happens on upgrade during the next open in
        write mode (e.g., `siftd ingest`).
    """
    expected = """
        CREATE VIRTUAL TABLE content_fts USING fts5(
            text_content,
            event_content_id UNINDEXED,
            event_id         UNINDEXED,
            conversation_id  UNINDEXED,
            tokenize='porter unicode61 remove_diacritics 1'
        )
    """

    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='content_fts'"
    ).fetchone()
    if row is None:
        conn.execute(expected)
        return

    existing_sql = (row[0] or "").lower()
    has_porter = "tokenize" in existing_sql and "porter" in existing_sql
    if has_porter:
        return

    conn.execute("DROP TABLE IF EXISTS content_fts")
    conn.execute(expected)
    rebuild_fts_index(conn)


# What counts as indexable text. This is the single definition: every writer of
# `content_fts` (ingest via `index_conversations`, merge and slice via
# `rebuild_fts_index`) inserts exactly the rows `_INDEX_INSERT` selects, and
# `get_fts_sync_status` asks the same question to decide whether a block is
# *missing*. Ingest used to decide this a second time in Python, against the
# parsed block; it no longer does, so the index and its own drift check cannot
# disagree about which rows belong (#75). The `!= ''` is what keeps an empty
# string from counting as permanently missing: it is indexable by `IS NOT NULL`
# alone, but it can never match a query, so there is nothing to gain by indexing it.
_INDEXABLE = (
    "json_valid(ec.content)"
    " AND json_extract(ec.content, '$.text') IS NOT NULL"
    " AND json_extract(ec.content, '$.text') != ''"
)

# Explicit rowids enable bounded pruning. If alignment is unproven, partial
# writes let FTS5 allocate unused rowids instead. Both modes index the same text.
_INDEX_INSERT = """
    INSERT INTO content_fts ({rowid_column}text_content, event_content_id, event_id, conversation_id)
    SELECT
        {rowid_value}
        json_extract(ec.content, '$.text'),
        ec.id,
        ec.event_id,
        e.conversation_id
    FROM {relations}
    WHERE {predicate}
"""

#: A full rebuild has nothing to drive from, so it starts wherever it likes.
_FULL_RELATIONS = "event_content ec JOIN events e ON e.id = ec.event_id"


def _scoped_relations(scope_table: str) -> str:
    """Reach the blocks of a staged scope from the *scope*, not from the corpus.

    Written out rather than left to the analyzer. `events` is reached through
    ``idx_events_conversation_kind`` when the scope is the driving relation; when it
    is not, the alternative is a scan of either corpus table with the scope applied
    as a filter — the whole index, per push (#52's complaint, on the insert side).
    """
    return (
        f"{scope_table} sc"
        " CROSS JOIN events e ON e.conversation_id = sc.id"
        " CROSS JOIN event_content ec ON ec.event_id = e.id"
    )

_SCOPE_TABLE = "_fts_scope"

#: `derived_state` name carrying "the index's rowids are `event_content`'s rowids".
#: Absent or dirty means unproven, and the prune falls back to the scan — see
#: `storage/sqlite.delete_conversations`. A full rebuild sets it; anything that can
#: renumber one side without the other (VACUUM, an older build's insert) clears it.
ROWID_ALIGNMENT = "fts_rowids"


def mark_rowids_aligned(conn: sqlite3.Connection) -> None:
    """Record that this index's rowids are the content table's rowids."""
    mark_clean(conn, ROWID_ALIGNMENT)


def rowids_aligned(conn: sqlite3.Connection, *, scope: DirtyScope | None = None) -> bool:
    """Trust the alignment claim only if the index was clean before our writes.

    A released writer can allocate its own rowids, but its changes to
    `event_content` still fire the database's FTS dirty triggers. Our scoped
    writers take a snapshot under the same transaction and can discount their
    own triggers; a generation bump from a nested prune still invalidates it.
    """
    if is_dirty(conn, ROWID_ALIGNMENT):
        return False
    if scope is None:
        return not is_dirty(conn, FTS)
    return not scope.was_dirty and generation(conn, FTS) == scope.generation


def _flag_rowid_mismatch(conn: sqlite3.Connection) -> None:
    mark_dirty(conn, ROWID_ALIGNMENT)
    # Bump the generation, unlike our content triggers: enclosing write scopes
    # must not clear an integrity finding as if it was one of their own edits.
    mark_dirty(conn, FTS)


def _prune_by_conversation(conn: sqlite3.Connection, scope_table: str) -> None:
    """Scan once; the conversation column is unindexed, but live ownership wins."""
    conn.execute(f"""
        DELETE FROM content_fts
        WHERE conversation_id IN (SELECT id FROM {scope_table})
          AND NOT EXISTS (
              SELECT 1 FROM event_content ec JOIN events e ON e.id = ec.event_id
              WHERE ec.id = content_fts.event_content_id
                AND e.conversation_id IS NOT content_fts.conversation_id
          )
    """)


def prune_deleted_conversations(conn: sqlite3.Connection, scope_table: str) -> None:
    """Remove index rows for a staged set of conversations, before their cascade."""
    if not rowids_aligned(conn):
        _prune_by_conversation(conn, scope_table)
        return

    conn.execute("""
        CREATE TEMP TABLE _deleting_content (
            rowid INTEGER PRIMARY KEY, id TEXT NOT NULL,
            conversation_id TEXT NOT NULL, indexable INTEGER NOT NULL
        )
    """)
    try:
        conn.execute(f"""
            INSERT INTO _deleting_content (rowid, id, conversation_id, indexable)
            SELECT ec.rowid, ec.id, e.conversation_id,
                   CASE WHEN {_INDEXABLE} THEN 1 ELSE 0 END
            FROM {_scoped_relations(scope_table)}
        """)
        # Probe only the staged rowids. A missing document for indexable text,
        # an unexpected document for non-indexable content, or a foreign owner
        # disproves the claim. Finding all expected documents is sufficient
        # under the claim; arbitrary extra FTS-only rows are the doctor's job.
        mismatch = conn.execute("""
            SELECT 1 FROM _deleting_content dc
            LEFT JOIN content_fts f ON f.rowid = dc.rowid
            WHERE (dc.indexable AND (f.event_content_id IS NOT dc.id
                                  OR f.conversation_id IS NOT dc.conversation_id))
               OR (NOT dc.indexable AND f.rowid IS NOT NULL)
            LIMIT 1
        """).fetchone()
        if mismatch is not None:
            _prune_by_conversation(conn, scope_table)
            _flag_rowid_mismatch(conn)
            return

        # Keep the ownership check in the DELETE itself. Both it and the probe
        # above are rowid-addressed, never scans of the full FTS index.
        conn.execute("""
            DELETE FROM content_fts
            WHERE rowid IN (SELECT rowid FROM _deleting_content WHERE indexable)
              AND EXISTS (
                  SELECT 1 FROM _deleting_content dc WHERE dc.rowid = content_fts.rowid
                    AND dc.id = content_fts.event_content_id
                    AND dc.conversation_id = content_fts.conversation_id
              )
        """)
    finally:
        conn.execute("DROP TABLE temp._deleting_content")


@contextmanager
def _staged_scope(conn: sqlite3.Connection, conversation_ids: list[str]) -> Iterator[None]:
    """Stage ``conversation_ids`` in a temp table for the scoped index write.

    The temp table, not an ``IN (?, ?, …)`` list, is the scope carrier — see
    ``rebuild_fts_index`` for why. The table is dropped on exit whether or not
    the caller's statements succeed.
    """
    conn.execute(f"DROP TABLE IF EXISTS temp.{_SCOPE_TABLE}")
    conn.execute(f"CREATE TEMP TABLE {_SCOPE_TABLE} (id TEXT PRIMARY KEY)")
    try:
        conn.executemany(
            f"INSERT OR IGNORE INTO {_SCOPE_TABLE} VALUES (?)",
            [(cid,) for cid in conversation_ids],
        )
        yield
    finally:
        conn.execute(f"DROP TABLE IF EXISTS temp.{_SCOPE_TABLE}")


def _insert_index_rows(
    conn: sqlite3.Connection,
    predicate: str | None = None,
    params: tuple = (),
    relations: str | None = None,
    *,
    explicit_rowids: bool,
) -> None:
    """Run the one index insert, optionally restricted by ``predicate``.

    ``predicate`` is an SQL condition over ``e`` (events) and ``ec`` (event_content),
    ANDed onto the indexability filter. ``None`` inserts every indexable row.
    ``relations`` chooses how the rows are reached — the corpus, or a staged scope
    (see ``_scoped_relations``). Every writer goes through here, so the insert half
    of the index has exactly one spelling.
    """
    def insert(*, explicit: bool) -> None:
        sql = _INDEX_INSERT.format(
            rowid_column="rowid, " if explicit else "",
            rowid_value="ec.rowid," if explicit else "",
            relations=relations or _FULL_RELATIONS,
            predicate=_INDEXABLE if predicate is None else f"{_INDEXABLE} AND {predicate}",
        )
        conn.execute(sql, params)

    if explicit_rowids:
        try:
            insert(explicit=True)
            return
        except sqlite3.IntegrityError as exc:
            # FTS5 reports a duplicate rowid as SQLITE_CONSTRAINT. The default
            # ABORT rolls back the whole INSERT statement, not the transaction.
            # Never ignore the row (lost text) or replace it (lost owner).
            if exc.sqlite_errorcode != sqlite3.SQLITE_CONSTRAINT or (
                predicate is None and relations is None
            ):
                raise
            _flag_rowid_mismatch(conn)
    elif not is_dirty(conn, ROWID_ALIGNMENT):
        # Do not let a later FTS coverage check re-certify these rowids.
        mark_dirty(conn, ROWID_ALIGNMENT)
    insert(explicit=False)


def realign_fts_rowids(conn: sqlite3.Connection) -> str | None:
    """Establish the rowid claim for this index, on a maintenance path. Idempotent.

    Returns ``None`` when nothing was needed, ``"marked"`` when an empty index was
    claimed for free, ``"rebuilt"`` when the index had to be rewritten.

    Why this is not in `open_database`: it is Θ(corpus), and a write-open is reached
    by reads-as-writes — the search-log capture, the clicked-signal capture,
    ``doctor`` — so an upgrade would land a full index rebuild inside a web search,
    holding the write lock that pushes need. Until it runs the scan fallback is
    correct and merely slower, which is the trade the prune made. The work belongs
    where Θ(corpus) is already expected: the end of an ingest run and a merge's
    maintenance (an explicit ``siftd db rebuild-fts`` also lands the claim).

    Verifying instead of rebuilding was measured and rejected. An agreeing index
    still costs a probe per indexed row (``event_content_id`` is a column in the FTS
    table, so this reads the index once and seeks the content table): 13.7 s cold
    against 29.7 s to rebuild, on the 21k-conversation anchor — 2.2×, not the order
    of magnitude that would justify a second code path. And on that anchor, whose
    index is partial (319,898 documents for 1,264,847 content rows), verification
    *fails*, so a verify-first design would pay both.
    """
    if rowids_aligned(conn):
        return None
    if is_dirty(conn, FTS):
        # Someone has to rebuild the index, and that rebuild records the claim itself
        # (`rebuild_fts_index` writes explicit rowids and marks aligned). Doing it here
        # would be a merge or an ingest repairing drift it did not cause, which is what
        # the tripwire exists to keep separate: the flag stays for the post-commit
        # rebuild / `siftd db rebuild-fts`.
        return None
    if conn.execute("SELECT 1 FROM content_fts LIMIT 1").fetchone() is None:
        # Nothing indexed (a fresh database, or a slice built with `--no-fts`):
        # alignment is a property of the index, and an empty one has it.
        mark_rowids_aligned(conn)
        return "marked"
    rebuild_fts_index(conn)
    return "rebuilt"


def index_conversations(
    conn: sqlite3.Connection, conversation_ids: list[str], *, scope: DirtyScope | None = None
) -> None:
    """Insert index rows for ``conversation_ids``' indexable content. Never deletes.

    Precondition: none of these conversations may already have ``content_fts``
    rows. That holds for a conversation ``store_conversation`` just created —
    it always mints a fresh ULID, so nothing can be indexed under that id yet.
    Callers that may re-index an existing conversation must use
    ``rebuild_fts_index(conversation_ids=...)``, which deletes first; calling
    this on one would duplicate its rows.

    Why insert-only: ``content_fts.conversation_id`` is an FTS5 ``UNINDEXED``
    column, so any delete predicate on it scans the whole index (#52). Paying
    that scan once per ingested conversation would make bulk ingest cost
    conversations × index size. The insert half is driven by
    ``idx_events_conversation_kind`` and does not have that problem.

    Pass the FTS ``scope`` taken before the transaction's content writes, so
    their own dirty triggers do not disable explicit rowids. Does not commit.
    """
    if not conversation_ids:
        return
    explicit = rowids_aligned(conn, scope=scope)
    if len(conversation_ids) == 1:
        _insert_index_rows(
            conn, "e.conversation_id = ?", (conversation_ids[0],), explicit_rowids=explicit,
        )
        return
    with _staged_scope(conn, conversation_ids):
        _insert_index_rows(
            conn, relations=_scoped_relations(_SCOPE_TABLE), explicit_rowids=explicit,
        )


def rebuild_fts_index(
    conn: sqlite3.Connection,
    *,
    commit: bool = False,
    conversation_ids: list[str] | None = None,
    prune: bool = True,
    scope: DirtyScope | None = None,
) -> None:
    """Rebuild the FTS index from event_content blocks.

    Indexes every event_content row with indexable text — the text and thinking
    block types.

    ``conversation_ids`` scopes *both* halves, the delete and the insert, to
    those conversations and leaves every other indexed row untouched. That is
    what lets a merge index exactly what it just wrote rather than re-reading
    the corpus (#49). ``None`` is the full rebuild; an empty list is a no-op,
    since "index what this merge touched" over an empty set has nothing to do.

    ``prune=False`` skips the delete half. It is only correct when the caller
    knows those conversations have no index rows yet — a new conversation, or one
    whose rows a replacing delete already removed — because the delete is what
    keeps the insert from indexing a block twice. It exists because the delete is
    the statement's only Θ(index) part: `content_fts.conversation_id` is FTS5
    UNINDEXED, so pruning a single conversation reads the whole index.

    The scope rides a temp table rather than an ``IN (?, ?, …)`` list, and that
    is not just about the bound-parameter cap. ``content_fts.conversation_id``
    is an FTS5 ``UNINDEXED`` column, so *any* predicate on it scans the whole
    index — batching the delete multiplies that scan by the batch count instead
    of amortizing it. The insert half is scope-driven. Pass the FTS ``scope``
    taken before the transaction's content writes to discount their triggers
    when deciding how to allocate rowids.
    """
    # event_content may not exist yet when called from ensure_fts_table before migration 4 runs
    if not table_exists(conn, "event_content"):
        return

    if conversation_ids is None:
        conn.execute("DELETE FROM content_fts")
        _insert_index_rows(conn, explicit_rowids=True)
        mark_rowids_aligned(conn)
        # A full rebuild covers every row the flag could describe, so it alone
        # may clear unconditionally. The scoped branch below does not: it covers
        # the conversations it names, and its caller settles through a
        # ``DirtyScope`` taken before the caller's own writes (see
        # ``api/merge.py``).
        mark_clean(conn, FTS)
    elif conversation_ids:
        with _staged_scope(conn, conversation_ids):
            if prune:
                _prune_by_conversation(conn, _SCOPE_TABLE)
            _insert_index_rows(
                conn, relations=_scoped_relations(_SCOPE_TABLE),
                explicit_rowids=rowids_aligned(conn, scope=scope),
            )

    if commit:
        conn.commit()


def count_fts_drift(conn: sqlite3.Connection) -> dict:
    """Exact FTS5 drift counts: the two anti-joins the dirty flag stands in for.

    Θ(event_content + content_fts), in one statement so both counts come from one
    snapshot. This is the authority; ``get_fts_sync_status`` pays for it only
    when the flag says the answer may be non-zero.
    """
    if not table_exists(conn, "content_fts"):
        return {"orphaned_count": 0, "missing_count": 0}

    row = conn.execute(f"""
        SELECT
            (SELECT COUNT(*) FROM content_fts
              WHERE event_content_id NOT IN (SELECT id FROM event_content)),
            (SELECT COUNT(*) FROM event_content ec
              WHERE {_INDEXABLE}
                AND ec.id NOT IN (SELECT event_content_id FROM content_fts))
    """).fetchone()
    return {"orphaned_count": row[0], "missing_count": row[1]}


def get_fts_sync_status(conn: sqlite3.Connection) -> dict:
    """Detect FTS5 index sync issues with event_content.

    Returns dict with keys: orphaned_count, missing_count.
    All zeros if FTS table doesn't exist or the dirty flag says the index is
    current — which is the ordinary case, and the reason this is O(1) on the
    search path instead of two Θ(event_content) anti-joins (#3).

    A clean flag is the fast path only; it is not the whole answer. An absent
    ``derived_state`` (a database that predates the tripwire, or one no write
    has opened yet) means nothing recorded the writes, and a dirty flag means a
    write did — in both cases the anti-join runs, so the exact counts survive.

    A raw ``DELETE FROM content_fts`` sets no flag: FTS5 virtual tables cannot
    carry triggers. That write is invisible here by construction, which is why
    ``doctor``'s ``fts-tripwire`` check counts drift *without* consulting the
    flag instead of asking this function.
    """
    if not table_exists(conn, "content_fts"):
        return {"orphaned_count": 0, "missing_count": 0}
    if not is_dirty(conn, FTS):
        return {"orphaned_count": 0, "missing_count": 0}
    return count_fts_drift(conn)


def fts_flag_and_drift(conn: sqlite3.Connection) -> dict:
    """The dirty flag and the exact drift counts, read in one statement.

    One statement, not three: this backs a doctor check that runs against a live
    database, and a writer committing between two reads would let a clean flag
    sit next to non-zero drift — a false accusation of a broken tripwire. Returns
    ``dirty=None`` when the ``derived_state`` table is absent (no tripwire to
    compare against); the check reports that separately.
    """
    if not table_exists(conn, "content_fts"):
        return {"dirty": None, "orphaned_count": 0, "missing_count": 0}
    has_flag_table = table_exists(conn, "derived_state")
    flag = (
        "(SELECT dirty FROM derived_state WHERE name = 'fts')"
        if has_flag_table
        else "NULL"
    )
    row = conn.execute(f"""
        SELECT
            {flag},
            (SELECT COUNT(*) FROM content_fts
              WHERE event_content_id NOT IN (SELECT id FROM event_content)),
            (SELECT COUNT(*) FROM event_content ec
              WHERE {_INDEXABLE}
                AND ec.id NOT IN (SELECT event_content_id FROM content_fts))
    """).fetchone()
    return {
        "dirty": None if row[0] is None else bool(row[0]),
        "orphaned_count": row[1],
        "missing_count": row[2],
    }


def reconcile_fts_state(conn: sqlite3.Connection) -> bool:
    """Re-derive the flag from an exact drift count; returns the new dirty state.

    The one path that may clear a flag a partial indexer left set, because it
    verifies the whole product rather than claiming coverage. Two callers, both
    of which amortize Θ(event_content) over work they already pay for:

    * the write-open, when ``ensure_derived_state`` created or repaired the
      tripwire — only then is the recorded value known to be meaningless;
    * the end of an ingest run that *found* the flag dirty, so a stale-but-clean
      flag (a write later undone, a cascade delete that took its index rows with
      it) stops charging every search the anti-join.

    A flag the count finds dirty stays dirty: only a rebuild can cover a write no
    indexer saw. Does not commit; the caller owns the transaction.
    """
    # The coverage count says nothing about rowids. A dirty index could have
    # been maintained by an older writer, so don't revive its alignment claim.
    if is_dirty(conn, FTS) and not is_dirty(conn, ROWID_ALIGNMENT):
        mark_dirty(conn, ROWID_ALIGNMENT)
    counts = count_fts_drift(conn)
    if counts["orphaned_count"] or counts["missing_count"]:
        mark_dirty(conn, FTS)
        return True
    mark_clean(conn, FTS)
    return False


# SQLite caps bound parameters (SQLITE_MAX_VARIABLE_NUMBER). Below this many
# candidate ids we push the scope into the FTS query (so LIMIT selects the top-N
# *in-scope* hits); above it we skip the IN clause and leave the caller to
# post-filter a wider global fetch. Narrow scopes — the case the pushdown exists
# to protect — are always well under this bound.
_FTS_INLINE_SCOPE_MAX = 900


def _derivative_exclusion_clause(conn: sqlite3.Connection) -> tuple[str, tuple[str, ...]]:
    """SQL predicate excluding events in derivative exchanges or legacy derivative conversations.

    Expects ``events e`` to be in scope. Returns ``("", ())`` when no
    ``siftd:derivative`` tag exists so non-derivative corpora pay zero extra joins.
    """
    if not table_exists(conn, "tags") or not table_exists(conn, "tag_assignments"):
        return "", ()

    from siftd.storage.tags import DERIVATIVE_TAG, get_tag_id

    tag_id = get_tag_id(conn, DERIVATIVE_TAG)
    if tag_id is None:
        return "", ()
    clause = (
        " AND NOT EXISTS ("
        "SELECT 1 FROM tag_assignments ta "
        "WHERE ta.target_kind = 'exchange' AND ta.target_id = e.id AND ta.tag_id = ?"
        ")"
        " AND NOT EXISTS ("
        "SELECT 1 FROM tag_assignments ta "
        "WHERE ta.target_kind = 'exchange' AND ta.target_id = e.parent_id AND ta.tag_id = ?"
        ")"
        " AND NOT EXISTS ("
        "SELECT 1 FROM tag_assignments ta "
        "WHERE ta.target_kind = e.kind AND ta.target_id = e.id AND ta.tag_id = ?"
        ")"
        " AND NOT EXISTS ("
        "SELECT 1 FROM tag_assignments ta "
        "WHERE ta.target_kind = 'conversation' AND ta.target_id = e.conversation_id AND ta.tag_id = ?"
        ")"
    )
    return clause, (tag_id, tag_id, tag_id, tag_id)


def search_content(
    conn: sqlite3.Connection,
    query: str,
    limit: int = 20,
    *,
    raw_fts: bool = False,
    conversation_ids: set[str] | None = None,
    exclude_derivative: bool = False,
) -> list[dict]:
    """Search text content using FTS5 MATCH.

    Returns list of dicts with: conversation_id, event_id, kind, snippet, rank.

    ``conversation_ids`` optionally constrains the match to a candidate set at
    query level, so ``limit`` selects the top-N in-scope hits rather than the
    top-N global hits (which a scoped caller would then post-filter, losing
    in-scope evidence buried below the global cap). Pushed down only for sets
    small enough to fit SQLite's bound-parameter limit; larger sets fall back to
    an unscoped match and rely on the caller's post-filter.
    """
    sanitized = sanitize_fts5_query(query, raw=raw_fts, operator="and")
    if sanitized.fts_query is None:
        return []
    scope_clause = ""
    scope_params: tuple = ()
    if conversation_ids is not None and 0 < len(conversation_ids) <= _FTS_INLINE_SCOPE_MAX:
        placeholders = ",".join("?" * len(conversation_ids))
        scope_clause = f" AND content_fts.conversation_id IN ({placeholders})"
        scope_params = tuple(conversation_ids)
    excl_clause, excl_params = _derivative_exclusion_clause(conn) if exclude_derivative else ("", ())
    cur = conn.execute(
        f"""
        SELECT
            content_fts.conversation_id,
            content_fts.event_id,
            e.kind,
            {_SNIPPET_EXPR} as snippet,
            content_fts.rank
        FROM content_fts
        JOIN events e ON e.id = content_fts.event_id
        WHERE content_fts MATCH ?{scope_clause}{excl_clause}
        ORDER BY content_fts.rank
        LIMIT ?
        """,
        (sanitized.fts_query, *scope_params, *excl_params, limit),
    )
    return [
        {
            "conversation_id": row["conversation_id"],
            "event_id": row["event_id"],
            "kind": row["kind"],
            "snippet": row["snippet"],
            "rank": row["rank"],
        }
        for row in cur.fetchall()
    ]


def _fts5_conversation_ids_ordered(
    conn: sqlite3.Connection,
    fts_query: str,
    limit: int,
    *,
    excl_clause: str = "",
    excl_params: tuple[str, ...] = (),
) -> list[str]:
    """Run FTS5 MATCH and return distinct conversation IDs (best-first).

    Paged rather than grouped, and the difference is not cosmetic. ``GROUP BY
    conversation_id ORDER BY MIN(rank)`` looks like the direct expression of the
    question, but `conversation_id` is an FTS5 **UNINDEXED** column: reading it
    means fetching the row's content from the content shadow table, so grouping
    over every match reads the whole matched slice of a 307 MB table. On the
    production anchor a common two-token query (5,823 matching rows) took
    **1,187 ms and 11,587 statements** that way, against 8 ms and 5,812 for the
    same ranking with a limit.

    So the ranking is done once, over ids only, and a bounded page is materialised
    and de-duplicated here. A short page (hits clustered in few conversations)
    extends, and only exhausting the matches answers "fewer than `limit`". The
    order is unchanged: the first appearance of a conversation is its best hit.
    """
    wanted = max(limit, 1)
    page = max(wanted * 4, 50)
    seen: dict[str, None] = {}
    if excl_clause:
        sql = (
            "SELECT content_fts.conversation_id FROM content_fts "
            "JOIN events e ON e.id = content_fts.event_id "
            f"WHERE content_fts MATCH ?{excl_clause} "
            "ORDER BY content_fts.rank LIMIT ?"
        )
    else:
        sql = (
            "SELECT conversation_id FROM content_fts "
            "WHERE content_fts MATCH ? "
            "ORDER BY rank LIMIT ?"
        )
    while True:
        rows = conn.execute(sql, (fts_query, *excl_params, page)).fetchall()
        for row in rows:
            seen.setdefault(row["conversation_id"], None)
            if len(seen) >= wanted:
                return list(seen)
        if len(rows) < page:
            return list(seen)
        page *= 4


@dataclass(frozen=True)
class Fts5Recall:
    """FTS5 recall decision result for a query."""

    conversation_ids: list[str]
    mode: str
    fts_query: str | None


def fts5_recall_conversations(
    conn: sqlite3.Connection,
    query: str,
    limit: int = 80,
    *,
    raw_fts: bool = False,
    exclude_derivative: bool = False,
) -> tuple[set[str], str]:
    """FTS5 recall: try AND semantics first, fall back to OR for broader recall.

    Args:
        conn: Database connection.
        query: Search query string.
        limit: Maximum conversation IDs to return.
        raw_fts: If True, pass query directly to FTS5 without sanitization and
            skip OR fallback.
        exclude_derivative: If True, ignore hits in derivative exchanges or
            legacy derivative conversations.

    Returns:
        Tuple of (conversation_id set, mode string).
        Mode is "and", "or", or "none".
    """
    recall = fts5_recall_details(
        conn, query, limit=limit, raw_fts=raw_fts, exclude_derivative=exclude_derivative,
    )
    return set(recall.conversation_ids), recall.mode


def fts5_recall_details(
    conn: sqlite3.Connection,
    query: str,
    *,
    limit: int = 80,
    min_and_hits: int = 10,
    raw_fts: bool = False,
    exclude_derivative: bool = False,
) -> Fts5Recall:
    """FTS5 recall with detail about the chosen query form.

    Default (raw_fts=False): sanitizes user input (quoted tokens, operators
    stripped from control position), then falls back to OR if AND yields fewer
    than min_and_hits results. Short tokens (one/two letters) are preserved.

    Raw mode (raw_fts=True): passes query directly to FTS5 without sanitization
    and skips the OR fallback entirely.

    Args:
        conn: Database connection.
        query: Search query string.
        limit: Maximum conversation IDs to return.
        min_and_hits: Minimum conversations to keep AND mode (default: 10).
        raw_fts: If True, use raw FTS5 syntax; skip sanitization and OR fallback.
        exclude_derivative: If True, ignore hits in derivative exchanges or
            legacy derivative conversations.

    Returns:
        Fts5Recall with ordered conversation IDs, mode string, and the concrete
        FTS5 MATCH expression used (fts_query).
    """
    sanitized = sanitize_fts5_query(query, raw=raw_fts, operator="and")
    if sanitized.fts_query is None:
        return Fts5Recall(conversation_ids=[], mode="none", fts_query=None)

    excl_clause, excl_params = _derivative_exclusion_clause(conn) if exclude_derivative else ("", ())

    # Phase 1: AND (or raw query)
    try:
        ids = _fts5_conversation_ids_ordered(
            conn, sanitized.fts_query, limit, excl_clause=excl_clause, excl_params=excl_params,
        )
        if (raw_fts and ids) or (not raw_fts and len(ids) >= min_and_hits):
            return Fts5Recall(conversation_ids=ids, mode="and", fts_query=sanitized.fts_query)
    except sqlite3.OperationalError as e:
        log.warning("fts5 phase 1 failed for query %r: %s", query, e)

    # Phase 2: OR rewrite for broader recall (skipped in raw mode)
    if not raw_fts and sanitized.tokens:
        or_query = " OR ".join(f'"{t}"' for t in sanitized.tokens)
        try:
            ids = _fts5_conversation_ids_ordered(
                conn, or_query, limit, excl_clause=excl_clause, excl_params=excl_params,
            )
            if ids:
                return Fts5Recall(conversation_ids=ids, mode="or", fts_query=or_query)
        except sqlite3.OperationalError as e:
            log.warning("fts5 phase 2 or-rewrite failed: %s", e)

    return Fts5Recall(conversation_ids=[], mode="none", fts_query=None)


def fts5_best_hit_for_conversation(
    conn: sqlite3.Connection,
    fts_query: str,
    *,
    conversation_id: str,
) -> dict | None:
    """Return the best (lowest-rank) hit for a conversation, including snippet."""
    cur = conn.execute(
        f"""
        SELECT
            e.kind,
            {_SNIPPET_EXPR} as snippet,
            content_fts.rank
        FROM content_fts
        JOIN events e ON e.id = content_fts.event_id
        WHERE content_fts MATCH ?
          AND content_fts.conversation_id = ?
        ORDER BY content_fts.rank
        LIMIT 1
        """,
        (fts_query, conversation_id),
    )
    row = cur.fetchone()
    if not row:
        return None
    return {"kind": row["kind"], "snippet": row["snippet"], "rank": row["rank"]}


def fts5_first_event_in_conversation(
    conn: sqlite3.Connection,
    phrase: str,
    *,
    conversation_id: str,
    limit: int | None = 1,
) -> str | None | list[str]:
    """Return the event_id(s) of FTS5 phrase match(es) in chronological order.

    Sorts by rowid (insertion order) rather than relevance rank so 'first'
    means the earliest occurrence in the conversation timeline.

    Args:
        conn: Database connection.
        phrase: Literal phrase text to match. Internally wrapped as an FTS5
            phrase query with embedded quotes escaped.
        conversation_id: Scope match to this conversation.
        limit: When 1 (default), returns the first event_id as str | None.
            When None, returns all matching event_ids as list[str].

    Returns:
        When limit=1: event_id string, or None if no match.
        When limit=None: list of event_id strings (may be empty).
    """
    escaped = phrase.replace('"', '""')
    phrase_query = f'"{escaped}"'
    sql = """
        SELECT content_fts.event_id
        FROM content_fts
        WHERE content_fts MATCH ?
          AND content_fts.conversation_id = ?
        ORDER BY content_fts.rowid
    """
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    cur = conn.execute(sql, (phrase_query, conversation_id))
    rows = cur.fetchall()
    if limit == 1:
        return rows[0]["event_id"] if rows else None
    return [row["event_id"] for row in rows]


def fts5_all_events_in_conversation(
    conn: sqlite3.Connection,
    phrase: str,
    *,
    conversation_id: str,
) -> list[str]:
    """Return all event_ids matching phrase in chronological order.

    Thin wrapper around fts5_first_event_in_conversation with limit=None.
    """
    result = fts5_first_event_in_conversation(conn, phrase, conversation_id=conversation_id, limit=None)
    assert isinstance(result, list)
    return result
