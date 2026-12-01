"""Merge an external SQLite database (slice) into the main siftd database.

Uses ATTACH DATABASE for efficient cross-DB INSERT...SELECT. Vocabulary
tables are matched by natural key and remapped — the same harness/model/
workspace may have different ULIDs on each machine. Core tables use
INSERT OR IGNORE so UNIQUE constraints handle dedup naturally.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path

from siftd.storage.derived_state import FTS, ROLLUPS, dirty_scope, is_dirty, mark_clean
from siftd.storage.fts import rebuild_fts_index
from siftd.storage.replacement import (
    ConversationCarryover,
    restore_and_report,
    snapshot_conversation,
)
from siftd.storage.sql_helpers import has_conversation_owners_table, table_exists
from siftd.storage.sqlite import delete_conversations, open_database, schema_version

logger = logging.getLogger(__name__)


def merge_database(
    target_db: Path,
    source_path: Path,
    *,
    dry_run: bool = False,
    replace: bool = True,
    before_commit: Callable[[sqlite3.Connection, dict], None] | None = None,
    preflight: bool = True,
    user_id: str | None = None,
) -> dict:
    """Merge a source database (slice) into the target database.

    Args:
        target_db: Path to the main siftd database.
        source_path: Path to the source database to merge in.
        dry_run: If True, compute counts but roll back all changes.
        replace: If True (default), replace stale conversations with newer
            versions from the source. If False, keep existing versions.
        before_commit: Optional callback(conn, stats) invoked after merge
            but before commit.  Runs in the same transaction as the merge,
            so any writes are atomic with the merge itself.
        preflight: If True (default), run structural integrity checks on the
            source before merging. Pass False when the caller has already
            run preflight (e.g. receive_database calls merge_database after
            its own preflight check).
        user_id: Pushing identity. When set (and the target has a
            ``conversation_owners`` table), the merge is owner-partitioned: it
            may only insert into / replace conversations the pusher owns or that
            are unowned. None (single-tenant / SSH) merges unrestricted. This is
            the multi-tenant write-IDOR guard — without it one client can forge
            content into, or destroy, another tenant's conversations.

    Returns:
        Dict with counts of merged entities.

    Raises:
        FileNotFoundError: If either database does not exist.
        PreflightError: If preflight=True and source fails integrity checks.
    """
    if not target_db.exists():
        raise FileNotFoundError(f"Target database not found: {target_db}")
    if not source_path.exists():
        raise FileNotFoundError(f"Source database not found: {source_path}")

    if preflight:
        from siftd.api.database import run_preflight
        run_preflight(source_path)

    conn = open_database(target_db)
    try:
        conn.execute("ATTACH DATABASE ? AS src", (str(source_path),))

        # Reject schema version mismatch — merge is for same-version slices.
        target_ver = schema_version(conn)
        source_ver = schema_version(conn, "src")
        if target_ver != source_ver:
            conn.execute("DETACH DATABASE src")
            raise RuntimeError(
                f"Schema version mismatch: target is v{target_ver}, "
                f"source is v{source_ver}. Both databases must be the same "
                f"schema version to merge."
            )

        source_missing = _missing_merge_runtime_schema(conn, "src")
        if source_missing:
            conn.execute("DETACH DATABASE src")
            missing = ", ".join(source_missing)
            raise RuntimeError(
                "Source database is missing required runtime schema: "
                f"{missing}. Open it with the current build before merging."
            )

        # Foreign keys stay ON (as `open_database` left them) rather than being
        # switched off for the merge, so that `ON DELETE CASCADE` fires and a
        # replaced conversation's delete closure is the one the schema declares
        # — not a second copy kept in sync by hand, which is what it was until
        # #51 and which went stale exactly once: the v9 derived-tier tables were
        # added, merge was not updated, and every replacing merge failed its own
        # `foreign_key_check` permanently (#20).
        #
        # They are additionally *deferred*, which is a smaller claim than it
        # looks. It is NOT that the merge inserts children before parents: the
        # step order below is parent-first throughout, and SQLite already defers
        # self-referential checks within a single statement, so `events.parent_id`
        # — the one place a cross-DB `INSERT ... SELECT` really can carry a child
        # ahead of its parent — needs nothing. Immediate checking passes today.
        # Deferring is what keeps that from mattering: it holds the parent-first
        # step order as an implementation detail rather than promoting it to a
        # load-bearing invariant that nothing states and no test covers, and it
        # routes every violation through one channel — the `foreign_key_check`
        # below, with a readable message — instead of a bare IntegrityError from
        # whichever statement happened to reach the dangling row first.
        #
        # It does not weaken the check. `INSERT OR IGNORE` does not swallow a
        # deferred violation: the row inserts, the counter holds, and COMMIT
        # raises. `foreign_key_check` catches it first; COMMIT is the backstop.
        #
        # `defer_foreign_keys` is per-transaction and resets at COMMIT, so it has
        # to be set *inside* one — and unlike `foreign_keys`, which is silently
        # ignored mid-transaction, it can be. Hence the explicit BEGIN: the
        # transaction otherwise starts implicitly at the first INSERT, well after
        # this point. The dry-run branch keeps its SAVEPOINT instead, which opens
        # a transaction of its own; adding a BEGIN there too would leave one open
        # at RELEASE, and DETACH cannot run inside a transaction.
        #
        # `recursive_triggers` is deliberately NOT set, though #51 proposed it.
        # It reads as necessary — the polymorphic cleanup has to fire for the
        # events and blocks the *cascade* deletes, not the statement — but SQLite
        # fires AFTER DELETE triggers for cascade-deleted rows either way, which
        # `test_replace_leaves_no_trace_of_the_old_conversation` pins.
        if dry_run:
            conn.execute("SAVEPOINT merge_dry_run")
        else:
            conn.execute("BEGIN")
        conn.execute("PRAGMA defer_foreign_keys = ON")

        # Snapshot the FTS dirty flag before the merge's own content writes, so
        # the scoped rebuild below can clear it: the scope is derived from the
        # content the merge just inserted, so it covers exactly that. Clean at
        # entry is the precondition (see storage/derived_state.py) — a merge
        # cannot vouch for writes it did not make.
        fts_scope = dirty_scope(conn, FTS)
        rollups_were_dirty = is_dirty(conn, ROLLUPS)

        stats = _merge_attached(conn, replace=replace, user_id=user_id)
        rollup_ids = stats.pop("_rollup_conversation_ids", [])

        # Index what this merge wrote, in the merge's own transaction —
        # unconditional (#49). In-transaction
        # because `_replace_stale_conversations` already deleted the replaced
        # rows' index entries below; splitting the delete from the insert is
        # what would leave a window where search sees neither version.
        #
        # The scope is derived from the *content* the source carried, not from
        # `new_conversation_ids`/`replaced_conversation_ids`. Those answer a
        # question about conversation rows, and the thing being indexed is
        # content rows: a conversation present in both databases under the same
        # id is neither new nor replaced, yet the `event_content` insert above
        # still adds the source's blocks to it. Scoping by conversation
        # bookkeeping left exactly that case unsearchable.
        if not dry_run:
            fts_ids = [
                row[0] for row in conn.execute("""
                    SELECT DISTINCT e.conversation_id
                    FROM src.event_content sec
                    CROSS JOIN main.events e
                    WHERE e.id = sec.event_id
                """).fetchall()
            ]
            # Pruning costs a scan of the whole index (`content_fts.conversation_id`
            # is FTS5 UNINDEXED): 2.7 s cold, ~0.14 s warm, for a push that may be
            # re-indexing twenty rows. It is also usually pointless, and that is
            # decidable without touching the index: a conversation that is new to
            # the target has no index rows to prune, and a replaced one had its
            # rows removed by the delete that replaced it (`delete_conversations`
            # clears `content_fts` itself). Only a conversation present under the
            # same id — neither new nor replaced, whose blocks this merge adds to —
            # can have rows that must go before the insert, which is what keeps it
            # from duplicating.
            already_indexed = set(stats["new_conversation_ids"]) | set(
                stats["replaced_conversation_ids"]
            )
            rebuild_fts_index(
                conn,
                conversation_ids=fts_ids,
                prune=not set(fts_ids) <= already_indexed,
                scope=fts_scope,
            )
            # Content triggers only toggle the flag. A nested replacement prune
            # can discover an alignment mismatch and bump its generation; that
            # finding must survive this scoped write.
            fts_scope.settle(conn, own_bumps=0)

        # Maintain the derived usage tier for what this merge wrote, in this same
        # transaction when the tier was current at entry: the delta covers exactly
        # the conversations the merge touched, so it can vouch for them the way the
        # FTS scope above vouches for its index rows. If the flag was already
        # dirty (a writer that indexes nothing, an upgrade, a changed price) the
        # merge cannot know what else is stale -- leave it set and let the
        # post-commit rebuild repair the whole tier.
        if not dry_run and rollup_ids and not rollups_were_dirty:
            from siftd.storage.usage_rollup import refresh_rollups

            refresh_rollups(conn, rollup_ids)
            mark_clean(conn, ROLLUPS)

        # Partial writes above use FTS5 allocation until alignment is proven.
        # Establish it here, where Θ(corpus) upgrade work is accepted, not in
        # whoever's next search. If a scoped write found drift, leave the flags
        # for the repair path instead of claiming the rest of the index is sound.
        if not dry_run:
            from siftd.storage.fts import realign_fts_rowids

            realign_fts_rowids(conn)

        # Validate FK integrity before committing (so failures are atomic), on
        # the dry run too. A dry run's whole job is to say what the real run
        # would do, and this is the check the real run can *fail* on — skipping
        # it made the one prediction worth having the one it could not make.
        # It was skipped because with foreign keys off both paths were equally
        # blind; now that the real path checks, parity is one condition.
        #
        # This used to be `PRAGMA foreign_key_check`, which walks every table in
        # the database — Θ(corpus) per push, 5-14 s on the production database,
        # to re-prove that a 7.8 GB database with no violations has none. The
        # rows this merge can make dangling are the slice's, and `_fk_violations`
        # asks about exactly those (see the coverage declaration below). COMMIT is
        # still the backstop for anything the declaration misses: the pragma above
        # sets `defer_foreign_keys`, so a violation anywhere in this transaction —
        # including one a trigger's delete left behind — fails the commit and
        # leaves the push with nothing, which is the same outcome with a worse
        # message.
        violations = _fk_violations(conn)
        if violations:
            if dry_run:
                conn.execute("ROLLBACK TO merge_dry_run")
                conn.execute("RELEASE merge_dry_run")
            else:
                conn.rollback()
            tables = {v[0] for v in violations}
            raise RuntimeError(
                f"Foreign key violations after merge (tables: {', '.join(sorted(tables))}). "
                "This may indicate a schema mismatch — please report this bug."
            )

        if before_commit and not dry_run:
            before_commit(conn, stats)

        if dry_run:
            conn.execute("ROLLBACK TO merge_dry_run")
            conn.execute("RELEASE merge_dry_run")
        else:
            conn.commit()

        conn.execute("DETACH DATABASE src")
    finally:
        conn.close()

    # The derived tier is current here unless the flag says otherwise: a merge
    # maintains it inside its own transaction (see above) whenever it was clean at
    # entry. A dirty flag means someone else's uncovered write (a raw edit, a
    # concurrent writer, an upgrade) or a price change noticed by the write-open
    # below, and only a full rebuild can repair that. Post-commit because it is
    # the repair path, not the common one: a failure here leaves the tier stale
    # and the flag set, so the next maintainer tries again.
    if not dry_run:
        post_conn = open_database(target_db)
        try:
            from siftd.api.database import refresh_planner_stats_after_write
            from siftd.storage.usage_rollup import rebuild_rollups

            if is_dirty(post_conn, ROLLUPS):
                rebuild_rollups(post_conn)
                post_conn.commit()
            # A receive-only server grows by merges alone; nothing else
            # would ever give its planner statistics (#80).
            refresh_planner_stats_after_write(post_conn)
        finally:
            post_conn.close()

    return stats


def _merge_attached(conn, *, replace: bool = True, user_id: str | None = None) -> dict:
    """Perform the merge with source attached as 'src'. Returns stats dict.

    When ``user_id`` is set and the target carries ownership data, the merge is
    owner-partitioned (multi-tenant write-IDOR guard): every cross-DB write is
    confined to conversations the pusher owns or that are unowned, so one
    client cannot inject content into, or destroy, another tenant's threads.
    When ``user_id`` is None (single-tenant / SSH) the merge is unrestricted —
    the eligible sets below resolve to "all rows" and behavior is unchanged.
    """
    owner_scoped = bool(user_id) and has_conversation_owners_table(conn)
    if owner_scoped and conn.execute("SELECT 1 FROM conversation_owners LIMIT 1").fetchone() is None:
        # Nothing is owned, so every conversation is eligible and the guard has
        # nothing to partition. Not a shortcut around the rule: this is the rule
        # evaluated once instead of once per conversation, and it is the state a
        # server is in until its first multi-tenant write.
        owner_scoped = False

    # --- Step 1: Vocabulary ID mapping ---
    conn.execute("""
        CREATE TEMP TABLE _id_map (
            table_name TEXT NOT NULL,
            source_id  TEXT NOT NULL,
            target_id  TEXT NOT NULL,
            PRIMARY KEY (table_name, source_id)
        )
    """)

    workspaces_matched = 0

    # 1. harnesses — match on name
    _map_vocabulary(conn, "harnesses", "name")

    # 2. models — match on raw_name
    _map_vocabulary(conn, "models", "raw_name")

    # 3. providers — match on name
    _map_vocabulary(conn, "providers", "name")

    # 4. tools — match on name
    _map_vocabulary(conn, "tools", "name")

    # 5. workspaces — special: match on git_remote first, fall back to path
    workspaces_matched = _map_workspaces(conn)

    # 6. tags — match on name
    _map_vocabulary(conn, "tags", "name")

    # 7. tool_aliases — match on (raw_name, remapped harness_id), remap both FKs
    _map_tool_aliases(conn)

    # NOTE: pricing is NOT merged. It is reference data (a fact about a model,
    # identical on every machine — see siftd.pricing), not per-machine data. Copying
    # it between machines was the contamination vector that froze stale prices via
    # INSERT OR IGNORE. The post-merge open_database() below reprojects the LOCAL
    # pricing reference onto the merged DB (including any newly-merged models), so
    # prices stay sourced from this machine's reference, not the source DB's.

    # --- Step 1b: Replace stale conversations with newer source versions ---
    replaced_conversations = 0
    replaced_conversation_ids: list[str] = []
    carryovers: dict[str, ConversationCarryover] = {}
    if replace:
        replaced_conversations, replaced_conversation_ids, carryovers = (
            _replace_stale_conversations(
                conn, user_id=user_id, owner_scoped=owner_scoped,
            )
        )

    # --- Step 2: Core tables with FK remapping ---

    # The conversations this merge creates: source ids with no target row yet
    # *and* no target row already claiming their natural key (the harness +
    # external_id unique index is the other way an insert deduplicates, and
    # `replace=False` leans on it). This used to be a temp-table copy of every
    # target conversation plus a `NOT IN` diff over it — Θ(target) work, per push,
    # however small the push. Two indexed anti-joins answer it over the slice.
    new_conversation_ids = [
        row[0]
        for row in conn.execute("""
            SELECT sc.id FROM src.conversations sc
            LEFT JOIN _id_map hm ON hm.table_name = 'harnesses' AND hm.source_id = sc.harness_id
            WHERE NOT EXISTS (SELECT 1 FROM main.conversations mc WHERE mc.id = sc.id)
              AND NOT EXISTS (
                    SELECT 1 FROM main.conversations mc
                    WHERE mc.harness_id = COALESCE(hm.target_id, sc.harness_id)
                      AND mc.external_id = sc.external_id)
        """)
    ]
    new_conversations = len(new_conversation_ids)
    src_conv_count = conn.execute("SELECT COUNT(*) FROM src.conversations").fetchone()[0]
    skipped_conversations = src_conv_count - new_conversations

    # conversations — remap harness_id, workspace_id
    conn.execute("""
        INSERT OR IGNORE INTO conversations
            (id, external_id, harness_id, workspace_id, branch, started_at, ended_at)
        SELECT
            sc.id,
            sc.external_id,
            COALESCE(hm.target_id, sc.harness_id),
            COALESCE(wm.target_id, sc.workspace_id),
            sc.branch,
            sc.started_at,
            sc.ended_at
        FROM src.conversations sc
        LEFT JOIN _id_map hm ON hm.table_name = 'harnesses' AND hm.source_id = sc.harness_id
        LEFT JOIN _id_map wm ON wm.table_name = 'workspaces' AND wm.source_id = sc.workspace_id
    """)

    # --- Step 1c: Owner-eligible target sets (multi-tenant write-IDOR guard) ---
    # Every child-row insert below confines itself to these sets instead of the
    # whole DB. When owner_scoped, eligible = conversations the pusher owns OR
    # that are unowned (the just-inserted source conversations are unowned here —
    # they're stamped to the pusher in receive's before_commit — so the pusher's
    # own new content lands, while another tenant's owned conversations are
    # excluded). Unscoped, every row is eligible, so no set is materialised and
    # no filter is emitted at all: the copy of every target conversation that
    # used to back "all rows" was a scan of the whole table for a predicate that
    # is trivially true.
    # The two parent predicates every child insert needs. Both were set expressions
    # over the target — `column IN (SELECT id FROM main.events WHERE conversation_id
    # IN …)`, i.e. a full scan of `main.events` (1.8M rows on the production
    # database) per statement — and both are per-row questions the slice can ask:
    # does this parent exist here, and may this pusher touch it? Asked as `EXISTS`
    # they are primary-key probes, one per slice row.
    #
    # The owner guard lives *inside* the probe rather than in a materialised set of
    # eligible conversations. That set was a copy of `main.conversations` — every
    # conversation the server has, on every push — built to answer a question two
    # index lookups answer per row: `conversation_owners` is keyed on
    # conversation_id, so "owned by this pusher" and "owned by nobody" are the same
    # primary-key lookup.
    def owner_ok(column: str) -> str:
        """`AND (owned by this pusher OR unowned)`, emitted only when scoped."""
        if not owner_scoped:
            return ""
        return (
            f" AND (EXISTS (SELECT 1 FROM conversation_owners o"
            f" WHERE o.conversation_id = {column} AND o.user_id = :merge_user)"
            f" OR NOT EXISTS (SELECT 1 FROM conversation_owners o2"
            f" WHERE o2.conversation_id = {column}))"
        )

    def conv_exists(column: str) -> str:
        """The conversation this row belongs to is in the target (and eligible)."""
        return f"EXISTS (SELECT 1 FROM main.conversations c WHERE c.id = {column}{owner_ok(column)})"

    def event_exists(column: str) -> str:
        """The event this row belongs to is in the target (and eligible)."""
        return (
            f"EXISTS (SELECT 1 FROM main.events e WHERE e.id = {column}"
            f"{owner_ok('e.conversation_id')})"
        )

    scope_bind = {"merge_user": user_id} if owner_scoped else {}

    def where(*clauses: str) -> str:
        live = [c for c in clauses if c]
        return f"WHERE {' AND '.join(live)}" if live else ""

    # content_blobs — SHA256 PK, INSERT OR IGNORE handles dedup.
    # `changes()` is the insert's own count: the two `COUNT(*)` scans this used to
    # sandwich the statement with were Θ(blobs) each (515k rows on the production
    # database) to learn a number the write already knows.
    conn.execute("""
        INSERT OR IGNORE INTO content_blobs
        SELECT * FROM src.content_blobs
    """)
    blob_added = conn.execute("SELECT changes()").fetchone()[0]

    # --- Step 2b: Polymorphic event tables (v4 schema, present in all DBs opened since slice 1) ---
    #
    # The child inserts below used to say "the parent is in the target *and* its
    # conversation is eligible", spelled as
    #   event_id IN (SELECT id FROM main.events WHERE conversation_id IN (...))
    # which scanned `main.events` — 1.8M rows on the production database — once
    # per statement, to re-derive a set the slice already carries. Two facts make
    # the scan unnecessary: the merge inserts the slice's events just above (so an
    # event id that landed is in the target by construction), and under owner
    # scoping the eligible event set is the slice's own events that belong to an
    # eligible conversation — one indexed probe per slice event, not per event in
    # the database. What the scan used to *guarantee* — a child row never points
    # at a parent this merge did not put there — is now the FK channel below.
    if table_exists(conn, "events", schema="src"):
        # events — explicit columns
        conn.execute(f"""
            INSERT OR IGNORE INTO events
                (id, kind, conversation_id, parent_id, external_id, timestamp, sequence)
            SELECT se.id, se.kind, se.conversation_id, se.parent_id, se.external_id, se.timestamp,
                   se.sequence
            FROM src.events se
            {where(conv_exists("se.conversation_id"))}
        """, scope_bind)
        # event_response — remap model_id, provider_id
        conn.execute(f"""
            INSERT OR IGNORE INTO event_response
                (event_id, model_id, provider_id, input_tokens, output_tokens)
            SELECT
                ser.event_id,
                COALESCE(mm.target_id, ser.model_id),
                COALESCE(pm.target_id, ser.provider_id),
                ser.input_tokens,
                ser.output_tokens
            FROM src.event_response ser
            LEFT JOIN _id_map mm ON mm.table_name = 'models' AND mm.source_id = ser.model_id
            LEFT JOIN _id_map pm ON pm.table_name = 'providers' AND pm.source_id = ser.provider_id
            {where(event_exists("ser.event_id"))}
        """, scope_bind)
        # event_tool_call — remap tool_id
        conn.execute(f"""
            INSERT OR IGNORE INTO event_tool_call
                (event_id, tool_id, input, result_hash, status)
            SELECT
                setc.event_id,
                COALESCE(tm.target_id, setc.tool_id),
                setc.input,
                setc.result_hash,
                setc.status
            FROM src.event_tool_call setc
            LEFT JOIN _id_map tm ON tm.table_name = 'tools' AND tm.source_id = setc.tool_id
            {where(event_exists("setc.event_id"))}
        """, scope_bind)

    # A session total is one snapshot across all its models. A repeat or older
    # merge must not mix in extra models when the target already has a snapshot.
    conn.execute(f"""
        INSERT INTO conversation_model_usage
            (conversation_id, model_id, input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens)
        SELECT u.conversation_id, mm.target_id, u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_creation_tokens
        FROM src.conversation_model_usage u
        JOIN _id_map mm ON mm.table_name = 'models' AND mm.source_id = u.model_id
        {where(conv_exists("u.conversation_id"),
               "u.conversation_id NOT IN (SELECT conversation_id FROM main.conversation_model_usage)")}
    """, scope_bind)

    # conversation_links — keyed by the child, parent held as an external_id, so
    # nothing to remap and a parent that never lands is just a dangling edge.
    # Confined to eligible conversations like every other child row.
    conn.execute(f"""
        INSERT OR IGNORE INTO conversation_links
            (conversation_id, kind, parent_external_id, anchor)
        SELECT sl.conversation_id, sl.kind, sl.parent_external_id, sl.anchor
        FROM src.conversation_links sl
        {where(conv_exists("sl.conversation_id"))}
    """, scope_bind)

    # --- Step 3: Content + Attribute tables ---

    if table_exists(conn, "event_content", schema="src"):
        conn.execute(f"""
            INSERT OR IGNORE INTO event_content
                (id, event_id, block_index, block_type, content)
            SELECT sec.id, sec.event_id, sec.block_index, sec.block_type, sec.content
            FROM src.event_content sec
            {where(event_exists("sec.event_id"))}
        """, scope_bind)

    # Polymorphic attributes: kept only when their target is here, which is what
    # the merge has always done — as two `IN (SELECT …)` sets over the target's
    # conversations and events, i.e. two full scans of `main.events` per push.
    # The same question asked of the slice is one primary-key probe per attribute
    # row: exists as a conversation, or exists as an event.
    conn.execute(f"""
        INSERT OR IGNORE INTO attributes
        SELECT * FROM src.attributes a
        {where(f"{conv_exists('a.target_id')} OR {event_exists('a.target_id')}")}
    """, scope_bind)

    # --- Step 4: Tag junction tables (remap tag_id) ---

    # New tags = source rows inserted as-is (identity mapping: source_id kept as target_id).
    # Existing tags get remapped to target's ULID, so source_id != target_id.
    new_tags = conn.execute("""
        SELECT COUNT(*) FROM _id_map
        WHERE table_name = 'tags' AND source_id = target_id
    """).fetchone()[0]

    # --- tag_assignments (polymorphic, added slice 5) ---
    # Workspace target_ids are remapped via _id_map; conversation/event IDs are preserved.
    #
    # The question this filter answers is per row — "is this tag's target here, and
    # may this pusher touch it?" — but it used to be asked four times as a set: three
    # `IN (SELECT id FROM main.events WHERE conversation_id IN …)` (three full scans
    # of `main.events`) plus a join scan of `event_content` into `events`. On the
    # production database that was ~11 s for a push carrying **three** tag rows.
    # Asked per row it is a handful of primary-key probes over the slice's rows.
    if table_exists(conn, "tag_assignments", schema="src"):
        conn.execute(f"""
            INSERT OR IGNORE INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at)
            SELECT
                sta.id,
                sta.target_kind,
                CASE
                    WHEN sta.target_kind = 'workspace'
                    THEN COALESCE(ws_map.target_id, sta.target_id)
                    ELSE sta.target_id
                END AS target_id,
                COALESCE(tag_map.target_id, sta.tag_id) AS tag_id,
                sta.applied_at
            FROM src.tag_assignments sta
            LEFT JOIN _id_map tag_map ON tag_map.table_name = 'tags'       AND tag_map.source_id = sta.tag_id
            LEFT JOIN _id_map ws_map  ON ws_map.table_name  = 'workspaces' AND ws_map.source_id  = sta.target_id
            WHERE CASE sta.target_kind
                WHEN 'conversation' THEN {conv_exists("sta.target_id")}
                WHEN 'workspace' THEN
                    EXISTS (SELECT 1 FROM main.workspaces w
                            WHERE w.id = COALESCE(ws_map.target_id, sta.target_id))
                WHEN 'block' THEN
                    EXISTS (SELECT 1 FROM main.event_content ec JOIN main.events e ON e.id = ec.event_id
                            WHERE ec.id = sta.target_id{owner_ok("e.conversation_id")})
                WHEN 'prompt' THEN {event_exists("sta.target_id")}
                WHEN 'response' THEN {event_exists("sta.target_id")}
                WHEN 'tool_call' THEN {event_exists("sta.target_id")}
                WHEN 'exchange' THEN {event_exists("sta.target_id")}
                ELSE 0
            END
        """, scope_bind)

    # --- Step 4b: Re-attach what the replaced conversations carried ---
    # Here, not beside the delete, because a carryover re-points onto rows that
    # only exist once the source's conversations, events and tag vocabulary have
    # landed — steps 2 through 4 above. Ownership needs no rejoin and could have
    # gone earlier (it used to, as `_replaced_owner_map`), but splitting the two
    # halves apart is how one of them comes to be dropped: that split is exactly
    # what #77 was, in mirror image of #54.
    #
    # Deferring ownership past the child inserts does not widen the merge's owner
    # gate. Under `owner_scoped` the stale match already confined itself to
    # conversations the pusher owns or that are unowned, so the replacement is
    # eligible either way — as the pusher's own row before, as an unowned row now,
    # which is the branch `owner_ok` describes for every other source conversation.
    #
    # The ordering this depends on is not only asserted here:
    # `test_replace_carries_tags_and_ownership` re-points an element tag onto
    # the replacement's event, which can only pass if events have landed.
    for source_conv_id, carryover in carryovers.items():
        restore_and_report(
            conn, source_conv_id, carryover,
            subject=f"the conversation replaced by {source_conv_id}",
            operation="the merge",
        )

    # --- Step 5: content_blobs ref_count ---

    conn.execute("""
        UPDATE content_blobs SET ref_count = (
            SELECT COUNT(*) FROM event_tool_call WHERE result_hash = content_blobs.hash
        ) WHERE hash IN (SELECT hash FROM src.content_blobs)
    """)

    # --- Step 5b: GC orphan blobs introduced by this merge (D2) ---
    # content_blobs are copied wholesale (unfiltered) above, but the
    # event_tool_call rows that reference them are filtered (to landed events,
    # now also owner-gated). So a blob whose only referrers were skipped (a
    # dedup'd duplicate conversation, an owner-excluded tenant, or a
    # non-landing event) ends up with ref_count = 0 and never gets collected:
    # the AFTER DELETE trigger on event_tool_call only fires for rows that
    # existed to be deleted. Left alone this leaks one blob per unreferenced
    # source blob on every overlapping re-push — unbounded growth. Delete the
    # ones this merge introduced that the recompute just proved unreferenced.
    # Scoped to src hashes (don't touch pre-existing orphans) and safe under
    # content-addressing: a future push that needs the blob re-supplies it.
    conn.execute("""
        DELETE FROM content_blobs
        WHERE ref_count = 0
          AND hash IN (SELECT hash FROM src.content_blobs)
    """)
    blob_deleted = conn.execute("SELECT changes()").fetchone()[0]

    # Every conversation whose events this merge could have added to or changed:
    # the ones it just created, the ones it replaced, and the ones already present
    # under the same id that received the source's new blocks (the copy below is
    # INSERT OR IGNORE per event, so a re-push of a grown conversation lands rows in
    # a pre-existing conversation). A superset is fine -- refreshing a conversation
    # whose rows did not change recomputes the same values -- so this is the set of
    # source conversations that exist in the target, not a diff of what landed.
    # Owner-excluded conversations are in it too and are recomputed harmlessly.
    rollup_conversation_ids = [
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT sc.id FROM src.conversations sc"
            " CROSS JOIN main.conversations mc WHERE mc.id = sc.id"
        )
    ]

    # Clean up
    conn.execute("DROP TABLE _id_map")

    return {
        "conversations": new_conversations - replaced_conversations,
        "replaced_conversations": replaced_conversations,
        "skipped_conversations": skipped_conversations,
        "new_conversation_ids": new_conversation_ids,
        "replaced_conversation_ids": replaced_conversation_ids,
        # The net blob delta after GC: what landed and is referenced, not transient
        # orphans. Both numbers come from the statements themselves (`changes()`),
        # so nothing scans `content_blobs` to count it.
        "content_blobs": blob_added - blob_deleted,
        "tags": new_tags,
        "workspaces_matched": workspaces_matched,
        # Private: consumed by merge_database's derived-tier maintenance and
        # removed before the caller sees the stats. Not part of the public shape.
        "_rollup_conversation_ids": rollup_conversation_ids,
    }


def _replace_stale_conversations(
    conn, *, user_id: str | None = None, owner_scoped: bool = False,
) -> tuple[int, list[str], dict[str, ConversationCarryover]]:
    """Delete target conversations that have a newer version in source.

    A source conversation is "newer" when it shares the same
    (harness_id, external_id) but has a later ULID (= later ingest time).
    This happens when a conversation is re-ingested after growing or after
    a parser fix.

    Deletes the stale conversation and all its children so the subsequent
    INSERT OR IGNORE picks up the source version instead of skipping it.

    When ``owner_scoped`` (multi-tenant push with a known ``user_id``), the
    stale match is confined to conversations the pusher OWNS or that are
    UNOWNED. Without this, the match keys purely on the client-controlled
    ``(harness_id, external_id)``: a hostile client could push a colliding
    natural key with a newer ULID and DELETE another tenant's conversation
    (and have the replacement re-stamped to that tenant) — the most reachable
    write-side multi-tenant IDOR, needing no knowledge of the victim's ULIDs.

    Returns (count_replaced, replacement_source_ids, carryovers) where
    replacement_source_ids are the source conversation IDs that will replace the
    stale target versions, and carryovers maps each of those to what the target
    version held that no source row reproduces — re-attached in step 4b.
    """
    # Find stale target conversations: same natural key, source ULID is newer.
    # ULIDs are lexicographically time-ordered, so id comparison works.
    owner_predicate = ""
    match_params: tuple = ()
    if owner_scoped:
        owner_predicate = (
            " AND (EXISTS (SELECT 1 FROM conversation_owners o"
            "      WHERE o.conversation_id = m.id AND o.user_id = ?)"
            "      OR NOT EXISTS (SELECT 1 FROM conversation_owners o2"
            "      WHERE o2.conversation_id = m.id))"
        )
        match_params = (user_id,)
    # `CROSS JOIN`, i.e. "the slice is the outer loop", stated explicitly: left to
    # itself the analyzer scans `main.conversations` (every conversation in the
    # database) and looks the slice up through the unique index, for a push that
    # carries a handful. The condition is in the WHERE clause for the same reason a
    # comma join is: an ON clause over an expression on the target side is what
    # talked it out of the index in the first place.
    stale_rows = conn.execute(f"""
        SELECT m.id AS target_id, s.id AS source_id
        FROM src.conversations s
        CROSS JOIN main.conversations m
        WHERE m.harness_id = COALESCE(
                (SELECT im.target_id FROM _id_map im
                 WHERE im.table_name = 'harnesses' AND im.source_id = s.harness_id),
                s.harness_id)
          AND m.external_id = s.external_id
          AND s.id > m.id{owner_predicate}
    """, match_params).fetchall()

    if not stale_rows:
        return 0, [], {}

    # Take everything the delete below would destroy that no source row puts
    # back — tags and ownership, through the same primitive ingest's replacement
    # door uses (`storage/replacement.py`). Keyed by the *source* id, because
    # that is the conversation the carryover re-attaches to: merge replaces on
    # the natural key, so the replacement arrives under a different ULID.
    #
    # This has to happen here rather than after the delete, and it is not a
    # matter of taste: the `tr_polymorphic_*_cleanup` triggers are AFTER DELETE
    # triggers, so they fire on merge's top-level deletes whatever the
    # foreign_keys pragma says. Once the delete has run there is nothing left to
    # read. Ownership alone used to be carried here, by a pair of temp tables
    # (`_stale_to_source` / `_replaced_owner_map`) that hand-rolled half of what
    # this primitive does — the mirror image of #54, which carried the other
    # half and dropped this one.
    #
    # Keying the dict by source id loses nothing: `conversations` is UNIQUE on
    # (harness_id, external_id), which is what the match above joins on, so
    # stale target and replacement source are in bijection.
    carryovers = {
        source_id: snapshot_conversation(conn, target_id)
        for target_id, source_id in stale_rows
    }

    # One delete, expressed once. This used to be 12 statements re-deriving the
    # closure `delete_conversations` already expresses — kept in sync with it by
    # nothing at all, which is how the v9 derived-tier tables came to be added
    # without merge learning about them, and every replacing merge then failed
    # its own `foreign_key_check` permanently (#20, #51). Merge now holds no
    # opinion about what a conversation's children are, nor about `content_fts`
    # being the one child no cascade can reach; `storage/sqlite.py` holds both,
    # and `tests/architecture/test_replacement_carry.py` holds *it* to the
    # tables a delete actually reaches.
    delete_conversations(conn, [target_id for target_id, _ in stale_rows])

    return len(stale_rows), list(carryovers), carryovers


def _map_vocabulary(conn, table: str, natural_key: str) -> None:
    """Map source vocabulary IDs to target IDs via natural key match.

    For rows that exist in target: map source_id → target_id.
    For rows new to target: INSERT them and map source_id → source_id (identity).
    """
    # Insert new rows from source that have no natural-key match in target
    conn.execute(f"""
        INSERT OR IGNORE INTO {table}
        SELECT s.* FROM src.{table} s
        WHERE NOT EXISTS (
            SELECT 1 FROM main.{table} t WHERE t.{natural_key} = s.{natural_key}
        )
    """)

    # Map ALL source IDs → target equivalents via natural key JOIN
    conn.execute(f"""
        INSERT OR IGNORE INTO _id_map (table_name, source_id, target_id)
        SELECT '{table}', s.id, t.id
        FROM src.{table} s
        JOIN main.{table} t ON t.{natural_key} = s.{natural_key}
    """)


def _map_workspaces(conn) -> int:
    """Map workspace IDs with git_remote priority, path fallback. Returns matched-by-remote count."""

    # Phase 1: Match by git_remote (non-NULL on both sides)
    conn.execute("""
        INSERT OR IGNORE INTO _id_map (table_name, source_id, target_id)
        SELECT 'workspaces', s.id, t.id
        FROM src.workspaces s
        JOIN main.workspaces t ON t.git_remote = s.git_remote
        WHERE s.git_remote IS NOT NULL AND t.git_remote IS NOT NULL
    """)
    matched_by_remote = conn.execute(
        "SELECT COUNT(*) FROM _id_map WHERE table_name = 'workspaces'"
    ).fetchone()[0]

    # Phase 2: For unmapped source workspaces, try path match
    conn.execute("""
        INSERT OR IGNORE INTO _id_map (table_name, source_id, target_id)
        SELECT 'workspaces', s.id, t.id
        FROM src.workspaces s
        JOIN main.workspaces t ON t.path = s.path
        WHERE (s.git_remote IS NULL OR t.git_remote IS NULL)
          AND NOT EXISTS (
            SELECT 1 FROM _id_map m
            WHERE m.table_name = 'workspaces' AND m.source_id = s.id
        )
    """)

    # Phase 3: Insert genuinely new workspaces
    conn.execute("""
        INSERT OR IGNORE INTO workspaces (id, path, git_remote, discovered_at)
        SELECT
            s.id,
            CASE
                WHEN EXISTS (
                    SELECT 1 FROM main.workspaces t
                    WHERE t.path = s.path
                      AND t.git_remote IS NOT NULL
                      AND s.git_remote IS NOT NULL
                      AND t.git_remote != s.git_remote
                )
                THEN s.path || ' [remote=' || s.git_remote || ']'
                ELSE s.path
            END,
            s.git_remote,
            s.discovered_at
        FROM src.workspaces s
        WHERE NOT EXISTS (
            SELECT 1 FROM _id_map m
            WHERE m.table_name = 'workspaces' AND m.source_id = s.id
        )
    """)

    # Map the newly inserted workspaces (identity mapping)
    conn.execute("""
        INSERT OR IGNORE INTO _id_map (table_name, source_id, target_id)
        SELECT 'workspaces', s.id, s.id
        FROM src.workspaces s
        WHERE NOT EXISTS (
            SELECT 1 FROM _id_map m
            WHERE m.table_name = 'workspaces' AND m.source_id = s.id
        )
    """)

    return matched_by_remote


def _missing_merge_runtime_schema(conn, schema_name: str) -> list[str]:
    """Return runtime schema objects merge depends on but the DB does not have."""
    required = ("content_blobs", "events", "event_response", "event_tool_call", "event_content", "conversation_links", "conversation_model_usage")
    return [f"{table} table" for table in required if not table_exists(conn, table, schema=schema_name)]


def _map_tool_aliases(conn) -> None:
    """Map tool_aliases: match on (raw_name, remapped harness_id), remap both FKs."""

    # Insert new aliases with remapped FKs
    conn.execute("""
        INSERT OR IGNORE INTO tool_aliases (id, raw_name, harness_id, tool_id)
        SELECT
            s.id,
            s.raw_name,
            COALESCE(hm.target_id, s.harness_id),
            COALESCE(tm.target_id, s.tool_id)
        FROM src.tool_aliases s
        LEFT JOIN _id_map hm ON hm.table_name = 'harnesses' AND hm.source_id = s.harness_id
        LEFT JOIN _id_map tm ON tm.table_name = 'tools' AND tm.source_id = s.tool_id
        WHERE NOT EXISTS (
            SELECT 1 FROM main.tool_aliases t
            WHERE t.raw_name = s.raw_name
              AND t.harness_id = COALESCE(hm.target_id, s.harness_id)
        )
    """)




#: Every foreign key a merge can populate, per table it writes: the child table,
#: the column whose value comes from the slice (so "the rows this push could have
#: written" is one primary-key join away), and each FK column with the parent
#: table and column it points at.
#:
#: `_fk_violations` is generated from this, so this dict — not the SQL below — is
#: the single statement of what a merge has to keep consistent.
#: `tests/test_merge_fk_coverage.py` holds it to `PRAGMA foreign_key_list` for
#: every table listed here, so a column added to the schema without a line in
#: this dict fails the suite instead of silently escaping the check. That is the
#: failure this campaign found twice already (#20, #51): merge kept a private
#: copy of the schema, the schema grew, and nothing compared the two.
_FK_COVERAGE: dict[str, tuple[str, tuple[tuple[str, str, str], ...]]] = {
    "conversations": ("id", (
        ("harness_id", "harnesses", "id"),
        ("workspace_id", "workspaces", "id"),
    )),
    "events": ("id", (
        ("conversation_id", "conversations", "id"),
        ("parent_id", "events", "id"),
    )),
    "event_response": ("event_id", (
        ("event_id", "events", "id"),
        ("model_id", "models", "id"),
        ("provider_id", "providers", "id"),
    )),
    "event_tool_call": ("event_id", (
        ("event_id", "events", "id"),
        ("tool_id", "tools", "id"),
        ("result_hash", "content_blobs", "hash"),
    )),
    "event_content": ("id", (
        ("event_id", "events", "id"),
    )),
    "conversation_model_usage": ("conversation_id", (
        ("conversation_id", "conversations", "id"),
        ("model_id", "models", "id"),
    )),
    "conversation_links": ("conversation_id", (
        ("conversation_id", "conversations", "id"),
    )),
    "tag_assignments": ("id", (
        ("tag_id", "tags", "id"),
    )),
    "tool_aliases": ("id", (
        ("harness_id", "harnesses", "id"),
        ("tool_id", "tools", "id"),
    )),
    "tool_usage_by_conv": ("conversation_id", (
        ("conversation_id", "conversations", "id"),
        ("tool_id", "tools", "id"),
    )),
    "usage_by_conv_model": ("conversation_id", (
        ("conversation_id", "conversations", "id"),
        ("model_id", "models", "id"),
        ("provider_id", "providers", "id"),
    )),
    "conversation_stats": ("conversation_id", (
        ("conversation_id", "conversations", "id"),
    )),
}


def _fk_violations(conn) -> list[tuple[str, str]]:
    """(table, column) pairs where the merged rows point at a parent that is gone.

    Only the rows this push could have written are examined — the slice's rows,
    joined to their landed counterparts by primary key — so the cost is a handful
    of index probes per slice row rather than a walk of every table in a
    multi-gigabyte database. A row the insert deduplicated or filtered out is not
    this merge's business, and is not examined.

    Returns ``[(table, column)]``; empty means the merge is consistent as far as
    the declaration covers it. ``merge_database`` treats a non-empty answer the
    way it treated a `PRAGMA foreign_key_check` violation: roll back, raise.
    """
    found: list[tuple[str, str]] = []
    for table, (key, fks) in _FK_COVERAGE.items():
        if not table_exists(conn, table, schema="main") or not table_exists(conn, table, schema="src"):
            continue
        for column, parent, parent_key in fks:
            # Driven from the slice, explicitly: `CROSS JOIN` pins the order, because
            # left to the analyzer these queries happily scanned `main.event_response`
            # (1M rows) as the outer loop and probed the slice for each row — the
            # corpus-sized plan this check exists to avoid.
            dangling = conn.execute(f"""
                SELECT 1 FROM src.{table} s
                CROSS JOIN main.{table} m
                WHERE m.{key} = s.{key}
                  AND m.{column} IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM main.{parent} p WHERE p.{parent_key} = m.{column})
                LIMIT 1
            """).fetchone()
            if dangling is not None:
                found.append((table, column))
    return found
