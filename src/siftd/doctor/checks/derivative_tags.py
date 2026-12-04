"""Detects missing exchange-level derivative tags and convertible legacy conversation tags."""

from siftd.doctor.contract import CheckContext, CheckCost, Finding

FIX = "siftd backfill --derivative-tags"


class DerivativeTagsCheck:
    """Detects untagged derivative exchanges and legacy conversation-level tags.

    Exchanges containing retrieval calls to siftd (``siftd search|query|ask``, the
    ``siftd`` skill, or siftd MCP tools) receive an exchange-level
    ``siftd:derivative`` tag at ingest. Older databases carry conversation-level
    tags instead; ``siftd backfill --derivative-tags`` adds missing exchange
    tags and removes convertible legacy conversation tags, while leaving
    unconvertible legacy tags in place for backward compatibility.
    """

    name = "derivative-tags"
    description = "Missing exchange-level derivative tags or convertible legacy tags"
    has_fix = True
    requires_db = True
    requires_embed_db = False
    cost: CheckCost = "fast"

    def run(self, ctx: CheckContext) -> list[Finding]:
        from siftd.storage.tags import plan_derivative_tags

        plan = plan_derivative_tags(ctx.get_db_conn())
        findings: list[Finding] = []

        missing = len(plan.missing_targets)
        convertible = len(plan.convertible_conv_ids)
        if missing or convertible:
            parts: list[str] = []
            if missing:
                parts.append(f"{missing} derivative exchange(s) untagged")
            if convertible:
                parts.append(f"{convertible} legacy conversation tag(s) convertible to exchange level")
            findings.append(
                Finding(
                    check=self.name,
                    severity="warning",
                    message=", ".join(parts),
                    fix_available=True,
                    fix_command=FIX,
                    context={
                        "missing_exchanges": missing,
                        "convertible_conversations": convertible,
                    },
                )
            )

        unconvertible = len(plan.unconvertible_conv_ids)
        if unconvertible:
            findings.append(
                Finding(
                    check=self.name,
                    severity="info",
                    message=(
                        f"{unconvertible} conversation(s) keep legacy conversation-level "
                        "siftd:derivative tag (no re-derivable retrieval tool call)"
                    ),
                    fix_available=False,
                    context={"unconvertible_conversations": unconvertible},
                )
            )

        return findings
