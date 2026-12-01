from siftd.doctor.contract import CheckContext, CheckCost, Finding


class EmbeddingsCompatCheck:
    """Validates embedding index compatibility with current backend configuration.

    Reports, never decides: the condition set and remedy both come from
    :func:`siftd.storage.embeddings.index_compat_issues`, so ``doctor fix``
    executes the cheap in-place upgrade when one exists rather than a
    multi-hour ``--rebuild``.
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
        # An empty index is unbuilt, not incompatible.
        if identity.pop("chunk_count") == 0:
            return []

        # Backend may be unresolvable (missing extra, bad config); compare only
        # what's known rather than failing this check.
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
                # No hint channel on a Finding: fold the remedy into the message
                # when there's no single command to run.
                message=issue.message if issue.command else issue.line(),
                fix_available=issue.command is not None,
                fix_command=issue.command,
                context={**issue.context, "kind": issue.kind},
            )
            for issue in issues
        ]
