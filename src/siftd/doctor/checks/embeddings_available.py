from siftd.doctor.contract import CheckContext, CheckCost, Finding


class EmbeddingsAvailableCheck:
    """Reports embedding support installation status (informational only)."""

    name = "embeddings-available"
    description = "Embedding support installation status"
    has_fix = False
    requires_db = False
    requires_embed_db = False
    cost: CheckCost = "fast"

    def run(self, ctx: CheckContext) -> list[Finding]:
        from siftd.embeddings import availability

        st = availability.embedding_status()
        if st.usable:
            return []

        if ctx.embed_db_paired and ctx.embed_db_path.exists():
            if st.disabled:
                return [
                    Finding(
                        check=self.name,
                        severity="info",
                        message="Embeddings database exists while embeddings are disabled (embed.backend = 'off')",
                        fix_available=False,
                        hint="Run 'siftd embed --clear' to remove the unused index.",
                    )
                ]
            return [
                Finding(
                    check=self.name,
                    severity="warning",
                    message="Embeddings database exists but no usable embedding backend is configured",
                    fix_available=False,
                    hint="Configure embed.backend, or run 'siftd embed --clear' to remove the index.",
                    context={"install_hint": "siftd install embed-local"},
                )
            ]

        return []
