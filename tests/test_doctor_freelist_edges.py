"""Doctor reports space callers could reclaim from a real SQLite freelist."""

import sqlite3
from contextlib import closing

from siftd.doctor.checks.freelist import FreelistCheck
from siftd.doctor.contract import CheckContext


def test_freelist_check_formats_large_waste_in_mib(tmp_path):
    db = tmp_path / "space.db"
    ctx = CheckContext(db, tmp_path / "embed.db", tmp_path, tmp_path, tmp_path)
    with closing(sqlite3.connect(db)) as conn, closing(ctx):
        # At 1 KiB per page, SQLite stores this blob on 2048 overflow pages.
        conn.executescript("""
            PRAGMA page_size = 1024;
            CREATE TABLE sample (payload BLOB);
            INSERT INTO sample VALUES (zeroblob(2088960));
        """)
        assert FreelistCheck().run(ctx) == []
        conn.execute("DELETE FROM sample")
        conn.commit()
        finding, = FreelistCheck().run(ctx)

        assert finding.severity == "info"
        assert "2048 free page(s) (2.0 MiB, 100% of DB)" in finding.message
        assert finding.context["wasted_bytes"] == 2_097_152
        assert finding.fix_available is False
