"""Which models have responses no price covers, read from the usage rollup."""

from __future__ import annotations

import sqlite3

from siftd.storage.sql_helpers import table_exists
from siftd.storage.sqlite import get_models_without_pricing


def unpriced_model_names(conn: sqlite3.Connection) -> set[str]:
    """Names of the models with a response the cost rule cannot price.

    The rollup's ``cost IS NULL`` is the cost rule's own answer
    (:func:`~siftd.storage.sqlite.get_models_without_pricing` joins through the
    same fragment, so the two cannot disagree), and it is a few thousand rows
    where the response scan is every response in the archive. A database with no
    rollup (a slice never ingested) takes the scan.
    """
    if not table_exists(conn, "pricing"):
        return set()
    if not table_exists(conn, "usage_by_conv_model"):
        return {row["model_name"] for row in get_models_without_pricing(conn)}
    return {
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT m.name FROM usage_by_conv_model u"
            " JOIN models m ON m.id = u.model_id WHERE u.cost IS NULL"
        )
    }
