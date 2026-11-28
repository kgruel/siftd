"""Raw harness fixture answers through the CLI's storage lifecycle."""

import json
import sqlite3
from contextlib import closing

import pytest
from conftest import fixture_source, load_golden_input

from siftd.cli import main

AGY_LOGS = ".gemini/antigravity-cli/brain/agy-demo/.system_generated/logs"


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    db = tmp_path / "usage.db"

    def cli(*args):
        rc = main(["--db", str(db), *args])
        captured = capsys.readouterr()
        assert rc == 0, captured.err
        return captured.out

    return cli


def test_usage_and_canonical_calls_survive_ingest_reparse_and_rebuild(tmp_path, cli):
    db = tmp_path / "usage.db"
    fixture_source(tmp_path, "adapters/claude_code/streamed_message/input.jsonl", ".claude/projects/demo", "702f7990.jsonl")
    fixture_source(tmp_path, "adapters/codex_cli/multi_call_usage/input.jsonl", ".codex/sessions", "019c1c5c.jsonl")
    fixture_source(tmp_path, "adapters/antigravity_cli/tokens/input.jsonl", AGY_LOGS, "transcript_full.jsonl")
    fixture_source(tmp_path, "adapters/pi_agent/empty_result/input.jsonl", ".pi/agent/sessions/--demo--", "a2502109.jsonl")

    fixture_source(tmp_path, "copilot_cli_receipts.jsonl", ".copilot/session-state/receipts-demo", "events.jsonl")

    # Claude repeats one message's snapshot. Codex's final cumulative input includes cached reads.
    # Antigravity excludes reads from native input and the transcript names no model.
    agy_input = 15_814 + (2_110 + 16_282) + (22_630 + 20_381) + (2_486 + 20_312)
    expected = {
        "local-test": (13 + 9, 3 + 0, 2, 2, ["search.grep"]),
        None: (agy_input, 122 + 122 + 222 + 107, 4, 4, ["file.read", "file.read", "shell.execute"]),
        "claude-sonnet-5": (2 + 41_215 + 3_301, 176, 1, 1, ["search.web"] * 2),
        "gpt-5.4": (191 + 30_336 + 173 + 30_464, 95 + 60, 2, 2, ["file.read", "shell.execute"]),
        "gpt-5.2-codex": (102_011, 1_797, 13, 7, ["shell.execute"] * 7),
    }

    def listing(*filters):
        return json.loads(cli("query", "--json", *filters))["result"]

    def check_answers():
        rows = listing()
        assert len(rows) == len(expected)
        assert {row["model"] for row in rows} == expected.keys()
        for row in rows:
            inputs, outputs, responses, measured, calls = expected[row["model"]]
            assert row["tokens"] == inputs + outputs
            detail = json.loads(cli("show", row["id"], "--tools", "all", "--json"))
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
            assert [(block["name"], block["count"]) for block in displayed] == [(name, 1) for name in calls]
            assert len({block["tool_call_id"] for block in displayed}) == len(calls)
        for name in ("search.web", "shell.execute", "file.read", "search.grep"):
            assert {match["id"] for match in listing("--tool", name)} == {
                row["id"] for row in rows if name in expected[row["model"]][-1]
            }

        with closing(sqlite3.connect(db)) as conn:
            rolled = conn.execute(
                "SELECT m.raw_name, u.input_tokens, u.cache_read_tokens, u.cache_creation_tokens, "
                "u.response_count, u.responses_with_tokens FROM usage_by_conv_model u "
                "LEFT JOIN models m ON m.id = u.model_id ORDER BY m.raw_name"
            ).fetchall()
        assert rolled == [
            (None, 100_015, 56_975, 0, 4, 4),
            ("claude-sonnet-5", 44_518, 41_215, 3_301, 1, 1),
            ("gpt-5.2-codex", 102_011, 82_304, 0, 13, 7),
            ("gpt-5.4", 61_164, 60_800, 0, 2, 2),
            ("local-test", 22, 12, 0, 2, 2),
        ]

        check_report()

    def check_report():
        # Each model occurs in exactly one fixture. The report rounds to 0.01 Mtok.
        report = cli("report", "model-usage", "--var", "limit=3")
        assert [line.split() for line in report.splitlines() if line.split() and line.split()[0] in expected] == [
            ["gpt-5.2-codex", "13", "0.1", "0.0", "0.1"],
            ["gpt-5.4", "2", "0.06", "0.0", "0.06"],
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

    agy, = json.loads(cli("peek", "agy-demo", "--json"))["exchanges"]
    assert (agy["cache_inclusive_input_tokens"], agy["output_tokens"]) == (100_015, 573)
    assert agy["tool_calls"] == [{"name": "file.read", "count": 2}, {"name": "shell.execute", "count": 1}]

    pi, = json.loads(cli("peek", "a2502109", "--json"))["exchanges"]
    assert (pi["cache_inclusive_input_tokens"], pi["output_tokens"]) == (61_164, 155)
    assert pi["tool_calls"] == [{"name": "file.read", "count": 1}, {"name": "shell.execute", "count": 1}]

    copilot, = json.loads(cli("peek", "receipts-demo", "--json"))["exchanges"]
    assert (copilot["cache_inclusive_input_tokens"], copilot["output_tokens"]) == (22, 3)
    assert copilot["tool_calls"] == [{"name": "search.grep", "count": 1}]

    ingest = ["ingest", "-a", "claude_code", "-a", "codex_cli", "-a", "antigravity_cli", "-a", "pi_agent", "-a", "copilot_cli", "--json"]
    for flags, counter in [((), "ingested"), ((), "skipped"), (("--reparse",), "replaced")]:
        events = [json.loads(line) for line in cli(*ingest, *flags).splitlines()]
        summary = next(event for event in events if event["type"] == "summary")
        assert summary["files"][counter] == 5
        check_answers()

    with closing(sqlite3.connect(db)) as conn:
        conn.execute("DELETE FROM usage_by_conv_model")
        conn.execute("DELETE FROM conversation_stats")
        conn.commit()
    check_report()  # Committed source facts are readable before the batch rebuild.
    cli("backfill", "--pricing")
    check_answers()


def test_antigravity_partial_planner_usage(tmp_path, cli):
    path = fixture_source(tmp_path, "adapters/antigravity_cli/tokens/input.jsonl", AGY_LOGS, "transcript_full.jsonl").as_path
    records = [json.loads(line) for line in path.read_text().splitlines()]
    # Keep the real planner declarations and change only their reported counters.
    fields = iter([
        {"input_tokens": None, "cache_read_tokens": 0, "output_tokens": 7},
        {"input_tokens": 0},
        {"cache_read_tokens": 11},
        {"output_tokens": 0, "cache_read_tokens": None},
    ])
    for record in records:
        if record["type"] == "PLANNER_RESPONSE":
            for key in ("input_tokens", "output_tokens", "cache_read_tokens"):
                record.pop(key)
            record.update(next(fields))
    path.write_text("".join(json.dumps(record) + "\n" for record in records))

    agy, = json.loads(cli("peek", "agy-demo", "--json"))["exchanges"]
    assert (agy["cache_inclusive_input_tokens"], agy["output_tokens"]) == (11, 7)
    ingest = ("ingest", "-a", "antigravity_cli")
    for args in [ingest, ingest, (*ingest, "--reparse"), ("backfill", "--pricing")]:
        cli(*args)
        row, = json.loads(cli("query", "--json"))["result"]
        detail = json.loads(cli("show", row["id"], "--json"))
        assert row["token_coverage"] == detail["token_coverage"] == {
            "responses": 4, "with_input": 1, "with_output": 2, "with_tokens": 3,
        }
        assert (detail["total_input_tokens"], detail["total_output_tokens"], row["tokens"]) == (11, 7, 18)
        with closing(sqlite3.connect(tmp_path / "usage.db")) as conn:
            counters = conn.execute(
                "SELECT r.input_tokens, r.output_tokens, a.value FROM events e "
                "JOIN event_response r ON r.event_id = e.id LEFT JOIN attributes a "
                "ON a.target_kind = 'response' AND a.target_id = e.id AND a.key = 'cache_read_input_tokens' "
                "ORDER BY e.sequence"
            ).fetchall()
        assert counters == [(None, 7, "0"), (0, None, None), (None, None, "11"), (None, 0, None)]


def test_pi_builtin_tool_names_are_searchable(tmp_path, cli):
    # Pi 1.7 createAllToolDefinitions. Extension-defined names keep their spelling.
    tools = [
        ("bash", "shell.execute"), ("powershell", "shell.execute"), ("read", "file.read"),
        ("edit", "file.edit"), ("write", "file.write"), ("grep", "search.grep"),
        ("find", "file.glob"), ("ls", "file.glob"), ("extension_tool", "extension_tool"),
    ]
    path = fixture_source(
        tmp_path, "adapters/pi_agent/empty_result/input.jsonl", ".pi/agent/sessions/--demo--", "pi-tools.jsonl",
    ).as_path
    header, prompt, assistant = [json.loads(line) for line in path.read_text().splitlines()[:3]]
    assistant["message"]["content"] = [
        {"type": "toolCall", "name": raw, "id": str(i), "arguments": {}} for i, (raw, _) in enumerate(tools)
    ]
    path.write_text("".join(json.dumps(record) + "\n" for record in (header, prompt, assistant)))
    cli("ingest", "-a", "pi_agent")
    row, = json.loads(cli("query", "--json"))["result"]
    detail = json.loads(cli("show", row["id"], "--tools", "all", "--json"))
    displayed = [b["name"] for b in detail["turns"][0]["narrative"] if b["type"] == "tool_call"]
    assert displayed == [canonical for _, canonical in tools]
    for name in set(displayed):
        matches = json.loads(cli("query", "--json", "--tool", name))["result"]
        assert [match["id"] for match in matches] == [row["id"]]


def test_opencode_vscode_and_historical_copilot_lifecycle(tmp_path, cli):
    opencode = tmp_path / ".local/share/opencode/opencode.db"
    opencode.parent.mkdir(parents=True)
    load_golden_input("opencode", "tool_use", tmp_path).as_path.rename(opencode)
    fixture_source(tmp_path, "vscode_turn_patches.jsonl",
                   ".config/Code/User/workspaceStorage/demo/chatSessions", "vscode-turn-patches.jsonl")
    fixture_source(tmp_path, "adapters/copilot_cli/minimal/input.jsonl",
                   ".local/state/.copilot/session-state/legacy", "events.jsonl")
    # OpenCode stores three disjoint input counters. VS Code stores inclusive
    # modelTotals. Historical Copilot messages carry no billed token counts.
    expected = {
        "claude-3-opus": (500 + 50 + 10, 120, 1, 1, ["shell.execute"]),
        "example": (57, 19, 1, 1, ["file.read", "file.glob"]),
        "claude-haiku-4-5": (0, 0, 2, 0, ["shell.execute"]),
    }

    def check_answers():
        rows = json.loads(cli("query", "--json"))["result"]
        assert sorted(row["model"] for row in rows) == sorted(expected)
        for row in rows:
            inputs, outputs, responses, measured, calls = expected[row["model"]]
            detail = json.loads(cli("show", row["id"], "--tools", "all", "--json"))
            assert (detail["total_input_tokens"], detail["total_output_tokens"]) == (inputs, outputs)
            assert detail["total_tokens"] == row["tokens"] == inputs + outputs
            assert detail["token_coverage"] == row["token_coverage"] == {
                "responses": responses, "with_input": measured, "with_output": measured, "with_tokens": measured,
            }
            shown = [(b["name"], b["count"]) for t in detail["turns"] for b in t["narrative"] if b["type"] == "tool_call"]
            assert shown == [(name, 1) for name in calls]
        for name in ("file.read", "file.glob", "shell.execute"):
            matches = json.loads(cli("query", "--tool", name, "--json"))["result"]
            assert {m["id"] for m in matches} == {r["id"] for r in rows if name in expected[r["model"]][-1]}

    exchange, = json.loads(cli("peek", "vscode-turn-patches", "--json"))["exchanges"]
    assert (exchange["cache_inclusive_input_tokens"], exchange["output_tokens"]) == (57, 19)
    ingest = ("ingest", "-a", "opencode", "-a", "vscode", "-a", "copilot_cli")
    for args in [ingest, ingest, (*ingest, "--reparse")]:
        cli(*args)
        check_answers()
    with closing(sqlite3.connect(tmp_path / "usage.db")) as conn:
        conn.execute("DELETE FROM usage_by_conv_model")
        conn.execute("DELETE FROM conversation_stats")
        conn.commit()
    cli("backfill", "--pricing")
    check_answers()


def test_opencode_output_includes_separately_reported_reasoning(tmp_path, cli):
    source = tmp_path / ".local/share/opencode/opencode.db"
    source.parent.mkdir(parents=True)
    load_golden_input("opencode", "multi_session", tmp_path).as_path.rename(source)
    # Give the first fixture response a priced model; its recorded usage stays unchanged.
    with closing(sqlite3.connect(source)) as conn:
        conn.execute(
            "UPDATE message SET data = json_set(data, '$.modelID', 'claude-3-opus-20240229', "
            "'$.providerID', 'anthropic') WHERE id = 'msg_fa6d6c8d2001aa3n08mS8MSDIO'"
        )
        conn.commit()
    db = tmp_path / "usage.db"
    ingest = ("ingest", "-a", "opencode")

    def check():
        first, = json.loads(cli("query", "-w", "/Users/user/work/1", "--json"))["result"]
        # First real 1.18.5 message: 6866 + 1792 input, 5 visible + 13 reasoning.
        assert first["tokens"] == 8676
        detail = json.loads(cli("show", first["id"], "--json"))
        assert (detail["total_input_tokens"], detail["total_output_tokens"]) == (8658, 18)
        # Opus per million: 6866 × $15 + 1792 × $1.50 + (5 + 13) × $75.
        with closing(sqlite3.connect(db)) as conn:
            cost, = conn.execute(
                "SELECT cost FROM usage_by_conv_model WHERE conversation_id = ?", (first["id"],)
            ).fetchone()
        assert cost == pytest.approx(0.107028)
        return first["id"]

    cli(*ingest)
    check()
    cli(*ingest)
    cid = check()
    # Older siftd stored only the five visible tokens. A new projection alone
    # cannot distinguish those rows from old producers with inclusive output.
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "UPDATE event_response SET output_tokens = 5 "
            "WHERE event_id IN (SELECT id FROM events WHERE conversation_id = ?)", (cid,)
        )
        conn.commit()
    cli(*ingest, "--reparse")
    check()
    cli("backfill", "--pricing")
    check()


def test_opencode_registered_tools_are_displayed_and_searchable(tmp_path, cli):
    # OpenCode v1.19.6 registers these literal tool IDs. Its shell ID is always
    # "bash", including hosts where the underlying command runs in PowerShell.
    tools = [
        ("grep", "search.grep"), ("glob", "file.glob"), ("edit", "file.edit"),
        ("apply_patch", "file.edit"), ("read", "file.read"), ("write", "file.write"),
        ("webfetch", "web.fetch"), ("websearch", "search.web"), ("task", "task.spawn"),
        ("question", "ui.ask"), ("todowrite", "ui.todo"), ("skill", "skill.invoke"),
        ("plan_exit", "ui.plan"), ("extension_tool", "extension_tool"),
    ]
    path = tmp_path / ".local/share/opencode/opencode.db"
    path.parent.mkdir(parents=True)
    load_golden_input("opencode", "tool_use", tmp_path).as_path.rename(path)
    with closing(sqlite3.connect(path)) as conn:
        # Keep the fixture's original bash call and add distinct calls to its response.
        for i, (raw, _) in enumerate(tools, 1):
            conn.execute(
                "INSERT INTO part SELECT ?, message_id, session_id, time_created + ?, time_updated + ?, "
                "json_set(data, '$.tool', ?, '$.callID', ?) FROM part WHERE id = 'p3'",
                (f"pt-{i}", i, i, raw, f"call-{i}"),
            )
        conn.commit()
    cli("ingest", "-a", "opencode")
    row, = json.loads(cli("query", "--json"))["result"]
    names = ["shell.execute", *(canonical for _, canonical in tools)]
    for name in dict.fromkeys(names):
        matches = json.loads(cli("query", "--tool", name, "--json"))["result"]
        assert [match["id"] for match in matches] == [row["id"]], name
    detail = json.loads(cli("show", row["id"], "--tools", "all", "--json"))
    shown = [b["name"] for b in detail["turns"][0]["narrative"] if b["type"] == "tool_call"]
    assert shown == names


def test_vscode_selected_model_survives_unallocated_billing(tmp_path, cli, monkeypatch):
    # Pin both models' prices independently of the shipped reference.
    from siftd.pricing import PriceEntry

    prices = [
        PriceEntry("gpt-4o", "openai", 2, 6, 1, None, "fixture", None),
        PriceEntry("gpt-4o-mini", "openai", 0.15, 0.6, 0.075, None, "fixture", None),
    ]
    monkeypatch.setattr("siftd.pricing._load_shipped", lambda: {(p.model, p.provider): p for p in prices})
    session = tmp_path / ".config/Code/User/workspaceStorage/demo/chatSessions/attribution.json"
    session.parent.mkdir(parents=True)
    components = [
        {"model": "gpt-4o", "inputTokens": 10, "cachedTokens": 2, "outputTokens": 3},
        {"model": "gpt-4o-mini", "inputTokens": 20, "cachedTokens": 1, "outputTokens": 4},
    ]
    session.write_text(json.dumps({
        "version": 3, "sessionId": "attribution", "creationDate": 1700000000000,
        "requests": [{"requestId": "r", "responseId": "reply", "timestamp": 1700000000000,
                      "message": {"text": "Ask a subagent"}, "modelId": "gpt-4o", "modelTotals": components}],
    }))

    for args in [("ingest", "-a", "vscode"), ("ingest", "-a", "vscode", "--reparse"), ("backfill", "--pricing")]:
        cli(*args)
        [row] = json.loads(cli("query", "--model", "gpt-4o", "--json"))["result"]
        detail = json.loads(cli("show", row["id"], "--json"))
        assert row["model"] == "gpt-4o" and row["tokens"] == 37
        assert row["cost"] is None
        assert (detail["model"], detail["total_input_tokens"], detail["total_output_tokens"]) == ("gpt-4o", 30, 7)
        assert detail["token_coverage"]["responses"] == 1
        # Mixed components stay unallocated; only the selected model matches this turn.
        assert not json.loads(cli("query", "--model", "gpt-4o-mini", "--json"))["result"]
        assert "gpt-4o" not in cli("report", "model-usage", "--var", "limit=3")
        with closing(sqlite3.connect(tmp_path / "usage.db")) as conn:
            assert conn.execute(
                "SELECT model_id, input_tokens, output_tokens, cache_read_tokens, response_count, cost "
                "FROM usage_by_conv_model"
            ).fetchall() == [(None, 30, 7, 3, 1, None)]
            allocation, = conn.execute("SELECT value FROM attributes WHERE key='usage.unallocated_model_totals'").fetchone()
            assert json.loads(allocation) == components

    # Reparse with distinguishable selected and billed names so either filter must work.
    # At the reference mini rates, 0.8M × 0.15 + 0.2M × 0.075 + 0.1M × 0.60 = $0.195.
    raw = json.loads(session.read_text())
    raw["requests"][0]["modelId"] = "gpt-5.2"
    raw["requests"][0]["modelTotals"] = [
        {"model": "gpt-4o-mini", "inputTokens": 1_000_000, "cachedTokens": 200_000, "outputTokens": 100_000}
    ]
    session.write_text(json.dumps(raw))
    cli("ingest", "-a", "vscode", "--reparse")
    cli("backfill", "--pricing")
    [row] = json.loads(cli("query", "--json"))["result"]
    assert row["model"] == "gpt-5.2" and row["cost"] == 0.195
    for model, expected_ids in [("gpt-5.2", {row["id"]}), ("gpt-4o-mini", {row["id"]}), ("gpt-3", set())]:
        listing = json.loads(cli("query", "--model", model, "--json"))["result"]
        assert {r["id"] for r in listing} == expected_ids
        search = json.loads(cli("search", "--mode", "fts", "--no-exclude-active", "--model", model,
                                "--json", "subagent"))["results"]
        assert {r["conversation_id"] for r in search} == expected_ids
    assert ["gpt-4o-mini", "1", "1.0", "0.1", "1.1"] in [
        line.split() for line in cli("report", "model-usage", "--var", "limit=3").splitlines()
    ]
    sliced = tmp_path / "slice.db"
    cli("db", "slice", str(sliced))
    for db in (tmp_path / "usage.db", sliced):
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute(
                "SELECT m.raw_name, u.input_tokens, u.output_tokens, ROUND(u.cost, 4) FROM usage_by_conv_model u "
                "JOIN models m ON m.id = u.model_id"
            ).fetchall() == [("gpt-4o-mini", 1_000_000, 100_000, 0.195)]
            assert conn.execute("SELECT model_name FROM conversation_stats").fetchone() == ("gpt-5.2",)


def test_copilot_builtin_tool_filters(tmp_path, cli):
    path = fixture_source(tmp_path, "copilot_cli_delegated_receipts.jsonl",
                          ".copilot/session-state/tools", "events.jsonl").as_path
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    # The baseline is the actual tool list sent by Copilot CLI v1.0.117. Its
    # provider tool descriptions define the operations; exercise one of each.
    names = {
        "create": "file.write", "edit": "file.edit", "glob": "file.glob",
        "read_bash": "shell.output", "stop_bash": "task.kill", "skill": "skill.invoke",
        "task": "task.spawn", "read_agent": "task.output", "write_agent": "task.message",
        "run_dynamic_workflow": "workflow.run",
    }
    baseline = next(r for r in rows if r["type"] == "session.tool_baseline")
    assert names.keys() <= {t["name"] for t in baseline["data"]["tools"]}
    names["extension_glob"] = "extension_glob"
    message = next(r for r in rows if r["type"] == "assistant.message")
    message["data"]["toolRequests"] = [
        {"name": name, "toolCallId": f"call-{name}", "arguments": {}} for name in names
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows if r["type"] in {
        "session.start", "user.message", "assistant.message",
    }))
    cli("ingest", "-a", "copilot_cli")
    row, = json.loads(cli("query", "--json"))["result"]
    detail = json.loads(cli("show", row["id"], "--tools", "all", "--json"))
    shown = [b["name"] for t in detail["turns"] for b in t["narrative"] if b["type"] == "tool_call"]
    assert shown == list(names.values())
    for canonical in names.values():
        matches = json.loads(cli("query", "--tool", canonical, "--json"))["result"]
        assert [m["id"] for m in matches] == [row["id"]]


def test_native_opencode_2x_database_and_migrated_sessions(tmp_path, cli):
    # 2.4.2's own session export reconstructs the split parts, then the inline suffix.
    source = tmp_path / ".local/share/opencode/opencode.db"
    source.parent.mkdir(parents=True)
    load_golden_input("opencode", "native_v2", tmp_path).as_path.rename(source)
    legacy = load_golden_input("opencode", "tool_use", tmp_path).as_path
    with closing(sqlite3.connect(legacy)) as old, closing(sqlite3.connect(source)) as db:
        db.executescript("\n".join(old.iterdump()))
        # OpenCode's migration keeps its v1 tables. The shadow has stale values.
        db.execute("INSERT INTO session(id,directory,time_created,time_updated) VALUES "
                   "('ses_v2_reader','/old',1770000000000,1770000000999)")
        db.commit()

    def verify(shell_count):
        rows = json.loads(cli("query", "--json"))["result"]
        assert len(rows) == 2
        row, = [r for r in rows if r["model"] == "example-v2"]
        detail = json.loads(cli("show", row["id"], "--tools", "all", "--json"))
        assert (detail["total_input_tokens"], detail["total_output_tokens"], row["tokens"]) == (7 + 11 + 5, 3 + 2, 28)
        assert detail["token_coverage"] == row["token_coverage"] == {
            "responses": 1, "with_input": 1, "with_output": 1, "with_tokens": 1,
        }
        calls = [b["name"] for turn in detail["turns"] for b in turn["narrative"] if b["type"] == "tool_call"]
        assert calls == ["shell.execute", "file.read", "shell.execute" if shell_count == 2 else "file.edit"]
        for name, count in (("file.read", 1), ("shell.execute", 2), ("file.edit", 2 - shell_count)):
            matches = json.loads(cli("query", "--json", "--tool", name))["result"]
            assert len(matches) == count
            assert (row["id"] in [m["id"] for m in matches]) == bool(count)

    ingest = ("ingest", "-a", "opencode")
    for args in [ingest, ingest, (*ingest, "--reparse")]:
        cli(*args)
        verify(2)
    with closing(sqlite3.connect(tmp_path / "usage.db")) as db:
        db.execute("DELETE FROM usage_by_conv_model")
        db.execute("DELETE FROM conversation_stats")
        db.commit()
    cli("backfill", "--pricing")
    verify(2)

    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE session_message SET data=json_set(data,'$.content[0].name','patch') "
                   "WHERE id='msg_response_v2'")
        db.commit()
    cli(*ingest)
    verify(1)


@pytest.mark.parametrize("snapshot_only", [True, False], ids=["historical-summary", "resumed-without-shutdown"])
def test_copilot_session_accounting_is_separate_from_response_coverage(tmp_path, cli, snapshot_only):
    # From two real Copilot 1.0.117 shutdowns, with the last one withheld.
    path = fixture_source(tmp_path, "copilot_cli_resumed_accounting.jsonl",
                          ".copilot/session-state/4d60df36-0034-4b4f-a84b-d1c8c56e8155", "events.jsonl").as_path
    events = [json.loads(line) for line in path.read_text().splitlines()]
    first_close = next(i for i, event in enumerate(events) if event["type"] == "session.shutdown")
    if snapshot_only:
        events = [event for event in events[:first_close + 1] if event["type"] != "session.usage_record"]
        inputs, outputs, cached, responses, measured = 22, 3, 12, 2, 0
    else:
        events.pop()  # No final shutdown: append the unjoinable 13/3 receipt once.
        inputs, outputs, cached, responses, measured = 22 + 13, 3 + 3, 12 + 8, 3, 2
    path.write_text("".join(json.dumps(e) + "\n" for e in events))
    billed = [{"model": "local-test", "input_tokens": inputs, "output_tokens": outputs,
               "cache_read_tokens": cached, "cache_creation_tokens": 0}]
    peek = json.loads(cli("peek", "4d60df36", "--json"))
    assert peek["session_usage"] == billed
    ingest = ("ingest", "-a", "copilot_cli")
    for args in [ingest, ingest, (*ingest, "--reparse"), ("backfill", "--pricing")]:
        if args[0] == "backfill":
            with closing(sqlite3.connect(tmp_path / "usage.db")) as db:
                db.execute("DELETE FROM usage_by_conv_model")
                db.execute("DELETE FROM conversation_stats")
                db.commit()
        cli(*args)
        row, = json.loads(cli("query", "--json", "--tool", "file.read"))["result"]
        detail = json.loads(cli("show", row["id"], "--tools", "all", "--json"))
        assert row["tokens"] == detail["total_tokens"] == inputs + outputs
        assert (detail["total_input_tokens"], detail["total_output_tokens"]) == (inputs, outputs)
        assert detail["session_usage"] == billed
        assert detail["token_coverage"] == row["token_coverage"] == {
            "responses": responses, "with_input": measured, "with_output": measured, "with_tokens": measured,
        }
        turns = detail["turns"]
        assert sum(turn["tokens"]["input"] for turn in turns) == (0 if snapshot_only else 22)
        assert [(b["name"], b["count"]) for turn in turns for b in turn["narrative"] if b["type"] == "tool_call"] == [
            ("file.read", 1),
        ]


@pytest.mark.parametrize(("inputs", "outputs", "cached", "cost"), [(22, 3, 12, "0.0001"), (0, 0, 0, "0.0")])
def test_cost_report_includes_session_only_measurements(tmp_path, cli, inputs, outputs, cached, cost):
    path = fixture_source(tmp_path, "copilot_cli_resumed_accounting.jsonl",
                          ".copilot/session-state/cost-demo", "events.jsonl").as_path
    events = [json.loads(line) for line in path.read_text().splitlines()]
    header = events[0]
    header["data"]["context"] = {"cwd": "/cost-demo"}
    shutdown = next(e for e in events if e["type"] == "session.shutdown")
    shutdown["data"]["modelMetrics"] = {"gpt-4o": {"usage": {
        "inputTokens": inputs, "outputTokens": outputs, "cacheReadTokens": cached, "cacheWriteTokens": 0,
    }}}
    path.write_text("\n".join(json.dumps(e) for e in (header, shutdown)) + "\n")
    cli("ingest", "-a", "copilot_cli")
    report = cli("report", "cost", "--var", "limit=5")
    assert ["/cost-demo", "gpt-4o", "multi", str(inputs), str(outputs), cost] in [
        line.split() for line in report.splitlines()
    ]


@pytest.mark.parametrize("mode, expected", [
    ("single", (35, 6)), ("unnamed", (35, 6)), ("multi", (35, 6)),
    ("partial", (35, 6)), ("no-output", (35, 6)), ("zero-output", (35, 0)),
    ("single-partial", (35, 6)), ("single-cache-floor", (30, 6)),
    ("resumed-cache-floor", (30, 6)), ("receipt-only-cache-floor", (30, 6)), ("historical-cache-floor", (25, 6)), ("single-zero", (35, 0)), ("mixed", (35, 6)), ("unknown-counters", (35, 6)),
])
def test_copilot_covered_receipts_never_add_a_second_model_charge(tmp_path, cli, mode, expected):
    path = fixture_source(tmp_path, "copilot_cli_resumed_accounting.jsonl",
                          ".copilot/session-state/covered", "events.jsonl").as_path
    rows = [json.loads(s) for s in path.read_text().splitlines()]
    cache_boundary = mode in ("resumed-cache-floor", "receipt-only-cache-floor", "historical-cache-floor")
    if cache_boundary:
        rows.pop()  # Observe the resumed session before its second shutdown.
        if mode == "receipt-only-cache-floor":
            rows = [r for r in rows if r["type"] != "session.shutdown"]
        if mode == "historical-cache-floor":
            first_close = next(i for i, r in enumerate(rows) if r["type"] == "session.shutdown")
            rows[first_close]["data"]["modelMetrics"]["local-test"]["usage"].pop("inputTokens")
            rows = [r for i, r in enumerate(rows) if i > first_close or r["type"] != "session.usage_record"]
        else:
            last = next(r for r in reversed(rows) if r["type"] == "session.usage_record")
            del last["data"]["usage"]["inputTokens"]
    else:
        rows = [r for r in rows if r["type"] != "session.shutdown"] + [rows[-1]]
    for row in rows:
        if row["type"] == "session.usage_record":
            raw = row["data"]["usage"]
            if mode == "unnamed":
                raw.pop("model")
            elif not cache_boundary:
                raw["model"] = "provider-version"
        if mode == "unnamed" and row["type"] == "assistant.message":
            row["data"].pop("model", None)
    if mode.startswith("single-"):
        usage = rows[-1]["data"]["modelMetrics"]["local-test"]["usage"]
        if mode == "single-partial":
            del usage["outputTokens"]
        elif mode == "single-cache-floor":
            del usage["inputTokens"]
            last_receipt = next(r for r in reversed(rows) if r["type"] == "session.usage_record")
            # The two full receipts contribute 13+9 input. The third only
            # proves its eight cached tokens, disjoint from those first calls.
            del last_receipt["data"]["usage"]["inputTokens"]
        else:
            usage["outputTokens"] = 0
    elif not cache_boundary and mode not in ("single", "unnamed"):
        metrics = rows[-1]["data"]["modelMetrics"] = {
            "a": {"usage": {"inputTokens": 10, "outputTokens": 2, "cacheReadTokens": 8}},
            "b": {"usage": {"inputTokens": 25, "outputTokens": 4, "cacheReadTokens": 12}},
        }
        if mode == "unknown-counters":
            # B exists in the producer's breakdown even though its counters
            # are unavailable. A cannot be assumed to own the anonymous calls.
            metrics["b"]["usage"] = {"inputTokens": None, "outputTokens": None}
        elif mode == "mixed":
            # ID-less third call contributed three of model A's four output
            # tokens. Of the other three observed, only one can overlap A.
            last_receipt = next(r for r in reversed(rows) if r["type"] == "session.usage_record")
            last_receipt["data"]["usage"]["model"] = "a"
            metrics["a"]["usage"]["outputTokens"] = 4
            del metrics["b"]["usage"]["outputTokens"]
        elif mode == "partial":
            # The model reporting two output tokens may cover two of the six
            # measured tokens. The other four cannot be attributed to a model.
            del metrics["b"]["usage"]["outputTokens"]
        elif mode == "no-output":
            for entry in metrics.values():
                del entry["usage"]["outputTokens"]
        elif mode == "zero-output":
            for entry in metrics.values():
                entry["usage"]["outputTokens"] = 0
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    def verify():
        row, = json.loads(cli("query", "--json"))["result"]
        detail = json.loads(cli("show", row["id"], "--json"))
        assert (detail["total_input_tokens"], detail["total_output_tokens"]) == expected
        assert row["tokens"] == sum(expected)
        measured = 0 if mode == "historical-cache-floor" else 2
        assert detail["token_coverage"] == {"responses": 3, "with_input": measured, "with_output": measured,
                                            "with_tokens": measured}
        turn_totals = [sum(t["tokens"][direction] for t in detail["turns"]) for direction in ("input", "output")]
        assert turn_totals == ([0, 0] if mode == "historical-cache-floor" else [22, 3])
        report = cli("report", "model-usage", "--var", "limit=10")
        assert "provider-version" not in report

    ingest = ("ingest", "-a", "copilot_cli")
    for operation in (ingest, ingest, (*ingest, "--reparse")):
        cli(*operation)
        verify()
    with closing(sqlite3.connect(tmp_path / "usage.db")) as conn:
        if mode in ("partial", "no-output", "mixed"):
            unknown, = conn.execute(
                "SELECT output_tokens, cost FROM usage_by_conv_model WHERE model_id IS NULL"
            ).fetchall()
            assert unknown == ({"partial": 4, "no-output": 6, "mixed": 2}[mode], None)
        conn.execute("DELETE FROM usage_by_conv_model")
        conn.execute("DELETE FROM conversation_stats")
        conn.commit()
    verify()
    cli("backfill", "--pricing")
    verify()
