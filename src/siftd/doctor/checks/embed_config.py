from siftd.doctor.contract import CheckContext, CheckCost, Finding


class EmbedConfigCheck:
    """Embedding backend usability and pending first-egress disclosure.

    Distinct from ``embeddings-compat`` (which compares a *built* index's stored
    metadata against the current config) and ``config-valid`` (which validates config
    *shape* — known backend name, positive dimensions, a resolvable api_key ref). This
    check catches the gap between the two: a backend that is syntactically valid but
    not actually usable (missing extra, missing key, bad preset requirement), surfaced
    whether or not an embeddings database has ever been built. It also surfaces the
    one-time remote first-egress disclosure so it doesn't go unnoticed on a headless
    ingest run.
    """

    name = "embed-config"
    description = "Embedding backend usability and pending egress disclosure"
    has_fix = True
    requires_db = False
    requires_embed_db = False
    cost: CheckCost = "fast"

    def run(self, ctx: CheckContext) -> list[Finding]:
        # Through the package, as the other embedding checks do: checks run on a
        # thread pool, and importing the submodule directly takes the package's
        # and availability's import locks in the opposite order from them, which
        # races into a _ModuleLock deadlock (tests/architecture/test_doctor_imports.py).
        # Called through the module so tests patch availability.embedding_status.
        from siftd.embeddings import availability

        findings: list[Finding] = []

        status = availability.embedding_status()
        configured = self._configured_backend_name()

        if not status.usable:
            if status.disabled or configured == "off":
                return []
            if configured:
                if "extra is not installed" in status.reason:
                    fix_command = "siftd install embed-local"
                elif "requires embed.api_key" in status.reason:
                    fix_command = "siftd config set embed.api_key <ref>"
                else:
                    fix_command = "siftd config set embed.backend <value>"
                findings.append(
                    Finding(
                        check=self.name,
                        severity="warning",
                        message=f"Configured embedding backend unusable: {status.reason}",
                        fix_available=True,
                        fix_command=fix_command,
                        context={"backend": configured, "reason": status.reason},
                    )
                )
            elif not configured and (not ctx.embed_db_paired or not ctx.embed_db_path.exists()):
                findings.append(
                    Finding(
                        check=self.name,
                        severity="info",
                        message="Semantic search not set up (no embedding backend configured)",
                        fix_available=False,
                        fix_command=None,
                        hint="Set embed.backend (voyage|openai|ollama|...), or run 'siftd install embed-local' for local CPU",
                        context={"reason": status.reason},
                    )
                )
            return findings

        findings.extend(self._check_egress_notice(ctx))
        return findings

    def _configured_backend_name(self) -> str:
        from siftd.config import get_config

        return (get_config("embed.backend") or "").strip().lower()

    def _check_egress_notice(self, ctx: CheckContext) -> list[Finding]:
        if not ctx.embed_db_paired:
            return []

        from siftd.embeddings.egress import egress_notice_pending

        notice = egress_notice_pending(ctx.embed_db_path)
        if not notice:
            return []

        return [
            Finding(
                check=self.name,
                severity="info",
                message=f"Pending first-egress disclosure: {notice}",
                fix_available=True,
                fix_command="siftd embed",
                context={"notice": notice},
            )
        ]
