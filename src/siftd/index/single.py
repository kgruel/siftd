"""An index of one session, in memory: the archive's own folds, schema and builders over a session it may not hold.

A running session answers ``GET /api/v1/live/{id}`` in the shape of ``GET /api/v1/conversations/{id}`` because it
*is* that answer, built by the same code from the same tables. Its project and the labels a person put on it are the
archive's to know, not the log's, so only derived tags are here, and not the one that says no model answered: the
answer may be on its way. Nothing is written to disk.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ftsvec import Index as SearchIndex
from harnesslog import Harness, SessionKey
from harnesslog.tree import Conversation

from siftd.index._db import resolve_event_row
from siftd.index._query_detail import build_conversation_detail, build_event_detail
from siftd.index._rules import UNANSWERED_TAG
from siftd.index.folds import fold_conversation
from siftd.index.rebuild import insert_folded_session, insert_many
from siftd.index.schema import open_staging_index
from siftd.pricing import PricingTable


class SessionIndex:
    """One folded session, answering what the index answers of it. Not for several threads at once."""

    def __init__(
        self, conv: Conversation, *, harness: Harness, pricing: PricingTable, path_key: SessionKey | None = None
    ) -> None:
        folded = fold_conversation(
            conv,
            harness=harness.name,
            harness_source=harness.info.source,
            pricing=pricing,
            path_key=path_key,
            source_kind="vault",
        )
        self.session_id = folded.session_id
        self._units, self._chunks = folded.search_units, folded.search_chunks
        self._conn = open_staging_index(Path(":memory:"))
        insert_many(self._conn, "workspaces", (folded.workspace,) if folded.workspace else ())
        insert_folded_session(self._conn, folded)
        when = folded.catalog["started_at"]
        derived = [
            {
                "session_id": folded.session_id,
                "tag": tag,
                "source": "derived",
                "applied_at": when,
                "applied_by": "siftd",
            }
            for tag in folded.derived_tags
            if tag != UNANSWERED_TAG
        ]
        insert_many(self._conn, "session_tags", derived)
        self._conn.commit()

    def conversation(self, **asked: Any) -> dict[str, Any]:
        """The payload of ``GET /api/v1/conversations/{id}``; ``asked`` is that route's own arguments."""
        if asked.get("anchor") == "around" and self._units:
            SearchIndex(self._conn).put(self.session_id, self._units, self._chunks)
            self._units = ()
        row = self._conn.execute("SELECT * FROM sessions WHERE id = ?", (self.session_id,)).fetchone()
        return build_conversation_detail(self._conn, row, **asked)

    def ran_in(self) -> dict[str, Any]:
        """Which conversation it is, where it runs, and what sent it, as its log says."""
        row = self._conn.execute(
            "SELECT s.canonical_ref AS ref, s.workspace_path AS folder, s.branch, s.git_remote AS remote, "
            "l.parent_external_id AS sent_by FROM sessions s "
            "LEFT JOIN session_links l ON l.session_id = s.id AND l.kind = 'subagent' WHERE s.id = ?",
            (self.session_id,),
        ).fetchone()
        return dict(row)

    def event(self, event_id: str, *, neighbors: bool = False) -> dict[str, Any] | None:
        """The payload of ``GET /api/v1/events/{id}``, or None when this session has no such event."""
        row = resolve_event_row(self._conn, event_id)
        return build_event_detail(self._conn, row, neighbors=neighbors) if row is not None else None

    def close(self) -> None:
        self._conn.close()
