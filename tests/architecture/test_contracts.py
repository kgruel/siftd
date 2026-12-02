"""CLI behavior contract tests.

These tests invoke CLI commands and verify output contracts. They
ensure JSON output is pure, exit codes are correct, and help text
is stable.
"""

import json
import subprocess

import pytest
from architecture.support import REPO_ROOT, source_files

from siftd.storage.sqlite import create_database


# =============================================================================
# Test Fixtures
# =============================================================================


@pytest.fixture
def test_db_path(tmp_path):
    """Create a minimal test database for contract tests."""
    db = tmp_path / "test.db"
    conn = create_database(db)
    conn.commit()
    conn.close()
    return db


@pytest.fixture
def nonexistent_db(tmp_path):
    """Return a path to a non-existent database file."""
    return tmp_path / "nonexistent.db"


# =============================================================================
# 1. JSON Purity Tests
# =============================================================================


class TestJsonPurity:
    """Commands with --json must output only valid JSON to stdout.

    Rationale: JSON output is for machine parsing. Any non-JSON text
    (tips, warnings, progress) breaks downstream tooling.

    Rule: stdout is valid JSON. stderr can have anything.
    """

    # Commands that support --json and can run without data
    # Format: (subcommand_args, requires_data)
    COMMANDS_WITH_JSON = [
        (["status", "--json"], False),
        (["adapters", "--json"], False),
        (["doctor", "--json"], False),
        (["tools", "--json"], True),  # May return empty if no tool calls
        (["workspaces", "--json"], True),
        (["query", "--json"], True),
        (["search", "--json", "test"], True),
        (["peek", "--json"], True),
    ]

    @pytest.mark.parametrize("cmd_suffix,requires_data", COMMANDS_WITH_JSON)
    def test_json_output_is_pure(self, cmd_suffix, requires_data, test_db_path):
        """stdout is valid JSON when --json is used."""
        cmd = ["uv", "run", "siftd", "--db", str(test_db_path)] + cmd_suffix
        result = subprocess.run(cmd, capture_output=True, text=True)

        stdout = result.stdout.strip()
        if stdout:
            try:
                json.loads(stdout)
            except json.JSONDecodeError as e:
                pytest.fail(
                    f"Command {' '.join(cmd_suffix)} produced invalid JSON:\n"
                    f"stdout: {stdout[:500]}...\n"
                    f"stderr: {result.stderr[:200]}...\n"
                    f"error: {e}"
                )
        # Empty stdout is acceptable for some commands with no data


# =============================================================================
# 2. Exit Code Contracts
# =============================================================================


class TestExitCodes:
    """Commands must return correct exit codes.

    Rule:
    - 0 = success
    - 1 = user error (bad args, missing file)
    - 2 = argparse error (invalid arguments)
    """

    def test_missing_db_returns_nonzero(self, nonexistent_db):
        """Commands that need DB return nonzero when DB missing."""
        cmd = ["uv", "run", "siftd", "--db", str(nonexistent_db), "db", "stats"]
        result = subprocess.run(cmd, capture_output=True, text=True)

        # Should fail because DB doesn't exist
        assert result.returncode != 0, (
            f"Expected nonzero exit code for missing DB, got {result.returncode}\n"
            f"stdout: {result.stdout}\n"
            f"stderr: {result.stderr}"
        )

    def test_success_returns_zero(self, test_db_path):
        """Successful commands return 0."""
        cmd = ["uv", "run", "siftd", "--db", str(test_db_path), "db", "stats"]
        result = subprocess.run(cmd, capture_output=True, text=True)

        assert result.returncode == 0, (
            f"Expected exit code 0, got {result.returncode}\n"
            f"stdout: {result.stdout}\n"
            f"stderr: {result.stderr}"
        )

    def test_invalid_args_returns_nonzero(self):
        """Invalid arguments return nonzero (argparse default is 2)."""
        cmd = ["uv", "run", "siftd", "--invalid-flag-that-does-not-exist"]
        result = subprocess.run(cmd, capture_output=True, text=True)

        assert result.returncode != 0, (
            f"Expected nonzero exit code for invalid args, got {result.returncode}"
        )

    def test_help_returns_zero(self):
        """--help returns 0."""
        cmd = ["uv", "run", "siftd", "--help"]
        result = subprocess.run(cmd, capture_output=True, text=True)

        assert result.returncode == 0, (
            f"Expected exit code 0 for --help, got {result.returncode}"
        )

    def test_version_returns_zero(self):
        """--version returns 0."""
        cmd = ["uv", "run", "siftd", "--version"]
        result = subprocess.run(cmd, capture_output=True, text=True)

        assert result.returncode == 0, (
            f"Expected exit code 0 for --version, got {result.returncode}"
        )


# =============================================================================
# 3. Command Reference Validation
# =============================================================================


class TestCommandReferences:
    """Check the first CLI word in literal-looking `siftd <word>` references.

    This is a source heuristic: prose and historical names have explicit
    exclusions. It does not validate options or dynamically assembled commands.
    """

    # Allowlist for intentional backward-compat patterns.
    # Format: (file_suffix, pattern) — pattern must appear in the string
    ALLOWLIST = [
        # storage/tags.py checks for 'siftd ask' to detect historical tool calls
        # in conversation logs (the old command name before rename to 'search')
        ("storage/tags.py", "siftd ask"),
    ]

    # Words that look like commands but are actually prose
    # These follow "siftd" in descriptive text, not command examples
    PROSE_WORDS = {
        "is", "was", "will", "can", "should", "must", "may", "has", "have",
        "CLI", "cli", "tool", "adapter", "adapters", "functionality", "storage",
        "data", "database", "generated", "installed", "project", "skill",
    }

    def test_command_references_are_valid(self, capsys):
        """Check command-like mentions by invoking the CLI, not scraping help."""
        import re

        from siftd.cli import main

        seen_exceptions = set()
        references = {}
        for path in source_files():
            relative = path.relative_to(REPO_ROOT).as_posix()
            for match in re.finditer(r"\bsiftd[ \t]+([a-z][\w-]*)", path.read_text()):
                command = match[1]
                exception = (relative.removeprefix("src/siftd/"), f"siftd {command}")
                if exception in self.ALLOWLIST:
                    seen_exceptions.add(exception)
                elif command not in self.PROSE_WORDS:
                    references.setdefault(command, set()).add(relative)

        invalid = {}
        for command, paths in sorted(references.items()):
            with pytest.raises(SystemExit) as result:
                main([command, "--help"])
            out, err = capsys.readouterr()
            if result.value.code != 0 or not out or err:
                invalid[command] = sorted(paths)

        assert not invalid, f"Unknown first command in source references: {invalid}"
        assert not set(self.ALLOWLIST) - seen_exceptions, (
            f"Stale command exceptions: {set(self.ALLOWLIST) - seen_exceptions}"
        )


# =============================================================================
# 4. Doctor Fix Command Validation
# =============================================================================


class TestDoctorFixCommands:
    """Doctor fix_command suggestions must reference valid CLI subcommands.

    Rationale: If doctor suggests "siftd foo --bar" to fix an issue,
    that command must actually exist. This catches the bug where doctor
    suggested non-existent flags.
    """

    def test_fix_commands_are_valid_subcommands(self, test_db_path):
        """All doctor fix_command values must be runnable CLI commands."""
        # Get doctor findings as JSON
        cmd = ["uv", "run", "siftd", "--db", str(test_db_path), "doctor", "--json"]
        result = subprocess.run(cmd, capture_output=True, text=True)

        if not result.stdout.strip():
            pytest.skip("No doctor output")

        data = json.loads(result.stdout)
        findings = data.get("findings", [])

        invalid_commands = []
        for finding in findings:
            fix_cmd = finding.get("fix_command", "")
            if not fix_cmd or not fix_cmd.startswith("siftd "):
                continue

            # Extract the subcommand (first word after 'siftd')
            parts = fix_cmd.split()
            if len(parts) < 2:
                continue

            subcommand = parts[1]
            # Skip if it looks like a flag (--db, etc.)
            if subcommand.startswith("-"):
                continue

            # Verify the subcommand exists by checking --help
            help_result = subprocess.run(
                ["uv", "run", "siftd", subcommand, "--help"],
                capture_output=True,
                text=True,
            )
            if help_result.returncode != 0:
                invalid_commands.append(fix_cmd)

        assert not invalid_commands, (
            f"Doctor suggested invalid fix commands:\n"
            + "\n".join(f"  - {cmd}" for cmd in invalid_commands)
        )
