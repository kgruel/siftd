"""Raw Claude and Codex fixture answers through the installed CLI's storage lifecycle."""

import json
import sqlite3
from contextlib import closing

from conftest import fixture_source

from siftd.cli import main


def test_usage_and_canonical_calls_survive_ingest_reparse_and_rebuild(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    fixture_source(tmp_path, "adapters/claude_code/streamed_message/input.jsonl", ".claude/projects/demo", "702f7990.jsonl")
    fixture_source(tmp_path, "adapters/codex_cli/multi_call_usage/input.jsonl", ".codex/sessions", "019c1c5c.jsonl")

    # Claude repeats one message's usage on three chunks. Take its last snapshot.
    # Codex repeats cumulative counters. The final input already includes 82,304 cached.
    expected = {
        "claude-sonnet-5": (2 + 41_215 + 3_301, 176, "search.web", 2),
        "gpt-5.2-codex": (102_011, 1_797, "shell.execute", 7),
    }

    db = tmp_path / "usage.db"

    def cli(*args):
        rc = main(["--db", str(db), *args])
        captured = capsys.readouterr()
        assert rc == 0, captured.err
        return captured.out

    def listing(*filters):
        return json.loads(cli("query", "--json", *filters))["result"]

    def check_answers():
        rows = listing()
        assert sorted(row["model"] for row in rows) == sorted(expected)
        for row in rows:
            inputs, outputs, canonical_tool, calls = expected[row["model"]]
            assert row["tokens"] == inputs + outputs
            detail = json.loads(cli("show", row["id"], "--tools", "all", "--json"))
            responses, measured = (1, 1) if canonical_tool == "search.web" else (13, 7)
            assert row["token_coverage"] == detail["token_coverage"] == {
                "responses": responses, "with_input": measured, "with_output": measured, "with_tokens": measured,
            }
            assert (detail["total_input_tokens"], detail["total_output_tokens"]) == (inputs, outputs)
            assert detail["total_tokens"] == inputs + outputs
            assert sum(turn["tokens"]["input"] for turn in detail["turns"]) == inputs
            assert sum(turn["tokens"]["output"] for turn in detail["turns"]) == outputs
            displayed = [
                block for turn in detail["turns"] for block in turn["narrative"]
                if block["type"] == "tool_call"
            ]
            assert [(block["name"], block["count"]) for block in displayed] == [(canonical_tool, 1)] * calls
            assert len({block["tool_call_id"] for block in displayed}) == calls
            assert [match["id"] for match in listing("--tool", canonical_tool)] == [row["id"]]

        with closing(sqlite3.connect(db)) as conn:
            rolled = conn.execute(
                "SELECT m.raw_name, u.input_tokens, u.cache_read_tokens, u.cache_creation_tokens, "
                "u.response_count, u.responses_with_tokens FROM usage_by_conv_model u "
                "JOIN models m ON m.id = u.model_id ORDER BY m.raw_name"
            ).fetchall()
        assert rolled == [
            ("claude-sonnet-5", 44_518, 41_215, 3_301, 1, 1),
            ("gpt-5.2-codex", 102_011, 82_304, 0, 13, 7),
        ]

        check_report()

    def check_report():
        # Each model occurs in exactly one fixture. The report rounds to 0.01 Mtok.
        report = cli("report", "model-usage", "--var", "limit=2")
        assert [line.split() for line in report.splitlines() if line.split() and line.split()[0] in expected] == [
            ["gpt-5.2-codex", "13", "0.1", "0.0", "0.1"],
            ["claude-sonnet-5", "1", "0.04", "0.0", "0.04"],
        ]

    # Peek reads these files before a database exists. Empty Codex prompts have
    # no input observation. The measured exchange already includes cached input.
    claude = json.loads(cli("peek", "702f7990", "--json"))["exchanges"]
    assert [(e["input_tokens"], e["cache_inclusive_input_tokens"]) for e in claude] == [(2, 44_518)]
    codex = json.loads(cli("peek", "019c1c5c", "--json"))["exchanges"]
    assert [(e["input_tokens"], e["cache_inclusive_input_tokens"]) for e in codex] == [
        (0, None), (0, None), (102_011, 102_011),
    ]

    ingest = ["ingest", "-a", "claude_code", "-a", "codex_cli", "--json"]
    for flags, counter in [((), "ingested"), ((), "skipped"), (("--reparse",), "replaced")]:
        events = [json.loads(line) for line in cli(*ingest, *flags).splitlines()]
        summary = next(event for event in events if event["type"] == "summary")
        assert summary["files"][counter] == 2
        check_answers()

    with closing(sqlite3.connect(db)) as conn:
        conn.execute("DELETE FROM usage_by_conv_model")
        conn.execute("DELETE FROM conversation_stats")
        conn.commit()
    check_report()  # Committed source facts are readable before the batch rebuild.
    cli("backfill", "--pricing")
    check_answers()
