"""Sender-local record of the conversation revisions confirmed by each destination."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from siftd.paths import state_dir


@dataclass(frozen=True)
class PushReceipts:
    scope: str

    @property
    def path(self) -> Path:
        return state_dir() / "push-receipts.db"

    def delivered(self) -> set[str]:
        if not self.path.exists():
            return set()
        with closing(sqlite3.connect(self.path)) as conn:
            # Another sender can have created the file but not committed its schema.
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'delivered'").fetchone():
                return set()
            return {row[0] for row in conn.execute(
                "SELECT revision FROM delivered WHERE scope = ?", (self.scope,),
            )}

    def record(self, revisions: list[str], *, reset: bool = False) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS delivered (scope TEXT, revision TEXT, "
                "PRIMARY KEY (scope, revision)) WITHOUT ROWID"
            )
            if reset:
                conn.execute("DELETE FROM delivered WHERE scope = ?", (self.scope,))
            conn.executemany(
                "INSERT OR IGNORE INTO delivered VALUES (?, ?)",
                ((self.scope, revision) for revision in revisions),
            )
