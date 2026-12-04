from siftd.doctor.contract import CheckContext, CheckCost, Finding


class EmbeddingsCompatCheck:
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
        if identity.pop("chunk_count") == 0:
            return []

        from siftd.embeddings.contract import EmbeddingError

        backend_name = backend_model = backend_dimension = None
        try:
            from siftd.embeddings.base import get_backend

            backend = get_backend(verbose=False)
        except (RuntimeError, ValueError, OSError, EmbeddingError):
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
                message=issue.message,
                fix_available=issue.command is not None,
                fix_command=issue.command,
                hint=None if issue.command else issue.hint,
                context={**issue.context, "kind": issue.kind},
            )
            for issue in issues
        ]
