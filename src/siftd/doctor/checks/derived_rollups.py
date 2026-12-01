from siftd.doctor.contract import CheckContext, CheckCost, Finding


class DerivedRollupsCheck:
    """Whether the materialized usage tier still describes the event tables.

    The tier (``usage_by_conv_model`` + ``conversation_stats``) is maintained
    incrementally, so it is only as current as the last writer that maintained it.
    Two independent questions are asked, deliberately in that shape:

    - **Is it there at all?** A database whose tables were dropped, truncated, or
      never built reads zero tokens and zero cost for conversations that have
      usage. This is not hypothetical: `create_empty_database` writes the schema
      without the tier, and an interrupted repair can leave it half-built.
    - **Does it agree with the raw rows?** ``SUM(usage_by_conv_model.response_count)``
      is defined to equal the number of response events (every response lands in
      exactly one group), and ``conversation_stats`` carries one row per
      conversation. A mismatch means rows changed through a path that did not
      maintain the tier — a raw ``INSERT INTO events``, a writer outside ingest,
      or a crash between content and maintenance.

    Neither question consults the ``rollups`` dirty flag, and that is the point:
    the flag is an *intention* recorded by the writers that maintain the tier, and
    a writer that never records one would otherwise leave the tier quietly stale.
    This check is the tripwire for that class of bug; the flag is what keeps the
    common path cheap. A dirty flag with matching counts still needs maintenance:
    a write can change costs or tokens without changing any row counts.
    """

    name = "derived-rollups"
    description = "Usage rollups out of sync with the event tables"
    has_fix = True
    requires_db = True
    requires_embed_db = False
    # Two COUNT(*)s over the tier plus one over events: index-order scans, no
    # joins, seconds at most on a corpus of millions.
    cost: CheckCost = "slow"

    def run(self, ctx: CheckContext) -> list[Finding]:
        from siftd.storage.derived_state import ROLLUPS, is_dirty
        from siftd.storage.usage_rollup import rollup_sync_status

        conn = ctx.get_db_conn()
        status = rollup_sync_status(conn)
        findings: list[Finding] = []

        conversations = status.conversations
        responses = status.responses
        stats_rows = status.stats_rows
        rollup_rows = status.rollup_rows
        if conversations == 0:
            return []  # an empty corpus has nothing to be stale about

        if stats_rows is None:
            findings.append(Finding(
                check=self.name,
                severity="error",
                message=(
                    "conversation_stats does not exist, so every listing reads its "
                    "counts and cost from scratch or not at all. The tier has never "
                    "been built in this database."
                ),
                fix_available=True,
                fix_command="siftd ingest --rebuild-rollups",
                context={"conversations": conversations},
            ))
        elif stats_rows != conversations:
            # Either direction is wrong, and both are reachable: a row can be
            # missing (a write that did not maintain the tier) or left behind (a
            # conversation deleted with foreign keys off, or a hand-rolled delete).
            missing = conversations - stats_rows
            detail = (
                f"{missing} conversation(s) have no conversation_stats row"
                if missing > 0
                else f"{-missing} row(s) name conversations that no longer exist"
            )
            findings.append(Finding(
                check=self.name,
                severity="error",
                message=(
                    f"conversation_stats and conversations disagree: {detail} "
                    f"({stats_rows} row(s) for {conversations} conversation(s)), so "
                    "listing counts, tokens and cost do not describe the corpus. "
                    "Rebuild the rollups."
                ),
                fix_available=True,
                fix_command="siftd ingest --rebuild-rollups",
                context={"conversations": conversations, "stats_rows": stats_rows},
            ))

        if rollup_rows is None:
            findings.append(Finding(
                check=self.name,
                severity="error",
                message=(
                    "usage_by_conv_model does not exist: no per-model, per-workspace or "
                    "per-provider usage can be read at all (token totals and cost come "
                    "from it). The tier has never been built in this database."
                ),
                fix_available=True,
                fix_command="siftd ingest --rebuild-rollups",
                context={"responses": responses},
            ))
        elif rollup_rows != responses:
            # Not gated on responses > 0: a raw delete of events leaves rollup rows
            # behind, and that is a mismatch in the other direction.
            findings.append(Finding(
                check=self.name,
                severity="error",
                message=(
                    f"usage_by_conv_model accounts for {rollup_rows} response(s) of "
                    f"{responses} response event(s): rows changed without the tier "
                    "being maintained (a raw write, a writer outside ingest, or an "
                    "interrupted run). Rebuild the rollups."
                ),
                fix_available=True,
                fix_command="siftd ingest --rebuild-rollups",
                context={"responses": responses, "rollup_response_count": rollup_rows},
            ))

        if not findings and is_dirty(conn, ROLLUPS):
            # Not a fault: the tier is *known* to need work, and the next ingest does
            # it. Reported only when nothing above already explains a problem — an
            # info line after an error only dilutes the error.
            findings.append(Finding(
                check=self.name,
                severity="info",
                message=(
                    "Usage rollups are flagged for maintenance (a stored conversation, "
                    "a changed price, or an un-upgraded tier). The statistics sweep "
                    "uses raw data; reports based on the usage tier can still be out of "
                    "date until `siftd ingest` rebuilds it."
                ),
                fix_available=True,
                fix_command="siftd ingest --rebuild-rollups",
            ))

        return findings
