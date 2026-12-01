from siftd.doctor.contract import CheckContext, CheckCost, Finding


class OrphanedChunksCheck:
    """Detects embedding chunks whose conversations no longer exist in the main DB.

    Not an index-compat verdict (`index_compat_issues` doesn't cover it -- a
    schema-current index can still carry orphaned chunks), but the fix shares
    `storage.embeddings`'s cheap command: a plain `siftd embed` prunes every
    conversation missing from the main DB on every incremental run, before it
    decides whether there is anything new to index (the indexer's `to_prune`
    sweep). A full `--rebuild` re-embeds the whole corpus for nothing a plain
    run doesn't already do here.
    """

    name = "orphaned-chunks"
    description = "Embedding chunks referencing deleted conversations"
    has_fix = True
    requires_db = True
    requires_embed_db = True
    cost: CheckCost = "fast"

    def run(self, ctx: CheckContext) -> list[Finding]:
        from siftd.embeddings import embeddings_available

        if not embeddings_available():
            return []

        if not ctx.embed_db_path.exists():
            return []

        conn = ctx.get_db_conn()
        embed_conn = ctx.get_embed_conn()

        from siftd.storage.embeddings import EMBED_UPGRADE_COMMAND, get_indexed_conversation_ids

        embed_ids = get_indexed_conversation_ids(embed_conn)
        if not embed_ids:
            return []

        main_ids = {
            row[0]
            for row in conn.execute("SELECT id FROM conversations").fetchall()
        }

        orphaned_ids = embed_ids - main_ids
        if not orphaned_ids:
            return []

        placeholders = ",".join("?" * len(orphaned_ids))
        count = embed_conn.execute(
            f"SELECT COUNT(*) FROM chunks WHERE conversation_id IN ({placeholders})",
            list(orphaned_ids),
        ).fetchone()[0]

        return [
            Finding(
                check=self.name,
                severity="warning",
                message=f"{count} orphaned chunk(s) from {len(orphaned_ids)} deleted conversation(s)",
                fix_available=True,
                fix_command=EMBED_UPGRADE_COMMAND,
                context={"chunk_count": count, "conversation_count": len(orphaned_ids)},
            )
        ]
