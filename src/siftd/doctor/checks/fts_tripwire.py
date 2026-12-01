from siftd.doctor.contract import CheckContext, CheckCost, Finding
from siftd.storage.sql_helpers import table_exists


class FtsTripwireCheck:
    """Checks the FTS dirty flag and the triggers that set it.

    Two conditions, and only one of them is about drift.

    *The tripwire is absent* — no ``derived_state`` table, or one of the
    ``event_content`` triggers is missing. A dropped trigger does not fail; it
    silently stops recording writes, so the index can rot while every search
    reports it clean. Any write-open recreates both (``ensure_derived_state``),
    which is why the fix here is an ordinary write command rather than a new
    one.

    *The tripwire is present but the flag disagrees with the index* — a clean
    flag beside non-zero drift means a writer changed the index or its inputs
    through a path the trigger could not see: a raw ``DELETE FROM content_fts``
    (FTS5 virtual tables cannot carry triggers), or a dropped-then-recreated
    trigger window. This is why the check counts drift *without* asking
    ``get_fts_sync_status``, which trusts the flag on the search path.
    The opposite disagreement — dirty flag, zero drift — is not a fault: a
    partial indexer that inherited a dirty state deliberately leaves it for a
    rebuild (see ``storage/derived_state.py``), and a write that indexes nothing
    (a block with no searchable text) sets the flag without adding drift. It is
    reported as info because the consequence is real but harmless: searches keep
    paying the full audit until something rebuilds the index.
    """

    name = "fts-tripwire"
    description = "FTS dirty flag and its event_content triggers are intact"
    has_fix = True
    requires_db = True
    requires_embed_db = False
    cost: CheckCost = "fast"

    def run(self, ctx: CheckContext) -> list[Finding]:
        from siftd.storage.derived_state import TRIGGER_NAMES
        from siftd.storage.fts import fts_flag_and_drift

        conn = ctx.get_db_conn()
        if not table_exists(conn, "event_content"):
            return []

        installed = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            ).fetchall()
        }
        missing = [name for name in TRIGGER_NAMES if name not in installed]
        # Read the flag and the counts together, and before drawing any
        # conclusion from them: doctor runs against a live database, and a
        # writer committing between two statements could otherwise pair a clean
        # flag with fresh drift and turn a race into a false accusation.
        state = fts_flag_and_drift(conn)
        drift = (state["orphaned_count"] or 0) + (state["missing_count"] or 0)

        findings: list[Finding] = []
        has_table = table_exists(conn, "derived_state")
        if not has_table:
            findings.append(Finding(
                check=self.name,
                severity="warning",
                message=(
                    "FTS dirty flag is not installed: this database has not been "
                    "opened for writing since the tripwire was added, so search "
                    "still audits the whole index. Any write command installs it."
                ),
                fix_available=True,
                fix_command="siftd ingest",
                context={"derived_state": "absent"},
            ))
        elif state["dirty"] is None:
            findings.append(Finding(
                check=self.name,
                severity="warning",
                message=(
                    "FTS dirty flag row is missing from derived_state; the next "
                    "write-open re-creates it and re-derives its value."
                ),
                fix_available=True,
                fix_command="siftd ingest",
                context={"derived_state": "row-absent"},
            ))

        # Independent of the flag's value: a trigger that is gone recorded
        # nothing, so it is a separate fault from a flag that disagrees.
        if has_table and missing:
            findings.append(Finding(
                check=self.name,
                severity="error",
                message=(
                    f"Missing FTS dirty trigger(s): {', '.join(missing)} — writes "
                    "through them went unrecorded, so the index may be stale "
                    "without any search noticing."
                ),
                fix_available=True,
                fix_command="siftd ingest --rebuild-fts",
                context={"missing": missing},
            ))

        if state["dirty"] is False and drift:
            findings.append(Finding(
                check=self.name,
                severity="error",
                message=(
                    f"FTS dirty flag says the index is current, but {drift} "
                    "index row(s) disagree — a write bypassed the tripwire "
                    "(a raw content_fts delete, or writes with the trigger "
                    "missing). Rebuild the index."
                ),
                fix_available=True,
                fix_command="siftd ingest --rebuild-fts",
                context={
                    "orphaned_count": state["orphaned_count"],
                    "missing_count": state["missing_count"],
                },
            ))
        elif state["dirty"] is True and not drift:
            findings.append(Finding(
                check=self.name,
                severity="info",
                message=(
                    "FTS dirty flag is set, but the index matches event_content: "
                    "a write landed through a path that indexes nothing (a block "
                    "with no indexable text) or inherited this state from an "
                    "earlier one. Search still audits the whole index until a "
                    "rebuild clears the flag."
                ),
                fix_available=True,
                fix_command="siftd ingest --rebuild-fts",
            ))
        return findings
