from siftd.doctor.contract import CheckContext, CheckCost, Finding


class EmbeddingsCompatCheck:
    """Validates embedding index compatibility with current backend configuration.

    Reports, never decides: the condition set and the remedy both come from
    :func:`siftd.storage.embeddings.index_compat_issues` — the same source
    ``siftd search`` and ``siftd embed --status`` read (B3). That matters most
    for ``doctor fix``, which *executes* ``fix_command``: a v2 index resolves to
    ``siftd embed`` (an in-place upgrade that keeps every vector), not to a
    multi-hour ``--rebuild``, and a backend/model/dimension mismatch carries no
    executable fix at all, because restoring config is the cheap path and siftd
    must not choose a re-embed on the user's behalf.
    """

    name = "embeddings-compat"
    description = "Embedding index matches current backend configuration"
    has_fix = True
    requires_db = False
    requires_embed_db = True
    cost: CheckCost = "fast"

    def run(self, ctx: CheckContext) -> list[Finding]:
        from siftd.embeddings import embeddings_available

        if not embeddings_available():
            return []

        if not ctx.embed_db_path.exists():
            return []

        from siftd.embeddings.indexer import SCHEMA_VERSION
        from siftd.storage.embeddings import index_compat_issues, read_index_identity

        embed_conn = ctx.get_embed_conn()
        identity = read_index_identity(embed_conn)
        # An empty index is unbuilt, not incompatible — identity metadata is
        # stamped at build time, so there is nothing to compare yet.
        if identity.pop("chunk_count") == 0:
            return []

        # The live backend is what the next build would use; when it can't be
        # resolved (missing extra, bad config — a different check's finding), the
        # schema verdict still stands, so compare only what's known.
        from siftd.embeddings.contract import EmbeddingError

        backend_name = backend_model = backend_dimension = None
        try:
            from siftd.embeddings.base import get_backend

            backend = get_backend(verbose=False)
        except (RuntimeError, EmbeddingError):
            backend = None
        if backend is not None:
            backend_name, backend_model, backend_dimension = (
                backend.name, backend.model, backend.dimension,
            )

        issues = index_compat_issues(
            current_schema_version=SCHEMA_VERSION,
            backend_name=backend_name,
            backend_model=backend_model,
            backend_dimension=backend_dimension,
            **identity,
        )

        return [
            Finding(
                check=self.name,
                severity=issue.remedy.severity,
                # No hint channel on a Finding: when the remedy isn't a single
                # runnable command, it rides the message instead of vanishing.
                message=issue.message if issue.command else issue.line(),
                fix_available=issue.command is not None,
                fix_command=issue.command,
                context={**issue.context, "kind": issue.kind},
            )
            for issue in issues
        ]
