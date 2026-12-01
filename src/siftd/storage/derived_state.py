"""Dirty flags for the derived tier: which derived products an unindexed write has dated.

The FTS index is derived from ``event_content``, and the question "is it stale?"
was answered by two anti-joins over the whole table — run on every search, because
nothing cheaper recorded that a write had landed. This module is that cheaper
record: a one-row-per-product flag that a write sets and an indexer clears.

Four decisions shape it, and each one is load-bearing:

**The flag is set by SQL triggers, not by Python.** `delete_conversations`,
`merge_database`, backfill, migrations and an out-of-band ``sqlite3`` edit all
change ``event_content`` without going through ingest, so a Python-side
``mark_dirty`` call is a rule a new writer can forget. A trigger on
``event_content`` fires for every one of them, including rows removed by
``ON DELETE CASCADE``, which a caller-side call cannot see. The flag therefore
cannot be forgotten by construction rather than by discipline.

**The steady state costs a btree probe per row, not a statement.** Each trigger
carries a ``WHEN`` guard on the flag, so its body — the only write — runs once,
on the first content write after a clean state. The trigger still *fires* per
row, and SQLite reports that to a trace callback, so a statement-count harness
sees one extra statement per content row; there is no way around that from
inside SQL. (Measured: the guarded body is ~1.0 µs per row on a warm connection
and suppresses every write after the first. ``./dev perf`` records the ingest
delta; see the campaign state doc.)

**Clearing is a claim about coverage, so only a covering writer may clear.**
``mark_clean`` is unconditional, but ``dirty_scope`` exists for the partial
writers: it snapshots the flag *before* the scope's own writes and ``settle``s
only when the snapshot was clean *and* its own writes were the only flags —
``mark_dirty`` bumps a generation. An FTS scope expects zero bumps: its
content triggers only toggle the flag, while an integrity finding in a nested
prune or insert bumps the generation and must survive the outer scope. A
rollup scope spanning commits compares the generation against the bumps it
caused. A flag that was
already dirty may describe an earlier, unrelated write this indexer did not
cover, so it stays dirty until something rebuilds the index. Without that rule, a direct
``INSERT INTO event_content`` followed by any later ingest would be cleared by
an indexer that never saw it — a silent stale index, which is the defect the
tripwire exists to prevent.

**Absence is dirty.** ``derived_state`` is created on the first write-open that
lacks it (no ``SCHEMA_VERSION`` bump: no stored row changes meaning), so a
database that predates this module cannot answer "clean" — nothing recorded its
writes. ``is_dirty`` returns True when the table, or the product's row, is
absent, and ``siftd.storage.fts`` falls back to the exact anti-join in that case.
``ensure_derived_state`` says whether a write-open created or repaired something;
only then does that open pay for a count, because only then does the recorded
value stop describing the database. A flag that was already dirty is left alone:
every index-writing path settles it in the same transaction as its content
writes, so a rollback keeps the two in step and a surviving dirty flag means a
write nobody indexed — a rebuild's job, not a re-count's.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from siftd.domain.models import (
    BILLED_MODEL_ATTRIBUTE,
    SESSION_COVERED_RESPONSE_ATTRIBUTE,
    UNALLOCATED_SESSION_USAGE_ATTRIBUTE,
)
from siftd.storage.sql_helpers import table_exists

# The derived products this table tracks. `name` is a column rather than a fixed
# row because each tier has its own writer set and its own cost of being wrong:
#
#   fts      the FTS5 index, flagged by triggers on `event_content`
#   rollups  usage_by_conv_model, conversation_stats and tool_usage_by_conv.
#            Maintained by writers at conversation grain. Triggers witness input
#            writes and legacy rewrites that do not maintain the new tool stats.
FTS = "fts"
ROLLUPS = "rollups"

_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS derived_state (
    name       TEXT PRIMARY KEY,
    dirty      INTEGER NOT NULL DEFAULT 0,
    generation INTEGER NOT NULL DEFAULT 0
)
"""

# One trigger per statement kind that can change the index's input. The column
# list on the UPDATE trigger is the subset that reaches `content_fts`: `content`
# is the indexed text, `event_id` is the row's join to its conversation, and
# `block_index` is the block's identity in the conversation. A column outside
# that set (e.g. `block_type`, which only decides indexability at insert time)
# cannot change an existing index row and does not fire.
#
# Every body is guarded so a clean state costs one probe rather than one write:
# the `WHEN` reads the flag, and the upsert keeps the row's value at 1. The
# `ON CONFLICT` arm covers a row that was deleted out from under the trigger.
_TRIGGERS: dict[str, str] = {
    "tr_event_content_fts_dirty_insert": """
        CREATE TRIGGER IF NOT EXISTS tr_event_content_fts_dirty_insert
        AFTER INSERT ON event_content
        WHEN NOT EXISTS (SELECT 1 FROM derived_state WHERE name = 'fts' AND dirty = 1)
        BEGIN
            INSERT INTO derived_state (name, dirty) VALUES ('fts', 1)
                ON CONFLICT(name) DO UPDATE SET dirty = 1;
        END
    """,
    "tr_event_content_fts_dirty_update": """
        CREATE TRIGGER IF NOT EXISTS tr_event_content_fts_dirty_update
        AFTER UPDATE OF content, event_id, block_index ON event_content
        WHEN NOT EXISTS (SELECT 1 FROM derived_state WHERE name = 'fts' AND dirty = 1)
        BEGIN
            INSERT INTO derived_state (name, dirty) VALUES ('fts', 1)
                ON CONFLICT(name) DO UPDATE SET dirty = 1;
        END
    """,
    "tr_event_content_fts_dirty_delete": """
        CREATE TRIGGER IF NOT EXISTS tr_event_content_fts_dirty_delete
        AFTER DELETE ON event_content
        WHEN NOT EXISTS (SELECT 1 FROM derived_state WHERE name = 'fts' AND dirty = 1)
        BEGIN
            INSERT INTO derived_state (name, dirty) VALUES ('fts', 1)
                ON CONFLICT(name) DO UPDATE SET dirty = 1;
        END
    """,
}

TRIGGER_NAMES: tuple[str, ...] = tuple(_TRIGGERS)

# Rollups distinguish a normal generation bump (a HEAD store intending to
# refresh its conversation) from an input write no maintainer has claimed.
# The latter must bump even if a HEAD ingest already has work pending. Once
# recorded, it is sticky until a covering rebuild, so a million legacy inserts
# cost one flag write, not a million. Both states answer `is_dirty`.
_UNCOVERED = 2
_OLD_ROLLUP_TRIGGER = "tr_conversation_stats_legacy_insert"


def _rollup_trigger_sql() -> dict[str, str]:
    triggers: dict[str, str] = {}

    def add(table: str, op: str, condition: str = "1") -> None:
        name = f"tr_{table}_rollups_{op.split()[0].lower()}"
        triggers[name] = f"""
            CREATE TRIGGER {name} AFTER {op} ON {table}
            WHEN ({condition}) AND NOT EXISTS (
                SELECT 1 FROM derived_state WHERE name = '{ROLLUPS}' AND dirty = {_UNCOVERED}
            )
            BEGIN
                INSERT INTO derived_state (name, dirty, generation) VALUES ('{ROLLUPS}', {_UNCOVERED}, 1)
                    ON CONFLICT(name) DO UPDATE SET dirty = excluded.dirty, generation = generation + 1;
            END
        """

    def changed(table: str, columns: str, condition: str = "1") -> None:
        changes = " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in columns.split(", "))
        add(table, f"UPDATE OF {columns}", f"({changes}) AND ({condition})")

    def parent_exists(table: str, key: str, parent: str) -> str:
        return f"EXISTS (SELECT 1 FROM {table} WHERE id = {parent}.{key})"

    def usage_attribute(row: str) -> str:
        return f"""({row}.target_kind = 'response' AND {row}.key IN (
                    'cache_read_input_tokens', 'cache_creation_input_tokens',
                    '{BILLED_MODEL_ATTRIBUTE}', '{SESSION_COVERED_RESPONSE_ATTRIBUTE}'))
                OR ({row}.target_kind = 'conversation' AND {row}.scope = 'analyzer'
                    AND {row}.key = '{UNALLOCATED_SESSION_USAGE_ATTRIBUTE}')"""

    # A whole-conversation FK cascade also deletes the derived rows, so it is
    # already covered. Direct child deletes still need a witness. A cascade
    # from a single event is witnessed by the events trigger, not its payload.
    add("conversations", "INSERT")  # even a conversation with no events
    changed("conversations", "harness_id")
    for table, parent, key, columns in (
        ("events", "conversations", "conversation_id", "kind, conversation_id"),
        ("event_response", "events", "event_id", "event_id, model_id, provider_id, input_tokens, output_tokens"),
        ("event_tool_call", "events", "event_id", "event_id, tool_id"),
        ("conversation_model_usage", "conversations", "conversation_id",
         "conversation_id, model_id, input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens"),
    ):
        add(table, "INSERT")
        add(table, "DELETE", parent_exists(parent, key, "OLD"))
        changed(table, columns)

    add("attributes", "INSERT", usage_attribute("NEW"))
    add("attributes", "DELETE", f"""({usage_attribute('OLD')}) AND (
        (OLD.target_kind = 'response' AND {parent_exists('events', 'target_id', 'OLD')}) OR
        (OLD.target_kind = 'conversation' AND {parent_exists('conversations', 'target_id', 'OLD')}))""")
    changed("attributes", "target_kind, target_id, key, value, scope",
            f"({usage_attribute('NEW')}) OR ({usage_attribute('OLD')})")
    add("pricing", "INSERT")
    add("pricing", "DELETE")
    # 0.14.0 UPSERTs on every write-open even if the rates did not change.
    changed("pricing", "model_id, provider_id, input_per_mtok, output_per_mtok, "
            "cache_read_per_mtok, cache_creation_per_mtok")
    changed("harnesses", "source")
    changed("models", "name, creator")
    changed("providers", "name")

    # A completed legacy rebuild can damage tool stats even with no input writes.
    add("conversation_stats", "INSERT", "NEW.maintains_tool_stats = 0")
    return triggers


_ROLLUP_TRIGGERS = _rollup_trigger_sql()
_ROLLUP_TRIGGER_PLACEHOLDERS = ", ".join("?" for _ in _ROLLUP_TRIGGERS)
_ROLLUP_STATE_SQL = f"""
    SELECT dirty OR (SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger'
                     AND name IN ({_ROLLUP_TRIGGER_PLACEHOLDERS})) != {len(_ROLLUP_TRIGGERS)}, generation
    FROM derived_state WHERE name = '{ROLLUPS}'
"""


def ensure_rollup_writer_guard(conn: sqlite3.Connection) -> bool:
    """Install missing witnesses on write-open, after the tables and columns exist."""
    existing = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    if _OLD_ROLLUP_TRIGGER in existing:
        conn.execute(f"DROP TRIGGER {_OLD_ROLLUP_TRIGGER}")
    missing = _ROLLUP_TRIGGERS.keys() - existing
    for name in sorted(missing):
        conn.execute(_ROLLUP_TRIGGERS[name])
    return bool(missing)


def _rollup_state(conn: sqlite3.Connection) -> tuple[bool, int]:
    """One snapshot of the flag, witness coverage and the generation it refers to."""
    try:
        row = conn.execute(_ROLLUP_STATE_SQL, tuple(_ROLLUP_TRIGGERS)).fetchone()
    except sqlite3.OperationalError as exc:
        if _is_missing_table(exc):
            return True, 0
        raise
    return (bool(row[0]), int(row[1])) if row else (True, 0)


def uncovered_rollup_inputs(conn: sqlite3.Connection) -> bool:
    """Whether an unclaimed mutation was recorded before the caller's own writes."""
    return conn.execute(
        "SELECT 1 FROM derived_state WHERE name = ? AND dirty = ?", (ROLLUPS, _UNCOVERED),
    ).fetchone() is not None


def record_rollup_store(conn: sqlite3.Connection, *, was_uncovered: bool) -> None:
    """Claim exactly one store's generation bump, without clearing earlier drift.

    The caller holds the writer lock from the snapshot of `was_uncovered` until
    this call. It wrote exactly one conversation's inputs. If a witness was set
    in that interval it belongs to this conversation; adopt its bump as the
    store's. An earlier witness must stay sticky, separately from this store.
    """
    if was_uncovered:
        mark_dirty(conn, ROLLUPS)
    else:
        conn.execute(
            "INSERT INTO derived_state (name, dirty, generation) VALUES (?, 1, 1)"
            " ON CONFLICT(name) DO UPDATE SET dirty = 1,"
            " generation = generation + (dirty != ?)",
            (ROLLUPS, _UNCOVERED),
        )


def ensure_derived_state_table(conn: sqlite3.Connection) -> None:
    """Restore the tripwires' table before any of their inputs are written."""
    conn.execute(_TABLE_DDL)


def ensure_derived_state(conn: sqlite3.Connection) -> bool:
    """Create the flag table and the ``event_content`` triggers where either is missing.

    Called from the write-open path only, idempotently, inside the migration
    transaction. Returns True when the recorded value cannot be trusted, so the
    caller re-derives it once with an exact count (``reconcile_fts_state``):

      - the table was created: an existing database's index was maintained by
        writers that recorded nothing here, so its first value is "verify";
      - a trigger was missing and has just been recreated: rows written while it
        was gone went unrecorded (this is also what makes a dropped trigger
        self-healing rather than silent);
      - the product's row was deleted.

    False means the stored value still describes the database, and the caller
    must not pay for a count — a *dirty* flag is not evidence of a lost write.
    Every writer that indexes also settles the flag in its own transaction, so
    SQLite's rollback covers both sides and a crash cannot leave the two out of
    step. "Dirty" therefore means "a write landed that this connection did not
    index", which only a rebuild or an explicit count can resolve; running the
    count on every write-open would charge every ``tag``/``ingest``/``search``
    for a fact that has not changed.
    """
    created = not table_exists(conn, "derived_state")
    ensure_derived_state_table(conn)
    _add_generation_column(conn)

    existing = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
    }
    missing = [name for name in _TRIGGERS if name not in existing]
    for name in missing:
        conn.execute(_TRIGGERS[name])

    if created:
        conn.execute("INSERT INTO derived_state (name, dirty) VALUES (?, 1)", (FTS,))
        return True

    unrecorded = (
        conn.execute("SELECT 1 FROM derived_state WHERE name = ?", (FTS,)).fetchone() is None
    )
    if unrecorded:
        mark_dirty(conn, FTS)
    return bool(missing or unrecorded)


def _add_generation_column(conn: sqlite3.Connection) -> None:
    """Add ``generation`` to a ``derived_state`` table that predates it (create-if-missing).

    A derived-tier shape change, not a stored-row meaning change: no
    ``SCHEMA_VERSION`` bump, and an existing database starts all generations at
    0, which is correct — it has recorded no flag events under the new rule yet.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(derived_state)")}
    if "generation" not in columns:
        conn.execute(
            "ALTER TABLE derived_state ADD COLUMN generation INTEGER NOT NULL DEFAULT 0"
        )


def _is_missing_table(exc: sqlite3.OperationalError) -> bool:
    """Whether ``exc`` is SQLite reporting that ``derived_state`` is not there.

    The flag is read on the search path and written once per stored conversation,
    so probing ``sqlite_master`` first costs a statement every time — and the
    answer cannot change under a connection between two statements of the same
    transaction. Attempting the statement is the probe. A failed statement does
    not abort the surrounding transaction, which is what makes this safe inside
    the write path.
    """
    return "no such table" in str(exc).lower()


def is_dirty(conn: sqlite3.Connection, name: str) -> bool:
    """Whether ``name``'s derived product needs verification.

    Absent table or row answers True. Rollups also need every witness trigger
    before their flag can be trusted. This never writes.
    """
    if name == ROLLUPS:
        return _rollup_state(conn)[0]
    try:
        row = conn.execute("SELECT dirty FROM derived_state WHERE name = ?", (name,)).fetchone()
    except sqlite3.OperationalError as exc:
        if _is_missing_table(exc):
            return True
        raise
    return row is None or bool(row[0])


def mark_dirty(conn: sqlite3.Connection, name: str) -> bool:
    """Flag ``name`` for verification, bumping its generation. False when the table is absent.

    Writers that change derived inputs *outside* a trigger's reach — a new
    derived tier, a changed price, or a propagation that is not a write to
    ``event_content`` — call this explicitly. An FTS mismatch uses it to
    prevent an enclosing scope from clearing the flag.

    Every call bumps ``generation``, even when the flag is already set. A
    boolean cannot distinguish "my writes set this" from "someone else's did
    too", and a scope that spans commits (an ingest run) has to make exactly
    that distinction before it clears the flag — see ``DirtyScope.settle``. The
    cost is one row update per call, on a row already dirty; measured as part of
    ``ingest.cold`` in ``./dev perf``.
    """
    try:
        conn.execute(
            "INSERT INTO derived_state (name, dirty, generation) VALUES (?, 1, 1)"
            " ON CONFLICT(name) DO UPDATE SET dirty = MAX(derived_state.dirty, 1),"
            " generation = derived_state.generation + 1",
            (name,),
        )
    except sqlite3.OperationalError as exc:
        if _is_missing_table(exc):
            return False
        raise
    return True


def mark_clean(conn: sqlite3.Connection, name: str) -> bool:
    """Record that ``name`` is derived from the current writes. Returns False when absent.

    Only for a writer that covered *everything* dirty (a full rebuild) or for
    one whose coverage a :class:`DirtyScope` vouched for. An unqualified call
    from a partial indexer can clear a flag that describes someone else's write.
    """
    try:
        conn.execute(
            "INSERT INTO derived_state (name, dirty, generation) VALUES (?, 0, 0)"
            " ON CONFLICT(name) DO UPDATE SET dirty = 0, generation = 0",
            (name,),
        )
    except sqlite3.OperationalError as exc:
        if _is_missing_table(exc):
            return False
        raise
    return True


def generation(conn: sqlite3.Connection, name: str) -> int:
    """How many times ``name`` has been flagged since it was last clean.

    Absent table or row answers 0; ``settle`` treats that as "nothing to compare
    against" and refuses to clear (see :class:`DirtyScope`).
    """
    try:
        row = conn.execute(
            "SELECT generation FROM derived_state WHERE name = ?", (name,)
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if _is_missing_table(exc):
            return 0
        raise
    return int(row[0]) if row else 0


@dataclass(frozen=True)
class DirtyScope:
    """The dirty flag as it stood before one write scope's own writes.

    Take it *before* the scope writes content, and settle after the scope's
    index write. ``settle`` clears only when it can prove its own writes were
    the only ones that flagged the product — two conditions:

    * the snapshot was clean: a flag already dirty may describe an earlier write
      this scope did not cover, and only the verifier (``reconcile_fts_state``
      on a write-open, or a full rebuild) may clear that;
    * the generation advanced by exactly the flags this scope caused
      (``own_bumps``). A boolean flag cannot tell "my writes set it" from
      "someone else's did too", and a scope can span commits — an ingest run
      snapshots before its first store and settles after many per-conversation
      commits, where a price change in another process flags the rollups in
      between. Clearing that flag would leave the other writer's stale costs in
      place with nothing to notice.

    Pass ``own_bumps=0`` when the scope's only writes are content triggers.
    This preserves integrity findings raised by a nested FTS operation even
    within a single transaction. ``None`` only checks the entry snapshot.
    """

    name: str
    was_dirty: bool
    #: ``generation`` at entry, the baseline ``own_bumps`` is added to.
    generation: int = 0

    def settle(self, conn: sqlite3.Connection, *, own_bumps: int | None = None) -> bool:
        """Clear the flag if this scope provably covered everything dirty. Returns whether it cleared."""
        if self.was_dirty:
            return False
        if own_bumps is not None and generation(conn, self.name) != self.generation + own_bumps:
            return False
        # A concurrent full rebuild can reset the generation between commits.
        # An unclaimed input witness is never this run's, even if the count
        # happens to match after such a reset.
        if self.name == ROLLUPS and uncovered_rollup_inputs(conn):
            return False
        return mark_clean(conn, self.name)


def dirty_scope(conn: sqlite3.Connection, name: str) -> DirtyScope:
    """Snapshot ``name``'s flag and generation for a scope that will cover its own writes."""
    if name == ROLLUPS:
        was_dirty, started_at = _rollup_state(conn)
        return DirtyScope(name=name, was_dirty=was_dirty, generation=started_at)
    return DirtyScope(
        name=name, was_dirty=is_dirty(conn, name), generation=generation(conn, name)
    )
