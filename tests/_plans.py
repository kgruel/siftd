"""Shared plan assertions: "did this statement scan a corpus-sized table?"

Extracted from the S6b merge tests, which needed it first; the statistics sweep
(S7) needs the same predicate, and two copies of an alias resolver is exactly the
kind of drift that makes a plan test quietly stop testing anything.
"""

from __future__ import annotations

import re

_PAREN = re.compile(r"\(.*?\)")

#: Tables whose size grows with the corpus: no statement on a hot path may scan one.
_CORPUS_TABLES = frozenset({
    "events",
    "event_content",
    "event_response",
    "event_tool_call",
    "attributes",
    "tag_assignments",
    "conversations",
    "conversation_model_usage",
    "conversation_links",
    "content_blobs",
    "usage_by_conv_model",
    "conversation_stats",
    "tool_usage_by_conv",
})


def _relations(sql: str) -> dict[str, tuple[str, str]]:
    """alias (or bare name) -> (schema, table) for the FROM/JOIN items in `sql`."""
    found: dict[str, tuple[str, str]] = {}
    for match in re.finditer(
        r"\b(?:FROM|JOIN)\s+(?:(src|main)\s*\.\s*)?([A-Za-z_]\w*)"
        r"(?:\s+(?:AS\s+)?([A-Za-z_]\w*))?",
        sql,
        re.I,
    ):
        schema, table, alias = match.group(1), match.group(2), match.group(3)
        if alias and alias.upper() in {
            "ON", "USING", "WHERE", "LEFT", "JOIN", "CROSS", "INNER", "GROUP", "ORDER",
            "LIMIT", "SELECT", "AND", "OUTER", "NATURAL", "UNION", "AS",
        }:
            alias = None
        found[(alias or table).lower()] = (schema.lower() if schema else "", table.lower())
    return found


def _main_scans(sql: str, plan: list[str], *, exempt: frozenset[str] = frozenset()) -> list[str]:
    """Plan lines that SCAN a relation this module treats as corpus-sized.

    ``exempt`` names relations the caller has a stated reason to allow (the merge
    tests exempt the FTS index, which has no rowid mapping to prune by).
    """
    relations = _relations(sql)
    src_tables = {table for schema, table in relations.values() if schema == "src"}
    scans: list[str] = []
    for line in plan:
        if not line.upper().startswith("SCAN"):
            continue
        item = _PAREN.sub("", line[4:]).strip().split()[0].rstrip(",").lower()
        if item in {"(", "constant", "row", "1"} or item.isdigit():
            continue
        schema, table = relations.get(item, ("main", item))
        if table in exempt or schema == "src":
            continue
        if schema == "" and table in src_tables and f"main.{table}" not in sql.lower():
            # An un-aliased `src.x` prints bare, exactly like a `main.x` would; a
            # statement that references both without aliases would be ambiguous
            # here, and is treated as main (the conservative reading).
            continue
        if table in _CORPUS_TABLES:
            scans.append(f"{line}  [{' '.join(sql.split())[:90]}]")
    return scans
