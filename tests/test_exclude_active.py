"""Tests for active session exclusion from search results."""

from pathlib import Path
from unittest.mock import patch

from siftd.search import get_active_conversation_ids


class TestGetActiveConversationIds:
    """Tests for get_active_conversation_ids.

    The seam is ``list_active_session_paths``: search needs file identity only,
    because it resolves conversations through ``ingested_files``.
    """

    def test_returns_conv_ids_for_active_files(self, test_db_with_ingested_files):
        """Active session file paths should map to their conversation IDs."""
        db = test_db_with_ingested_files
        active_paths = [
            Path("/home/user/.claude/projects/abc/session-active.jsonl"),
            Path("/home/user/.claude/projects/xyz/session-active2.jsonl"),
        ]

        with patch("siftd.peek.scanner.list_active_session_paths", return_value=active_paths):
            result = get_active_conversation_ids(db["db_path"])

        assert result == {db["active_conv_id"], db["active2_conv_id"]}

    def test_excludes_inactive_files(self, test_db_with_ingested_files):
        """Files not in active sessions should not appear in results."""
        db = test_db_with_ingested_files
        active_paths = [Path("/home/user/.claude/projects/abc/session-active.jsonl")]

        with patch("siftd.peek.scanner.list_active_session_paths", return_value=active_paths):
            result = get_active_conversation_ids(db["db_path"])

        assert db["inactive_conv_id"] not in result
        assert result == {db["active_conv_id"]}

    def test_returns_empty_when_no_active_sessions(self, test_db_with_ingested_files):
        """No active sessions means nothing to exclude."""
        with patch("siftd.peek.scanner.list_active_session_paths", return_value=[]):
            result = get_active_conversation_ids(test_db_with_ingested_files["db_path"])

        assert result == set()

    def test_returns_empty_when_active_files_not_ingested(self, test_db_with_ingested_files):
        """Active files that haven't been ingested shouldn't match anything."""
        active_paths = [Path("/home/user/.claude/projects/unknown/no-match.jsonl")]

        with patch("siftd.peek.scanner.list_active_session_paths", return_value=active_paths):
            result = get_active_conversation_ids(test_db_with_ingested_files["db_path"])

        assert result == set()

    def test_handles_scanner_exception_gracefully(self, test_db_with_ingested_files):
        """If discovery raises, return empty set instead of blocking search."""
        with patch(
            "siftd.peek.scanner.list_active_session_paths",
            side_effect=OSError("disk error"),
        ):
            result = get_active_conversation_ids(test_db_with_ingested_files["db_path"])

        assert result == set()

    def test_handles_import_error_gracefully(self, test_db_with_ingested_files):
        """If the peek module can't be imported, return empty set."""
        with patch(
            "siftd.peek.scanner.list_active_session_paths",
            side_effect=ImportError("no module"),
        ):
            result = get_active_conversation_ids(test_db_with_ingested_files["db_path"])

        assert result == set()
