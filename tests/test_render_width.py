"""Width-budgeted CLI listings must fit the terminal, even with wide data."""

from types import SimpleNamespace

import pytest
from conftest import make_db
from painted.core._text_width import display_width

from siftd.api.adapters import AdapterInfo
from siftd.cli import main


@pytest.fixture
def listing_db(tmp_path, monkeypatch):
    workspace = tmp_path / ("深い階層-" * 12) / "worktree-leaf"
    rows = [dict(external_id="sample", tags=["review", "terminal"])]
    db = make_db(tmp_path / "listing.db", workspace_path=str(workspace),
                 model_name="claude-opus-4-5-20251101", conversations=rows)
    session = SimpleNamespace(
        session_id="01ABCDEFGHJKMNPQRSTVWXYZ01", workspace_name="worktree-leaf",
        branch="term/discipline", last_activity=1780000000, exchange_count=12,
        preview_available=True, model="claude-opus-4-5-20251101",
        adapter_name="claude_code", parent_session_id=None,
    )
    adapters = [AdapterInfo(
        name="antigravity_cli", origin="builtin", tier="contrib", locations=[str(workspace)],
        source_path=None, entrypoint=None, mirror_present=False, mirror_files=0,
    )]
    monkeypatch.setattr("siftd.api.list_active_sessions", lambda **_: [session])
    monkeypatch.setattr("siftd.api.list_adapters", lambda: adapters)
    return db


@pytest.mark.parametrize(("argv", "landmark"), [
    (["peek"], "01ABCDEFGHJK"), (["query"], "worktree-leaf"),
    (["db", "stats"], "worktree-leaf"), (["adapters"], "antigravity_cli"),
])
def test_listings_fit_terminal_at_and_between_breakpoints(
    listing_db, terminal_streams, monkeypatch, capsys, argv, landmark,
):
    terminal_streams(stdout=True)
    monkeypatch.delenv("SIFTD_ASCII", raising=False)
    # NO_COLOR removes escape sequences but leaves the Unicode TTY layout.
    monkeypatch.setenv("NO_COLOR", "1")
    for columns in (60, 61, 68, 79, 80, 81, 95, 120):
        monkeypatch.setenv("COLUMNS", str(columns))
        assert main(["--db", str(listing_db), *argv]) == 0
        out, err = capsys.readouterr()
        assert landmark in out
        assert err == ""
        if argv == ["db", "stats"]:
            # The budget covers the workspace table, not the status report's
            # prose (which includes the full path to the temporary database).
            out = out.split("Workspaces (top 10)", 1)[1].split("\n\n", 1)[0]
            assert landmark in out
        for line in out.splitlines():
            assert display_width(line.rstrip()) <= columns, (columns, line)
