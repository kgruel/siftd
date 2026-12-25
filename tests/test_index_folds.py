"""Pure fold tests: real harnesslog fixtures, shell tags, opening, pricing, turn metrics, files, ftsvec."""

from __future__ import annotations

import ast
import hashlib
import itertools
import json
import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta, timezone
from itertools import accumulate, islice
from pathlib import Path, PurePosixPath
from typing import Any, cast

import anyio
import harnesslog
import pytest
from ftsvec import Unit, window
from harnesslog import At, Bundle, Ledger, SessionKey, assemble, records
from harnesslog.decoders import HARNESSES
from harnesslog.records import Disposition, Meta, Session, Unknown
from harnesslog.tree import (
    BILLED_MODEL_ATTRIBUTE,
    CONTAINMENT_KINDS,
    SESSION_COVERED_RESPONSE_ATTRIBUTE,
    UNALLOCATED_MODEL_USAGE_ATTRIBUTE,
    UNALLOCATED_SESSION_USAGE_ATTRIBUTE,
    ContentBlock,
    Conversation,
    HarnessInfo,
    Lineage,
    Prompt,
    Response,
    SessionModelUsage,
    ToolCall,
    Usage,
)
from hypothesis import assume, event, example, given, reject, settings
from hypothesis import strategies as st
from packaging.version import Version

from siftd.annotations import AnnotationEvent
from siftd.ids import (
    OLD_KINDS,
    OLD_MORE,
    OLD_NAMES,
    OLD_ROWS,
    canonical_sid,
    event_id,
    folder_ref,
    imported_source,
    is_safe_id,
    normalize_workspace_path,
    parse_target,
    project_ref,
    repository_ref,
    session_id,
    session_ref,
    workspace_id,
)
from siftd.index._rules import (
    AUTO_TAG_VOCABULARY,
    DERIVATIVE_TAG,
    FILE_TOOLS,
    OPENING_CHARS,
    OPENING_TEXTS,
    OPENING_WINDOW,
    SHELL_TAG_PREFIX,
    SHELL_TOOL,
    SHELL_TOOLS,
    SUGGESTION_TAG,
    TITLE_CHARS,
    UNANSWERED_TAG,
    WARMUP_TAG,
    Saying,
    canonical_tool_name,
    categorize_shell_command,
    conversation_title,
    cut_line,
    dump_json,
    extract_text,
    extract_thinking,
    extract_tool_result,
    extract_tool_use_id,
    format_utc_z,
    heard,
    is_derivative_tool_call,
    is_search_of_siftd,
    opening_of,
    parse_date_bound,
    parse_model_name,
    person_opening,
    safe_instant,
    safe_utc_z,
    said_only_in,
    shell_tag_for_call,
    texts_of,
    to_utc,
    touched_files,
    unrecorded_file_note,
)
from siftd.index.changes import (
    INC_STATE_KEYS,
    OldNames,
    SessionRank,
    SourceEntry,
    Unsaid,
    candidate_beats,
    count_unsaid,
    decode_source_entry,
    decode_unsaid,
    diff_source_fingerprints,
    encode_inc_state,
    encode_source_entry,
    encode_unread_entry,
    erased_ref_from_source,
    erased_refs_for,
    expand_erasures,
    filter_aliases,
    inc_state_key,
    is_byte_whole_erased,
    is_whole_erased,
    join_old_names,
    no_inc_state,
    old_names_erased,
    parse_inc_state,
    parse_inc_states,
    plan_peer_keys,
    rank_for_folded,
    rank_from_catalog,
    raw_inc_states,
    say_too_much,
    select_vault_winners,
    should_replace_existing,
    source_fingerprints_from_state,
    source_key,
    split_source_key,
    with_retries_due,
)
from siftd.index.columns import encode_columns
from siftd.index.folds import FoldedSession, fold_conversation, said_in
from siftd.index.ledger import UNNAMED, LedgerEntry, is_news, ledger_entries, reason_name
from siftd.index.lineage import (
    LinkRow,
    SessionIdentity,
    build_identity_lookup,
    build_identity_maps,
    candidate_parent_sids,
    match_unresolved_children,
    resolve_parent_id,
    resolve_session_links,
    select_primary_parent,
)
from siftd.index.projects import KNOWN, Facts, Placed, Said, place_all, places_over, where_it_ran
from siftd.index.stamp import (
    FOLD_VERSION,
    build_stamp,
    canonical_json,
    legacy_watermark_digest,
    made_otherwise,
    made_with_newer,
    pricing_digest,
    release_order,
    source_fingerprint,
)
from siftd.index.tags import (
    SessionTagTarget,
    TagRow,
    compute_desired_tags,
    count_user_tags,
    diff_session_tags,
    events_to_legacy_tags,
    fold_tag_events,
    legacy_tags_to_events,
    parse_global_tag_names,
    plan_entity_tag_mutation,
    plan_global_tag_mutation,
    resolve_tag_action,
)
from siftd.index.workspaces import (
    RemoteProvider,
    SessionWorkspaceFact,
    aggregate_workspace,
    is_remote_provider_lost,
    refresh_workspace_remote,
    select_remote_provider,
    session_time_bounds,
)
from siftd.pricing import (
    CostBreakdown,
    PriceEntry,
    PricingTable,
    compute_cost,
    load_pricing_reference,
    uncached_input_tokens,
)
from siftd.surface.mcp_server import build_mcp_server

FIXTURES = Path(__file__).parent / "fixtures"
ISO_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")


@pytest.fixture(scope="module")
def pricing() -> PricingTable:
    return PricingTable(load_pricing_reference())


@pytest.mark.parametrize(
    ("filename", "harness_name"),
    [
        ("claude_code_minimal.jsonl", "claude_code"),
        ("codex_cli_minimal.jsonl", "codex_cli"),
        ("pi_agent_minimal.jsonl", "pi_agent"),
        ("copilot_cli_minimal.jsonl", "copilot_cli"),
        (".aider.chat.history.md", "aider"),
        ("vscode_turn_patches.jsonl", "vscode"),
    ],
)
def test_fold_real_harnesslog_fixtures(filename: str, harness_name: str, pricing: PricingTable) -> None:
    """Fold real harnesslog fixtures across 6 harnesses and assert core invariants."""
    harness = next(h for h in HARNESSES if h.name == harness_name)
    bundle = harnesslog.open_file(harness, FIXTURES / filename, tz=UTC if harness.local_time else None)
    asm = harnesslog.assemble(bundle)
    assert asm.conversations, f"expected conversations from {filename}"

    use_key = asm.key if len(asm.conversations) == 1 else None
    for conv in asm.conversations:
        folded = fold_conversation(
            conv,
            harness=harness.name,
            harness_source=harness.info.source,
            pricing=pricing,
            path_key=use_key,
            source_kind="vault",
            source_device="laptop",
            source_ref=filename,
        )
        assert folded.session_id.startswith("s_") and is_safe_id(folded.session_id)
        assert folded.canonical_ref.startswith(f"session:{harness_name}/")
        assert ISO_Z_RE.fullmatch(folded.catalog["started_at"])
        if folded.catalog["ended_at"] is not None:
            assert ISO_Z_RE.fullmatch(folded.catalog["ended_at"])
        assert folded.catalog["total_tokens"] == folded.catalog["input_tokens"] + folded.catalog["output_tokens"]
        assert folded.catalog["prompts"] == len(conv.prompts)
        for ev in folded.events:
            assert ev["id"].startswith("e_") and is_safe_id(ev["id"])
            assert ISO_Z_RE.fullmatch(ev["timestamp"])
        for tm in folded.turn_metrics:
            assert ISO_Z_RE.fullmatch(tm["started_at"])
            if tm["ended_at"] is not None:
                assert ISO_Z_RE.fullmatch(tm["ended_at"])
        # Pure determinism check
        folded2 = fold_conversation(
            conv,
            harness=harness.name,
            harness_source=harness.info.source,
            pricing=pricing,
            path_key=use_key,
            source_kind="vault",
            source_device="laptop",
            source_ref=filename,
        )
        assert folded == folded2


@pytest.mark.parametrize(
    ("cmd", "expected"),
    [
        ("pytest tests/ -q", "test"),
        ("cd /tmp/repo && uv run pytest -k foo", "test"),
        ("cargo test --workspace", "test"),
        ("go test ./...", "test"),
        ("ruff check src", "lint"),
        ("uv run ty check src", "lint"),
        ("git status -sb", "vcs"),
        ("gh pr view 42", "vcs"),
        ("rg pattern src/", "search"),
        ("cat file.txt | grep needle", "search"),
        ("ls -la /tmp", "file"),
        ("echo hi | wc -l", "file"),
        ("curl -s https://example.com", "remote"),
        ("sqlite3 index.db '.tables'", "db"),
        ("docker compose ps", "infra"),
        ("claude --version", "ai"),
        ("python3 script.py", "python"),
        ("uv run python -c 'print(1)'", "python"),
        ("npm run build", "node"),
        ("uv sync", "package"),
        ("echo hello", "shell"),
        ("totally_unknown_binary --flag", None),
        ("", None),
    ],
)
def test_shell_categorization(cmd: str, expected: str | None) -> None:
    assert categorize_shell_command(cmd) == expected
    want_tag = f"shell:{expected}" if expected else None
    assert shell_tag_for_call("shell.execute", {"command": cmd}) == want_tag
    assert shell_tag_for_call("file.read", {"command": cmd}) is None


def _ran(command: str) -> tuple[str, dict[str, str]]:
    return "shell.execute", {"command": command}


@pytest.mark.parametrize(
    ("call", "reads"),
    [
        (("mcp__siftd__search", {}), True),
        (("mcp__siftd__query", {}), True),
        (("mcp__siftd__list_conversations", {}), True),
        (("siftd_show", {}), True),
        (("mcp__siftd__tag", {}), False),
        (("mcp__siftd__stats", {}), False),
        (("skill.invoke", {"skill": "siftd"}), False),  # it reads how to, and nothing yet
        (("skill.invoke", {"skill": "other"}), False),
        (_ran("siftd ask 'why'"), True),
        (_ran("cd ~/code && siftd --json search sqlite | head"), True),
        (_ran("uvx siftd --index /tmp/i.db show s_abc --around 'one box'"), True),
        (_ran("git status\nsiftd peek"), True),
        (_ran("siftd tag --current review"), False),
        (_ran("siftd --version; rg query"), False),
        (_ran("cd siftd && rg search"), False),
    ],
)
def test_a_conversation_is_derivative_once_it_reads_others(call: tuple[str, dict[str, str]], reads: bool) -> None:
    assert is_derivative_tool_call(*call) is reads


def test_each_tool_that_reads_conversations_over_mcp_makes_one_derivative(tmp_path: Path) -> None:
    server = build_mcp_server(index_path=tmp_path / "index.db", read_only=True)
    reads = {tool.name for tool in anyio.run(server.list_tools)} - {
        "doctor",
        "list_projects",
    }  # which say what no conversation says
    assert {name for name in reads if is_derivative_tool_call(f"mcp__siftd__{name}", {})} == reads


@pytest.mark.parametrize(
    ("calls", "spent"),
    [
        ([_ran("siftd search queue"), _ran("siftd show s_abc --at-turn 3"), _ran("siftd show s_def")], True),
        ([("skill.invoke", {"skill": "siftd"}), ("mcp__siftd__search", {"q": "queue"})], True),
        ([_ran("siftd search queue"), _ran("cargo test"), _ran("git commit")], False),
        ([_ran("siftd show s_abc"), _ran("siftd show s_abc --from-end")], False),  # to go on with it
        ([_ran("siftd query --since yesterday")], False),
        ([_ran("cargo test")], False),
        ([], False),
    ],
)
def test_a_turn_is_spent_on_a_search_of_siftd_if_it_does_little_else(
    calls: list[tuple[str, dict[str, str]]], spent: bool
) -> None:
    assert is_search_of_siftd(calls) is spent


def test_opening_cleaner_and_rules() -> None:
    assert person_opening("<command-name>review</command-name><command-args>PR 12</command-args>") == "/review PR 12"
    assert person_opening("<bash-input>pytest -q</bash-input><bash-stdout>ok</bash-stdout>") == "!pytest -q"
    assert person_opening("<system-reminder>ignore</system-reminder>Fix the bug") == "Fix the bug"
    assert (
        person_opening(
            "Caveat: The messages below were generated by the user. DO NOT respond to these messages. Real prompt"
        )
        == "Real prompt"
    )
    assert person_opening("[Workflow harness — v1] context\nTask text follows: Ship it") == "Ship it"
    assert person_opening("[Workflow harness — v1] no handover") == ""
    assert len(cut_line("a" * 300, 240)) == 240 and cut_line("a" * 300, 240).endswith("…")
    # Between two words, unless that would lose half of what fits.
    assert [cut_line(t, 14) for t in ("Pour the slab today", "Pour the slabs today", "Read /a/very/long/path")] == [
        "Pour the slab…",
        "Pour the…",
        "Read /a/very/…",
    ]

    assert parse_model_name("claude-sonnet-4-5-20250929") == ("claude-sonnet-4-5", "anthropic")
    assert parse_model_name("gpt-5") == ("gpt-5", "openai")
    assert parse_model_name("gemini-2.5-pro-preview") == ("gemini-2.5-pro", "google")
    assert parse_model_name("custom-local-llm") == ("custom-local-llm", None)

    assert parse_date_bound("2026-01-15") == "2026-01-15"
    assert parse_date_bound("today") is not None
    assert parse_date_bound("7d") is not None
    assert parse_date_bound("2w") is not None
    with pytest.raises(ValueError):
        parse_date_bound("not-a-date")

    assert touched_files("file.edit", {"file_path": "src/a.py"}, workspace_path="/repo") == {"/repo/src/a.py": "e"}
    assert touched_files("file.edit", {"path": "relative.py"}, workspace_path=None) == {}


# How Claude Code asks for a guess at the next prompt, in its two wordings, each cut in the middle.
_GUESS = "[SUGGESTION MODE: Suggest what the user might type.] FIRST: Look. Reply with ONLY the suggestion, {}."
_GUESSES = (
    _GUESS.format("no quotes or explanation"),
    "[SUGGESTION MODE] TASK: Find a next step, or nothing. Output ONLY the suggestion, or nothing.",
)
_OWN = {"Warmup": WARMUP_TAG, **dict.fromkeys(_GUESSES, SUGGESTION_TAG)}
# One text of a prompt, who speaks in it, and what they say. A harness may wrap any of them.
_SPOKEN = (
    ("Fix the lock", "words", "Fix the lock"),
    ("Mention the warmup, then Warmup", "words", "Mention the warmup, then Warmup"),
    ("Warmup", "words", "Warmup"),
    ('{"file": "a.md"}', "words", '{"file": "a.md"}'),
    ("/Users/ada/shots/one.png", "words", "/Users/ada/shots/one.png"),
    ("Warmup the lock's cache", "words", "Warmup the lock's cache"),
    ("<command-name>/review</command-name><command-args>PR 12</command-args>", "words", "/review PR 12"),
    ("<bash-input>make</bash-input>", "words", "!make"),
    ("This session is being continued from a previous", "words", "This session is being continued from a previous"),
    ("<command-name>/clear</command-name>", "command", "/clear"),
    ("<command-name>/model</command-name><command-args>opus</command-args>", "command", "/model opus"),
    ("/exit", "command", "/exit"),
    ("# AGENTS.md instructions for /x <INSTRUCTIONS> Be\nkind </INSTRUCTIONS>", "harness", ""),
    ("<environment_context>\n<cwd>/x</cwd>\n</environment_context>", "harness", ""),
    ("<recommended_plugins> a b", "harness", ""),
    ("<image name=[Image #1]>", "harness", ""),
    ("</image>", "harness", ""),
    ("Why is </image> left over", "words", "Why is </image> left over"),
    ("[Request interrupted by user for tool use]", "harness", ""),
    *((guess.replace(". ", ".\n\n"), "words", guess) for guess in _GUESSES),
    # Not the harness's request: more than it, less than it, or another wording.
    *(
        (s, "words", s)
        for s in (
            f"Fix the lock. {_GUESSES[0]}",
            f"{_GUESSES[0]} Then fix the lock.",
            "[SUGGESTION MODE: Suggest",
            _GUESS.format("loud"),
        )
    ),
    ("<local-command-stdout>Set</local-command-stdout>", "harness", ""),
)
_WRAPS = (
    "{}",
    "<system-reminder>Today is Tuesday</system-reminder>\n{}",
    "{}\n<task-notification>x</task-notification>",
)


@given(
    prompts=st.lists(
        st.lists(st.tuples(st.sampled_from([*_SPOKEN, None]), st.sampled_from(_WRAPS), st.booleans()), max_size=2),
        max_size=3,
    ),
    replies=st.lists(st.sampled_from(["error", "nothing", "blank", "text", "thinking", "paid"]), max_size=2),
    call=st.sampled_from([False, False, False, True]),
    titled=st.sampled_from([False, False, True]),
    erased=st.sampled_from([0, 0, 2]),
)
@example(prompts=[[(_SPOKEN[2], "{}", False)]], replies=["text"], call=False, titled=False, erased=0)
@example(prompts=[[(_SPOKEN[2], "{}", False)]], replies=["text"], call=True, titled=False, erased=0)
@example(prompts=[[(_SPOKEN[-7], "{}", False)]], replies=["text"], call=True, titled=False, erased=0)
@example(prompts=[[(_SPOKEN[-7], "{}", False)]], replies=[], call=False, titled=False, erased=0)
@example(
    prompts=[[(_SPOKEN[-6], "{}", False)], [(_SPOKEN[2], "{}", False)]], replies=[], call=False, titled=False, erased=0
)
@example(
    prompts=[[(_SPOKEN[2], "{}", True)], [(_SPOKEN[0], "{}", False)]], replies=[], call=False, titled=False, erased=0
)
@settings(max_examples=200, deadline=None)
def test_only_what_nobody_answered_is_set_aside_and_only_what_says_nothing_is_left_out(
    prompts: list[list[tuple[tuple[str, str, str] | None, str, bool]]],
    replies: list[str],
    call: bool,
    titled: bool,
    erased: int,
) -> None:
    """A call ends the question; a model's reply answers a prompt, a harness's error does not; a harness's own call is
    one whether or not it was answered, and nothing else is; none has two of the tags; a conversation is empty when
    nobody but its harness spoke in it."""
    blocks = [
        [
            ContentBlock("image", {"type": "image"})
            if piece is None
            else ContentBlock("meta_text", {"meta_text": wrap.format(piece[0])})
            if meta
            else ContentBlock("text", {"text": wrap.format(piece[0])})
            for piece, wrap, meta in prompt
        ]
        for prompt in prompts
    ]
    said = {
        "error": Response(timestamp="", content=[ContentBlock("text", {"text": "API Error"})], model="<synthetic>"),
        "nothing": Response(timestamp="", content=[], model="opus"),
        "blank": Response(timestamp="", content=[ContentBlock("text", {"text": " "})], model="opus"),
        "text": Response(timestamp="", content=[ContentBlock("text", {"text": "Done"})], model="opus"),
        "thinking": Response(timestamp="", content=[ContentBlock("thinking", {"thinking": "Hm"})], model="opus"),
        "paid": Response(timestamp="", content=[], model="opus", usage=Usage(input_tokens=1, output_tokens=3)),
    }
    responses = [replace(said[r]) for r in replies]
    if call:
        responses.append(Response(timestamp="", content=[], tool_calls=[ToolCall("Read", {}, None, "success")]))
    conv = Conversation(
        external_id="claude_code::q",
        harness=HarnessInfo("claude_code", "anthropic"),
        started_at="2026-04-01T10:00:00Z",
        prompts=[Prompt(timestamp="", content=b) for b in blocks],
        preamble=responses,
        attributes={"custom_title": "The lock"} if titled else {},
    )
    folded = fold_conversation(
        conv, harness="claude_code", harness_source="anthropic", pricing=PricingTable([]), erased_lines=erased
    )

    pieces = [piece for prompt in prompts for piece, _, _ in prompt]
    words = [piece[2] if piece else "a picture" for piece in pieces if piece is None or piece[1] == "words"]
    answered = bool({"text", "thinking", "paid"} & set(replies))
    asked = {_OWN.get(said) for said in words}
    own = asked.pop() if len(asked) == 1 else None
    aside = own or (UNANSWERED_TAG if words and not answered else None)
    set_aside = {WARMUP_TAG, SUGGESTION_TAG, UNANSWERED_TAG} & set(folded.derived_tags)
    assert set_aside == ({aside} if aside and not call else set())
    voices = {piece[1] for piece in pieces if piece}
    nothing = "commands" if "command" in voices else "harness" if "harness" in voices else "empty"
    # An empty text a harness wrapped is the harness's.
    empty = not (words or answered or call or titled)
    assert folded.nothing_in == ("" if not empty else "erased" if erased else nothing)


@pytest.mark.parametrize(("text", "voice", "said"), _SPOKEN)
def test_who_speaks_in_a_prompt(text: str, voice: str, said: str) -> None:
    for wrap in _WRAPS:
        assert heard(wrap.format(text)) == (voice, said)
    assert heard(" \n") == ("", "")


def test_a_script_s_prompt_names_its_conversation_when_nobody_typed_one() -> None:
    def opening(*blocks: ContentBlock) -> str:
        conv = Conversation(
            external_id="claude_code::q",
            harness=HarnessInfo("claude_code", "anthropic"),
            started_at="",
            prompts=[Prompt(timestamp="", content=list(blocks))],
        )
        return fold_conversation(
            conv, harness="claude_code", harness_source="anthropic", pricing=PricingTable([])
        ).catalog["opening"]

    script = ContentBlock("meta_text", {"meta_text": "Review the diff"})
    assert opening(script) == "Review the diff"
    assert opening(script, ContentBlock("text", {"text": "Fix the lock"})) == "Fix the lock"
    assert opening(script, ContentBlock("text", {"text": "/clear"})) == "Review the diff"
    # Another agent's words name nothing, but this agent was spoken to: the harness's aside is not what it is about.
    assert opening(script, ContentBlock("text", {"text": '<teammate-message teammate_id="lead"> Go on'})) == ""
    assert opening(ContentBlock("meta_text", {"meta_text": "<system-reminder>x</system-reminder>"})) == ""
    # No deeper than a live session's row looks, which keeps only its first few texts: the two are called alike.
    assert opening(*[ContentBlock("meta_text", {"meta_text": "/clear"})] * 40, script) == ""


_NOBODY = (
    "",
    "Warmup",
    "/clear",
    "/model opus",
    "<command-name>/effort</command-name><command-args>high</command-args>",
    "<local-command-stdout>Set</local-command-stdout>",
    "<task-notification><task-id>b1</task-id></task-notification>",
    "[SUGGESTION MODE: Suggest the next",
    "[Request interrupted by user for tool use]",
    "<environment_context> <cwd>/x</cwd>",
    "<recommended_plugins> a b c",
    "<user_action> <context>User initiated a review task.",
    '<teammate-message teammate_id="lead"> {"type":"shutdown_request"}',
    "# AGENTS.md instructions for /x",
    "Base directory for this skill: /x/skills/ship # Ship",
    '{ "file": "a.md" }',
)


def test_a_conversation_opens_with_the_first_prompt_that_says_what_it_is_about() -> None:
    for text, said in [
        ("Fix the warmup in the scheduler", "Fix the warmup in the scheduler"),
        ("<command-name>/review</command-name><command-args>the adapter</command-args>", "/review the adapter"),
        ('<div class="x"> why does this\n wrap?', '<div class="x"> why does this wrap?'),
        ("<ide_opened_file>The user opened a.py</ide_opened_file> Fix it", "Fix it"),
        ("Implement the following plan:\n\n# The pour\n\n## Context", ("The pour", "# The pour ## Context")),
        ('<teammate-message teammate_id="lead" summary="Clear the frictions"> You are', "Clear the frictions"),
        (
            '<teammate-message teammate_id="lead">\n{"taskId":"4","subject":"Map the \\"adapters\\""}',
            'Map the "adapters"',
        ),
        ('{\n  "file": "/x/a.md",\n  "frontmatter": {"name": "", "title": "Small\\nqueries"}', "Small queries"),
        ("<user_action> <action>review</action> <results>\nThe lock holds.", "The lock holds."),
    ]:
        opening = said if isinstance(said, tuple) else (said, said)
        assert (opening_of([text]), opening_of([*_NOBODY[1:], text, "And then this"])) == (opening, opening), text
    assert opening_of([text for text in _NOBODY if text != "Warmup"]) == ("", "")
    assert opening_of(["/clear"] * OPENING_TEXTS + ["Fix it"]) == ("", "")


# A prompt, and what a person would call the conversation it opens.
_CALLED = [
    ("# Pour the slab\n\nYou are a mason.", "Pour the slab"),
    ("### Pour **the** `slab`\n- now", "Pour the slab"),
    ("Pour the slab.\n\n# Why\nBecause", "Pour the slab. # Why Because"),  # Prose has no heading to stop at.
    ("#hashtags are not headings\nat all", "#hashtags are not headings at all"),
    ("# Task\nName: fix/slab\nTitle: Pour the slab\nBranch: b\n\n## Description\nTitle: no", "Pour the slab"),
    ("# Task\nPour it\n\nTitle: no", "Task"),
    ("## Shared context\nA\n### Notes\n```sh\n## a comment\n```\n## Pour the slab\nB", "Pour the slab"),
    ("# Eval Context\n\nBe brief.", "Eval Context"),
    ('<pasted_content id="5b6e">\nPour the slab\n</pasted_content>', "Pour the slab"),
    ("<objective>\nPour the slab.\n\nPurpose: a floor", "Pour the slab. Purpose: a floor"),
    ('<experiment vertex="x">\n\n<config>\n  <goal>Pour the slab</goal>\n  <n/>', "Pour the slab"),
    ('<skill name="slab" location="/x">\nRelative to /x.\n\n# Slab pouring\n\nHow', "Slab pouring"),
    ("> **Pour** [the slab](https://x.y/z) in `a_b` and __init__.py", "Pour the slab in a_b and __init__.py"),
    ("Pour src/**/*.py and lib/**", "Pour src/**/*.py and lib/**"),
    ("Run this:\n```bash\npour --slab\n```", "Run this: pour --slab"),
    ("```\n```", "``` ```"),  # Nothing but marks: they are what there is.
    ("You are a mason. Pour the slab.", "You are a mason. Pour the slab."),
    ("Warmup", "Warmup"),
    ("Base directory for this skill: /x/skills/slab\n\n# Slab pouring\n\nHow", "Slab pouring"),
    ("Base directory for this skill: /x/skills/slab", ""),
]


@pytest.mark.parametrize(("text", "name"), _CALLED)
def test_a_conversation_is_called_by_its_heading_without_marks_or_wrappers(text: str, name: str) -> None:
    opening = opening_of([text])
    assert opening.name == conversation_title({}, opening) == name
    # What it is called takes nothing from how it opens, which is one line and stays the words as they were written.
    ran = text.startswith("Base directory")
    assert opening.line == (name if ran else " ".join(text.split()))


@pytest.mark.parametrize(
    ("models", "called"),
    [(["<synthetic>"], None), (["<synthetic>", "<synthetic>", "gpt-5"], "gpt-5"), (["gpt-5", None, None], None)],
)
def test_a_harness_answering_itself_is_no_model(models: list[str | None], called: str | None) -> None:
    replies = [Response(timestamp="", content=[ContentBlock("text", {"text": "x"})], model=m) for m in models]
    folded = fold_conversation(
        Conversation(
            external_id="claude_code::m",
            harness=HarnessInfo("claude_code", "anthropic"),
            started_at="",
            prompts=[Prompt(timestamp="", content=[ContentBlock("text", {"text": "Fix it"})], responses=replies)],
        ),
        harness="claude_code",
        harness_source="anthropic",
        pricing=PricingTable([]),
    )
    assert folded.catalog["model"] == called
    assert [e["model"] for e in folded.events if e["kind"] == "response"] == models  # The log's own word stays there.


def test_what_a_harness_ran_names_a_conversation_only_where_nobody_said_a_word() -> None:
    skill = "Base directory for this skill: /x/skills/slab\n\n# Slab pouring"
    assert opening_of([skill, "Fix it"]) == opening_of(["Warmup", "Fix it"]) == ("Fix it", "Fix it")
    assert opening_of([skill], ["Fix it"]) == ("Slab pouring", "Slab pouring")


# Words as a prompt has them, and as a person would say them: without Markdown's marks.
_WRITTEN = [("fix", "fix"), ("`the`", "the"), ("**lock**", "lock"), ("#5", "#5"), ("編集", "編集"), ("so…", "so…")]
_WRITTEN += [(c * n, c * n) for c, n in (("x", 79), ("y", 81), ("z", 170))]


@st.composite
def _openers(draw: st.DrawFn) -> tuple[str, str]:
    """A prompt that opens a conversation, and the opening an index of version 1 kept for it: one line, or what it is
    called and then how it opens, where the two differ."""

    def words(gaps: str) -> tuple[str, str, str]:
        """Some words as written, with ``gaps`` between them, then the same on one line, then as they are said."""
        some = draw(st.lists(st.sampled_from(_WRITTEN), min_size=1, max_size=8))
        first, *rest = [written for written, _ in some]
        text = first + "".join(draw(st.sampled_from(gaps)) + word for word in rest)
        return text, " ".join([first, *rest]), " ".join(said for _, said in some)

    kind = draw(st.sampled_from(["words", "heading", "json", "summary"]))
    text, line, said = words(" \n\t\x85\u2028" if kind == "words" else " \t")
    if kind == "json":
        return json.dumps({"id": 7, "title": text}), cut_line(line, 160)
    if kind == "summary":
        return f'<teammate-message teammate_id="lead" summary="{text}"> You are', cut_line(line, 240)
    if kind == "heading":
        body, below, _ = words(" \n")
        text, line = f"## {text}\n\n{body}", f"## {line} {below}"
    return text, cut_line(line, 240) if said == line else f"{cut_line(said, 160)}\n{cut_line(line, 240)}"


_GIVEN = st.sampled_from(["", " \n", "Mend\n  the lock ", "word " * 50, "x" * 200, 7])


@given(
    opener=st.none() | _openers(),
    quiet=st.lists(st.sampled_from(["/clear", "</image>", "<system-reminder>x</system-reminder>"]), max_size=3),
    script=st.booleans(),
    given_=st.fixed_dictionaries(
        {},
        optional={
            "custom_title": _GIVEN,
            "title": _GIVEN,
            "agent_description": _GIVEN.filter(lambda task: isinstance(task, str)),
        },
    ),
)
@settings(max_examples=300, deadline=None)
def test_the_title_kept_is_the_one_an_index_of_version_1_worked_out_when_asked(
    opener: tuple[str, str] | None, quiet: list[str], script: bool, given_: dict[str, Any]
) -> None:
    """Version 1 kept ``title\\nopening`` in one column. A reader split it, and called the conversation by the name a
    person gave it, else the harness's, else the task as kept, else the line above the opening."""
    text, kept = opener or ("", "")
    blocks = [ContentBlock("text", {"text": q}) for q in quiet]
    if opener:
        blocks.append(
            ContentBlock("meta_text", {"meta_text": text}) if script else ContentBlock("text", {"text": text})
        )
    conv = Conversation(
        external_id="claude_code::t",
        harness=HarnessInfo("claude_code", "anthropic"),
        started_at="",
        prompts=[Prompt(timestamp="", content=blocks)],
        attributes=given_,
    )
    cat = fold_conversation(conv, harness="claude_code", harness_source="anthropic", pricing=PricingTable([])).catalog

    custom, harness = (v if isinstance(v := given_.get(key), str) else "" for key in ("custom_title", "title"))
    task = cut_line(" ".join(given_.get("agent_description", "").split()), 160)
    names = [" ".join(name.split()) for name in (custom, harness, task, kept.split("\n")[0])]
    assert cat["title"] == cut_line(next(filter(None, names), ""), 160)
    assert cat["opening"] == kept.split("\n")[-1]
    assert len(cat["title"]) <= 160 and len(cat["title"].splitlines()) == bool(cat["title"])


_NAMES = st.sampled_from(["", "main", "claude-opus-5-5", 'a "b"', "編集"])
_COUNT = st.integers(0, 5_000_000)
_DOLLARS = st.none() | st.integers(0, 10**9).map(lambda micro: micro / 1e6)
_TALLY = st.dictionaries(st.sampled_from(["shell.execute", "file.read", "編集"]), st.integers(1, 300))
_REMOTES = {("ada", "/w/siftd"): "git.example/ada/siftd", ("Bob B", "/w/siftd"): "git.example/bob/fork"}
_ROW = st.fixed_dictionaries(
    {
        "started_at": st.integers(0, 2**41).map(
            lambda ms: f"{datetime.fromtimestamp(ms / 1000, UTC):%Y-%m-%dT%H:%M:%S}Z"
        ),
        "prompts": st.integers(0, 40),
        "workspace": st.sampled_from([None, "/w/siftd", "/w/siftd/.claude/worktrees/a", "/"]),
        "project": st.sampled_from([None, "siftd", "notes"]),
        "owner": st.sampled_from([None, "ada", "Bob B"]),
        "model": st.none() | _NAMES,
        "title": _NAMES,
        "tags": st.lists(_NAMES, max_size=2),
        "tool_calls": _TALLY,
        "tool_errors": _TALLY,
        **dict.fromkeys(
            ["input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens", "tokens"], _COUNT
        ),
        **dict.fromkeys(
            ["cost_uncached_input", "cost_cache_read", "cost_cache_write", "cost_output", "cost"], _DOLLARS
        ),
    },
    optional={
        "parent_id": st.sampled_from(["X0", "X1", "gone"]),
        "error_count": st.integers(0, 9),
        "preamble": st.just(True),
    },
)


@given(st.lists(_ROW, max_size=12), st.booleans())
def test_columns_keep_what_the_rows_say(drawn: list[dict[str, Any]], wire: bool) -> None:
    """Read back by the plainest reader, the columns are the rows. (``ui/lib/columns.ts`` is the one that ships.)"""
    ids = [(f"s_{i:024d}" if wire else f"X{i}") for i in range(len(drawn))]
    rows = [
        {"id": sid, "git_remote": _REMOTES.get((row["owner"], row["workspace"])), **row}
        for sid, row in zip(ids, drawn, strict=True)
    ]
    c = json.loads(json.dumps(encode_columns(rows)))

    def words(column: list[Any]) -> list[Any]:
        seen, out = 0, []
        for back in column[1]:
            seen += back == 0
            out.append(column[0][seen - (back or 1)])
        return out

    def tallies(column: list[Any]) -> list[dict[str, int]]:
        names, sizes, places, back, counts = column
        at, count = iter(places), iter(counts)
        sets = [[names[a] for a in islice(at, size)] for size in sizes]
        out = [{name: next(count) for name in held} for held in words([sets, back])]
        assert (next(at, None), next(count, None)) == (None, None)  # Nothing sent that no row has.
        return out

    assert c["n"] == len(rows)
    assert (
        ["s_" + c["id"][k : k + 24] for k in range(0, len(c["id"]), 24)] if isinstance(c["id"], str) else c["id"]
    ) == ids
    assert words(c["title"]) == [r["title"] for r in rows]
    assert words(c["model"]) == [r["model"] for r in rows]
    assert words(c["project"]) == [r["project"] for r in rows]
    folders = zip(c["workspace"][0], c["owner"], c["remote"], strict=True)
    told = [tuple(r[k] for k in ("workspace", "owner", "git_remote")) for r in rows]
    assert list(map(tuple, words([list(folders), c["workspace"][1]]))) == told
    assert len(c["owner"]) == len(set(told)), "a folder is written once"
    began = [-at for at in accumulate(c["began"])]
    assert [f"{datetime.fromtimestamp(ms / 1000, UTC):%Y-%m-%dT%H:%M:%S}Z" for ms in began] == [
        r["started_at"] for r in rows
    ]
    assert [ids[p] if isinstance(p, int) else p for p in c["parent"]] == [r.get("parent_id") for r in rows]
    assert c["tags"] == [r["tags"] for r in rows]
    assert c["turns"] == [r["prompts"] + r.get("preamble", False) for r in rows]
    assert tallies(c["tools"]) == [r["tool_calls"] for r in rows]
    failed = tallies(c["failed"])
    assert failed == [r["tool_errors"] for r in rows]
    assert (c["errors"] or [sum(f.values()) for f in failed]) == [r.get("error_count", 0) for r in rows]
    entered = [f + r + w for f, r, w in zip(c["fresh"], c["read"], c["written"], strict=True)]
    assert entered == [r["input_tokens"] for r in rows]
    assert (c["tokens"] or [i + o for i, o in zip(entered, c["output"], strict=True)]) == [r["tokens"] for r in rows]

    # A dollar is its tokens at its model's rate, and what is left over.
    rates = dict(zip(dict.fromkeys(r["model"] for r in rows), c["rates"], strict=True))
    for i, r in enumerate(rows):
        tokens = [max(0, c["fresh"][i]), c["read"][i], c["written"][i], c["output"][i]]
        spent = [
            None if (over := part[i]) is None else math.floor(t * rate + 0.5) + over
            for part, t, rate in zip(c["paid"], tokens, rates[r["model"]], strict=True)
        ]
        said = [r[k] for k in ("cost_uncached_input", "cost_cache_read", "cost_cache_write", "cost_output")]
        assert spent == [None if d is None else round(d * 1e6) for d in said]
        whole = None if c["cost"][i] is None else c["cost"][i] + sum(m or 0 for m in spent)
        assert whole == (None if r["cost"] is None else round(r["cost"] * 1e6))


def test_fold_pricing_turn_metrics_files_and_legacy_ids(pricing: PricingTable) -> None:
    """Verify Anthropic exclusive vs OpenAI inclusive tokens, open turns, files, and event_legacy_ids."""
    conv = Conversation(
        harness="claude_code",
        external_id="claude_code::sess-1",
        workspace_path="/work/proj/",
        branch="main",
        started_at="2026-03-01T10:00:00+00:00",
        ended_at="2026-03-01T10:02:00+00:00",
        attributes={"subagent_type": "Explore", "agent_description": "  Investigate   index  "},
        lineage=[Lineage(kind="subagent", parent="claude_code::parent-1")],
        preamble=[
            Response(
                external_id="r-pre",
                timestamp="2026-03-01T10:00:00Z",
                model="claude-sonnet-4-5-20250929",
                provider="anthropic",
                usage=Usage(input_tokens=100, output_tokens=50),
                content=[ContentBlock("text", {"text": "Resumed preamble"})],
            )
        ],
        prompts=[
            Prompt(
                external_id="p-1",
                timestamp="2026-03-01T10:00:10Z",
                content=[
                    ContentBlock("text", {"text": "<system-reminder>x</system-reminder>Check tests and read file"})
                ],
                responses=[
                    Response(
                        external_id="r-1",
                        timestamp="2026-03-01T10:00:20Z",
                        model="claude-sonnet-4-5-20250929",
                        provider="anthropic",
                        usage=Usage(input_tokens=1000, output_tokens=200),
                        attributes={
                            "cache_read_input_tokens": "5000",
                            "cache_creation_input_tokens": "400",
                            "cache_creation_ephemeral_5m_input_tokens": "400",
                            "reasoning_output_tokens": "80",
                        },
                        content=[
                            ContentBlock("thinking", {"thinking": "Inspecting"}),
                            ContentBlock("text", {"text": "Running tests now."}),
                        ],
                        tool_calls=[
                            ToolCall(
                                tool_name="Read",
                                external_id="tc-1",
                                timestamp="2026-03-01T10:00:25Z",
                                input={"file_path": "src/app.py"},
                                result={"ok": True},
                                status="success",
                                attributes={"completed_at": "2026-03-01T10:00:26+00:00"},
                            ),
                            ToolCall(
                                tool_name="Bash",
                                external_id="tc-2",
                                timestamp="2026-03-01T10:00:30Z",
                                input={"command": "pytest -q && siftd search foo"},
                                result={"exit_code": 1},
                                status="error",
                            ),
                        ],
                    )
                ],
            ),
            Prompt(
                external_id="p-open",
                timestamp="2026-03-01T10:01:00Z",
                content=[ContentBlock("text", {"text": "Open prompt with no reply"})],
                responses=[],
            ),
        ],
    )

    leg_ids = {
        ("response", 0): "01LEG_PRE",
        ("prompt", 0): "01LEG_P0",
        ("response", 1): "01LEG_R1",
        ("tool_call", 0): "01LEG_TC0",
        ("tool_call", 1): "01LEG_TC1",
        ("prompt", 1): "01LEG_P1",
    }
    folded = fold_conversation(
        conv,
        harness="claude_code",
        harness_source="anthropic",
        pricing=pricing,
        event_legacy_ids=leg_ids,
    )

    cat = folded.catalog
    assert cat["preamble"] == 1
    assert cat["prompts"] == 2
    assert cat["responses"] == 2
    assert cat["tool_calls"] == 2
    assert cat["error_count"] == 1
    assert cat["opening"] == "Check tests and read file"
    assert cat["workspace_path"] == "/work/proj"
    assert cat["agent_type"] == "Explore"
    assert cat["agent_description"] == "Investigate index"
    assert cat["files_recorded"] == 1
    assert cat["cache_write_5m"] == 400
    assert cat["reasoning_tokens"] == 80
    # Anthropic exclusive: pre(100) + r1(1000 + 5000 + 400 = 6400) = 6500
    assert cat["input_tokens"] == 6500
    assert cat["output_tokens"] == 250
    assert cat["total_tokens"] == 6750

    # Verify cost delegates cleanly to siftd.pricing.compute_cost (no hardcoded dividend constant!)
    price = pricing.resolve("claude-sonnet-4-5", provider="anthropic", harness_source="anthropic", creator="anthropic")
    cb_pre = compute_cost(
        price, input_tokens=100, output_tokens=50, harness_source="anthropic", harness_name="claude_code"
    )
    cb_r1 = compute_cost(
        price,
        input_tokens=1000,
        output_tokens=200,
        cache_read_tokens=5000,
        cache_creation_tokens=400,
        harness_source="anthropic",
        harness_name="claude_code",
    )
    assert cb_pre.total is not None and cb_r1.total is not None
    assert cb_pre.cache_dividend is not None and cb_r1.cache_dividend is not None
    assert folded.economy["cost_basis"] == "responses"
    assert folded.economy["cost"] == pytest.approx(round(cb_pre.total + cb_r1.total, 6))
    assert folded.economy["cache_dividend"] == pytest.approx(round(cb_pre.cache_dividend + cb_r1.cache_dividend, 6))

    # Tool alias + shell:* + siftd:derivative
    assert {t["tool_name"]: (t["call_count"], t["error_count"]) for t in folded.tools} == {
        "file.read": (1, 0),
        "shell.execute": (1, 1),
    }
    assert {t["tag"]: t["call_count"] for t in folded.tool_tags} == {"shell:test": 1}
    assert folded.derived_tags == ("siftd:derivative",)
    assert len(folded.files) == 1
    assert folded.files[0]["path"] == "/work/proj/src/app.py"
    assert folded.files[0]["reads"] == 1

    # Turn metrics: 3 turns (preamble=0, turn 1, open turn 2)
    assert len(folded.turn_metrics) == 3
    t_open = folded.turn_metrics[2]
    assert t_open["ended_at"] is None and t_open["duration_ms"] is None
    assert t_open["context_tokens"] is None and t_open["cost"] is None
    assert json.loads(t_open["models_json"]) == []
    assert t_open["cumulative_cost"] == folded.turn_metrics[1]["cumulative_cost"]

    # Legacy event IDs attached in tree-walk order
    got_legacy = [ev["legacy_id"] for ev in folded.events]
    assert got_legacy == ["01LEG_PRE", "01LEG_P0", "01LEG_R1", "01LEG_TC0", "01LEG_TC1", "01LEG_P1"]
    assert folded.search_units and folded.search_chunks


def test_fold_session_billed_and_unpriced_models(pricing: PricingTable) -> None:
    """Session-billed conversations keep turn costs NULL, use session_usage, and preserve unpriced NULL."""
    conv = Conversation(
        harness="copilot_cli",
        external_id="copilot_cli::sess-sb",
        workspace_path="/work/sb",
        started_at="2026-03-02T12:00:00Z",
        ended_at="2026-03-02T12:05:00Z",
        session_usage=[
            SessionModelUsage(
                model="claude-sonnet-4-5",
                input_tokens=4000,
                output_tokens=500,
                cache_read_tokens=2000,
                cache_creation_tokens=0,
            )
        ],
        prompts=[
            Prompt(
                timestamp="2026-03-02T12:00:01Z",
                content=[ContentBlock("text", {"text": "Run shell only"})],
                responses=[
                    Response(
                        timestamp="2026-03-02T12:00:05Z",
                        model="claude-sonnet-4-5",
                        attributes={SESSION_COVERED_RESPONSE_ATTRIBUTE: "1"},
                        content=[ContentBlock("text", {"text": "Done"})],
                        tool_calls=[
                            ToolCall(tool_name="shell.execute", input={"command": "git diff"}, status="success")
                        ],
                    ),
                    Response(
                        timestamp="2026-03-02T12:00:09Z",
                        model="unpriced-local-model",
                        attributes={BILLED_MODEL_ATTRIBUTE: "unpriced-local-model"},
                        usage=Usage(input_tokens=300, output_tokens=100),
                        content=[ContentBlock("text", {"text": "Local note"})],
                    ),
                ],
            )
        ],
    )
    folded = fold_conversation(conv, harness="copilot_cli", harness_source="github", pricing=pricing)
    assert folded.economy["cost_basis"] == "session"
    assert folded.economy["cost"] is not None and folded.economy["cost"] > 0
    assert all(tm["cost"] is None and tm["cumulative_cost"] is None for tm in folded.turn_metrics)
    assert folded.catalog["files_recorded"] == 0
    by_model = {m["model"]: m for m in folded.model_usage}
    assert by_model["unpriced-local-model"]["cost"] is None
    assert by_model["claude-sonnet-4-5"]["cost"] is not None

    # Purely unpriced conversation -> cost is None (never 0)
    unpriced = Conversation(
        harness="pi_agent",
        external_id="pi_agent::unpriced",
        started_at="2026-03-02T13:00:00Z",
        prompts=[
            Prompt(
                timestamp="2026-03-02T13:00:01Z",
                content=[ContentBlock("text", {"text": "hi"})],
                responses=[
                    Response(
                        timestamp="2026-03-02T13:00:02Z",
                        model="mystery-99",
                        usage=Usage(input_tokens=500, output_tokens=200),
                    )
                ],
            )
        ],
    )
    fu = fold_conversation(unpriced, harness="pi_agent", harness_source="local", pricing=pricing)
    assert fu.economy["cost"] is None
    assert fu.turn_metrics[0]["cost"] is None


# --- Generated conversations: the laws of fold_conversation ------------------------------------------------------

_T0 = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
_EPOCH = "1970-01-01T00:00:00Z"
_EAST = timezone(timedelta(hours=5, minutes=30))
_SPELLINGS = ("z", "lower", "js", "offset", "east", "naive")
_CANONICAL_SPELLINGS = ("z", "lower", "offset", "east", "naive")  # those format_utc_z turns into one string


def _spell(moment: datetime, how: str) -> str:
    """``moment`` the way one harness or another writes it; "z" is the canonical spelling."""
    utc = moment.astimezone(UTC)
    fraction = f"{utc.microsecond:06d}".rstrip("0")
    canonical = utc.strftime("%Y-%m-%dT%H:%M:%S") + (f".{fraction}" if fraction else "")
    return {
        "z": f"{canonical}Z",
        "lower": f"{canonical}z",
        "js": utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z",  # toISOString: always millis
        "offset": utc.isoformat(),
        "east": utc.astimezone(_EAST).isoformat(),
        "naive": utc.replace(tzinfo=None).isoformat(),  # naive means UTC
    }[how]


# Few distinct seconds, so equal instants and same-second stamps (where "…:05Z" sorts after "…:05.25Z") are common
_MOMENT_ST = st.builds(
    lambda s, ms: _T0 + timedelta(seconds=s, milliseconds=ms),
    st.integers(-2, 6) | st.sampled_from([-600, 7200]),
    st.sampled_from([0, 0, 250, 500]),
)
_READABLE_STAMP_ST = st.builds(_spell, _MOMENT_ST, st.sampled_from(_SPELLINGS))
# Mostly readable, in every spelling, sometimes not (absent or junk), so the fallbacks run too
_STAMP_ST = st.one_of(_READABLE_STAMP_ST, _READABLE_STAMP_ST, _READABLE_STAMP_ST, st.sampled_from(["", "soon"]))

# A price for each way a response can be billed: through its maker (two spellings of one model), only when served by
# github, on an incomplete row (so never), and not at all. Cache rates are given for one model and default for others.
_PRICING = PricingTable(
    [
        PriceEntry("claude-sonnet-4-5", "anthropic", 3.0, 15.0, 0.3, 3.75, None, None),
        PriceEntry("gpt-5", "openai", 1.25, 10.0, None, None, None, None),
        PriceEntry("local-llm", "github", 0.5, 1.5, None, 0.75, None, None),
        PriceEntry("gpt-half", "openai", 2.0, None, None, None, None, None),
    ]
)
_NAMED_MODELS = ("claude-sonnet-4-5-20250929", "claude-sonnet-4-5", "gpt-5", "local-llm", "gpt-half", "mystery-99")
_MODEL_ST = st.sampled_from((*_NAMED_MODELS, *_NAMED_MODELS[:4], None))  # more often priced than not
_HARNESS_PAIRS = (
    ("claude_code", "anthropic"),  # cache-exclusive input
    ("opencode", "multi"),  # cache-exclusive by harness name
    ("codex_cli", "openai"),  # cache-inclusive input
    ("copilot_cli", "github"),
    ("pi_agent", "multi"),
)
# What a cache or detail attribute holds, and what it means
_COUNT_OF = {"0": 0, "1": 1, "40": 40, "1200": 1200, "-5": 0, "x": None}
_CACHE_READ_KEYS = ("cache_read_input_tokens", "cached_input_tokens")
_DETAIL_KEYS = (
    ("cache_creation_ephemeral_5m_input_tokens", "cache_write_5m", "cache_write_5m"),
    ("cache_creation_ephemeral_1h_input_tokens", "cache_write_1h", "cache_write_1h"),
    ("reasoning_output_tokens", "reasoning", "reasoning_tokens"),
)  # (response attribute, name in detail_tokens_present, catalog column)
_TOKEN_KEYS = (*_CACHE_READ_KEYS, "cache_creation_input_tokens", *(k for k, _, _ in _DETAIL_KEYS))

_WORDS_ST = st.lists(st.sampled_from(["fix", "the", "index", "café", "tests", "x.y"]), min_size=1, max_size=4).map(
    " ".join
)
_TEXT_ST = st.one_of(
    _WORDS_ST,
    _WORDS_ST.map(lambda w: f"  {w}\n\n{w}  "),
    _WORDS_ST.map(lambda w: f"<system-reminder>ctx</system-reminder>{w}"),
    st.sampled_from(["", "   ", "…", f"<system-reminder>{'x ' * (OPENING_WINDOW // 2)}</system-reminder>Real"]),
)
_BLOCK_ST = st.one_of(
    _TEXT_ST.map(lambda t: ContentBlock("text", {"text": t})),
    _WORDS_ST.map(lambda t: ContentBlock("thinking", {"thinking": t})),
    st.just(ContentBlock("text", {"image": "png", "alt": "a"})),
)
_FILE_INPUT_ST = st.builds(
    lambda k, p, extra: {k: p, **extra},
    st.sampled_from(["file_path", "path", "Path", "filePath", "AbsolutePath", "TargetFile"]),
    st.sampled_from(["src/app.py", "/abs/b.py", "/abs/b.py/", "notes.txt", "/", "  ", "./x/../y.py"]),
    st.sampled_from([{}, {"limit": 5}]),
)
_SHELL_INPUT_ST = st.builds(
    lambda k, c: {k: c},
    st.sampled_from(["command", "cmd"]),
    st.sampled_from(["pytest -q", "git status", "cd repo && rg x", "ls -la", "uv sync", "siftd search x", "zork"]),
)
_OTHER_INPUT_ST = st.sampled_from([{}, {"skill": "siftd"}, {"pattern": "x", "glob": "*.py"}, None])
# Raw tool names (several harnesses' aliases and the canonical names), each with the input it usually gets
_FILE_TOOL_NAMES = ("Read", "Edit", "Write", "read", "edit", "write", "view", "create", "apply_patch")
_TOOL_FAMILIES = (
    (
        (*_FILE_TOOL_NAMES, "file.read", "file.edit", "file.write", "read_file", "edit_file", "write_file"),
        _FILE_INPUT_ST,
    ),
    (("Bash", "bash", "shell_command", "shell.execute"), _SHELL_INPUT_ST),
    (("Skill", "skill.invoke", "mcp__siftd__search", "search.grep", ""), _OTHER_INPUT_ST),
)
_TOOL_NAME_AND_INPUT_ST = st.sampled_from(_TOOL_FAMILIES).flatmap(
    lambda family: st.tuples(
        st.sampled_from(family[0]), st.one_of(family[1], family[1], family[1], _FILE_INPUT_ST | _SHELL_INPUT_ST)
    )
)
_TOOL_CALL_ST = st.builds(
    lambda name_and_input, **fields: ToolCall(*name_and_input, **fields),
    _TOOL_NAME_AND_INPUT_ST,
    result=st.sampled_from([None, {"ok": True, "out": "é"}]),
    status=st.sampled_from(["success", "error", "error", "pending", ""]),
    external_id=st.sampled_from([None, "t1", "t2"]),
    timestamp=st.none() | _STAMP_ST,
    attributes=st.one_of(
        st.just({}),
        _STAMP_ST.map(lambda s: {"completed_at": s, "background_task_id": "b1"}),
        st.just({"background_task_id": "b1", "exit": "0", "pid": 7}),  # a value that is not text is not kept
    ),
)


@st.composite
def _responses(draw: st.DrawFn) -> Response:
    attrs = draw(st.dictionaries(st.sampled_from(_TOKEN_KEYS), st.sampled_from(sorted(_COUNT_OF)), max_size=4))
    flag = draw(st.sampled_from([None, None, BILLED_MODEL_ATTRIBUTE, UNALLOCATED_MODEL_USAGE_ATTRIBUTE]))
    flag = flag or draw(st.sampled_from([None, None, None, SESSION_COVERED_RESPONSE_ATTRIBUTE]))
    if flag is not None:
        attrs[flag] = draw(st.sampled_from(_NAMED_MODELS)) if flag == BILLED_MODEL_ATTRIBUTE else "1"
    if draw(st.booleans()):
        attrs["note"] = "kept"
    return Response(
        timestamp=draw(_STAMP_ST),
        content=draw(st.lists(_BLOCK_ST, max_size=2)),
        tool_calls=draw(st.lists(_TOOL_CALL_ST, max_size=3)),
        usage=draw(st.none() | st.builds(Usage, st.none() | st.integers(-5, 5000), st.none() | st.integers(-5, 900))),
        model=draw(_MODEL_ST),
        provider=draw(st.sampled_from([None, None, "anthropic", "openai"])),
        external_id=draw(st.sampled_from([None, "r1", "r2"])),
        attributes=attrs,
    )


_PROMPT_ST = st.builds(
    Prompt,
    timestamp=_STAMP_ST,
    content=st.lists(_BLOCK_ST, max_size=2),
    responses=st.lists(_responses(), max_size=3),
    external_id=st.sampled_from([None, "p1", "p2"]),
)
_TOKENS_ST = st.none() | st.integers(0, 9000)
_SESSION_USAGE_ST = st.builds(
    SessionModelUsage, st.sampled_from(_NAMED_MODELS), _TOKENS_ST, _TOKENS_ST, _TOKENS_ST, _TOKENS_ST
)
# fold_conversation's optional arguments, and what each means when it is left out
_FOLD_DEFAULTS: dict[str, Any] = {
    "path_key": None,
    "source_kind": "vault",
    "source_device": None,
    "source_ref": None,
    "cache_key": None,
    "git_remote": None,
    "repository": None,
    "fallback_branch": None,
    "erased_lines": 0,
    "event_legacy_ids": None,
    "account": None,
}
_EVENT_SLOT_ST = st.tuples(st.sampled_from(["prompt", "response", "tool_call"]), st.integers(0, 5))


@st.composite
def _folds(draw: st.DrawFn) -> tuple[Conversation, dict[str, Any]]:
    """A conversation and the arguments to fold it with: most examples have several turns, tools and timestamps."""
    harness, source = draw(st.sampled_from(_HARNESS_PAIRS))
    conv = Conversation(
        external_id=draw(st.sampled_from([f"{harness}::sess-1", "sess-1", "sess-1::agent::a7"])),
        harness=HarnessInfo(harness, source),
        started_at=draw(_STAMP_ST),
        prompts=draw(st.lists(_PROMPT_ST, max_size=4)),
        preamble=draw(st.lists(_responses(), max_size=2)),
        session_usage=draw(st.lists(_SESSION_USAGE_ST, min_size=1, max_size=3))
        if draw(st.sampled_from([False, False, True]))
        else [],
        workspace_path=draw(
            st.sampled_from(
                ["/work/proj", "/work/proj/", "/work/SANDBOX", "/work/proj /", None, "rel/ws", "/", "", "  "]
            )
        ),
        branch=draw(st.sampled_from([None, "", " main ", "dev"])),
        ended_at=draw(st.none() | _STAMP_ST),
        attributes=draw(
            st.fixed_dictionaries(
                {},
                optional={
                    "subagent_type": st.just("Explore"),
                    "agent_description": st.sampled_from(["  Look   into\tit ", "   ", "word " * 60, "y" * 201]),
                    "title": st.just("kept"),
                    "turns": st.just(3),  # not text: not kept
                },
            )
        )
        | draw(st.sampled_from([{}, {}, {}, {}, {UNALLOCATED_SESSION_USAGE_ATTRIBUTE: "1"}])),
        lineage=tuple(
            draw(
                st.lists(
                    st.builds(
                        Lineage,
                        st.sampled_from(["subagent", "fork", "resume", "branch"]),
                        st.sampled_from(["p-1", "p-2"]),
                        st.sampled_from([None, "a1"]),
                    ),
                    max_size=3,
                )
            )
        ),
    )
    options = {
        "path_key": st.builds(
            SessionKey, st.just(harness), st.sampled_from(["", "key-1"]), st.sampled_from([None, "", "parent-1"])
        ),
        "source_kind": st.sampled_from(["vault", "imported", "legacy"]),
        "source_device": st.sampled_from([None, "laptop"]),
        "source_ref": st.just("ref.jsonl"),
        "cache_key": st.just("ck"),
        "git_remote": st.sampled_from(["", "git@host:proj"]),
        "repository": st.just("/work"),
        "fallback_branch": st.just("trunk"),
        "erased_lines": st.integers(0, 3),
        "event_legacy_ids": st.dictionaries(_EVENT_SLOT_ST, st.sampled_from(["01LEG_A", "01LEG_B"])),
        "account": st.sampled_from(["ada", "Ada Lovelace"]),
    }
    kw = draw(st.fixed_dictionaries({}, optional=options))
    return conv, {"harness": harness, "harness_source": source, "pricing": _PRICING, **kw}


_FOLD_ST = _folds()
_PATH_ST = st.sampled_from(
    ["/abs/a.py", "/abs/b.py", "/abs/b.py/", "/abs/b.py /", "src/a.py", "/", "/abs/APPENDIX", "  "]
)
_PATCH_ST = st.lists(
    st.tuples(st.sampled_from(["Add File", "Update File", "Delete File", "Move to"]), _PATH_ST), max_size=3
).map(lambda named: "\n".join(["*** Begin Patch", *(f"*** {how}: {path}\n+x" for how, path in named), "*** End Patch"]))
_FILE_CALL_ST = st.one_of(
    st.builds(
        lambda name, path, stamp: ToolCall(name, {"file_path": path}, timestamp=stamp),
        st.sampled_from(sorted(FILE_TOOLS)),
        _PATH_ST,
        st.none() | _STAMP_ST,
    ),
    st.builds(lambda patch: ToolCall("file.edit", {"raw": patch}), _PATCH_ST),
    st.builds(lambda patch: ToolCall("shell.execute", {"cmd": f"apply_patch <<'P'\n{patch}\nP"}), _PATCH_ST),
)


@st.composite
def _file_work(draw: st.DrawFn) -> tuple[Conversation, dict[str, Any]]:
    """A session that mostly reads and edits a few files, touching each more than once at stamps that tie and cross."""
    harness, source = draw(st.sampled_from(_HARNESS_PAIRS))
    calls = st.lists(_FILE_CALL_ST, min_size=1, max_size=4)
    responses = st.lists(st.builds(Response, _STAMP_ST, tool_calls=calls), min_size=1, max_size=2)
    conv = Conversation(
        "sess-f",
        HarnessInfo(harness, source),
        draw(_STAMP_ST),
        prompts=draw(st.lists(st.builds(Prompt, _STAMP_ST, responses=responses), min_size=1, max_size=3)),
        workspace_path=draw(st.sampled_from(["/work/proj", None])),
    )
    return conv, {"harness": harness, "harness_source": source, "pricing": _PRICING}


def _priced_turn(harness: str, source: str) -> tuple[Conversation, dict[str, Any]]:
    """A fully priced turn, then one of each billing case: cache reads, a model only the harness serves, and so on."""
    stamp = "2026-03-01T10:00:00Z"
    cached = {"cache_read_input_tokens": "40", "cache_creation_input_tokens": "1"}
    priced = [Response(stamp, usage=Usage(333, 5), model="gpt-5", attributes={"cached_input_tokens": "40"})]
    mixed = [
        Response(stamp, usage=Usage(1201, 77), model="claude-sonnet-4-5", attributes=cached),
        Response(stamp, usage=Usage(101, 0), model="local-llm"),
        Response(stamp, usage=Usage(7, 1), model="local-llm", provider="anthropic"),
        Response(stamp, attributes={"cache_creation_input_tokens": "1"}),  # no usage, yet one token of input
    ]
    prompts = [Prompt(stamp, responses=priced), Prompt(stamp, responses=mixed)]
    conv = Conversation(f"{harness}::s", HarnessInfo(harness, source), stamp, prompts=prompts)
    return conv, {"harness": harness, "harness_source": source, "pricing": _PRICING}


_T = "2026-03-01T10:00:0"  # the first nine seconds of a day, one digit short


def _case(conv: Conversation) -> tuple[Conversation, dict[str, Any]]:
    """``conv`` with the arguments to fold it as its own harness."""
    return conv, {"harness": conv.harness.name, "harness_source": conv.harness.source, "pricing": _PRICING}


_CODEX = HarnessInfo("codex_cli", "openai")
_REPEATED_WORK = _case(  # one file touched twice at one instant spelled two ways, and two git commands
    Conversation(
        "s",
        _CODEX,
        f"{_T}0Z",
        prompts=[
            Prompt(
                f"{_T}1Z",
                responses=[
                    Response(
                        f"{_T}2Z",
                        tool_calls=[
                            ToolCall("file.read", {"file_path": "/abs/a.py"}, timestamp=f"{_T}5.250Z"),
                            ToolCall("file.edit", {"file_path": "/abs/a.py"}, timestamp=f"{_T}5.25Z"),
                            ToolCall("shell.execute", {"command": "git status"}),
                            ToolCall("shell.execute", {"command": "git log"}),
                        ],
                    )
                ],
            )
        ],
    )
)
_FRACTIONS_SORT_BEFORE_WHOLES = _case(  # "…05.25Z" sorts before "…05Z" as text, but comes after it in time
    Conversation(
        "s",
        _CODEX,
        f"{_T}0Z",
        prompts=[Prompt(f"{_T}6Z", responses=[Response(f"{_T}7Z"), Response(f"{_T}7.5Z")])],
        preamble=[Response(f"{_T}5Z"), Response(f"{_T}5.250Z")],
    )
)
_ONE_NAMED_ONE_NOT = _case(  # a tie between a model and no model
    Conversation(
        "s",
        _CODEX,
        f"{_T}0Z",
        prompts=[Prompt(f"{_T}1Z", responses=[Response(f"{_T}2Z"), Response(f"{_T}3Z", model="gpt-5")])],
    )
)
_CLAUDE_SUBAGENT = _case(  # a claude_code subagent that states another relation but not its parent session
    Conversation("s::agent::a7", HarnessInfo("claude_code", "anthropic"), f"{_T}0Z", lineage=(Lineage("fork", "p-1"),))
)
_SERVED_SNAPSHOT = (  # a snapshot of a model that only the harness's own provider prices, and of one without counts
    Conversation(
        "s",
        HarnessInfo("copilot_cli", "github"),
        "2026-03-01T10:00:00Z",
        session_usage=[SessionModelUsage("local-llm", 1000, 100, 40, 0), SessionModelUsage("gpt-5")],
    ),
    {"harness": "copilot_cli", "harness_source": "github", "pricing": _PRICING},
)
_EMPTY_GIT_REMOTE = (  # empty string git_remote folds identically to None
    Conversation("s", _CODEX, f"{_T}0Z", workspace_path="/work/proj"),
    {"harness": "codex_cli", "harness_source": "openai", "pricing": _PRICING, "git_remote": ""},
)


def _opt(kw: dict[str, Any], name: str) -> Any:
    return kw.get(name, _FOLD_DEFAULTS[name])


def _walk(conv: Conversation) -> list[tuple[str, Any, int, int | None]]:
    """Every node that becomes an event, in document order: (kind, node, turn, position of its parent)."""
    nodes: list[tuple[str, Any, int, int | None]] = []
    turns = ([(None, conv.preamble)] if conv.preamble else []) + [(p, p.responses) for p in conv.prompts]
    for turn, (prompt, responses) in enumerate(turns):
        if prompt is not None:
            nodes.append(("prompt", prompt, turn, None))
        prompt_at = len(nodes) - 1 if prompt is not None else None
        for resp in responses:
            nodes.append(("response", resp, turn, prompt_at))
            resp_at = len(nodes) - 1
            nodes.extend(("tool_call", tc, turn, resp_at) for tc in resp.tool_calls)
    return nodes


def _ordinals(nodes: list[tuple[str, Any, int, int | None]]) -> list[int]:
    """Each node's position among the nodes of its kind (the index a capture ref or legacy id is filed under)."""
    seen: Counter[str] = Counter()
    out = []
    for kind, *_ in nodes:
        out.append(seen[kind])
        seen[kind] += 1
    return out


def _documented_event_ids(nodes: list[tuple[str, Any, int, int | None]], ref: str, account: str | None) -> list[str]:
    """``native:<id>``, else ``at:<time>``, else ``seq:<ordinal>``; ``again:<n>:`` before one that was there."""
    before: list[tuple[str, str]] = []
    ids = []
    for (kind, node, _, _), n in zip(nodes, _ordinals(nodes), strict=True):
        at = safe_utc_z(node.timestamp)
        key = f"native:{node.external_id}" if node.external_id else f"at:{at}" if at else f"seq:{n}"
        again = before.count((kind, key))
        before.append((kind, key))
        ids.append(event_id(ref, kind, f"again:{again}:{key}" if again else key, account=account))
    return ids


def _session_billed(conv: Conversation) -> bool:
    return bool(conv.session_usage) or UNALLOCATED_SESSION_USAGE_ATTRIBUTE in conv.attributes


def _billed(resp: Response) -> tuple[str | None, str | None]:
    """The model a response is billed to and its maker, by harnesslog's billing attributes (None: billed elsewhere)."""
    if UNALLOCATED_MODEL_USAGE_ATTRIBUTE in resp.attributes or SESSION_COVERED_RESPONSE_ATTRIBUTE in resp.attributes:
        return None, None
    return parse_model_name(resp.attributes.get(BILLED_MODEL_ATTRIBUTE) or resp.model)


def _is_counted(event: dict[str, Any]) -> bool:
    """Whether a response states any token count, were it 0."""
    return any(event[count] is not None for count in ("input_tokens", "output_tokens", "cache_read", "cache_creation"))


def _response_cost(resp: Response, event: dict[str, Any], harness_source: str) -> CostBreakdown:
    """A response's billed price applied to the counts its event reports (input there includes the cache)."""
    if not _is_counted(event):
        return CostBreakdown(total=None)
    model, creator = _billed(resp)
    return compute_cost(
        _PRICING.resolve(model, provider=resp.provider, harness_source=harness_source, creator=creator),
        input_tokens=event["input_tokens"] or 0,
        output_tokens=max(0, event["output_tokens"] or 0),
        cache_read_tokens=event["cache_read"] or 0,
        cache_creation_tokens=event["cache_creation"] or 0,
        inclusive_input=True,
    )


def _money(values: list[float]) -> object:
    """What a sum of priced costs must read: None when nothing was priced, never 0."""
    return pytest.approx(sum(values), abs=2e-6) if values else None


def _rows(folded: FoldedSession) -> list[dict[str, Any]]:
    return [
        folded.economy,
        *folded.model_usage,
        *folded.tools,
        *folded.tool_tags,
        *folded.files,
        *folded.turn_metrics,
        *folded.events,
        *folded.links,
        *folded.attributes,
    ]


@given(case=_FOLD_ST)
@settings(max_examples=50, deadline=None)
def test_fold_is_deterministic_and_blind_to_dict_order(case: tuple[Conversation, dict[str, Any]]) -> None:
    conv, kw = case

    def flip(d: dict | None) -> dict | None:
        return None if d is None else dict(reversed(d.items()))

    def flip_resp(r: Response) -> Response:
        calls = [replace(tc, attributes=flip(tc.attributes), input=flip(tc.input)) for tc in r.tool_calls]
        blocks = [replace(b, content=flip(b.content)) for b in r.content]
        return replace(r, attributes=flip(r.attributes), content=blocks, tool_calls=calls)

    flipped = replace(
        conv,
        attributes=flip(conv.attributes),
        preamble=[flip_resp(r) for r in conv.preamble],
        prompts=[
            replace(
                p,
                content=[replace(b, content=flip(b.content)) for b in p.content],
                responses=[flip_resp(r) for r in p.responses],
            )
            for p in conv.prompts
        ],
    )
    folded = fold_conversation(conv, **kw)
    assert fold_conversation(conv, **kw) == folded
    assert fold_conversation(flipped, **kw) == folded
    assert all(row["session_id"] == folded.session_id for row in _rows(folded))
    assert folded.catalog["id"] == folded.economy["session_id"] == folded.session_id


@given(case=_FOLD_ST)
@settings(max_examples=50, deadline=None)
def test_what_is_said_in_a_conversation_is_what_the_index_keeps_of_it(
    case: tuple[Conversation, dict[str, Any]],
) -> None:
    conv, kw = case
    folded = fold_conversation(conv, **kw)
    kept = []
    for row in folded.events:
        told = [block["content"] for block in folded.event_content if block["event_id"] == row["id"]]
        told += [row[side] for side in ("tool_input", "tool_result") if row[side] is not None]
        kept.append(Saying(row["external_id"], row["timestamp"], row["kind"] == "prompt", tuple(told)))
    assert [*said_in(conv)] == kept


@given(case=_FOLD_ST, place=st.integers(0, 4))
def test_a_link_to_an_event_holds_when_another_is_found_before_it(
    case: tuple[Conversation, dict[str, Any]], place: int
) -> None:
    """A later harnesslog takes a record for a prompt, at a time of its own, that this one did not know."""
    conv, kw = case
    found = Prompt(timestamp="1999-01-01T00:00:00Z", content=[])
    more = replace(conv, prompts=[*conv.prompts[:place], found, *conv.prompts[place:]])

    def ids(conv: Conversation) -> list[str]:
        """Of the events that say an id or a time."""
        told = zip(_walk(conv), fold_conversation(conv, **kw).events, strict=True)
        return [
            ev["id"]
            for (_, node, _, _), ev in told
            if node is not found and (node.external_id or safe_utc_z(node.timestamp))
        ]

    assert ids(more) == ids(conv)


@given(case=_FOLD_ST)
@settings(max_examples=50, deadline=None)
def test_fold_emits_one_safe_distinct_event_per_node_in_document_order(
    case: tuple[Conversation, dict[str, Any]],
) -> None:
    conv, kw = case
    folded = fold_conversation(conv, **kw)
    nodes = _walk(conv)
    legacy = _opt(kw, "event_legacy_ids") or {}
    events = folded.events
    ids = [ev["id"] for ev in events]
    assert [(ev["seq"], ev["kind"], ev["turn"]) for ev in events] == [
        (seq, kind, turn) for seq, (kind, _, turn, _) in enumerate(nodes)
    ]
    assert len(set(ids)) == len(ids) and all(i.startswith("e_") and is_safe_id(i) for i in ids)
    assert ids == _documented_event_ids(nodes, folded.canonical_ref, _opt(kw, "account"))
    for ev, (kind, node, _, parent), n in zip(events, nodes, _ordinals(nodes), strict=True):
        assert ev["parent_event_id"] == (None if parent is None else ids[parent])
        assert (ev["external_id"], ev["legacy_id"]) == (node.external_id, legacy.get((kind, n)))
        tool_fields = (ev["tool_name"], ev["raw_tool_name"], ev["tool_status"], ev["tool_input"], ev["tool_result"])
        if kind == "tool_call":
            tool = canonical_tool_name(kw["harness"], node.tool_name)
            tag = shell_tag_for_call(tool, node.input)
            assert tool_fields == (
                tool,
                node.tool_name,
                node.status or "pending",
                None if node.input is None else dump_json(node.input),
                None if node.result is None else dump_json(node.result),
            )
            assert ev["tool_tags_json"] == dump_json([tag] if tag else [])
        else:
            assert tool_fields == (None,) * 5 and ev["tool_tags_json"] == "[]"
        if kind == "response":
            assert (ev["model"], ev["provider"]) == (parse_model_name(node.model)[0], node.provider)
        else:
            assert (ev["model"], ev["provider"], ev["input_tokens"], ev["cache_read"]) == (None,) * 4
    assert [(c["event_id"], c["block_index"], c["block_type"], c["content"]) for c in folded.event_content] == [
        (ids[at], b, blk.block_type, dump_json(blk.content))
        for at, (kind, node, _, _) in enumerate(nodes)
        if kind != "tool_call"
        for b, blk in enumerate(node.content)
    ]


@given(case=_FOLD_ST | _file_work())
@example(case=_REPEATED_WORK)
@settings(max_examples=50, deadline=None)
def test_fold_counts_every_call_tool_tag_and_file_once(case: tuple[Conversation, dict[str, Any]]) -> None:
    conv, kw = case
    folded = fold_conversation(conv, **kw)
    cat, nodes = folded.catalog, _walk(conv)
    calls = [(node, ev) for (kind, node, _, _), ev in zip(nodes, folded.events, strict=True) if kind == "tool_call"]
    tools = [canonical_tool_name(kw["harness"], tc.tool_name) for tc, _ in calls]
    errors = [tc.status == "error" for tc, _ in calls]
    assert (cat["prompts"], cat["responses"], cat["tool_calls"], cat["error_count"], cat["preamble"]) == (
        len(conv.prompts),
        sum(kind == "response" for kind, *_ in nodes),
        len(calls),
        sum(errors),
        int(bool(conv.preamble)),
    )
    assert [(r["tool_name"], r["call_count"], r["error_count"]) for r in folded.tools] == [
        (t, tools.count(t), sum(e for u, e in zip(tools, errors, strict=True) if u == t)) for t in sorted(set(tools))
    ]
    tags = [tag for (tc, _), t in zip(calls, tools, strict=True) if (tag := shell_tag_for_call(t, tc.input))]
    assert [(r["tag"], r["call_count"]) for r in folded.tool_tags] == sorted(Counter(tags).items())
    derivative = any(is_derivative_tool_call(t, tc.input) for (tc, _), t in zip(calls, tools, strict=True))
    assert (DERIVATIVE_TAG in folded.derived_tags) == derivative
    assert not (calls and {WARMUP_TAG, SUGGESTION_TAG, UNANSWERED_TAG} & set(folded.derived_tags))

    # A call that names files is one read, edit or write of each; the rest leave the files unrecorded
    touches = [
        (t, touched_files(t, tc.input, workspace_path=cat["workspace_path"]), ev)
        for (tc, ev), t in zip(calls, tools, strict=True)
    ]
    named = [(path, op, ev) for _, files, ev in touches for path, op in files.items()]
    assert [f["path"] for f in folded.files] == sorted({path for path, _, _ in named})
    for f in folded.files:
        mine = [(op, ev) for path, op, ev in named if path == f["path"]]
        assert (f["reads"], f["edits"], f["writes"]) == tuple(sum(op == o for op, _ in mine) for o in "rew")
        assert json.loads(f["turns_json"]) == sorted({ev["turn"] for _, ev in mine})
        assert f["basename"] == (PurePosixPath(f["path"]).name or "/")
        stamps = [(to_utc(ev["timestamp"]), i, ev["timestamp"]) for i, (_, ev) in enumerate(mine)]
        assert f["first_at"] == min(stamps)[2]  # the earliest, and the first of equals
        assert f["last_at"] == max(stamps, key=lambda s: (s[0], -s[1]))[2]
    shell, unnamed = (sum(t in which and not files for t, files, _ in touches) for which in (SHELL_TOOLS, FILE_TOOLS))
    recorded = bool(named) or not (shell or unnamed)
    assert cat["files_recorded"] == int(recorded)
    internal = {a["key"]: a["value"] for a in folded.attributes if a["scope"] == "internal"}
    assert internal.get("unnamed_file_work") == (None if recorded else f"{shell},{unnamed}")

    # Attributes: each tool call's (stamps normalized) under its event, then the conversation's own
    by_scope: dict[str, list[tuple[str, str]]] = {}
    for a in folded.attributes:
        by_scope.setdefault(a["scope"], []).append((a["key"], a["value"]))
    for tc, ev in calls:
        want = [
            (k, (safe_utc_z(v) or v) if k == "completed_at" else v)
            for k, v in sorted(tc.attributes.items())
            if isinstance(v, str)
        ]
        assert by_scope.pop(f"event:{ev['id']}", []) == want
    assert by_scope.pop("", []) == sorted((k, v) for k, v in conv.attributes.items() if isinstance(v, str))
    assert set(by_scope) <= {"internal"}
    usage_json = internal.get("session_usage_json")
    assert (json.loads(usage_json) if usage_json else []) == [asdict(s) for s in conv.session_usage]


@given(case=_FOLD_ST)
@example(case=_priced_turn("claude_code", "anthropic"))
@example(case=_priced_turn("opencode", "multi"))
@example(case=_priced_turn("copilot_cli", "github"))
@settings(max_examples=50, deadline=None)
def test_fold_conserves_tokens_from_events_to_turns_models_and_catalog(
    case: tuple[Conversation, dict[str, Any]],
) -> None:
    conv, kw = case
    harness, source = kw["harness"], kw["harness_source"]
    folded = fold_conversation(conv, **kw)
    cat, nodes, events = folded.catalog, _walk(conv), folded.events
    responses = [(node, ev) for (kind, node, _, _), ev in zip(nodes, events, strict=True) if kind == "response"]

    # Each response event reports its true input (uncached + cache read + cache creation) and what it was told
    for resp, ev in responses:
        attrs = resp.attributes
        raw_in, raw_out = (resp.usage.input_tokens, resp.usage.output_tokens) if resp.usage else (None, None)
        cr = next((n for k in _CACHE_READ_KEYS if (n := _COUNT_OF.get(attrs.get(k, ""))) is not None), None)
        cc = _COUNT_OF.get(attrs.get("cache_creation_input_tokens", "")) or 0
        true_in = uncached_input_tokens(raw_in or 0, cr or 0, harness_source=source, harness_name=harness)
        true_in += (cr or 0) + cc
        assert ev["input_tokens"] == (true_in if raw_in is not None or true_in else None)
        assert (ev["output_tokens"], ev["cache_read"], ev["cache_creation"] or 0) == (raw_out, cr, cc)
        assert (ev["cache_creation"] is None) == ("cache_creation_input_tokens" not in attrs)

    # Turns sum their own events
    assert [tm["turn"] for tm in folded.turn_metrics] == list(range(conv.turn_count))
    for tm in folded.turn_metrics:
        evs = [ev for ev in events if ev["turn"] == tm["turn"]]
        rs, tcs = [ev for ev in evs if ev["kind"] == "response"], [ev for ev in evs if ev["kind"] == "tool_call"]
        assert (tm["responses"], tm["tool_calls"], tm["tool_errors"]) == (
            len(rs),
            len(tcs),
            sum(ev["tool_status"] == "error" for ev in tcs),
        )
        assert (tm["input_tokens"], tm["output_tokens"], tm["cache_read_tokens"], tm["cache_creation_tokens"]) == (
            sum(ev["input_tokens"] or 0 for ev in rs),
            sum(max(0, ev["output_tokens"] or 0) for ev in rs),
            sum(ev["cache_read"] or 0 for ev in rs),
            sum(ev["cache_creation"] or 0 for ev in rs),
        )
        assert tm["context_tokens"] == next(
            (e["input_tokens"] for e in rs[::-1] if e["input_tokens"] is not None), None
        )
        assert json.loads(tm["models_json"]) == list(dict.fromkeys(ev["model"] for ev in rs if ev["model"]))
        assert json.loads(tm["tool_tags_json"]) == Counter(t for ev in tcs for t in json.loads(ev["tool_tags_json"]))
    tms = folded.turn_metrics
    assert [tm["cumulative_tokens"] for tm in tms] == list(
        accumulate(t["input_tokens"] + t["output_tokens"] for t in tms)
    )

    # Model rows: one per billed model and who served it (a session snapshot replaces what the responses of a model
    # said, and is of the harness's own provider); the catalog sums them
    billed = Counter((_billed(resp)[0] or "unknown", resp.provider or source) for resp, _ in responses)
    rows = {(r["model"], r["provider"]): r for r in folded.model_usage}
    assert list(rows) == sorted(rows) and len(rows) == len(folded.model_usage)
    by_session: dict[str, list[SessionModelUsage]] = {}
    for su in conv.session_usage:
        by_session.setdefault(parse_model_name(su.model)[0] or "", []).append(su)
    covered = {*by_session, *(["unknown"] if _session_billed(conv) else [])}
    assert set(rows) == {(model, source) for model in by_session} | {by for by in billed if by[0] not in covered}
    for (model, provider), row in rows.items():
        assert row["input_tokens"] >= row["cache_read_tokens"] + row["cache_write_tokens"]
        sus = by_session.get(model)
        of_it = [n for by, n in billed.items() if by[0] == model and (sus is not None or by[1] == provider)]
        assert row["responses"] == sum(of_it)
        mine = [
            (r, ev) for r, ev in responses if (_billed(r)[0] or "unknown", r.provider or source) == (model, provider)
        ]
        if sus is not None:  # the snapshot's input includes its cache
            assert (row["input_tokens"], row["output_tokens"], row["cache_read_tokens"], row["cache_write_tokens"]) == (
                sum(max(s.input_tokens or 0, (s.cache_read_tokens or 0) + (s.cache_creation_tokens or 0)) for s in sus),
                sum(s.output_tokens or 0 for s in sus),
                sum(s.cache_read_tokens or 0 for s in sus),
                sum(s.cache_creation_tokens or 0 for s in sus),
            )
        else:
            assert (row["input_tokens"], row["output_tokens"], row["cache_read_tokens"], row["cache_write_tokens"]) == (
                sum(ev["input_tokens"] or 0 for _, ev in mine),
                sum(max(0, ev["output_tokens"] or 0) for _, ev in mine),
                sum(ev["cache_read"] or 0 for _, ev in mine),
                sum(ev["cache_creation"] or 0 for _, ev in mine),
            )
    for column in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"):
        assert cat[column] == sum(r[column] for r in rows.values())
    assert cat["total_tokens"] == cat["input_tokens"] + cat["output_tokens"]
    if not _session_billed(conv):
        assert (cat["input_tokens"], cat["output_tokens"], cat["cache_read_tokens"], cat["cache_write_tokens"]) == (
            sum(tm["input_tokens"] for tm in tms),
            sum(tm["output_tokens"] for tm in tms),
            sum(tm["cache_read_tokens"] for tm in tms),
            sum(tm["cache_creation_tokens"] for tm in tms),
        )
        assert cat["total_tokens"] == (tms[-1]["cumulative_tokens"] if tms else 0)

    # Detail counts (cache-write windows, reasoning) are summed wherever a response states them
    present = []
    for attr, name, column in _DETAIL_KEYS:
        stated = [n for resp, _ in responses if (n := _COUNT_OF.get(resp.attributes.get(attr, ""))) is not None]
        assert cat[column] == sum(stated)
        present += [name] if stated else []
    internal = {a["key"]: a["value"] for a in folded.attributes if a["scope"] == "internal"}
    assert internal.get("detail_tokens_present") == (",".join(sorted(present)) or None)


@given(case=_FOLD_ST)
@example(case=_priced_turn("claude_code", "anthropic"))
@example(case=_priced_turn("opencode", "multi"))
@example(case=_priced_turn("copilot_cli", "github"))
@example(case=_SERVED_SNAPSHOT)
@example(case=_ONE_NAMED_ONE_NOT)
@settings(max_examples=50, deadline=None)
def test_fold_prices_each_response_and_the_economy_sums_the_models(case: tuple[Conversation, dict[str, Any]]) -> None:
    conv, kw = case
    source = kw["harness_source"]
    folded = fold_conversation(conv, **kw)
    nodes, eco = _walk(conv), folded.economy
    responses = [
        (node, ev, turn) for (kind, node, turn, _), ev in zip(nodes, folded.events, strict=True) if kind == "response"
    ]
    costs = [_response_cost(resp, ev, source) for resp, ev, _ in responses]
    session_billed = _session_billed(conv)
    assert eco["cost_basis"] == ("session" if session_billed else "responses")

    # Each model row costs what its responses (or its session snapshot, priced at its totals) cost
    expected: dict[tuple[str, str], list[CostBreakdown]] = {}
    for su in conv.session_usage:
        model, creator = parse_model_name(su.model)
        counts = (su.input_tokens, su.output_tokens, su.cache_read_tokens, su.cache_creation_tokens)
        price = None if set(counts) == {None} else _PRICING.resolve(model, harness_source=source, creator=creator)
        i, o, r, c = (n or 0 for n in counts)
        cb = compute_cost(
            price, input_tokens=i, output_tokens=o, cache_read_tokens=r, cache_creation_tokens=c, inclusive_input=True
        )
        expected.setdefault((model or "", source), []).append(cb)
    covered = {model for model, _ in expected}
    for (resp, _, _), cb in zip(responses, costs, strict=True):
        model = _billed(resp)[0] or "unknown"
        if model not in covered and not (session_billed and model == "unknown"):
            expected.setdefault((model, resp.provider or source), []).append(cb)
    rows = {(r["model"], r["provider"]): r for r in folded.model_usage}
    assert set(rows) == set(expected)

    # A row's dollars and the economy's are those of what is priced, component by component; unpriced is None, never 0
    everything = [cb for cbs in expected.values() for cb in cbs]
    for told, cbs in ((eco, everything), *((rows[by], cbs) for by, cbs in expected.items())):
        for column, part in (
            ("cost", "total"),
            ("cost_uncached_input", "uncached_input"),
            ("cost_cache_read", "cache_read"),
            ("cost_cache_write", "cache_creation"),
            ("cost_output", "output"),
            ("cache_dividend", "cache_dividend"),
        ):
            assert told[column] == _money([getattr(cb, part) for cb in cbs if cb.total is not None])
    parts = ("cost_uncached_input", "cost_cache_read", "cost_cache_write", "cost_output")
    if eco["cost"] is not None:
        assert eco["cost"] == pytest.approx(sum(eco[p] for p in parts), abs=1e-5)
    money = [eco[c] for c in ("cost", *parts, "cache_dividend")] + [r["cost"] for r in rows.values()]
    money += [tm[c] for tm in folded.turn_metrics for c in ("cost", "cumulative_cost")]
    assert all(m is None or m == round(m, 6) for m in money)  # stored to the micro-dollar

    # A turn costs its responses when every one that states its tokens is priced; the running total counts whatever was
    if session_billed:
        assert all(tm["cost"] is None and tm["cumulative_cost"] is None for tm in folded.turn_metrics)
        return
    running: list[float] = []
    for tm in folded.turn_metrics:
        mine = [
            cb.total
            for (_, ev, turn), cb in zip(responses, costs, strict=True)
            if turn == tm["turn"] and _is_counted(ev)
        ]
        known = [c for c in mine if c is not None]
        assert tm["cost"] == (_money(known) if mine and len(known) == len(mine) else None)
        running += known
        assert tm["cumulative_cost"] == _money(running)
    assert eco["cost"] == _money(running)


@given(case=_FOLD_ST)
@settings(max_examples=50, deadline=None)
def test_fold_search_inputs_come_from_this_sessions_text(case: tuple[Conversation, dict[str, Any]]) -> None:
    conv, kw = case
    folded = fold_conversation(conv, **kw)
    nodes, ids = _walk(conv), [ev["id"] for ev in folded.events]
    said = {}
    for at, (kind, node, _, _) in enumerate(nodes):
        if kind != "tool_call":
            texts = [t for b in node.content if b.block_type == "text" and (t := extract_text(b.content))]
            if joined := "\n".join(texts).strip():
                said[at] = joined
    assert folded.search_units == tuple(Unit(anchor=ids[at], text=text) for at, text in said.items())

    # Chunks cover whole turns that said something (prompt first, every response), and only their words
    spoken = {nodes[at][2] for at in said}
    anchors = [a for ch in folded.search_chunks for a in ch.anchors]
    assert set(anchors) == {
        ids[at] for at, (kind, _, turn, _) in enumerate(nodes) if kind != "tool_call" and turn in spoken
    }
    assert all(
        ch.kind == "exchange" and [ids.index(a) for a in ch.anchors] == sorted(map(ids.index, ch.anchors))
        for ch in folded.search_chunks
    )
    # A turn's exchange is its texts in order, a blank line apart; chunks window them at siftd's sizes
    turns: dict[int, list[str]] = {}
    for at, text in said.items():
        turns.setdefault(nodes[at][2], []).append(text)
    exchanges = [Unit(anchor=str(turn), text="\n\n".join(texts)) for turn, texts in turns.items()]
    want = window(exchanges, target=256, max=384, overlap=25)
    assert [ch.text for ch in folded.search_chunks] == [w.text for w in want]


def _sized(tokens: int) -> str:
    """A sentence that ftsvec estimates at exactly ``tokens`` tokens (four characters each)."""
    return "w" * (4 * tokens - 1) + "."


# Sentence sizes on either side of the window's limits: about 256 tokens, never over 384, 25 carried over
_WINDOW_SIZES = (1, 25, 26, 128, 129, 200, 256, 257, 384, 385)


@given(turns=st.lists(st.lists(st.sampled_from(_WINDOW_SIZES), min_size=1, max_size=3), min_size=1, max_size=4))
@example(turns=[[128], [129]])  # 257 tokens of turns: two windows
@example(turns=[[256, 128]])  # one turn of 385 tokens: split
@example(turns=[[200, 26, 200]])  # split, and 26 tokens is more than the carry-over
@settings(max_examples=60, deadline=None)
def test_fold_windows_turns_at_256_tokens_never_over_384_with_25_carried(turns: list[list[int]]) -> None:
    texts = [" ".join(map(_sized, sizes)) for sizes in turns]
    stamp = "2026-03-01T10:00:00Z"
    prompts = [Prompt(stamp, content=[ContentBlock("text", {"text": t})]) for t in texts]
    conv = Conversation("sess-w", HarnessInfo("codex_cli"), stamp, prompts=prompts)
    folded = fold_conversation(conv, harness="codex_cli", harness_source="openai", pricing=_PRICING)
    want = window([Unit(anchor=str(i), text=t) for i, t in enumerate(texts)], target=256, max=384, overlap=25)
    assert [ch.text for ch in folded.search_chunks] == [w.text for w in want]


@given(case=_FOLD_ST)
@example(case=_CLAUDE_SUBAGENT)
@settings(max_examples=50, deadline=None)
def test_fold_links_at_most_one_parent_per_relation(case: tuple[Conversation, dict[str, Any]]) -> None:
    conv, kw = case
    harness, path_key = kw["harness"], _opt(kw, "path_key")
    folded = fold_conversation(conv, **kw)
    kinds = [ln["kind"] for ln in folded.links]
    assert kinds == sorted(set(kinds), key=lambda k: (k not in CONTAINMENT_KINDS, k))  # where it ran, then the rest
    assert folded.catalog["parent_kind"] == (kinds[0] if kinds else None)
    assert folded.catalog["parent_id"] is None
    # A subagent with no stated parent: a claude_code "<session>::agent::<agent>" id names it, else the path's parent
    implied = None
    if harness == "claude_code" and "::agent::" in conv.external_id:
        implied = conv.external_id.split("::agent::", 1)[0]
    elif path_key is not None and path_key.parent:
        implied = f"{harness}::{path_key.parent}"
    for kind in {ln.kind for ln in conv.lineage} | {"subagent"}:
        stated = conv.parent(kind)  # the first link of a kind wins
        parent, anchor = (stated.parent, stated.anchor) if stated else (implied if kind == "subagent" else None, None)
        want = {"kind": kind, "parent_external_id": parent, "parent_session_id": None, "anchor": anchor}
        assert [ln for ln in folded.links if ln["kind"] == kind] == (
            [{"session_id": folded.session_id, **want}] if parent else []
        )


@given(case=_FOLD_ST)
@example(case=_FRACTIONS_SORT_BEFORE_WHOLES)
@settings(max_examples=50, deadline=None)
def test_fold_times_never_run_backwards(case: tuple[Conversation, dict[str, Any]]) -> None:
    conv, kw = case
    folded = fold_conversation(conv, **kw)
    cat, nodes, events = folded.catalog, _walk(conv), folded.events
    start = safe_utc_z(conv.started_at) or _EPOCH
    assert (cat["started_at"], cat["ended_at"]) == (start, safe_utc_z(conv.ended_at))
    if cat["ended_at"] is None:
        assert cat["duration_ms"] is None
    else:
        assert cat["duration_ms"] == max(0, round((to_utc(cat["ended_at"]) - to_utc(start)).total_seconds() * 1000))

    # An unreadable stamp is the parent's: a response takes its prompt's (or the start), a call its response's
    for ev, (_, node, _, parent) in zip(events, nodes, strict=True):
        assert ev["timestamp"] == (
            safe_utc_z(node.timestamp) or (events[parent]["timestamp"] if parent is not None else start)
        )

    # A turn spans from its prompt (else its first stamp) to its last stamp or tool completion, never backwards
    for tm in folded.turn_metrics:
        mine = [(ev, node) for ev, (_, node, turn, _) in zip(events, nodes, strict=True) if turn == tm["turn"]]
        later = [to_utc(ev["timestamp"]) for ev, _ in mine if ev["kind"] != "prompt"]
        later += [
            to_utc(c)
            for ev, n in mine
            if ev["kind"] == "tool_call" and (c := safe_utc_z(n.attributes.get("completed_at")))
        ]
        prompt = [to_utc(ev["timestamp"]) for ev, _ in mine if ev["kind"] == "prompt"]
        begin = prompt[0] if prompt else min(later)
        assert tm["started_at"] == _spell(begin, "z")
        if not later:
            assert tm["ended_at"] is None and tm["duration_ms"] is None
            continue
        end = max(begin, *later)
        assert (tm["ended_at"], tm["duration_ms"]) == (_spell(end, "z"), round((end - begin).total_seconds() * 1000))


def _respelled(conv: Conversation, how: str) -> Conversation:
    """``conv`` with every readable timestamp spelled ``how``."""

    def spell(stamp: str | None) -> str | None:
        return _spell(moment, how) if (moment := safe_instant(stamp)) is not None else stamp

    def call(tc: ToolCall) -> ToolCall:
        attrs = {k: (spell(v) if k == "completed_at" else v) for k, v in tc.attributes.items()}
        return replace(tc, timestamp=spell(tc.timestamp), attributes=attrs)

    def resp(r: Response) -> Response:
        return replace(r, timestamp=spell(r.timestamp), tool_calls=[call(tc) for tc in r.tool_calls])

    return replace(
        conv,
        started_at=spell(conv.started_at),
        ended_at=spell(conv.ended_at),
        preamble=[resp(r) for r in conv.preamble],
        prompts=[
            replace(p, timestamp=spell(p.timestamp), responses=[resp(r) for r in p.responses]) for p in conv.prompts
        ],
    )


@given(case=_FOLD_ST, a=st.sampled_from(_CANONICAL_SPELLINGS), b=st.sampled_from(_CANONICAL_SPELLINGS))
@settings(max_examples=40, deadline=None)
def test_fold_depends_on_instants_not_their_spelling(case: tuple[Conversation, dict[str, Any]], a: str, b: str) -> None:
    conv, kw = case
    assert fold_conversation(_respelled(conv, a), **kw) == fold_conversation(_respelled(conv, b), **kw)


def _primary_model(conv: Conversation) -> str | None:
    """The model a session used most (ties: the least name); without one, its session snapshot's largest model."""
    named = Counter(
        m
        for r in [*conv.preamble, *(r for p in conv.prompts for r in p.responses)]
        if (m := parse_model_name(r.model)[0])
    )
    if named:
        return min(named, key=lambda m: (-named[m], m))
    if conv.session_usage:
        top = min(conv.session_usage, key=lambda s: (-((s.input_tokens or 0) + (s.output_tokens or 0)), s.model))
        return parse_model_name(top.model)[0]
    return None


@given(case=_FOLD_ST)
@example(case=_ONE_NAMED_ONE_NOT)
@example(case=_EMPTY_GIT_REMOTE)
@settings(max_examples=50, deadline=None)
def test_fold_catalog_describes_the_conversation(case: tuple[Conversation, dict[str, Any]]) -> None:
    conv, kw = case
    harness = kw["harness"]
    folded = fold_conversation(conv, **kw)
    cat = folded.catalog
    sid = canonical_sid(harness, conv.external_id, path_key=_opt(kw, "path_key"))
    ref = session_ref(harness, sid)
    account = _opt(kw, "account")
    mine = session_id(ref, account=account)
    assert (folded.session_id, folded.canonical_ref, cat["id"], cat["canonical_ref"], cat["sid"]) == (
        mine,
        ref,
        mine,
        ref,
        sid,
    )
    # An account's copy is found by the id it has on that person's own machine too.
    assert folded.aliases == (() if account is None else ({"alias": session_id(ref), "session_id": mine},))
    assert cat["owner"] == account
    assert (cat["harness"], cat["harness_source"], cat["external_id"]) == (
        harness,
        kw["harness_source"],
        conv.external_id,
    )
    for name in ("source_kind", "source_device", "source_ref", "cache_key", "erased_lines"):
        assert cat[name] == _opt(kw, name)
    assert cat["branch"] == ((conv.branch or _opt(kw, "fallback_branch") or "").strip() or None)

    raw_ws = (conv.workspace_path or "").strip()
    ws = normalize_workspace_path(raw_ws) if raw_ws else None
    assert (cat["workspace_path"], cat["workspace_id"]) == (ws, ws and workspace_id(ws, account=account))
    git_remote = _opt(kw, "git_remote")
    assert folded.workspace == (
        ws
        and {
            "id": workspace_id(ws, account=account),
            "owner": account,
            "path": ws,
            "git_remote": git_remote or None,
            "first_seen_at": cat["started_at"],
            "last_seen_at": cat["ended_at"] or cat["started_at"],
        }
    )
    assert (cat["git_remote"], cat["old_remote"], cat["repository"]) == (
        git_remote or None,
        None,
        _opt(kw, "repository"),
    )
    if git_remote == "":
        assert folded.workspace is None or folded.workspace["git_remote"] is None
        assert folded == fold_conversation(conv, **{**kw, "git_remote": None})

    texts = [extract_text(b.content) for p in conv.prompts for b in p.content if b.block_type == "text"]
    assert cat["opening"] == opening_of(t for t in texts if t.strip()).line
    desc = " ".join((conv.attributes.get("agent_description") or "").split())
    assert (cat["agent_type"], cat["agent_description"]) == (
        conv.attributes.get("subagent_type"),
        cut_line(desc, TITLE_CHARS) if desc else None,
    )

    responses = [*conv.preamble, *(r for p in conv.prompts for r in p.responses)]
    unnamed = sum(not parse_model_name(r.model)[0] for r in responses)
    named = Counter(m for r in responses if (m := parse_model_name(r.model)[0]))
    if not named or max(named.values()) >= unnamed:  # the rest is test_fold_catalog_model_is_the_most_used_named_model
        assert cat["model"] == _primary_model(conv)


def _one_turn(responses: list[Response] | None = None, prompt_ids: list[str | None] | None = None) -> FoldedSession:
    stamp = "2026-03-01T10:00:00Z"
    prompts = [Prompt(stamp, external_id=p) for p in (prompt_ids or [None])]
    prompts[0].responses = responses or []
    conv = Conversation("sess-1", HarnessInfo("codex_cli"), stamp, prompts=prompts)
    return fold_conversation(conv, harness="codex_cli", harness_source="openai", pricing=_PRICING)


@given(
    usage=st.lists(_SESSION_USAGE_ST, min_size=1, max_size=4),
    models=st.lists(st.none(), max_size=2),
    unallocated=st.booleans(),
)
@example(
    usage=[SessionModelUsage("gpt-5", None, 5), SessionModelUsage("claude-sonnet-4-5", 5, 0)],
    models=[],
    unallocated=False,
)  # a tie: no count is no tokens
@settings(max_examples=60, deadline=None)
def test_fold_catalog_model_without_a_named_response_is_the_largest_session_model(
    usage: list[SessionModelUsage], models: list[None], unallocated: bool
) -> None:
    stamp = "2026-03-01T10:00:00Z"
    conv = Conversation(
        "sess-1",
        HarnessInfo("copilot_cli"),
        stamp,
        prompts=[Prompt(stamp, responses=[Response(stamp, model=m) for m in models])],
        session_usage=usage,
        attributes={UNALLOCATED_SESSION_USAGE_ATTRIBUTE: "1"} if unallocated else {},
    )
    folded = fold_conversation(conv, harness="copilot_cli", harness_source="github", pricing=_PRICING)
    largest = min(usage, key=lambda s: (-((s.input_tokens or 0) + (s.output_tokens or 0)), s.model))
    assert folded.catalog["model"] == _primary_model(conv) == parse_model_name(largest.model)[0]


@pytest.mark.xfail(strict=True, reason="model-less responses are counted as a model, so they can outvote named ones")
@given(models=st.lists(_MODEL_ST, max_size=6))
@example(models=[None, None, "gpt-5"])
@settings(max_examples=40, deadline=None)
def test_fold_catalog_model_is_the_most_used_named_model(models: list[str | None]) -> None:
    responses = [Response("2026-03-01T10:00:01Z", model=m) for m in models]
    named = Counter(m for r in responses if (m := parse_model_name(r.model)[0]))
    assert _one_turn(responses).catalog["model"] == (min(named, key=lambda m: (-named[m], m)) if named else None)


@given(prompt_ids=st.lists(st.sampled_from(["a", "a#1", "again:1:native:a", None]), min_size=1, max_size=5))
@settings(max_examples=40, deadline=None)
def test_fold_event_ids_are_distinct_whatever_the_external_ids(prompt_ids: list[str | None]) -> None:
    ids = [ev["id"] for ev in _one_turn(prompt_ids=prompt_ids).events]
    assert len(set(ids)) == len(ids)


# --- The index's pure rules ---------------------------------------------------------------------------------------

_ANY_MOMENT_ST = st.datetimes(
    min_value=datetime(1990, 1, 1),
    max_value=datetime(2100, 1, 1),
    timezones=st.sampled_from([UTC, timezone(timedelta(hours=-6)), _EAST]) | st.none(),
)


@given(moment=_ANY_MOMENT_ST, how=st.sampled_from(_CANONICAL_SPELLINGS))
@settings(max_examples=150)
def test_utc_formatting_round_trips_and_is_idempotent(moment: datetime, how: str) -> None:
    utc = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)  # naive means UTC
    text = format_utc_z(moment)
    assert text == _spell(utc, "z")  # the canonical spelling: Z, and no trailing zeros
    assert format_utc_z(utc.astimezone(_EAST)) == text
    assert format_utc_z(text) == safe_utc_z(text) == text  # idempotent on its own output
    spelled = _spell(utc, how)
    for parsed in (to_utc(text), to_utc(spelled), safe_instant(spelled)):
        assert parsed == utc and parsed is not None and parsed.utcoffset() == timedelta(0)
    assert format_utc_z(spelled) == safe_utc_z(spelled) == text  # every readable spelling of an instant
    for blank in (None, "", "  "):
        assert format_utc_z(blank) is None and safe_utc_z(blank) is None and safe_instant(blank) is None
    for junk in ("soon", "2026-13-01T10:00:00", "10:00"):
        assert safe_utc_z(junk) is None and safe_instant(junk) is None
        with pytest.raises(ValueError):
            to_utc(junk)


@pytest.mark.xfail(
    strict=True, reason="format_utc_z returns any Z-shaped string unchecked, canonical or not, real or not"
)
@given(text=st.one_of(_READABLE_STAMP_ST, st.sampled_from(["2026-02-30T10:00:00Z", "2026-03-01T25:00:00Z"])))
@example(text="2026-03-01T10:00:00.000Z")
@example(text="2026-02-30T10:00:00Z")
def test_safe_utc_z_gives_the_one_spelling_of_a_real_instant(text: str) -> None:
    moment = safe_instant(text)
    assert safe_utc_z(text) == (None if moment is None else _spell(moment, "z"))


_MODEL_PART_ST = st.sampled_from(
    [
        *("claude-", "gpt-", "gemini-", "codex-", "o", "-", ".", " ", "x"),
        *("opus", "sonnet", "haiku", "fable", "pro", "flash", "flash-lite", "ultra", "-preview", "-customtools"),
        *("3", "4", "5", "2.5", "20250929"),
    ]
)


@given(
    raw=st.lists(_MODEL_PART_ST, max_size=7).map("".join),
    family=st.sampled_from(["opus", "sonnet", "haiku", "fable"]),
    tier=st.sampled_from(["pro", "flash", "flash-lite", "ultra"]),
    major=st.integers(0, 12),
    minor=st.integers(0, 12),
)
@settings(max_examples=200)
def test_parse_model_name_is_idempotent_on_its_own_names(
    raw: str, family: str, tier: str, major: int, minor: int
) -> None:
    name, creator = parse_model_name(raw)
    assert (name is None) == (not raw.strip()) and parse_model_name(f" {raw}\t") == (name, creator)
    assert name is None or parse_model_name(name)[0] == name
    assert creator in (None, "anthropic", "openai", "google")
    prefix = {"anthropic": ("claude-",), "google": ("gemini-",), "openai": ("gpt-", "o", "codex-")}
    assert creator is None or name is not None and name.startswith(prefix[creator])
    # The dated, dotted and dashed spellings of one Claude model name it one way; Gemini drops a plain -preview
    plain = f"claude-{family}-{major}-{minor}"
    for spelling in (f"{plain}-20250929", f"claude-{family}-{major}.{minor}", plain):
        assert parse_model_name(spelling) == (plain, "anthropic")
    assert parse_model_name(f"claude-{family}-{major}") == (f"claude-{family}-{major}", "anthropic")
    assert parse_model_name(f"claude-{major}-{minor}-{family}-20250929") == (
        f"claude-{major}-{minor}-{family}",
        "anthropic",
    )
    assert parse_model_name(f"claude-{major}-{family}-20250929") == (f"claude-{major}-{family}", "anthropic")
    assert parse_model_name(f"claude-{family}") == (f"claude-{family}", None)
    gemini = f"gemini-{major}.{minor}-{tier}"
    assert parse_model_name(f"{gemini}-preview") == parse_model_name(gemini) == (gemini, "google")
    assert parse_model_name(f"{gemini}-preview-customtools") == (f"{gemini}-preview-customtools", "google")
    assert parse_model_name(f"{gemini}-exp") == (f"{gemini}-exp", None)
    assert parse_model_name(f"gpt-{major}.{minor}-mini") == (f"gpt-{major}.{minor}-mini", "openai")
    assert parse_model_name(f"o{major}-mini") == (f"o{major}-mini", "openai")


@pytest.mark.xfail(strict=True, reason="a dated Claude 3 name maps to a name that no longer says its maker")
@given(raw=st.lists(_MODEL_PART_ST, max_size=7).map("".join))
@example(raw="claude-3-5-haiku-20241022")
def test_parse_model_name_keeps_the_maker_of_its_own_names(raw: str) -> None:
    name, creator = parse_model_name(raw)
    assert name is None or parse_model_name(name) == (name, creator)


_TOLD = st.recursive(
    st.none() | st.booleans() | st.integers(0, 12) | st.text(alphabet="ab1 é\n", max_size=3),
    lambda inner: st.lists(inner, max_size=3)
    | st.dictionaries(st.sampled_from(["type", "text", "content", "source", "filtered_reason"]), inner, max_size=3),
    max_leaves=6,
)


def _told(value: Any) -> Iterator[str]:
    if isinstance(value, (dict, list)):
        for inner in value.values() if isinstance(value, dict) else value:
            yield from _told(inner)
    elif value not in (None, True, False) or type(value) is int:
        yield from [text] if (text := str(value).strip()) else []


def _says(*told: Any) -> list[Saying]:
    return [Saying("m1", "2026-04-01T10:00:00Z", True, tuple(dump_json(one) for one in told))]


@given(alone=st.lists(_TOLD, max_size=3), both=st.lists(_TOLD, max_size=3), more=st.lists(_TOLD, max_size=3))
@settings(max_examples=300, deadline=None)
def test_what_one_copy_of_a_message_says_alone_is_every_text_the_other_has_fewer_of(
    alone: list[Any], both: list[Any], more: list[Any]
) -> None:
    """Whatever the blocks are called and however they are nested, and in any order. It is what is lost with a copy."""
    one, other = _says(*alone, *both), _says(*both[::-1], *more)
    assert texts_of(one[0].told) == Counter([*_told(alone), *_told(both)])
    assert said_only_in(one, other) == Counter(_told(alone)) - Counter(_told(more))
    assert not said_only_in(one, one) and said_only_in(one, []) == texts_of(one[0].told)


@dataclass(frozen=True)
class _Copy:
    parts: tuple[int, ...]  # of what was said in the conversation, those that it has
    by_itself: bool  # whether each part is a message there; else some follow others in one message
    said: list[Saying]


@st.composite
def _copies(draw: st.DrawFn) -> tuple[list[str], list[tuple[int, ...]], list[_Copy]]:
    """What was said in a conversation, one part after another, the parts of each turn, and copies of it, as of a log
    that was cut, or that goes on: of each turn one has the beginning, or all, or nothing, and what comes first in it
    may have lost what was before. Parts of an answer that are one message there have the name and the time of the
    first."""
    turns, words = [], []
    for length in draw(st.lists(st.integers(1, 5), min_size=1, max_size=3)):
        turns.append(tuple(range(len(words), len(words) + length)))
        words += draw(st.lists(st.sampled_from(["go on", "ok"]), min_size=length, max_size=length))
    names = [draw(st.sampled_from([None, f"p{i}"])) for i, _ in enumerate(words)]
    copies = []
    for _ in range(draw(st.integers(2, 3))):
        by_itself, said, held = draw(st.booleans()), [], []
        for turn in turns:
            start = 0 if held else draw(st.integers(0, len(turn)))
            has = turn[start : draw(st.integers(start, len(turn)))]
            held += has
            for i in has:
                told = (dump_json({"text": words[i]}),)
                if i > max(has[0], turn[0] + 1) and not by_itself and draw(st.booleans()):  # no prompt goes on
                    said[-1] = said[-1]._replace(told=(*said[-1].told, *told))
                else:
                    said.append(Saying(names[i], f"2026-04-01T10:00:{i:02d}Z", i == turn[0], told))
        copies.append(_Copy(tuple(held), by_itself, said))
    return words, turns, copies


@given(drawn=_copies())
@settings(max_examples=1000, deadline=None)
def test_what_is_said_twice_is_lost_with_the_copy_that_has_it_twice(
    drawn: tuple[list[str], list[tuple[int, ...]], list[_Copy]],
) -> None:
    """The words say little, and the copies may have them as often as each other. What no other copy has is never
    missed; and nothing else is named, where the copies begin each turn alike and one has each part by itself."""
    words, turns, (one, *others) = drawn
    lost = Counter(words[i] for i in one.parts if not any(i in other.parts for other in others))
    found = said_only_in(one.said, *(other.said for other in others))
    assert not lost - found
    if len(others) == 1 and (one.by_itself or others[0].by_itself):
        begun = [{min({*turn} & {*copy.parts}, default=None) for copy in (one, *others)} for turn in turns]
        if all(len(first - {None}) < 2 for first in begun):
            assert found == lost


@given(
    data=st.text(alphabet="AZaz09+/", min_size=500, max_size=520),
    media=st.sampled_from(["image/png", "application/pdf"]),
    beside=st.sampled_from(["", "It says 3 errors"]),
    kind=st.sampled_from(["image", "document", "input_image", "text"]),
)
@settings(max_examples=60, deadline=None)
def test_what_siftd_0_17_wrote_in_place_of_a_picture_says_nothing(
    data: str, media: str, beside: str, kind: str
) -> None:
    """0.17 kept no picture and no binary file of a tool's result, and wrote what it had left out. A log has the thing
    itself, so there siftd.db says less, not more. What it says beside it counts, and so does what only looks alike."""
    source = {"type": "base64", "media_type": media, "data": data}
    size = {"original_size": len(data), "filtered_reason": "binary_content"}
    filtered = {"type": "filtered", "original_type": "base64", "media_type": media, **size}
    if kind == "text":
        log: Any = {"content": data, "note": beside}
        old: Any = {**log, "content": "[base64 content filtered]", **size, "filtered_reason": "base64_content"}
    else:
        picture = {"image_url": f"data:{media};base64,{data}"} if kind == "input_image" else {"source": source}
        log = {"content": [{"type": kind, **picture}, {"type": "text", "text": beside}]}
        old = {"content": [{"type": kind, "source": filtered}, {"type": "text", "text": beside}]}
    assert not said_only_in(_says(old), _says(log))
    assert not texts_of([dump_json(filtered)])
    lacks = {"content": [{"type": kind}, {"type": "text"}]}
    assert said_only_in(_says(old), _says(lacks)) == Counter([beside] if beside else [])
    alike = {**filtered, "filtered_reason": ["spam"]}
    assert texts_of([dump_json(alike)]) == Counter(["filtered", "base64", media, str(len(data)), "spam"])


@given(text=st.text(alphabet=" ab…\n", max_size=14), limit=st.integers(1, 10))
@settings(max_examples=150)
def test_cut_line_fits_and_keeps_a_prefix(text: str, limit: int) -> None:
    cut = cut_line(text, limit)
    assert len(cut) <= limit
    if len(text) <= limit:
        assert cut == text
    else:
        assert cut.endswith("…") and text.startswith(cut[:-1]) and cut[:-1] == cut[:-1].rstrip()
        # Between two words, unless the last of them is more than half of what fits.
        if " " in text[limit // 2 + 1 : limit - 1] and not text[limit - 1].isspace():
            assert text[len(cut) - 1].isspace()
    assert cut_line(text) == cut_line(text, OPENING_CHARS)


@given(
    harness=st.sampled_from([h.name for h in HARNESSES] + ["nonesuch"]),
    raw=st.sampled_from(sorted({n for h in HARNESSES for kv in h.tool_aliases.items() for n in kv}) + ["", "zork"])
    | st.none(),
)
@settings(max_examples=150)
def test_canonical_tool_name_is_the_harness_alias_and_idempotent(harness: str, raw: str | None) -> None:
    aliases = next((h.tool_aliases for h in HARNESSES if h.name == harness), {})
    canon = canonical_tool_name(harness, raw)
    assert canon == (aliases.get(raw, raw) if raw else "unknown")
    assert canonical_tool_name(harness, canon) == canon


_JSON_KEYS = ("text", "thinking", "id", "tool_use_id", "call_id", "content", "output", "result")
_JSON_ST = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False, allow_infinity=False) | st.text(max_size=6),
    lambda kids: st.lists(kids, max_size=3)
    | st.dictionaries(
        st.sampled_from([*_JSON_KEYS, "subject", "command", "cmd", "path"]) | st.text(max_size=3), kids, max_size=4
    ),
    max_leaves=8,
)


def _rendered(val: Any) -> str:
    """How a tool result's value reads: text as is, an object by its text, a list line by line, else as JSON or str."""
    if isinstance(val, str):
        return val
    if isinstance(val, dict):
        return val["text"] if isinstance(val.get("text"), str) else dump_json(val)
    if isinstance(val, list):
        return "\n".join(
            x if isinstance(x, str) else (str(x["text"]) if isinstance(x, dict) and "text" in x else dump_json(x))
            for x in val
        )
    return str(val)


_SCALAR_ST = st.none() | st.booleans() | st.integers() | st.text(max_size=6)
# A content block as a decoder hands it over: any JSON under the keys extractors read; subject and description scalar
_BLOCK_DICT_ST = st.fixed_dictionaries(
    {}, optional={**dict.fromkeys(_JSON_KEYS, _JSON_ST), "subject": _SCALAR_ST, "description": _SCALAR_ST}
)


@given(block=_BLOCK_DICT_ST, raw=_JSON_ST | _JSON_ST.map(json.dumps))  # JSON as decoded, or still as text
@example(block={"text": "said"}, raw="[1]")  # a text block thinks its text
@example(block={"call_id": "c1", "content": [{"text": "line"}, {"x": 1}, "more"]}, raw="")
@settings(max_examples=200)
def test_block_extractors_read_documented_keys_as_decoded_or_stored(block: dict[str, Any], raw: Any) -> None:
    stored = dump_json(block)
    assert json.loads(stored) == block and dump_json(dict(reversed(block.items()))) == stored
    assert stored == json.dumps(block, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    text = next((block[k] for k in ("text",) if isinstance(block.get(k), str)), None)
    thinking = next((block[k] for k in ("thinking", "text") if isinstance(block.get(k), str)), None)
    if thinking is None and ("subject" in block or "description" in block):
        s, d = block.get("subject"), block.get("description")
        thinking = f"{s}: {d}" if s and d else str(d or s or "")
    result_key = next((k for k in ("text", "content", "output", "result") if k in block), None)
    use_id = next(
        (block[k] for k in ("id", "tool_use_id", "call_id") if isinstance(block.get(k), str) and block[k]), None
    )
    for value, seen, otherwise in ((block, block, ""), (stored, json.loads(stored), stored)):
        # (a stored block with nothing to read reads as itself)
        assert extract_text(value) == (otherwise if text is None else text)
        assert extract_thinking(value) == (otherwise if thinking is None else thinking)
        assert extract_tool_result(value) == (otherwise if result_key is None else _rendered(seen[result_key]))
        assert extract_tool_use_id(value) == use_id
    # Anything else: a string that is not a JSON object is its own text, and the rest reads as nothing
    try:
        is_object = isinstance(json.loads(raw), dict) if isinstance(raw, str) else isinstance(raw, dict)
    except ValueError:
        is_object = False
    if not is_object:
        own = raw if isinstance(raw, str) else ""
        assert extract_text(raw) == extract_thinking(raw) == extract_tool_result(raw) == own
        assert extract_tool_use_id(raw) is None
    assert json.loads(dump_json(raw)) == raw


@pytest.mark.xfail(strict=True, reason="a list item's non-string text is rendered by str(): key order and repr leak in")
@given(block=_BLOCK_DICT_ST)
@example(block={"content": [{"text": {"b": None, "a": None}}]})
@settings(max_examples=50)
def test_a_tool_result_reads_the_same_decoded_or_stored(block: dict[str, Any]) -> None:
    assert extract_tool_result(block) == extract_tool_result(dump_json(block))


@given(
    inputs=st.dictionaries(
        st.sampled_from(["file_path", "path", "Path", "filePath", "AbsolutePath", "TargetFile", "other"]),
        st.sampled_from(
            [
                "/abs/a.py",
                "/abs/dir/",
                "/",
                "//",
                "  /abs/c.py ",
                "src/a.py",
                "./a/../b.py",
                "docs/APPENDIX",
                "   ",
                "",
                7,
            ]
        ),
    ),
    workspace=st.sampled_from([None, "", "/ws", "/ws/", "rel"]),
    tool=st.sampled_from(["shell.execute", "skill.invoke", "file.read", "mcp__siftd__search"]),
    raw=_JSON_ST,
)
@settings(max_examples=200)
def test_tool_input_rules_are_total_and_name_absolute_paths(
    inputs: dict[str, Any], workspace: str | None, tool: str, raw: Any
) -> None:
    keys = ("file_path", "path", "Path", "filePath", "AbsolutePath", "TargetFile")
    named = next((v.strip() for k in keys if isinstance(v := inputs.get(k), str) and v.strip()), None)
    if named is None:
        want = None
    elif named.startswith("/"):
        want = PurePosixPath(named)
    else:
        want = PurePosixPath(workspace) / named if workspace and workspace.startswith("/") else None
    read = touched_files("file.read", inputs, workspace_path=workspace)
    got = next(iter(read), None)
    assert set(read.values()) <= {"r"} and len(read) == (got is not None) and (got is None) == (want is None)
    if got is not None:
        assert got.startswith("/") and (got == "/" or not got.endswith("/"))
        assert PurePosixPath(got) == want or (got == "/" and str(want) == "//")
    # Total on whatever a decoder hands over
    for value in (raw, {"command": raw}, {"cmd": raw, "skill": raw, "file_path": raw}, None):
        mapping = value if isinstance(value, dict) else None
        for any_tool in (tool, *FILE_TOOLS, *SHELL_TOOLS):
            assert all(path.startswith("/") for path in touched_files(any_tool, mapping))
        assert shell_tag_for_call(tool, mapping) in AUTO_TAG_VOCABULARY | {None}
        assert is_derivative_tool_call(tool, mapping) in (True, False)


_GIVES_A_PATCH: dict[str, tuple[str, str, Callable[[str], dict[str, Any]]]] = {
    # what gives it, the tool, the folder that its paths start from, and the call
    "its tool": ("file.edit", "/ws", lambda patch: {"raw": patch}),
    "opencode": ("file.edit", "/ws", lambda patch: {"patchText": patch}),
    "no alias": ("apply_patch", "/ws", lambda patch: {"input": patch}),
    "shell": ("shell.execute", "/ws", lambda patch: {"cmd": f"apply_patch <<'EOF'\n{patch}\nEOF\npytest -q"}),
    "elsewhere": ("shell.execute", "/other", lambda patch: {"cmd": f"apply_patch '{patch}'", "workdir": "/other"}),
    "a folder": ("shell", "/a/b c", lambda p: {"command": ["sh", "-c", f'cd /a; cd "b c" && ls; apply_patch "{p}"']}),
    "words": ("shell", "/ws", lambda patch: {"command": ["apply_patch", patch]}),
    "a script": ("shell.execute", "/ws", lambda p: {"raw": f"text(await tools.apply_patch({json.dumps(p)}))"}),
    "unknown folder": ("shell.execute", "", lambda patch: {"cmd": f"cd $TMP && apply_patch <<E\n{patch}\nE"}),
}


@given(
    sections=st.lists(
        st.tuples(
            st.sampled_from(["Add", "Update", "Delete"]),
            st.sampled_from(["", "", "moved to/"]),
            st.lists(st.sampled_from(["+x", "-x", " x", "@@ def f():", "+*** Add File: no", " *** Move to: no", ""])),
        ),
        max_size=5,
    ),
    folders=st.lists(st.sampled_from(["", "/abs/", "src/it's/"]), min_size=5, max_size=5),
    how=st.sampled_from(sorted(_GIVES_A_PATCH)),
)
def test_a_patch_names_the_files_it_changes_however_it_is_given(
    sections: list[tuple[str, str, list[str]]], folders: list[str], how: str
) -> None:
    """Each once: one that is new is written, others are edited, and one that is moved is written where it goes. What
    stands in the files names none, nor does a command that has a patch in it and does not apply it."""
    tool, base, call = _GIVES_A_PATCH[how]
    lines, want = ["*** Begin Patch"], dict[str, str]()
    for n, ((does, moved, body), folder) in enumerate(zip(sections, folders, strict=False)):
        path = f"{folder}{n}.py"
        lines += [f"*** {does} File: {path}", *([f"*** Move to: {moved}{path}"] if moved else []), *body]
        want[path] = "w" if does == "Add" else "e"
        if moved:
            want[f"{moved}{path}"] = "w"
    patch = "\n".join([*lines, "*** End Patch"])
    assert touched_files(tool, call(patch), workspace_path="/ws") == {
        str(PurePosixPath(base or "/") / path): op for path, op in want.items() if base or path.startswith("/")
    }
    for command in (
        f"cat > a.patch <<'EOF'\n{patch}\nEOF",
        f"rg '{patch}' apply_patch.md",
        "apply_patch < a.patch",
    ):
        assert touched_files("shell.execute", {"command": command}, workspace_path="/ws") == {}


@given(
    days=st.integers(0, 2000),
    moment=st.datetimes(
        min_value=datetime(2000, 1, 2),
        max_value=datetime(2099, 12, 30),
        timezones=st.sampled_from([UTC, timezone(timedelta(hours=-6)), _EAST]),
    ),
    later=st.timedeltas(min_value=timedelta(0), max_value=timedelta(days=3)),
    pad=st.sampled_from(["", " ", "\t"]),
)
@settings(max_examples=150)
def test_parse_date_bound_accepts_its_forms_in_time_order(
    days: int, moment: datetime, later: timedelta, pad: str
) -> None:
    today = date.today()
    assert parse_date_bound(None) is None and parse_date_bound("") is None and parse_date_bound(pad + " ") is None
    assert parse_date_bound(f"{pad}Today{pad}") == today.isoformat()
    assert parse_date_bound("YESTERDAY") == (today - timedelta(days=1)).isoformat()
    assert parse_date_bound(f"{pad}{days}d") == (today - timedelta(days=days)).isoformat()
    assert parse_date_bound(f"{days}W") == (today - timedelta(weeks=days)).isoformat()
    assert parse_date_bound(f"{days + 1}d") < parse_date_bound(f"{days}d")  # type: ignore[operator]
    day = moment.date().isoformat()
    assert parse_date_bound(day) == day
    stamp = parse_date_bound(moment.isoformat())
    assert stamp == moment.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
    assert parse_date_bound(moment.isoformat(sep=" ", timespec="minutes")) == stamp[:16] + ":00"  # type: ignore[index]
    assert parse_date_bound((moment + later).isoformat()) >= stamp  # type: ignore[operator]
    for junk in ("not-a-date", "7x", "d7", "2026/01/15", "2026-1-5", "2026-02-30", "99999999999d", "4000000d"):
        with pytest.raises(ValueError):
            parse_date_bound(junk)


_PLAIN_ST = st.lists(st.sampled_from(["fix", "the", "café", "x.y", "(ok)", "…", "Caveats"]), max_size=4).flatmap(
    lambda ws: st.sampled_from([" ", "  ", "\n", "\t "]).map(lambda sep: sep.join(ws))
)
_INJECTED_TAGS = (
    "system-reminder",
    "local-command-stdout",
    "local-command-stderr",
    "local-command-caveat",
    "bash-stdout",
    "bash-stderr",
    "user-prompt-submit-hook",
    "tools-used-before-summary",
    "task-notification",
    "ide_opened_file",
    "ide_selection",
    "command-message",
)
_CAVEAT = (
    "Caveat: The messages below were generated by the user while running local commands. DO NOT respond to these "
    "messages or otherwise consider them in your response unless the user explicitly asks you to. "
)


@given(
    plain=_PLAIN_ST,
    args=_PLAIN_ST,
    tag=st.sampled_from(_INJECTED_TAGS),
    name=st.sampled_from(["review", "/review", "", "  "]),
    junk=_PLAIN_ST,
)
@settings(max_examples=150)
def test_person_opening_strips_harness_wrapping(plain: str, args: str, tag: str, name: str, junk: str) -> None:
    def said(text: str) -> str:
        words = " ".join(text.split())
        return "" if not words.replace("…", "").strip() else words

    assert person_opening(plain) == said(plain)
    out = person_opening(f"<{tag}>{junk}</{tag}>{plain}<IMAGE src='a.png'></image>")
    assert out == said(plain) and out == " ".join(out.split())
    # A closing image tag is the harness's after an opening one, whatever stands between, and where its line has nothing
    # else on it. Among words, with none opened before it, it is what somebody said.
    for text in (f"<image name=[Image #1]>{plain}</image>", f"</image>\n{plain}", f"{plain}\n </IMAGE> </image>\t"):
        assert person_opening(text) == said(plain)
    assert person_opening(f"Why </image> {plain}") == " ".join(["Why", "</image>", *plain.split()])
    assert person_opening(f"{plain}<{tag.upper()} id='1'>{junk}") == said(plain)  # an unclosed block runs to the end
    assert person_opening(_CAVEAT + plain) == said(plain)
    assert person_opening(f"[Workflow harness — v1] {junk} Task text follows: {plain}") == said(plain)
    assert person_opening(f"[Workflow harness - v2] {junk}") == ""
    cmd = name.strip()
    prefix = cmd if cmd.startswith("/") or not cmd else f"/{cmd}"
    wrapped = f"<command-message>m</command-message><command-name>{name}</command-name>"
    assert person_opening(f"{wrapped}<command-args>{args}</command-args>{plain}") == said(f"{prefix} {args} {plain}")
    assert person_opening(f"{wrapped}{plain}") == said(f"{prefix} {plain}")
    assert person_opening(f"<command-args>{args}</command-args>{plain}") == said(f"{args} {plain}")
    assert person_opening(f"<bash-input> {args} </bash-input><bash-stdout>{junk}</bash-stdout>") == said(
        f"!{args.strip()}"
    )


@given(harness=st.sampled_from([None, "", "codex_cli"]), shell=st.integers(0, 2500), unnamed=st.integers(0, 2500))
@example(harness=None, shell=1, unnamed=1)  # one of each: no plural
@settings(max_examples=100)
def test_unrecorded_file_note_counts_each_way(harness: str | None, shell: int, unnamed: int) -> None:
    assume(shell or unnamed)
    head, ways = unrecorded_file_note(harness, shell, unnamed).split(" worked through ")
    assert head == f"which files it touched is not recorded: {harness or 'its harness'}"
    want = [f"{shell:,} shell command" + ("" if shell == 1 else "s")] if shell else []
    if unnamed:
        want.append(
            f"{unnamed:,} file call that names no path" if unnamed == 1 else f"{unnamed:,} file calls that name no path"
        )
    assert ways.split(" and ") == want


_SHELL_COMMANDS = {
    "pytest tests/ -q": "test",
    "npm test": "test",
    "ruff check src": "lint",
    "uv run ty check": "lint",
    "git status -sb": "vcs",
    "rg pattern src/": "search",
    "cat f | grep needle": "search",
    "ls -la": "file",
    "echo hi | wc -l": "file",
    "curl -s https://x": "remote",
    "sqlite3 index.db .tables": "db",
    "docker compose ps": "infra",
    "claude --version": "ai",
    "python3 s.py": "python",
    "uv run python -c 1": "python",
    "npm run build": "node",
    "uv sync": "package",
    "echo hello": "shell",
    "zork --flag": None,
    "": None,
    "   ": None,
}
_SIFTD_READS = [p + t for p in ("mcp__siftd__", "siftd_") for t in ("search", "list_conversations", "show")]


@given(
    cmd=st.sampled_from(sorted(_SHELL_COMMANDS)),
    workdir=st.sampled_from(["repo", "/tmp/a b"]),
    key=st.sampled_from(["command", "cmd"]),
    tool=st.sampled_from(["shell.execute", "skill.invoke", "file.read", *_SIFTD_READS]),
    asks=st.sampled_from(["", "siftd search x", "siftd query -n 5", "siftd ask why", "siftd show"]),
    skill=st.sampled_from(["siftd", "other", None]),
)
@settings(max_examples=150)
def test_shell_commands_tag_by_category_and_siftd_reads_are_derivative(
    cmd: str, workdir: str, key: str, tool: str, asks: str, skill: str | None
) -> None:
    category = _SHELL_COMMANDS[cmd]
    assert categorize_shell_command(cmd) == category
    if not cmd.startswith("uv "):  # see test_a_leading_cd_does_not_change_the_shell_category
        assert categorize_shell_command(f"cd {workdir} && {cmd}") == category
    tag = f"{SHELL_TAG_PREFIX}{category}" if category else None
    assert tag is None or tag in AUTO_TAG_VOCABULARY
    assert shell_tag_for_call(SHELL_TOOL, {key: cmd}) == tag
    assert shell_tag_for_call(tool, {key: cmd}) == (tag if tool == SHELL_TOOL else None)
    assert shell_tag_for_call(SHELL_TOOL, {key: 7}) is None and shell_tag_for_call(SHELL_TOOL, None) is None
    inputs = {key: f"{cmd} && {asks}".strip(), **({"skill": skill} if skill else {})}
    assert is_derivative_tool_call(tool, inputs) == (tool in _SIFTD_READS or (tool == SHELL_TOOL and asks != ""))
    assert is_derivative_tool_call(tool, {}) == is_derivative_tool_call(tool, None) == (tool in _SIFTD_READS)


@pytest.mark.xfail(
    strict=True, reason="the `cd <dir> &&` prefix is dropped for the first word only, not for ^-anchored rules"
)
@given(cmd=st.sampled_from(sorted(_SHELL_COMMANDS)))
@example(cmd="uv sync")
def test_a_leading_cd_does_not_change_the_shell_category(cmd: str) -> None:
    assert categorize_shell_command(f"cd repo && {cmd}") == categorize_shell_command(cmd)


# --- Pure builder-rule properties (stamp, changes, tags, lineage, workspaces) --------------------------------

_HEX_RE = re.compile(r"^[0-9a-f]+$")
_PRICE_ENTRY_ST = st.builds(
    PriceEntry,
    model=st.sampled_from(["claude-sonnet-4-5", "gpt-5", "gemini-2.5-pro", "local-llm"]),
    provider=st.sampled_from(["anthropic", "openai", "google", "github"]),
    input_per_mtok=st.sampled_from([0.5, 1.25, 3.0]),
    output_per_mtok=st.sampled_from([1.5, 10.0, 15.0, None]),
    cache_read_per_mtok=st.sampled_from([0.1, 0.3, None]),
    cache_creation_per_mtok=st.sampled_from([0.75, 3.75, None]),
    source=st.just("test"),
    as_of=st.just("2026-01-01"),
)
_TABLE_SPAN_ST = st.tuples(
    st.sampled_from(["conversations", "events", "event_content", "attributes", "workspaces"]),
    st.integers(0, 50),
    st.one_of(st.none(), st.integers(0, 10)),
    st.one_of(st.none(), st.integers(0, 10)),
    st.sampled_from([0.0, 1.5, 42.0]),
)


@given(entries=st.lists(_PRICE_ENTRY_ST, min_size=1, max_size=5))
def test_pricing_digest_is_order_independent_and_sensitive(entries: list[PriceEntry]) -> None:
    """``pricing_digest`` is 64-hex, order-independent, and sensitive to rate, model, and provider."""
    p_sha = pricing_digest(entries)
    assert len(p_sha) == 64 and _HEX_RE.fullmatch(p_sha)
    assert pricing_digest(list(reversed(entries))) == p_sha
    e0 = entries[0]
    mut_rate = e0._replace(
        input_per_mtok=(e0.input_per_mtok or 0.0) + 1.0,
        output_per_mtok=(e0.output_per_mtok if e0.output_per_mtok is not None else 2.0),
    )
    assert pricing_digest([mut_rate, *entries[1:]]) != p_sha
    assert pricing_digest([e0._replace(model=f"{e0.model}-x"), *entries[1:]]) != p_sha
    assert pricing_digest([e0._replace(provider=f"{e0.provider}-x"), *entries[1:]]) != p_sha


@given(
    status=st.sampled_from(["ok", "non_legacy", "unreadable"]),
    schema_ver=st.integers(1, 5),
    user_ver=st.integers(0, 16),
    has_seq=st.booleans(),
    tables=st.lists(st.sampled_from(["conversations", "events", "tags", "workspaces"]), max_size=4),
    table_hashes=st.lists(
        st.tuples(st.sampled_from(["tags", "owners", "links", "files"]), st.sampled_from(["aa11", "bb22", "cc33"])),
        max_size=4,
    ),
    table_spans=st.lists(_TABLE_SPAN_ST, max_size=4),
)
def test_legacy_watermark_digest_is_order_independent_and_sensitive(
    status: str,
    schema_ver: int,
    user_ver: int,
    has_seq: bool,
    tables: list[str],
    table_hashes: list[tuple[str, str]],
    table_spans: list[tuple[str, int, int | None, int | None, float]],
) -> None:
    """``legacy_watermark_digest`` is 32-hex, order-independent across all lists, and sensitive to every field."""
    kw: dict[str, Any] = {
        "status": status,
        "schema_version": schema_ver,
        "user_version": user_ver,
        "has_sequence": has_seq,
        "tables": tables,
        "table_hashes": table_hashes,
        "table_spans": table_spans,
    }
    wm = legacy_watermark_digest(**kw)
    assert len(wm) == 32 and _HEX_RE.fullmatch(wm)
    assert (
        legacy_watermark_digest(
            **{
                **kw,
                "tables": list(reversed(tables)),
                "table_hashes": list(reversed(table_hashes)),
                "table_spans": list(reversed(table_spans)),
            }
        )
        == wm
    )
    for field, alt in (
        ("status", f"{status}!"),
        ("schema_version", schema_ver + 1),
        ("user_version", user_ver + 1),
        ("has_sequence", not has_seq),
        ("tables", [*tables, "extra"]),
        ("table_hashes", [*table_hashes, ("z", "ff")]),
        ("table_spans", [*table_spans, ("z", 1, 1, 1, 1.0)]),
    ):
        assert legacy_watermark_digest(**{**kw, field: alt}) != wm


@given(
    schema_ver=st.integers(1, 5),
    fold_ver=st.integers(1, 5),
    pricing_sha=st.sampled_from(["aa" * 32, "bb" * 32]),
    ir_ver=st.sampled_from([1, 2, "v1"]),
    harnesses=st.dictionaries(
        st.sampled_from(["claude_code", "codex_cli", "aider", "pi_agent"]),
        st.sampled_from([1, 2, "1.0"]),
        min_size=1,
        max_size=4,
    ),
    accounts_key=st.sampled_from([None, "/accounts"]),
    legacy_digest=st.sampled_from([None, "00" * 16, "11" * 16]),
    vault_key=st.sampled_from([None, "/vault/a", "/vault/b"]),
    vectors_cfg=st.sampled_from([None, ("id-1", "sp-1", "/vec"), ("id-1", "sp-2", "/vec")]),
)
def test_build_stamp_is_order_independent_and_sensitive(
    schema_ver: int,
    fold_ver: int,
    pricing_sha: str,
    ir_ver: int | str,
    harnesses: dict[str, int | str],
    accounts_key: str | None,
    legacy_digest: str | None,
    vault_key: str | None,
    vectors_cfg: tuple[Any, ...] | None,
) -> None:
    """``build_stamp`` is canonical JSON, invariant to harness dict order, and sensitive to every field."""
    rev_h = dict(reversed(list(harnesses.items())))
    assert canonical_json({"b": 1, "a": harnesses}) == canonical_json({"a": rev_h, "b": 1})
    kw: dict[str, Any] = {
        "schema_version": schema_ver,
        "fold_version": fold_ver,
        "pricing_sha": pricing_sha,
        "ir_version": ir_ver,
        "harness_versions": harnesses,
        "accounts_key": accounts_key,
        "legacy_digest": legacy_digest,
        "vault_key": vault_key,
        "vectors_cfg": vectors_cfg,
    }
    stamp = build_stamp(**kw)
    assert build_stamp(**{**kw, "harness_versions": rev_h}) == stamp
    assert json.loads(stamp) == {
        "schema_version": schema_ver,
        "fold_version": fold_ver,
        "pricing_digest": pricing_sha,
        "harness_versions": {"ir": ir_ver, "harnesses": harnesses},
        "accounts_key": accounts_key,
        "legacy_watermark": legacy_digest,
        "vault_key": vault_key,
        "vectors_cfg": list(vectors_cfg) if vectors_cfg is not None else None,
    }
    assert made_otherwise(stamp, stamp) is None
    for field, alt, said in (
        ("schema_version", schema_ver + 1, None),
        ("fold_version", fold_ver + 1, None),
        ("pricing_sha", f"{pricing_sha}0", "prices"),
        ("ir_version", f"{ir_ver}!", None),
        ("harness_versions", {**harnesses, "extra": 9}, None),
        ("accounts_key", "/accounts" if accounts_key is None else None, "moved"),
        ("legacy_digest", "ff" * 16 if legacy_digest != "ff" * 16 else None, "old-database"),
        ("vault_key", "/vault/other" if vault_key != "/vault/other" else None, "moved"),
        ("vectors_cfg", None if vectors_cfg is not None else ["id-x"], "embeddings"),
    ):
        other = build_stamp(**{**kw, field: alt})
        assert other != stamp and made_otherwise(stamp, other) == said
        # What is told from the index itself is said alone, whatever else changed with it.
        assert made_otherwise(stamp, build_stamp(**{**kw, field: alt, "fold_version": fold_ver + 1})) is None


_NUMBER = st.integers(0, 12)
_RELEASES = st.builds(
    lambda numbers, stage, post, dev: ".".join(map(str, numbers)) + stage + post + dev,
    st.lists(_NUMBER, min_size=1, max_size=3),
    st.sampled_from(["", "", "a1", "b1", "b2", "rc1", "rc10"]),
    st.sampled_from(["", "", ".post1"]),
    st.sampled_from(["", "", ".dev0", ".dev3"]),
)


@given(releases=st.lists(_RELEASES, min_size=2, max_size=6))
@example(releases=["0.18.0", "0.18.0.dev0", "0.18", "0.18.1", "0.18.0rc1", "0.18.0rc1.dev0", "0.9"])
def test_releases_are_ordered_as_python_orders_them(releases: list[str]) -> None:
    for one, other in itertools.product(releases, repeat=2):
        assert (release_order(one) < release_order(other)) is (Version(one) < Version(other))
    assert all(release_order(said) < release_order(releases[0]) for said in ("", "main", "0.18.0-dirty"))


@st.composite
def _makers(draw: st.DrawFn) -> dict[str, Any]:
    """A siftd as its indexes note it: the numbers of its form, its prices, how it reads logs, and the releases."""
    ascending = st.sampled_from(["0.18.0.dev0", "0.18.0", "0.18.1", "0.19.0"])
    return {
        "numbers": (draw(st.integers(4, 5)), draw(st.integers(11, 12))),
        "prices": draw(st.sampled_from("ab")),
        "reads": draw(st.sampled_from([1, 2])),
        "made_by": {"siftd": draw(ascending), "harnesslog": draw(ascending)},
    }


@given(one=_makers(), other=_makers(), here=st.sampled_from([None, "/vault/a"]))
def test_of_two_siftds_that_share_an_index_one_leaves_it_to_the_other(
    one: dict[str, Any], other: dict[str, Any], here: str | None
) -> None:
    """Else they would make it anew in turns, for as long as both run. Which one goes by what the difference is; where
    the stores or a person's settings make it, or two releases are the same, neither is newer."""

    def stamp(of: dict[str, Any], vault: str | None) -> str:
        schema, fold = of["numbers"]
        common: dict[str, Any] = dict.fromkeys(("legacy_digest", "accounts_key", "vectors_cfg"))
        made = {"pricing_sha": of["prices"], "ir_version": 1, "harness_versions": {"aider": of["reads"]}}
        return build_stamp(schema_version=schema, fold_version=fold, vault_key=vault, **made, **common)

    def leaves(own: dict[str, Any], made: dict[str, Any]) -> str | None:
        schema, fold = made["numbers"]
        meta = {"schema_version": str(schema), "fold_version": str(fold), "build_stamp": stamp(made, here)}
        assert made_with_newer(meta, stamp=stamp(own, None), releases=own["made_by"]) in (
            (None, "siftd") if made["numbers"] > own["numbers"] else (None,)
        )  # one that does not say who made it goes by its numbers
        meta["made_by"] = json.dumps(made["made_by"])
        return made_with_newer(meta, stamp=stamp(own, None), releases=own["made_by"])

    differ = {
        name: [release_order(maker["made_by"][name]) for maker in (one, other)]
        for name, what in (("siftd", "prices"), ("harnesslog", "reads"))
        if one[what] != other[what]
    }
    if one["numbers"] != other["numbers"]:
        assert (leaves(one, other), leaves(other, one)) == (
            (None, "siftd") if one["numbers"] > other["numbers"] else ("siftd", None)
        )
    else:
        assert leaves(one, other) == next((name for name, (own, made) in differ.items() if made > own), None)
        ordered = any(own != made for own, made in differ.values())
        assert bool(leaves(one, other) or leaves(other, one)) is ordered


@given(
    primary_ik=st.sampled_from(["ik-a", "ik-b"]),
    primary_path=st.sampled_from([None, "/logs/a.jsonl", "/logs/b.jsonl"]),
    primary_term=st.booleans(),
    primary_gen=st.sampled_from([None, 1, 2]),
    facts_ik=st.sampled_from([None, "fk-1", "fk-2"]),
    side_pairs=st.lists(
        st.tuples(st.sampled_from(["side/1", "side/2", "side/3"]), st.sampled_from(["sk-a", "sk-b"])),
        max_size=4,
        unique_by=lambda p: p[0],
    ),
)
def test_source_fingerprint_is_order_independent_and_sensitive(
    primary_ik: str,
    primary_path: str | None,
    primary_term: bool,
    primary_gen: int | None,
    facts_ik: str | None,
    side_pairs: list[tuple[str, str]],
) -> None:
    """``source_fingerprint`` is 32-hex, order-independent across sequence/mapping forms, and field-sensitive."""
    kw: dict[str, Any] = {
        "primary_input_key": primary_ik,
        "primary_path": primary_path,
        "primary_terminated": primary_term,
        "primary_generation": primary_gen,
        "facts_input_key": facts_ik,
        "side_input_keys": side_pairs,
    }
    fp = source_fingerprint(**kw)
    assert len(fp) == 32 and _HEX_RE.fullmatch(fp)
    assert source_fingerprint(**{**kw, "side_input_keys": dict(reversed(side_pairs))}) == fp
    assert source_fingerprint(
        primary_input_key=primary_ik,
        primary_path=primary_path,
        primary_terminated=primary_term,
        primary_generation=primary_gen,
    ) == source_fingerprint(**{**kw, "facts_input_key": None, "side_input_keys": ()})
    for field, alt in (
        ("primary_input_key", f"{primary_ik}!"),
        ("primary_path", "/other.jsonl" if primary_path != "/other.jsonl" else None),
        ("primary_terminated", not primary_term),
        ("primary_generation", 99 if primary_gen != 99 else None),
        ("facts_input_key", "fk-other" if facts_ik != "fk-other" else None),
        ("side_input_keys", [*side_pairs, ("side/extra", "sk-x")]),
    ):
        assert source_fingerprint(**{**kw, field: alt}) != fp


def test_stamp_wire_examples() -> None:
    """Pin stamp wire constants, canonical separators, pricing None-vs-tuple order, and watermark span sort."""
    assert FOLD_VERSION == 14
    assert canonical_json({"b": 1, "a": 2}) == '{"a":2,"b":1}'

    pe_none = PriceEntry("m", "p", 1.0, None, None, None, "test", "2026-01-01")
    pe_priced = PriceEntry("m", "p", 1.0, 2.0, None, None, "test", "2026-01-01")
    assert pricing_digest([pe_priced, pe_none]) == pricing_digest([pe_none, pe_priced])
    assert (
        pricing_digest([pe_priced, pe_none])
        == hashlib.sha256(
            canonical_json([["m", "p", None], ["m", "p", list(pe_priced.effective_rates() or ())]]).encode("utf-8")
        ).hexdigest()
    )

    assert legacy_watermark_digest(status="ok") == legacy_watermark_digest(
        status="ok", schema_version=0, user_version=0, has_sequence=False, tables=(), table_hashes=(), table_spans=()
    )
    span_a, span_b, span_c = ("events", 1, None, 0, 0.0), ("events", 1, 0, None, 0.0), ("events", 1, 0, 0, 0.0)
    spans = [span_a, span_b, span_c, ("events", 1, 1, 0, 0.0), ("events", 1, 0, 1, 0.0)]
    assert legacy_watermark_digest(status="ok", table_spans=spans) == legacy_watermark_digest(
        status="ok", table_spans=list(reversed(spans))
    )
    assert legacy_watermark_digest(status="ok", table_spans=[span_a]) != legacy_watermark_digest(
        status="ok", table_spans=[span_c]
    )
    assert legacy_watermark_digest(status="ok", table_spans=[span_b]) != legacy_watermark_digest(
        status="ok", table_spans=[span_c]
    )
    expected_wm = hashlib.sha256(
        canonical_json(
            {
                "status": "ok",
                "schema_version": 0,
                "user_version": 0,
                "has_sequence": False,
                "tables": [],
                "table_hashes": [],
                "table_spans": [list(span_a), list(span_b), list(span_c)],
            }
        ).encode("utf-8")
    ).hexdigest()[:32]
    assert legacy_watermark_digest(status="ok", table_spans=[span_c, span_b, span_a]) == expected_wm


_RANK_ST = st.builds(
    SessionRank,
    session_id=st.sampled_from(["s_1", "s_2", "s_3"]),
    source_kind=st.sampled_from(["vault", "imported", "legacy"]),
    event_count=st.integers(0, 5),
    activity_at=st.sampled_from(["", "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"]),
    source_device=st.sampled_from(["", "alpha", "beta"]),
    source_ref=st.sampled_from(["", "claude_code/a", "claude_code/b"]),
    received=st.booleans(),
)


@settings(max_examples=300)
@given(
    said=st.dictionaries(
        st.sampled_from("abcdefgh"),
        st.dictionaries(st.sampled_from("1234"), st.integers(1, 12), max_size=3),
        min_size=2,
    ),
    session_of=st.fixed_dictionaries({key: st.sampled_from([key, key, "x", "y"]) for key in "abcdefgh"}),
    kept=st.fixed_dictionaries({sha: st.sampled_from([None, 1, 1, 2, 5]) for sha in "1234"}),
    ours=st.sets(st.sampled_from("abcdefgh")),
    times=st.integers(1, 3),
    besides=st.integers(0, 40),
)
def test_logs_are_left_out_when_all_of_them_together_say_too_much_and_no_others(
    said: dict[str, dict[str, int]],
    session_of: dict[str, str],
    kept: dict[str, int | None],
    ours: set[str],
    times: int,
    besides: int,
) -> None:
    """What the others say comes to no more than is kept of it, so many times over, and what there is besides; one more
    of those left out would be too many. A chunk pays for one session, also where another names it, and all copies of a
    session count as one. Nothing of ours goes for the sake of others."""

    def too_many(said: dict[str, dict[str, int]]) -> set[str]:
        return say_too_much(said, session_of.__getitem__, ours=ours, kept=kept.get, times=times, besides=besides)

    out = too_many(said)
    assert out == too_many(dict(reversed(said.items())))
    sessions = {name: {key for key in said if session_of[key] == name} for name in map(session_of.get, said)}
    assert all(keys <= out or keys.isdisjoint(out) for keys in sessions.values())
    assert out & ours == too_many({key: said[key] for key in said if sessions[session_of[key]] & ours}) & ours

    beyond, named = {}, set[str]()
    for name in sorted(sessions, key=lambda name: min((key not in ours, key) for key in sessions[name])):
        there = {sha: max(said[key].get(sha, 0) for key in sessions[name]) for sha in "1234" if kept[sha]}
        there = {sha: size for sha, size in there.items() if size}
        paid = times * sum(kept[sha] or 0 for sha in there.keys() - named)
        named |= there.keys()
        beyond[name] = max(0, sum(there.values()) - paid)
    left = {name for name, keys in sessions.items() if keys <= out}
    event(f"{len(left)} of {len(sessions)} sessions left out")
    in_all = sum(says for name, says in beyond.items() if name not in left)
    assert in_all <= besides
    for name in left:
        assert beyond[name] + in_all > besides
        among = [
            one for one in beyond.keys() - left if sessions[one].isdisjoint(ours) == sessions[name].isdisjoint(ours)
        ]
        assert all(beyond[one] <= beyond[name] for one in among)


@given(ranks=st.tuples(_RANK_ST, _RANK_ST, _RANK_ST))
def test_session_rank_is_a_strict_preorder_where_vault_beats_legacy(
    ranks: tuple[SessionRank, SessionRank, SessionRank],
) -> None:
    """``candidate_beats`` is a strict preorder that breaks ties strictly. A log outranks rows of ``siftd.db`` that
    were imported, and those the ones still in the file, whatever is in them. A copy that a server for some projects
    gave comes after every other one."""
    r1, r2, r3 = ranks
    assert not candidate_beats(r1, r1)
    if candidate_beats(r1, r2):
        assert not candidate_beats(r2, r1)
    if candidate_beats(r1, r2) and candidate_beats(r2, r3):
        assert candidate_beats(r1, r3)

    for better, worse in (("vault", "imported"), ("imported", "legacy"), ("vault", "legacy")):
        first, second = replace(r1, source_kind=better), replace(r2, source_kind=worse, received=r1.received)
        assert candidate_beats(first, second) and not candidate_beats(second, first)
    ours, theirs = replace(r1, received=False), replace(r2, received=True)
    assert candidate_beats(ours, theirs) and not candidate_beats(theirs, ours)

    assert candidate_beats(
        replace(r1, event_count=r1.event_count + 1, activity_at="", source_device="", source_ref=""), r1
    )
    assert candidate_beats(replace(r1, activity_at=f"{r1.activity_at}z", source_device="", source_ref=""), r1)
    assert candidate_beats(replace(r1, source_device=f"{r1.source_device}z", source_ref=""), r1)
    assert candidate_beats(replace(r1, source_ref=f"{r1.source_ref}z"), r1)

    assert should_replace_existing(r1, None) is True
    assert should_replace_existing(r1, r2, existing_stale=True) is True
    assert should_replace_existing(r1, r2) == candidate_beats(r1, r2)
    assert should_replace_existing(r1, r2, existing_stale=False) == candidate_beats(r1, r2)


@given(
    dev=st.sampled_from(["laptop", "desktop", "bench"]),
    src=st.sampled_from(["claude_code/s1", "codex_cli/s2", "aider/proj%201"]),
    fp=st.sampled_from(["fp1111", "fp2222", "fp3333"]),
    refs=st.lists(
        st.sampled_from(["session:claude_code/s1", "session:claude_code/s2", "session:codex_cli/s2"]), max_size=3
    ),
    erased_flag=st.booleans(),
    derived_tags=st.lists(st.sampled_from(["a", "b", "c"]), max_size=4),
    leg_derived_tags=st.lists(st.sampled_from(["c", "d"]), max_size=3),
    unsaid=st.dictionaries(
        st.sampled_from(["session:claude_code/s1", "session:claude_code/s2", "session:codex_cli/s2"]),
        st.builds(Unsaid, st.sampled_from(["empty", "commands"]), st.booleans(), st.booleans()),
    ),
    accounts=st.sets(st.sampled_from(["ada", "ada:bob", "Ada Lovelace"])),
)
def test_source_key_and_entry_codecs_round_trip(
    dev: str,
    src: str,
    fp: str,
    refs: list[str],
    erased_flag: bool,
    derived_tags: list[str],
    leg_derived_tags: list[str],
    unsaid: dict[str, Unsaid],
    accounts: set[str],
) -> None:
    """``source_key``, source entries, and ``inc_state`` round-trip canonically."""
    skey = source_key(dev, src)
    assert "\0" in skey and split_source_key(skey) == (dev, src)

    enc = encode_source_entry(src, fp, refs, erased=erased_flag)
    if not erased_flag and sorted(set(refs)) == [f"session:{src}"]:
        assert enc == fp
    elif erased_flag:
        assert isinstance(enc, list) and len(enc) == 3 and enc[2] == 1
    else:
        assert isinstance(enc, list) and len(enc) == 2
    assert decode_source_entry(src, enc) == SourceEntry(fp, tuple(sorted(set(refs))), erased_flag)
    assert source_fingerprints_from_state({skey: enc}) == {skey: fp}

    # One that could not be read says nothing of any conversation, or keeps out those that something was erased from,
    # and is as it was noted until it is due again.
    noted_on, later = "2026-12-23", "2026-12-24"
    for again, day in itertools.product(("changed", "daily", "always"), (noted_on, later)):
        said = encode_unread_entry(fp, again, noted_on, refs if erased_flag else (), erased=erased_flag)
        noted = json.loads(json.dumps({skey: said, "other": enc}))
        kept = with_retries_due(noted, day)
        stands = again == "changed" or (again == "daily" and day == noted_on)
        still_out = tuple(sorted(set(refs))) if erased_flag else ()
        assert decode_source_entry(src, kept[skey]) == SourceEntry(fp if stands else "", still_out, erased_flag)
        assert kept["other"] == enc

    leg_tags = [
        [f"session:{src}", "t2", "2026-01-01T00:00:00Z", "leg"],
        ["session:a/0", "t1", "2026-01-01T00:00:00Z", "leg"],
    ]
    raw_state = encode_inc_state(
        sources={skey: enc},
        ws_remotes={"w_1": ["s_1", "git@host:repo"]},
        derived={"s_1": derived_tags, "s_empty": []},
        legacy_derived={"s_2": leg_derived_tags},
        legacy_tags=leg_tags,
        unsaid=unsaid,
    )
    parsed = parse_inc_state(raw_state)
    assert parsed is not None and tuple(sorted(parsed)) == INC_STATE_KEYS
    assert parsed["derived"] == ({"s_1": sorted(set(derived_tags))} if derived_tags else {})
    assert parsed["legacy_derived"] == ({"s_2": sorted(set(leg_derived_tags))} if leg_derived_tags else {})
    assert parsed["ws_remotes"] == {"w_1": ["s_1", "git@host:repo"]}
    assert parsed["legacy_tags"] == sorted(leg_tags)
    assert decode_unsaid(parsed["unsaid"]) == unsaid

    # A record an account, each under a key of its own in ``index_meta``; without the nameless store's there is none.
    empty = json.dumps(no_inc_state())
    meta = {"build_stamp": "", inc_state_key(None): empty, **{inc_state_key(name): raw_state for name in accounts}}
    assert parse_inc_states(meta) == {None: no_inc_state(), **dict.fromkeys(accounts, parsed)}
    assert raw_inc_states(meta) == {key: raw for key, raw in meta.items() if key != "build_stamp"}
    for broken in (*map(inc_state_key, accounts), None):
        held = {k: v for k, v in meta.items() if k != inc_state_key(None)} if broken is None else {**meta, broken: "["}
        assert parse_inc_states(held) is None

    left_out = [u.why for u in unsaid.values() if not u.kept]
    assert count_unsaid(unsaid.values()) == {why: left_out.count(why) for why in sorted(set(left_out))}


@given(
    through_byte=st.integers(0, 100),
    spans=st.lists(st.tuples(st.integers(0, 50), st.integers(0, 60)), max_size=4),
    erased_lines=st.lists(st.integers(1, 10), max_size=3),
    has_convs=st.booleans(),
)
def test_erasure_predicates_match_byte_and_line_coverage(
    through_byte: int,
    spans: list[tuple[int, int]],
    erased_lines: list[int],
    has_convs: bool,
) -> None:
    """Whole-erasure holds iff erased byte spans cover ``through_byte > 0`` or erased lines leave zero conversations."""
    byte_erased = through_byte > 0 and sum(length for _, length in spans) >= through_byte
    assert is_byte_whole_erased(through_byte, spans) == byte_erased
    assert is_whole_erased(through_byte, spans, erased_lines, has_convs) == (
        byte_erased or (bool(erased_lines) and not has_convs)
    )


@given(
    prev_fps=st.dictionaries(
        st.sampled_from(["a\0s1", "a\0s2", "a\0s3", "a\0s4"]), st.sampled_from(["fp1", "fp2"]), max_size=4
    ),
    curr_fps=st.dictionaries(
        st.sampled_from(["a\0s1", "a\0s2", "a\0s3", "a\0s4"]), st.sampled_from(["fp1", "fp2"]), max_size=4
    ),
)
def test_diff_source_fingerprints_partitions_keys(prev_fps: dict[str, str], curr_fps: dict[str, str]) -> None:
    """``diff_source_fingerprints`` returns sorted, disjoint ``(added, modified, removed)`` partitions."""
    prev_entries = {k: SourceEntry(fp, (), False) for k, fp in prev_fps.items()}
    added, modified, removed = diff_source_fingerprints(prev_entries, curr_fps)
    assert added == sorted(added) and modified == sorted(modified) and removed == sorted(removed)
    assert set(added) == curr_fps.keys() - prev_fps.keys()
    assert set(removed) == prev_fps.keys() - curr_fps.keys()
    assert set(modified) == {k for k in prev_fps.keys() & curr_fps.keys() if prev_fps[k] != curr_fps[k]}
    assert not (set(added) & set(modified)) and not (set(added) & set(removed)) and not (set(modified) & set(removed))


@given(
    alias_pairs=st.lists(
        st.tuples(st.sampled_from(["a1", "a2", "a3"]), st.sampled_from(["s_1", "s_2", "s_3"])),
        max_size=5,
    ),
    valid_ids=st.sets(st.sampled_from(["s_1", "s_2"]), max_size=2),
)
def test_filter_aliases_laws(alias_pairs: list[tuple[str, str]], valid_ids: set[str]) -> None:
    """``filter_aliases`` keeps every alias of the sessions there are: sorted, once each, whatever order they come."""
    aliases = filter_aliases(alias_pairs, valid_ids)
    assert aliases == sorted(set(aliases))
    assert filter_aliases(list(reversed(alias_pairs)), valid_ids) == aliases
    assert all(sid in valid_ids and (a, sid) in alias_pairs for a, sid in aliases)
    assert all((a, sid) in aliases for a, sid in alias_pairs if sid in valid_ids)


@given(
    names=st.lists(
        st.builds(
            OldNames,
            st.sampled_from(["session:claude_code/a", "session:aider/b"]),
            st.lists(st.sampled_from(["01A", "01B", "01C"]), max_size=2).map(tuple),
            st.lists(st.sampled_from(["siftd:derivative", "x"]), max_size=2).map(tuple),
            st.lists(st.sampled_from([(0, "hub", "git@host:a"), (1, "bench", "git@host:b")]), max_size=2).map(tuple),
            st.booleans(),
        ),
        max_size=5,
    ),
    received=st.sets(st.sampled_from(["session:claude_code/a", "session:aider/b"])),
    data=st.data(),
)
def test_a_conversation_is_known_by_all_the_names_anybody_gave_it(
    names: list[OldNames], received: set[str], data: st.DataObject
) -> None:
    """``join_old_names`` is a union by conversation: whoever says them, in whatever order and however often. A server
    for some projects says none of a conversation that is here from elsewhere."""
    joined, heard = join_old_names(names, received), [s for s in names if not s.received or s.ref in received]
    assert joined.keys() == {said.ref for said in heard}
    for ref, all_of_it in joined.items():
        of_it = [said for said in heard if said.ref == ref]
        assert all_of_it == OldNames(
            ref,
            *(tuple(sorted({one for s in of_it for one in getattr(s, what)})) for what in ("ids", "tags", "remotes")),
        )
    assert join_old_names([*data.draw(st.permutations(names)), *joined.values()], received) == joined


@given(
    kinds=st.dictionaries(st.sampled_from(OLD_KINDS), st.sampled_from(["there", "erased", "untold"])),
    elsewhere=st.sampled_from([None, "there", "erased"]),
    log=st.sampled_from([None, "whole", "went on"]),
)
def test_old_names_stay_in_the_old_database_once_what_was_imported_is_erased(
    kinds: dict[str, str], elsewhere: str | None, log: str | None
) -> None:
    """All of it, by what its files say. Of one that says nothing nobody takes it to be there, nor to be erased unless
    its conversation was. What another machine imported is that machine's."""
    ref = "session:claude_code/s"
    states = {source_key("hub", imported_source(ref, kind)): is_ for kind, is_ in kinds.items()}
    entries = {
        key: SourceEntry("fp", (ref,) if state == "there" else (), state == "erased") for key, state in states.items()
    }
    if elsewhere:
        entries[source_key("bench", imported_source(ref))] = SourceEntry("fp", (ref,), elsewhere == "erased")
    if log:
        entries[source_key("bench", "claude_code/s")] = SourceEntry("fp", (ref,), False)
    untold = {key for key, is_ in states.items() if is_ == "untold"}
    went_on = {source_key("bench", "claude_code/s")} if log == "went on" else set()
    out = old_names_erased(entries, device="hub", untold=untold, went_on=went_on)
    had = set(kinds.values())
    assert out == ({ref} if "there" not in had and ("erased" in had or ("untold" in had and went_on)) else set())


@given(
    imported=st.sampled_from([None, "there", "erased"]),
    logs=st.dictionaries(st.sampled_from(["laptop", "bench", "hub"]), st.sampled_from(["there", "erased", "went on"])),
)
def test_after_an_erasure_only_a_log_that_was_erased_too_and_went_on_speaks(
    imported: str | None, logs: dict[str, str]
) -> None:
    """Where what was imported of a conversation is erased, any other log may still say that. And a log that is erased
    keeps every other one out."""
    ref = "session:claude_code/s"
    entries = {
        source_key(by, f"claude_code/s-{by}"): SourceEntry("fp", (ref,), is_ == "erased") for by, is_ in logs.items()
    }
    if imported:
        entries[source_key("hub", imported_source(ref))] = SourceEntry("fp", (ref,), imported == "erased")
    went_on = {source_key(by, f"claude_code/s-{by}") for by, is_ in logs.items() if is_ == "went on"}
    encoded = {
        key: encode_source_entry(split_source_key(key)[1], said.fingerprint, said.refs, erased=said.erased)
        for key, said in entries.items()
    }
    found = expand_erasures(encoded, went_on=went_on)
    any_log, any_rows = "erased" in logs.values(), imported == "erased"
    speak = {key for key, said in entries.items() if not said.erased and found.speaks(key, ref)}
    if any_log:
        assert not speak
    elif any_rows:
        assert speak == went_on
    else:
        assert speak == entries.keys()
    assert found.silent_refs == ({ref} if (any_log or any_rows) and not speak else set())
    assert (ref in found.erased_refs) == (any_log or any_rows)


def test_changes_rules_examples() -> None:
    """Pin boundary/wire examples for rank constructors, malformed inc_state, erasure expansion, and peer planning."""
    assert split_source_key("dev\0a\0b") == ("dev", "a\0b")

    # rank_from_catalog and rank_for_folded agreement + fallback on empty fields
    for kw, want in (
        (
            dict(
                session_id="s_1",
                source_kind="vault",
                event_count=3,
                started_at="2026-01-01T00:00:00Z",
                ended_at=None,
                source_device=None,
                source_ref=None,
            ),
            SessionRank("s_1", "vault", 3, "2026-01-01T00:00:00Z", "", ""),
        ),
        (
            dict(
                session_id="s_1",
                source_kind="vault",
                event_count=3,
                started_at="2026-01-01T00:00:00Z",
                ended_at="2026-01-02T00:00:00Z",
                source_device="lap",
                source_ref="claude_code/a",
            ),
            SessionRank("s_1", "vault", 3, "2026-01-02T00:00:00Z", "lap", "claude_code/a"),
        ),
        (
            dict(
                session_id="s_1",
                source_kind="legacy",
                event_count=0,
                started_at=None,
                ended_at="",
                source_device="",
                source_ref="",
            ),
            SessionRank("s_1", "legacy", 0, "", "", ""),
        ),
    ):
        assert rank_from_catalog(**kw) == want  # type: ignore[arg-type]

    def _fold_codex(
        sid: str, *, n: int = 0, end: str | None = None, dev: str | None = None, ref: str | None = None
    ) -> FoldedSession:
        prompts = [Prompt(f"2026-03-01T10:0{i}:01Z") for i in range(n)]
        return fold_conversation(
            Conversation(sid, _CODEX, "2026-03-01T10:00:00Z" if n else "", ended_at=end, prompts=prompts),
            harness="codex_cli",
            harness_source="openai",
            pricing=_PRICING,
            source_kind="vault",
            source_device=dev,
            source_ref=ref,
        )

    f_small = _fold_codex("s1", n=1, dev="dev-a", ref="codex_cli/s1")
    f_big = _fold_codex("s1", n=2, end="2026-03-01T10:05:00Z", dev="dev-b", ref="codex_cli/s1")
    f_bare = _fold_codex("s_bare")
    rf_big, rf_small = rank_for_folded(f_big), rank_for_folded(f_small)
    assert rf_big == rank_from_catalog(
        session_id=f_big.session_id,
        source_kind="vault",
        event_count=len(f_big.events),
        started_at=f_big.catalog["started_at"],
        ended_at=f_big.catalog["ended_at"],
        source_device=f_big.catalog["source_device"],
        source_ref=f_big.catalog["source_ref"],
    )
    assert rf_small == rank_from_catalog(
        session_id=f_small.session_id,
        source_kind="vault",
        event_count=len(f_small.events),
        started_at=f_small.catalog["started_at"],
        ended_at=None,
        source_device="dev-a",
        source_ref="codex_cli/s1",
    )
    f_old = replace(f_bare, catalog={**f_bare.catalog, "source_kind": "legacy", "started_at": "", "ended_at": None})
    assert rank_for_folded(f_old) == SessionRank(f_bare.session_id, "legacy", 0, "", "", "")
    assert candidate_beats(rf_big, rf_small)

    # parse_inc_state malformed rejection
    valid_state = {k: ([] if k == "legacy_tags" else {}) for k in INC_STATE_KEYS}
    assert all(parse_inc_state(bad) is None for bad in (None, "", "{bad", "[]"))
    assert all(
        parse_inc_state(json.dumps({k: v for k, v in valid_state.items() if k != mk})) is None for mk in INC_STATE_KEYS
    )
    for bad_k, bad_val in (
        ("sources", []),
        ("ws_remotes", []),
        ("derived", []),
        ("legacy_derived", []),
        ("legacy_tags", {}),
    ):
        assert parse_inc_state(json.dumps({**valid_state, bad_k: bad_val})) is None

    # Erasure boundaries & ref extraction
    assert is_byte_whole_erased(0, [(0, 10)]) is False and is_byte_whole_erased(1, [(0, 1)]) is True
    assert is_byte_whole_erased(10, [(0, 10)]) is True and is_byte_whole_erased(10, [(10, 9)]) is False
    assert is_whole_erased(10, [], [1], False) is True and is_whole_erased(10, [], [1], True) is False
    assert is_whole_erased(10, [], [], False) is False
    for harness_name, src_name, want_ref in (
        ("claude_code", "claude_code/sess-1", "session:claude_code/sess-1"),
        ("claude_code", "claude_code/s1::agent::a2", "session:claude_code/s1.a2"),
        ("aider", "aider/a%20b", "session:aider/aTb"),
        ("claude_code", "sess-1", "session:claude_code/sess-1"),
        ("claude_code", "claude_code/", None),
    ):
        assert erased_ref_from_source(harness_name, src_name) == want_ref
    assert erased_refs_for("claude_code", "claude_code/sess-1", "key-2") == (
        "session:claude_code/key-2",
        "session:claude_code/sess-1",
    )
    assert erased_refs_for("claude_code", "claude_code/sess-1", "") == ("session:claude_code/sess-1",)
    assert erased_refs_for("claude_code", "claude_code/", "bad id") == ()
    ref = "session:claude_code/sess-1"
    assert erased_refs_for(OLD_ROWS, imported_source(ref)) == (ref,)
    assert [erased_refs_for(kind, imported_source(ref, kind)) for kind in (OLD_NAMES, OLD_MORE)] == [(), ()]

    # Cross-device erasure expansion
    k_er, k_peer, k_other = (
        source_key("dev-a", "claude_code/shared"),
        source_key("dev-b", "claude_code/shared"),
        source_key("dev-b", "claude_code/other"),
    )
    src_entries = {
        k_er: encode_source_entry("claude_code/shared", "fp1", ["session:claude_code/r1"], erased=True),
        k_peer: encode_source_entry(
            "claude_code/shared", "fp2", ["session:claude_code/r1", "session:claude_code/r2"], erased=False
        ),
        k_other: encode_source_entry("claude_code/other", "fp3", ["session:claude_code/other"], erased=False),
    }
    exp_new = expand_erasures(src_entries, newly_erased_sources={"claude_code/shared"})
    assert exp_new.decoded[k_other] == SourceEntry("fp3", ("session:claude_code/other",), False)
    assert exp_new.erased_sources == frozenset({"claude_code/shared"})
    assert exp_new.erased_refs == frozenset({"session:claude_code/r1", "session:claude_code/r2"})
    assert exp_new.newly_erased_peer_refs == frozenset({"session:claude_code/r1", "session:claude_code/r2"})
    exp_old = expand_erasures(src_entries, newly_erased_sources=frozenset())
    assert exp_old.erased_refs == exp_new.erased_refs and exp_old.newly_erased_peer_refs == frozenset()

    # plan_peer_keys + select_vault_winners
    k1, k2 = source_key("dev-a", "codex_cli/s1"), source_key("dev-b", "codex_cli/s1")
    k3, k4 = source_key("dev-c", "codex_cli/erased"), source_key("dev-d", "codex_cli/unrelated")
    dec_new = {
        k1: SourceEntry("fp1", (f_small.canonical_ref,), False),
        k2: SourceEntry("fp2", (f_big.canonical_ref,), False),
        k3: SourceEntry("fp3", (f_small.canonical_ref,), True),
        k4: SourceEntry("fp4", ("session:codex_cli/other",), False),
    }
    ref_set = {f_small.canonical_ref}
    assert plan_peer_keys(
        [k3, k4, k1, "missing\0x", k2],
        dec_new,
        changed_keys={k1},
        erased_sources=frozenset(),
        live_affected_refs=ref_set,
    ) == [k2]
    assert (
        plan_peer_keys(
            [k1, k2], dec_new, changed_keys=frozenset(), erased_sources={"codex_cli/s1"}, live_affected_refs=ref_set
        )
        == []
    )
    assert (
        plan_peer_keys(
            [k1, k2], dec_new, changed_keys=frozenset(), erased_sources=frozenset(), live_affected_refs=frozenset()
        )
        == []
    )

    f_huge_erased = _fold_codex("s1", n=3, end="2026-03-01T10:09:00Z", dev="dev-c", ref="codex_cli/erased")
    winners = select_vault_winners(
        [k3, "missing\0x", k2, k1],
        {k1: [f_small], k2: [f_bare, f_big], k3: [f_huge_erased]},
        erased_sources={"codex_cli/erased"},
        live_affected_refs=ref_set,
    )
    assert list(winners) == [f_big.canonical_ref] and winners[f_big.canonical_ref] == (rf_big, f_big)
    assert winners[f_big.canonical_ref][0].source_kind == "vault"
    assert select_vault_winners([k1], {k1: [f_small]}, erased_sources=frozenset(), live_affected_refs=frozenset()) == {}


_TAG_NAME_ST = st.sampled_from(["bug", "urgent", "review", "siftd:derivative"])
_ANN_EVENT_ST = st.builds(
    AnnotationEvent,
    target=st.sampled_from(["session:claude_code/s1", "session:claude_code/s2"]),
    tag=_TAG_NAME_ST,
    state=st.sampled_from(["present", "absent"]),
    at=st.sampled_from(["2026-04-01T10:00:00Z", "2026-04-02T10:00:00Z", "2026-04-03T10:00:00Z"]),
    by=st.sampled_from(["alice", "bob", "legacy"]),
)
_TAG_ROW_MAP_ST = st.dictionaries(
    st.tuples(st.sampled_from(["s_1", "s_2"]), _TAG_NAME_ST),
    st.builds(
        TagRow,
        source=st.sampled_from(["user", "derived"]),
        applied_at=st.sampled_from(["2026-04-01T10:00:00Z", "2026-04-02T10:00:00Z"]),
        applied_by=st.sampled_from(["alice", "siftd"]),
    ),
    max_size=6,
)


@given(
    events=st.lists(_ANN_EVENT_ST, max_size=8),
    derived_s1=st.lists(_TAG_NAME_ST, max_size=3),
    leg_derived_s1=st.lists(_TAG_NAME_ST, max_size=3),
)
def test_compute_desired_tags_satisfies_lww_and_derived_suppression(
    events: list[AnnotationEvent],
    derived_s1: list[str],
    leg_derived_s1: list[str],
) -> None:
    """``compute_desired_tags`` obeys LWW user precedence, derived suppression, and legacy tag round-trips."""
    sessions = {
        "s_1": SessionTagTarget("session:claude_code/s1", "2026-03-01T00:00:00Z"),
        "s_2": SessionTagTarget("session:claude_code/s2", "2026-03-02T00:00:00Z"),
    }
    derived_map, leg_derived_map = {"s_1": derived_s1}, {"s_1": leg_derived_s1}

    encoded_leg = events_to_legacy_tags([ev for ev in events if ev.state == "present"])
    decoded_leg = legacy_tags_to_events(encoded_leg)
    assert events_to_legacy_tags(decoded_leg) == encoded_leg
    assert all(ev.state == "present" for ev in decoded_leg)

    folded_all, eff = fold_tag_events(events)
    desired = compute_desired_tags(sessions, events=events, derived=derived_map, legacy_derived=leg_derived_map)
    assert (
        compute_desired_tags(
            sessions, derived=derived_map, legacy_derived=leg_derived_map, folded_all=folded_all, effective=eff
        )
        == desired
    )
    assert (
        compute_desired_tags(
            sessions, events=events, derived=derived_map, legacy_derived=leg_derived_map, folded_all=folded_all
        )
        == desired
    )
    assert (
        compute_desired_tags(
            sessions, events=events, derived=derived_map, legacy_derived=leg_derived_map, effective=eff
        )
        == desired
    )
    assert count_user_tags(desired) == sum(1 for row in desired.values() if row.source == "user")
    for sid, target in sessions.items():
        for tag, ev in eff.get(target.canonical_ref, {}).items():
            assert desired[(sid, tag)] == TagRow("user", ev.at, ev.by)
    for tag in set(derived_s1) | set(leg_derived_s1):
        winner = folded_all.get(("session:claude_code/s1", tag))
        if winner is not None and winner.state == "present":
            assert desired[("s_1", tag)] == TagRow("user", winner.at, winner.by)
        elif winner is not None and winner.state == "absent":
            assert ("s_1", tag) not in desired
        else:
            assert desired[("s_1", tag)] == TagRow("derived", "2026-03-01T00:00:00Z", "siftd")


@given(existing=_TAG_ROW_MAP_ST, desired=_TAG_ROW_MAP_ST)
def test_diff_session_tags_reconciles_minimally_and_is_idempotent(
    existing: dict[tuple[str, str], TagRow],
    desired: dict[tuple[str, str], TagRow],
) -> None:
    """``diff_session_tags`` minimally transforms ``existing`` into ``desired`` and is empty at fixed points."""
    diff = diff_session_tags(existing, desired)
    reconciled = dict(existing)
    for k in diff.to_delete:
        assert k in existing and k not in desired
        del reconciled[k]
    for sid, tag, src, at, by in diff.to_upsert:
        row = TagRow("user" if src == "user" else "derived", at, by)
        assert existing.get((sid, tag)) != row
        reconciled[(sid, tag)] = row
    assert reconciled == desired
    assert list(diff.to_delete) == sorted(diff.to_delete)
    assert [(sid, tag) for sid, tag, *_ in diff.to_upsert] == sorted((sid, tag) for sid, tag, *_ in diff.to_upsert)
    empty = diff_session_tags(desired, desired)
    assert empty.to_delete == () and empty.to_upsert == ()


@given(
    present_set=st.sets(_TAG_NAME_ST, max_size=3),
    elsewhere_set=st.sets(_TAG_NAME_ST, max_size=3),
    mut_tags=st.lists(st.sampled_from([" bug ", "urgent", "review", "   ", ""]), min_size=1, max_size=5),
)
def test_plan_entity_tag_mutation_tracks_sequential_state(
    present_set: set[str],
    elsewhere_set: set[str],
    mut_tags: list[str],
) -> None:
    """``plan_entity_tag_mutation`` tracks who has a tag, op by op, across duplicate and blank inputs."""
    cleaned = [t.strip() for t in mut_tags if t.strip()]
    if not cleaned:
        with pytest.raises(ValueError, match=r"^tags must be non-empty$"):
            plan_entity_tag_mutation(
                "apply", canonical_ref="session:claude_code/s1", tags=mut_tags, present_tags=present_set
            )
        return

    ops_apply = plan_entity_tag_mutation(
        "apply",
        canonical_ref="session:claude_code/s1",
        tags=mut_tags,
        present_tags=present_set,
        used_elsewhere=elsewhere_set,
    )
    seen = set(present_set)
    assert len(ops_apply) == len(cleaned)
    for tag, op in zip(cleaned, ops_apply, strict=True):
        assert op.tag == tag and op.event_state == "present" and op.db_op == "upsert" and op.status == "applied"
        assert op.count == (0 if tag in seen else 1)
        seen.add(tag)

    ops_remove = plan_entity_tag_mutation(
        "remove",
        canonical_ref="session:claude_code/s1",
        tags=mut_tags,
        present_tags=present_set,
        used_elsewhere=elsewhere_set,
    )
    rem_present = set(present_set)
    rem_used = set(present_set) | set(elsewhere_set)
    assert len(ops_remove) == len(cleaned)
    for tag, op in zip(cleaned, ops_remove, strict=True):
        assert op.tag == tag
        if tag not in rem_used:
            assert op.event_state is None and op.db_op == "none" and op.status == "not_found" and op.count == 0
        elif tag in rem_present:
            assert op.event_state == "absent" and op.db_op == "delete" and op.status == "removed" and op.count == 1
            rem_present.discard(tag)
            if tag not in elsewhere_set:
                rem_used.discard(tag)
        else:
            assert op.event_state is None and op.db_op == "none" and op.status == "removed" and op.count == 0


def test_tags_validation_and_global_plan_examples() -> None:
    """Pin action normalization, edge validation, and global rename/delete planning constraints."""
    assert resolve_tag_action("ignored", "present") == "apply"
    assert resolve_tag_action("ignored", "absent") == "remove"
    for valid in ("apply", "remove", "rename", "delete"):
        assert resolve_tag_action(valid, None) == valid
    with pytest.raises(ValueError, match="unsupported tag action"):
        resolve_tag_action("bogus", None)
    with pytest.raises(ValueError):
        plan_entity_tag_mutation("apply", canonical_ref="session:claude_code/s1", tags=["bad tag"], present_tags=set())

    assert parse_global_tag_names("delete", tag_name="  bug ") == ("bug", None)
    assert parse_global_tag_names("rename", old_name=" bug ", new_name=" fix ") == ("bug", "fix")
    for kw, expected_msg in (
        ({"action": "delete", "tag_name": "  "}, "delete requires tag name(s)"),
        ({"action": "rename", "old_name": "", "new_name": "fix"}, "rename requires tag name(s)"),
        ({"action": "rename", "old_name": "bug", "new_name": None}, "rename requires tag name(s)"),
        ({"action": "rename", "old_name": "bug", "new_name": "  "}, "rename requires tag name(s)"),
    ):
        with pytest.raises(ValueError, match=re.escape(expected_msg)):
            parse_global_tag_names(**kw)  # type: ignore[arg-type]

    targets = [("s_1", "session:claude_code/s1")]
    with pytest.raises(FileNotFoundError, match=r"^Tag not found: bug$"):
        plan_global_tag_mutation("delete", src="bug", dst=None, targets=(), dst_used=False)
    with pytest.raises(ValueError):
        plan_global_tag_mutation("rename", src="bug", dst="bad tag", targets=targets, dst_used=False)
    same_plan = plan_global_tag_mutation("rename", src="bug", dst="bug", targets=targets, dst_used=True)
    assert (same_plan.src, same_plan.dst, same_plan.apply_writes, same_plan.targets, same_plan.response) == (
        "bug",
        "bug",
        False,
        (),
        {"status": "renamed", "old_name": "bug", "new_name": "bug"},
    )
    with pytest.raises(ValueError, match=r"^Tag already exists: fix$"):
        plan_global_tag_mutation("rename", src="bug", dst="fix", targets=targets, dst_used=True)
    ren_plan = plan_global_tag_mutation("rename", src="bug", dst="fix", targets=targets, dst_used=False)
    assert (ren_plan.src, ren_plan.dst, ren_plan.apply_writes, ren_plan.targets, ren_plan.response) == (
        "bug",
        "fix",
        True,
        tuple(targets),
        {"status": "renamed", "old_name": "bug", "new_name": "fix"},
    )
    del_plan = plan_global_tag_mutation("delete", src="bug", dst=None, targets=targets, dst_used=False)
    assert (del_plan.src, del_plan.dst, del_plan.apply_writes, del_plan.targets, del_plan.response) == (
        "bug",
        None,
        True,
        tuple(targets),
        {"status": "deleted", "tag_name": "bug"},
    )


_IDENT_ST = st.builds(
    SessionIdentity,
    session_id=st.sampled_from(["s_1", "s_2", "s_3", "s_4"]),
    harness=st.sampled_from(["claude_code", "codex_cli"]),
    external_id=st.sampled_from(["claude_code::p1", "p1", "p2", "codex_cli::p1"]),
    sid=st.sampled_from(["p1", "p2", "p3"]),
)
_LINK_ST = st.builds(
    LinkRow,
    rowid=st.integers(1, 20),
    session_id=st.sampled_from(["s_1", "s_2", "s_3", "s_4"]),
    harness=st.sampled_from(["claude_code", "codex_cli"]),
    kind=st.sampled_from(["subagent", "fork", "resume", "branch"]),
    parent_external_id=st.sampled_from(["claude_code::p1", "p1", "p2", "p3", "missing", ""]),
)


@given(
    identities=st.lists(_IDENT_ST, max_size=8),
    links=st.lists(_LINK_ST, max_size=8, unique_by=lambda lr: lr.rowid),
)
def test_lineage_lookup_and_resolution_are_order_independent_and_reject_self_links(
    identities: list[SessionIdentity],
    links: list[LinkRow],
) -> None:
    """Lineage maps, lookup, resolution, and unresolved-child matching are order-independent and guard self-links."""
    by_ext, by_sid = build_identity_maps(identities)
    assert build_identity_maps(list(reversed(identities))) == (by_ext, by_sid)
    for ident in identities:
        assert by_ext[(ident.harness, ident.external_id)] >= ident.session_id
        assert by_sid[(ident.harness, ident.sid)] >= ident.session_id

    lookup = build_identity_lookup(identities)
    lookup_rev = build_identity_lookup(list(reversed(identities)))
    for lr in links:
        got = lookup(lr.harness, lr.parent_external_id)
        expected_pid = by_ext.get((lr.harness, lr.parent_external_id))
        if expected_pid is None:
            for cand_sid in candidate_parent_sids(lr.harness, lr.parent_external_id):
                if (cand := by_sid.get((lr.harness, cand_sid))) is not None:
                    expected_pid = cand
                    break
        assert got == expected_pid == lookup_rev(lr.harness, lr.parent_external_id)
        assert resolve_parent_id(lr.session_id, lr.harness, lr.parent_external_id, lookup) == (
            None if got == lr.session_id else got
        )

    res_full = resolve_session_links(links, lookup)
    assert resolve_session_links(list(reversed(links)), lookup, include_null_link_updates=True) == res_full
    res_nonnull = resolve_session_links(links, lookup, include_null_link_updates=False)
    assert res_nonnull.session_updates == res_full.session_updates
    assert res_nonnull.link_updates == tuple(u for u in res_full.link_updates if u[0] is not None)

    ordered_links = sorted(links, key=lambda lr: (lr.session_id, lr.rowid))
    expected_links = tuple(
        (resolve_parent_id(lr.session_id, lr.harness, lr.parent_external_id, lookup), lr.rowid) for lr in ordered_links
    )
    assert res_full.link_updates == expected_links
    by_sid_links: dict[str, list[tuple[str | None, str]]] = {}
    for lr, (pid, _rid) in zip(ordered_links, expected_links, strict=True):
        assert pid != lr.session_id
        by_sid_links.setdefault(lr.session_id, []).append((pid, lr.kind))
    assert len(res_full.session_updates) == len(by_sid_links)
    for su in res_full.session_updates:
        assert (su.parent_id, su.parent_kind) == select_primary_parent(by_sid_links[su.session_id])

    unresolved = [(f"child_{lr.rowid}", lr.parent_external_id, lr.harness) for lr in links]
    matched = match_unresolved_children(unresolved, identities)
    for child_sid, pext, harness in unresolved:
        assert (child_sid in matched) == (lookup(harness, pext) is not None)


def test_lineage_candidate_and_primary_parent_examples() -> None:
    """Pin ``candidate_parent_sids`` normalization and ``select_primary_parent`` subagent priority."""
    assert candidate_parent_sids("claude_code", "claude_code::abc") == ("claude_code::abc", "abc")
    assert candidate_parent_sids("claude_code", "abc") == ("abc",)
    assert candidate_parent_sids("claude_code", "") == ("",)
    with pytest.raises(ValueError, match=r"^resolved links must be non-empty$"):
        select_primary_parent(())
    assert select_primary_parent([("s_1", "fork"), (None, "subagent")]) == (None, "subagent")
    assert select_primary_parent([("s_1", "fork"), ("s_2", "resume")]) == ("s_1", "fork")


_TS_ST = st.sampled_from(
    ["2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", "2026-01-05T00:00:00Z", "2026-02-01T00:00:00Z"]
)
_WS_FACT_ST = st.builds(
    SessionWorkspaceFact,
    session_id=st.sampled_from(["s_1", "s_2", "s_3", "s_4", "s_5"]),
    git_remote=st.sampled_from([None, "", "git@host:org/a", "git@host:org/b"]),
    started_at=_TS_ST,
    ended_at=st.one_of(st.none(), st.just(""), _TS_ST),
)


# A folder, its remote, whether its log names a branch, and what its project is called where all these are known. None
# is a log that says nothing of a branch, False one that says there is no repository.
_FOLDERS = (
    ("/home/ada/code/siftd", "git@host:me/siftd.git", None, "siftd"),
    ("/home/ada/code/siftd-rust", "https://host/me/siftd-rust", None, "siftd-rust"),
    ("/Users/ada/Code/siftd", "ssh://git.example/org/siftd/", None, "siftd"),  # a mirror, on another machine
    ("/home/ada/code/siftd/.claude/worktrees/agent-1", None, None, "siftd"),
    ("/home/ada/code/siftd/.claude/worktrees/agent-1/docs", None, None, "siftd"),
    ("/home/ada/code/.worktrees/siftd/ui-flow", None, True, "siftd"),
    ("/home/ada/code/.worktrees/siftd/ui-flow/.claude/worktrees/wf_1", None, True, "siftd"),
    ("/home/ada/.subtask/workspaces/-home-ada-code-siftd--7", None, True, "siftd"),
    # A folder in a repository is the repository; one with a remote of another name keeps its own.
    ("/home/ada/code/loops/meta/notes", "git@host:org/loops.git", None, "loops"),
    ("/home/ada/code/loops/apps", None, None, "loops"),
    ("/home/ada/code/pile", "host/org/bpile", None, "pile"),
    ("/home/ada/code/pile/src/lib", None, None, "pile"),
    ("/home/ada/code/pile/.claude/worktrees/x", "host/org/bpile", None, "pile"),
    ("/home/ada/.subtask/workspaces/-home-ada-code-pile--2/src", "host/org/bpile", None, "pile"),
    # Worktrees a repository keeps in itself, and the same place beside projects.
    ("/home/ada/code/lab", "host/org/lab", None, "lab"),
    ("/home/ada/code/lab/.worktrees/spike", None, None, "lab"),
    ("/home/ada/code/lab/.worktrees/fix/lock", None, None, "lab"),
    ("/srv/.worktrees/portal/feature/lamp", None, True, "portal"),
    ("/srv/own/.worktrees/feature/lamp", "host/org/own", None, "own"),
    ("/home/ada/.gemini/antigravity-cli/worktrees/7f/spike", "host/org/lab", None, "lab"),
    # Where the dashes were slashes: the archive knows the folder, or the remote says, or nobody does.
    ("/home/ada/code/mcp/comms", None, True, "comms"),
    ("/home/ada/code/mcp/comms/docs", None, None, "comms"),
    ("/home/ada/.subtask/workspaces/-home-ada-code-mcp-comms--4", None, True, "comms"),
    ("/home/ada/.subtask/workspaces/-home-ada-dots--1", "https://host/org/dotfiles/", None, "dotfiles"),
    # A home folder may be a repository, and what is in it is not of that one.
    ("/home/ada", "host/ada/dots", True, "ada"),
)
# And those of which that is a guess: nothing says that they are in a repository, nor that they are not.
_FOLDERS_BY_NAME = (
    ("/home/ada/notes", None, None, "notes"),
    ("/home/ada/notes/trip", None, None, "trip"),
    ("/Users/ada/Code/pile", None, None, "pile"),  # as the one on another machine, whatever that is in
    ("/home/ada/code/sketch", None, None, "sketch"),
    # The place of a worktree says of which project it is one, and not that it is one.
    ("/home/ada/code/.worktrees/siftd/old", None, None, "siftd"),
    ("/home/ada/code/.worktrees/siftd/old/.claude/worktrees/wf_2", None, None, "siftd"),
    ("/home/ada/.subtask/workspaces/-home-ada-code-siftd--8", None, None, "siftd"),
    ("/srv/gone/.claude/worktrees/x", None, None, "gone"),
    # Whose worktree it is, nobody could say; nor what a place is that repositories are kept in, or things pass through.
    ("/home/ada/.subtask/workspaces/-home-ada-code-tbd-v2--4", None, True, None),
    ("/home/ada/.gemini/antigravity-cli/worktrees/7f/lamp", None, True, None),
    ("/home/ada/code/.worktrees/spike", None, True, None),
    ("/home/ada/code/.worktrees", None, None, None),
    ("/home/ada/code", None, None, None),
    ("/home/eve", None, None, None),
    ("/", None, None, None),
    ("/tmp/claude-1/scratchpad", None, None, None),
    ("/home/ada/tmp", None, None, None),
    ("/private/var/folders/ab/T/x", None, None, None),
    # And one that a log says of that it is in none, also by the word of another log.
    ("/home/ada/stories", None, False, None),
    ("/home/ada/letters", None, None, None),
)


def _ran(folder: str | None, remote: str | None = None, branch: bool | None = None, **more: Any) -> Facts:
    name = more.pop("name", folder)
    ref = session_ref("claude_code", str(name).replace("/", "."))
    given_ = {"device": "laptop", "folder": folder, "remote": remote, "in_repository": branch, **more}
    return Facts(ref=ref, harness="claude_code", external_id=ref, sid=str(name).replace("/", "."), **given_)


def _placed(ran: Iterable[Facts], said: Iterable[AnnotationEvent] = (), **files: Any) -> dict[str, Placed]:
    """Where each of ``ran`` is, by its reference, given the files that each touched."""
    by_ref = {one.ref: one for one in ran}
    return place_all(by_ref, Said.of(said), lambda refs: {ref: files[ref] for ref in files})


@given(
    order=st.permutations([*_FOLDERS, *_FOLDERS_BY_NAME]),
    others=st.sets(st.sampled_from(["/w/x", "/w/y/siftd", "/tmp"])),
)
@settings(max_examples=60, deadline=None)
def test_a_project_is_called_by_its_own_name(
    order: list[tuple[str, str | None, bool | None, str | None]], others: set[str]
) -> None:
    """Whatever order the logs come in and whatever else the archive holds; and the name can be searched for: it is
    in the path, or in the remote."""
    ran = [_ran(folder, remote, branch) for folder, remote, branch, _ in order]
    placed = _placed([*ran, *map(_ran, others), _ran("/home/ada/letters", branch=False, name="none-there")])
    assert {one.folder: placed[one.ref].project for one in ran} == {folder: name for folder, _, _, name in order}
    known = {placed[_ran(folder).ref].by for folder, _, _, _ in _FOLDERS}
    guessed = {placed[_ran(folder).ref].by for folder, _, _, _ in _FOLDERS_BY_NAME}
    assert (known, guessed) == ({"repository"}, {"folder", None})
    assert all(name is None or name in folder or name in (remote or "") for folder, remote, _, name in order)


def test_a_dashed_name_that_spells_two_folders_is_neither() -> None:
    place, one, other = (
        _ran("/h/.subtask/workspaces/-c-a-b--1"),
        _ran("/c/a/b", branch=True),
        _ran("/c/a-b", None, True),
    )
    assert _placed([place, one, other])[place.ref] == Placed()
    assert _placed([place, other])[place.ref].project == "a-b"


def test_where_a_conversation_ran_is_told_by_its_log_and_by_git() -> None:
    """The branch that a log names, and where git said the repository is, or that there is none. A home folder that is
    a repository has only itself in it, and worktrees of it elsewhere."""
    remote, silent = "host/me/dots", {"repository": None, "in_repository": None, "outside": False}
    there = {"in_repository": True, "outside": False}
    for folder, branch, repository, told in (
        ("/w/x", None, None, silent),
        ("/w/x", "main", None, silent | {"in_repository": True}),
        ("/w/x", "HEAD", None, silent | {"in_repository": False}),
        ("/w/x", None, "", silent | {"in_repository": False}),
        ("/w/x", "", None, silent),
        ("/w/x", "main", "", silent | {"in_repository": True}),
        ("/w/x", "HEAD", "/w", {"repository": "/w"} | there),
        ("/home/ada", None, "/home/ada", {"repository": "/home/ada"} | there),
        ("/tmp/fix", None, "/home/ada", {"repository": "/home/ada"} | there),
        ("/home/ada/notes", None, "/home/ada", silent),
        ("/home/ada/notes", "main", "/home/ada", silent | {"in_repository": True}),
        (None, None, None, silent),
    ):
        its_own = remote if folder != "/home/ada/notes" else None
        assert where_it_ran(folder, remote=remote, branch=branch, repository=repository) == {
            **{"folder": folder, "remote": its_own},
            **told,
        }
    assert where_it_ran("/w/x", remote=None, branch=None, repository="")["outside"]
    for odd in ("/w/x/../y", "//w/x", "w/x", "C:\\w\\x", "~/x"):  # Nobody but git knows where that is.
        told = where_it_ran(odd, remote=remote, branch="main", repository="/w/y")
        assert told == {"folder": None, "remote": remote, "repository": "/w/y"} | there
        nobody = where_it_ran(odd, remote=remote, branch=None, repository="/home/ada")
        assert (nobody["folder"], nobody["repository"], nobody["remote"]) == (None, None, None)


def test_a_folder_goes_by_what_siftd_db_says_of_it_as_a_guess() -> None:
    """It may have been another machine's. So may be a folder of the same name, which is in the project of that one."""
    rule = AnnotationEvent.placing(folder_ref("/w/api"), "work", at="2026-12-09T12:00:00Z", by="ada")
    old, silent = _ran("/c/prism", branch=True, old=True, name="old"), _ran("/c/prism/libs/cells")
    assert _placed([silent])[silent.ref] == Placed("cells", "folder", folder_ref("/c/prism/libs/cells"))
    assert _placed([old, silent])[silent.ref] == Placed("prism", "folder", folder_ref("/c/prism"))
    assert _placed([old])[old.ref] == Placed("prism", "repository", folder_ref("/c/prism"))
    assert (
        _placed([_ran("/home/eve", branch=True, old=True, name="old"), _ran("/home/eve")])[_ran("/home/eve").ref]
        == Placed()
    )
    # Its remote is its own, wherever that folder is; and what is said of the folder goes before that.
    moved, gone = _ran("/w/x", "host/org/api", old=True, name="old"), _ran(None, "host/org/api", name="gone")
    by_address = AnnotationEvent.placing(repository_ref("host/org"), "org", at="2026-12-09T12:00:00Z", by="ada")
    by_folder = AnnotationEvent.placing(folder_ref("/w"), "work", at="2026-12-09T12:00:00Z", by="ada")
    for lines, of_moved, of_gone in (
        ([], *[Placed("api", "repository", repository_ref("host/org/api"))] * 2),
        ([by_address], *[Placed("org", "place", repository_ref("host/org"))] * 2),
        (
            [by_address, by_folder],
            *(Placed("work", "place", folder_ref("/w")), Placed("org", "place", by_address.target)),
        ),
    ):
        assert list(_placed([moved, gone], lines).values()) == [of_moved, of_gone]
    # What a log says itself goes before what another says of the folder: a repository may move to another address.
    ada, eve = (_ran("/w/x", f"host/{who}/x", repository=at, name=who) for who, at in (("ada", "/w/x"), ("eve", "/w")))
    its_own = AnnotationEvent.placing(repository_ref("host/ada"), "ada's", at="2026-12-09T12:00:00Z", by="ada")
    assert list(_placed([ada, eve], [its_own]).values()) == [
        Placed("ada's", "place", its_own.target),
        Placed("w", "repository", folder_ref("/w")),
    ]
    there, here = _ran("/w/api", branch=True, device="bench"), _ran("/mnt/api")
    assert _placed([there, here], [rule])[here.ref] == Placed("work", "folder", folder_ref("/mnt/api"))
    other = _ran("/v/api", branch=True, device="bench")  # Of two projects it cannot be said which.
    assert _placed([there, other, here], [rule])[here.ref] == Placed("api", "folder", folder_ref("/mnt/api"))


def test_what_git_says_of_a_folder_holds_for_whatever_ran_there() -> None:
    """Where it says that there is no repository, neither one above the folder nor what the folder looks like makes one
    known."""
    none = {"outside": True, "in_repository": False}
    api, lost = _ran("/c/api", "host/org/api"), _ran("/c/api/lost", name="lost")
    said, tree = _ran("/c/api/lost", name="said", **none), _ran("/c/.worktrees/web/a", name="tree", **none)
    in_api = folder_ref("/c/api")
    assert _placed([api, lost])[lost.ref] == Placed("api", "repository", in_api)
    placed = _placed([api, lost, said, tree])
    assert placed[lost.ref] == Placed("api", "folder", in_api) and placed[said.ref] == Placed()
    assert placed[tree.ref] == Placed("web", "folder", folder_ref("/c/.worktrees/web"))


def test_what_is_said_of_a_sender_is_in_doubt_where_a_log_from_elsewhere_stands_between() -> None:
    """One of another machine may say that anybody sent it, and of one that a server for some projects gave nobody
    knows whether it still says who did."""
    home = AnnotationEvent.placing(session_ref("claude_code", "c9"), "home", at="2026-12-09T12:00:00Z", by="ada")
    by_nine, own = Placed("home", "said", home.target), Placed("api", "repository", folder_ref("/c/api"))
    for above, lines, one, expected in (
        ("c9", [home], {}, by_nine),
        ("c9", [home], {"device": "bench"}, replace(by_nine, by="elsewhere")),
        ("c9", [home], {"elsewhere": True}, replace(by_nine, by="elsewhere")),
        ("c9", [], {}, own),
        ("c9", [], {"device": "bench"}, own),
        ("c9", [], {"elsewhere": True}, replace(own, by="elsewhere")),
        ("c0", [], {}, own),  # these two sent each other
        ("c0", [], {"elsewhere": True}, replace(own, by="elsewhere")),
    ):
        ran = [_ran("/c/api", branch=True, name=name, sent_by=by) for name, by in (("c3", "c0"), ("c0", "c1"))]
        placed = _placed([*ran, _ran(None, name="c1", sent_by=above, **one)], lines)
        assert [placed[each.ref] for each in ran] == [expected] * 2, (above, bool(lines), one)


# Two repositories, one with a remote; a worktree elsewhere, of which git said whose it is; and folders in neither: one
# that both are in, one for what passes, and two that a project may be called after, if no log says that it is in none.
_REPOSITORIES = {
    "/c/api": ("api", "/c/api", "host/org/api"),
    "/c/api/docs": ("api", "/c/api", "host/org/api"),
    "/tmp/w1": ("api", "/c/api", "host/org/api"),
    "/c/web": ("web", "/c/web", None),
    "/c/web/a": ("web", "/c/web", None),
}
_WORKTREE = "/c/.worktrees/web/a"  # called what a worktree of it would be, and nobody says that it is one
_ODD = (f"{_WORKTREE}/z.py", "/c/web/../api/x.py")  # and what is spelled so that nobody could say where it is
_RAN_ST = st.fixed_dictionaries(
    {
        "folder": st.sampled_from([None, "/c", "/tmp", "/c/notes", "/home/ada/lab", _WORKTREE, *_REPOSITORIES]),
        "in_repository": st.sampled_from([None, None, False]),
        "sent_by": st.none() | st.integers(0, 5),
        "files": st.lists(
            st.tuples(
                st.sampled_from(["/c/api/x.py", "/c/web/a/y.py", "/c/z.md", "/tmp/w1/x.py", *_ODD]), st.booleans()
            ),
            max_size=4,
        ),
    }
)
_LINES_ST = st.lists(
    st.builds(
        AnnotationEvent.placing,
        st.integers(0, 6).map(lambda i: session_ref("claude_code", f"c{i}"))
        | st.sampled_from(["/", "/c", "/c/api", "/c/api/docs", "/c/web/a", "/tmp"]).map(folder_ref)
        | st.sampled_from(["host", "host/org", "host/org/api", "host/org/ap"]).map(repository_ref),
        st.sampled_from(["work", "home", "api", None]),
        at=st.integers(10, 20).map(lambda s: f"2026-12-09T12:00:{s}Z"),
        by=st.just("ada"),
    )
    | st.builds(
        AnnotationEvent.placing,
        st.integers(0, 6).map(lambda i: session_ref("claude_code", f"c{i}")),
        st.sampled_from(["work", "home", "api", None]),
        at=st.integers(10, 20).map(lambda s: f"2026-12-09T12:00:{s}Z"),
        by=st.just("mcp"),
        by_agent=st.just(True),
    ),
    max_size=6,
)


def _covering(place: str | None, rules: Collection[str]) -> str | None:
    """The longest of ``rules`` that ``place`` is, or is in."""
    over = [rule for rule in rules if place and (place == rule or place.startswith(f"{rule.rstrip('/')}/"))]
    return max(over, key=len) if over else None


# Every way in which one log says which repository its folder is in, by git or by a remote alone: what that is called,
# the folder it is at, and its address.
_BRANCH = {"branch": True}
_WAYS = (
    ("/c/api/docs", {"remote": "git@host:org/api.git", "repository": "/c/api"}, "api", "/c/api", "host/org/api"),
    ("/c/siftd/main", {"remote": "host/org/siftd", "repository": "/c/siftd/main"}, "siftd", "/c/siftd/main", None),
    ("/srv/tool.git", {"repository": "/srv/tool.git"}, "tool", "/srv/tool.git", None),
    ("/c/own/src", {"repository": "/c/own"}, "own", "/c/own", None),
    ("/c/lib/src", {"remote": "https://host/org/lib/"}, "lib", "/c/lib", None),
    ("/c/fork", {"remote": "host/org/upstream"}, "fork", "/c/fork", None),
    ("/c/fork/.claude/worktrees/w", {"remote": "host/org/upstream"}, "fork", "/c/fork", None),
    ("/c/lone/.claude/worktrees/w", _BRANCH, "lone", "/c/lone", None),
    ("/c/fork/.worktrees/w", {"remote": "host/org/upstream"}, "fork", "/c/fork", None),
    ("/c/.worktrees/zed/w", {"remote": "host/org/upstream"}, "zed", "/c/.worktrees/zed", None),
    ("/h/.subtask/workspaces/-c-fork--1", {"remote": "host/org/upstream"}, "fork", "/c/fork", None),
    ("/h/.subtask/workspaces/-c-x-y-z--1", _BRANCH, "z", "/c/x-y/z", None),  # it spells two that are called alike
    ("/h/.subtask/workspaces/-c-plain--1", _BRANCH, "plain", "/c/plain", None),
    ("/h/.gemini/antigravity-cli/worktrees/u/w", {"remote": "host/org/lent"}, "lent", None, None),
)
_FOLDER_RULES = ["/c", "/c/api", "/c/api/docs", "/c/fork", "/c/.worktrees", "/c/lone/.claude", "/h", "/srv/tool.git"]
_ADDRESS_RULES = ["host", "host/org", "host/org/api", "host/org/up", "host/org/upstream", "host/org/lib"]


@given(
    folders=st.dictionaries(st.sampled_from(_FOLDER_RULES), st.sampled_from(["work", "home"]), max_size=3),
    addresses=st.dictionaries(st.sampled_from(_ADDRESS_RULES), st.sampled_from(["work", "home"]), max_size=3),
    order=st.permutations(["asked", "silent", "root", "bare", "/c/fork", "/c/plain", "/c/x-y/z", "/c/x/y/z"]),
)
@settings(max_examples=100, deadline=None)
def test_what_is_said_of_a_place_holds_for_all_that_ran_there(
    folders: dict[str, str], addresses: dict[str, str], order: list[str]
) -> None:
    """However a log says where its repository is, and as much for one that ran there and says nothing of it, or ran
    where the repository is. What decided it is named, and is one of the places that a server for that project is told
    of."""
    at_a = {"at": "2026-12-09T12:00:00Z", "by": "ada"}
    lines = [AnnotationEvent.placing(folder_ref(rule), project, **at_a) for rule, project in folders.items()]
    lines += [AnnotationEvent.placing(repository_ref(rule), project, **at_a) for rule, project in addresses.items()]
    for way in _WAYS:
        _goes_by_the_nearest_rule(way, folders, addresses, lines, order)


def _goes_by_the_nearest_rule(
    way: tuple[Any, ...],
    folders: dict[str, str],
    addresses: dict[str, str],
    lines: list[AnnotationEvent],
    order: list[str],
) -> None:
    folder, said, name, at, address = way
    at = at or folder
    address = address or (said["remote"].removeprefix("https://").rstrip("/") if "remote" in said else None)
    ran = {"asked": _ran(folder, name="asked", **said), "silent": _ran(folder, name="silent")}
    ran |= {path: _ran(path, branch=True) for path in ("/c/fork", "/c/x-y/z", "/c/x/y/z")}
    ran["/c/plain"] = _ran("/c/plain")
    if "repository" in said:
        ran |= {"root": _ran(at, name="root"), "bare": _ran(folder, name="bare", repository=at)}
    placed = _placed([ran[key] for key in order if key in ran], lines)
    for key in ran.keys() & {"asked", "silent", "root", "bare"}:
        rule = _covering(folder if key != "root" else at, folders) or _covering(at, folders)
        if rule is not None:
            expected = Placed(folders[rule], "place", folder_ref(rule))
        elif (rule := _covering(address, addresses)) is not None:
            expected = Placed(addresses[rule], "place", repository_ref(rule))
        else:
            expected = Placed(name, "repository", folder_ref(at))
        assert placed[ran[key].ref] == expected, key
        if expected.by == "place":
            assert expected.at in places_over(folder, at, address)


@given(
    lines=st.lists(
        _LINES_ST.filter(bool).map(lambda lines: lines[0])
        | st.builds(
            AnnotationEvent,
            st.sampled_from([session_ref("claude_code", "c0"), project_ref("work"), project_ref("one team")]),
            st.sampled_from(["ours", "spring"]),
            st.sampled_from(["present", "absent"]),
            at=st.integers(10, 20).map(lambda s: f"2026-12-09T12:00:{s}Z"),
            by=st.just("ada"),
        ),
        max_size=8,
    )
)
def test_the_last_word_on_each_thing_is_what_is_said(lines: list[AnnotationEvent]) -> None:
    """Of projects: which each conversation, folder and address is in, and what each project is tagged. Of two at one
    instant, the one that names something holds. What a conversation is tagged is not said of a project. What an agent
    says counts where no person has said anything, or has taken back before that what was said."""
    last: dict[tuple[str, str | None], AnnotationEvent] = {}
    of_agents: dict[str, AnnotationEvent] = {}
    for line in sorted(lines, key=lambda ev: (ev.at, ev.state == "present", ev.project or "")):
        if line.by_agent:
            of_agents[line.target] = line
        else:
            last[line.target, line.tag] = line
    there = [last[key] for key in sorted(last, key=repr) if last[key].state == "present"]
    said, places = Said.of(lines), [ev for ev in there if ev.tag is None]
    for kind, by_name in (("session", said.sessions), ("folder", said.folders), ("repository", said.repositories)):
        of_kind = [(parse_target(ev.target), ev.project) for ev in places]
        assert by_name == {name: project for (at, name), project in of_kind if at == kind}
    assert said.by_agents == {
        ref: ev.project
        for ref, ev in of_agents.items()
        if ev.project and ((person := last.get((ref, None))) is None or (not person.project and person.at < ev.at))
    }
    assert set(said.rules) == {ev for ev in places if not ev.target.startswith("session:")}
    of_projects = [ev for ev in there if ev.target.startswith("project:")]
    assert {(name, tag): ev for name, tags in said.tags.items() for tag, ev in tags.items()} == {
        (parse_target(ev.target)[1], ev.tag): ev for ev in of_projects
    }


@given(drawn=st.lists(_RAN_ST, max_size=6), lines=_LINES_ST, order=st.randoms(use_true_random=False))
@settings(max_examples=400, deadline=None)
def test_a_conversation_is_where_the_first_that_says_anything_puts_it(
    drawn: list[dict[str, Any]], lines: list[AnnotationEvent], order: Any
) -> None:
    """Said of it, or else of the nearest that sent it; the nearest rule for its folder, for that of its repository, for
    an address; what an agent said of it, or else of the nearest that sent it; the repository; the one that its folder
    would be a worktree of; whatever its sender is in; the files most of its work was on, the changed ones first; and
    what its folder is called. Written here in the plainest way, over an archive whose folders are known from logs of
    their own."""
    last: dict[str, AnnotationEvent] = {}
    for line in sorted(lines, key=lambda ev: (ev.at, ev.project is not None, ev.project or "")):
        if not line.by_agent:
            last[line.target] = line
    said = {ref: ev.project for ref, ev in last.items() if ev.project is not None}
    by_agents = Said.of(lines).by_agents  # test_the_last_word_on_each_thing_is_what_is_said
    folders = {ref.removeprefix("folder:"): name for ref, name in said.items() if ref.startswith("folder:")}
    addresses = {ref.removeprefix("repository:"): name for ref, name in said.items() if ref.startswith("repository:")}
    ref_of = [session_ref("claude_code", f"c{i}") for i in range(len(drawn))]

    def sender(i: int) -> int | None:  # one that is not in the archive is known by its name alone
        up = drawn[i]["sent_by"] if i < len(drawn) else None
        return None if up == i else up

    def in_place(folder: str | None) -> Placed:
        if folder and ".." in folder:
            return Placed()
        name, at, remote = _REPOSITORIES.get(folder or "", (None, None, None))
        if (rule := _covering(folder, folders) or _covering(at, folders)) is not None:
            return Placed(folders[rule], "place", folder_ref(rule))
        if (rule := _covering(remote, addresses)) is not None:
            return Placed(addresses[rule], "place", repository_ref(rule))
        return Placed(name, "repository", folder_ref(at)) if name and at else Placed()

    def in_worktree() -> Placed:
        rule = in_place(_WORKTREE)
        return rule if rule.project else Placed("web", "folder", folder_ref("/c/.worktrees/web"))

    def of_file(path: str) -> Placed:
        folder = path.rpartition("/")[0]
        return in_worktree() if folder == _WORKTREE else in_place(folder)

    def spoken_of(i: int, words: Any, by: Any) -> Placed:
        up, seen = i, set()
        while up is not None and up not in seen:
            if (project := words.get(of := session_ref("claude_code", f"c{up}"))) is not None:
                return Placed(project, by, of)
            seen.add(up)
            up = sender(up)
        return Placed()

    def known(i: int) -> Placed:
        by_people, ran_in = spoken_of(i, said, "said"), in_place(drawn[i]["folder"]) if i < len(drawn) else Placed()
        found = by_people if by_people.project else ran_in
        word = spoken_of(i, by_agents, "agent") if found.by in (None, "repository") else Placed()
        return word if word.project not in (None, found.project) else found

    def by_files(i: int) -> str | None:
        files = [path for path, changed in drawn[i]["files"] if changed] or [path for path, _ in drawn[i]["files"]]
        of = Counter(of_file(path).project for path in files)
        return next((name for name, count in of.items() if name and 2 * count > len(files)), None)

    def expected(i: int, below: frozenset[int] = frozenset()) -> Placed:
        if (found := known(i)).project is not None or i >= len(drawn):
            return found
        if drawn[i]["folder"] == _WORKTREE:
            return in_worktree()
        up = sender(i)
        if up is not None and up < len(drawn) and up not in below:
            if (sent_in := expected(up, below | {i}).project) is not None:
                return Placed(sent_in, "sender", ref_of[up])
        return Placed(name, "files") if (name := by_files(i)) else by_name(i)

    def by_name(i: int) -> Placed:
        folder = drawn[i]["folder"]
        in_none = {one["folder"] for one in drawn if one["in_repository"] is False}
        if folder not in ("/c/notes", "/home/ada/lab") or folder in in_none:
            return Placed()
        return Placed(folder.rpartition("/")[2], "folder", folder_ref(folder))

    def as_the_log_has_it(sent_by: int | None) -> str | None:  # not always what the reference has
        if sent_by is None:
            return None
        return f"id::{sent_by}" if sent_by < len(drawn) and drawn[sent_by]["files"] else f"c{sent_by}"

    ran = [
        _ran("/c/api", "git@host:org/api.git", name="known-api", repository="/c/api"),
        _ran("/c/web", branch=True, name="known-web"),
        _ran("/tmp/w1", "git@host:org/api.git", name="known-w1", repository="/c/api"),
        *(
            replace(
                _ran(one["folder"], name=f"c{i}", branch=one["in_repository"]),
                sent_by=as_the_log_has_it(one["sent_by"]),
                external_id=f"id::{i}",
            )
            for i, one in enumerate(drawn)
        ),
    ]
    order.shuffle(ran)
    files = {ref: one["files"] for ref, one in zip(ref_of, drawn, strict=True)}
    placed: dict[str, Placed] = _placed(ran, lines, **files)
    for i, ref in enumerate(ref_of):
        if (sent_in_a_ring := _is_in_a_ring(i, sender)) and known(i).project is None:
            continue  # Where they sent each other, any of them may be the first.
        assert placed[ref] == expected(i), (i, sent_in_a_ring)
        some = _placing_of(ran, lines, drawn, ref_of, ref)
        assert some == {ref: placed[ref]}, "asked alone, it is where it is among all"


class _Counted(dict[str, Facts]):
    """The conversations, and how often one was looked up."""

    asked = 0

    def get(self, ref: str, default: Any = None) -> Any:
        self.asked += 1
        return super().get(ref, default)

    def __getitem__(self, ref: str) -> Facts:
        self.asked += 1
        return super().__getitem__(ref)


@pytest.mark.parametrize("ring", [False, True])
def test_who_sent_whom_is_followed_once_however_long_the_chain(ring: bool) -> None:
    """Agents that send each other: where the last of a chain stands is asked of each in it, but not of each anew."""

    def asked(n: int) -> int:
        last = f"c{n - 1}" if ring else None
        ran = [_ran("/c/plain", name=f"c{i}", sent_by=f"c{i - 1}" if i else last) for i in range(n)]
        facts = _Counted({one.ref: one for one in ran})
        place_all(facts, Said.of([]), lambda _refs: {})
        return facts.asked

    assert asked(400) <= 4.2 * asked(100)


def _is_in_a_ring(i: int | None, sender: Callable[[int], int | None]) -> bool:
    seen: set[int] = set()
    while i is not None:
        if i in seen:
            return True
        seen.add(i)
        i = sender(i)
    return False


def _placing_of(
    ran: list[Facts], lines: list[AnnotationEvent], drawn: list[dict[str, Any]], refs: list[str], ref: str
) -> dict[str, Placed]:
    files = {of: one["files"] for of, one in zip(refs, drawn, strict=True)}
    facts = {one.ref: one for one in ran}
    return place_all(facts, Said.of(lines), lambda asked: {one: files.get(one, []) for one in asked}, only=[ref])


_FORGED_ST = st.builds(
    _ran,
    st.sampled_from([None, "/c", "/c/api", "/c/new", "/tmp/w1", "/c/web/a"]),
    st.sampled_from([None, "host/org/api", "host/org/work", "/srv/work"]),
    st.booleans(),
    name=st.integers(0, 9).map(lambda i: f"c{i}"),
    repository=st.sampled_from([None, "/c/work", "/c/api"]),
    sent_by=st.none() | st.integers(0, 9).map(lambda i: f"c{i}"),
)


@given(
    own=st.lists(_FORGED_ST, max_size=5, unique_by=lambda one: one.ref),
    forged=st.lists(
        st.tuples(_FORGED_ST, st.sampled_from(["laptop", "bench"]), st.booleans()),
        max_size=5,
        unique_by=lambda one: one[0].ref,
    ),
    lines=_LINES_ST,
)
@example(  # The bench says who sent c1, which nobody here knows; that would put c0 where c2 is said to be.
    own=[_ran("/c/web/a", name="c0", sent_by="c1")],
    forged=[(_ran(None, name="c1", sent_by="c2"), "bench", False)],
    lines=[AnnotationEvent.placing(session_ref("claude_code", "c2"), "home", at="2026-12-09T12:00:10Z", by="ada")],
)
@settings(max_examples=400, deadline=None)
def test_no_log_from_elsewhere_makes_a_project_known(
    own: list[Facts], forged: list[tuple[Facts, str, bool]], lines: list[AnnotationEvent]
) -> None:
    """Whatever a server that is sent some projects only gives this machine for its own logs, or for another machine's,
    also by way of a server that is sent everything: what is known here of a conversation is what would be without
    them, or less. Of theirs, only what a person says."""
    alone = _placed(own, lines)
    refs = {one.ref for one in own}
    theirs = [
        replace(one, device=at, elsewhere=at == "laptop" or noted) for one, at, noted in forged if one.ref not in refs
    ]
    placed = _placed([*theirs, *own], lines)
    for ref, place in alone.items():
        assert placed[ref] == place or placed[ref].by not in KNOWN, "a log from elsewhere put it in a project"
    for one in theirs:
        if one.elsewhere and one.ref not in Said.of(lines).sessions:
            assert placed[one.ref].by not in KNOWN


@given(own=st.lists(_FORGED_ST, max_size=6, unique_by=lambda one: one.ref), lines=_LINES_ST)
@settings(max_examples=400, deadline=None)
def test_no_agent_makes_a_project_known_nor_speaks_over_a_person(
    own: list[Facts], lines: list[AnnotationEvent]
) -> None:
    """Whatever agents say, beside what people do: what is known then was known without them, and what people said
    stands. So no server is sent more, and nothing a person said is undone. An agent that says what is known makes no
    guess of it."""
    people = [line for line in lines if not line.by_agent]
    alone, placed = _placed(own, people), _placed(own, lines)
    for ref, place in placed.items():
        assert place == alone[ref] or (place.by not in KNOWN and alone[ref].by not in ("said", "place"))
        assert place.project != alone[ref].project or alone[ref].by not in KNOWN or place == alone[ref]


@given(
    candidates=st.lists(
        st.builds(
            RemoteProvider,
            session_id=st.sampled_from(["s_1", "s_2", "s_3"]),
            git_remote=st.sampled_from(["", "git@host:a", "git@host:b", "git@host:c"]),
        ),
        max_size=8,
    )
)
def test_select_remote_provider_picks_minimum_session_id_first_on_ties(candidates: list[RemoteProvider]) -> None:
    """``select_remote_provider`` ignores empty remotes and picks the minimum ``session_id``, first-seen on ties."""
    non_empty = [c for c in candidates if c.git_remote]
    expected = min(non_empty, key=lambda c: c.session_id) if non_empty else None
    assert select_remote_provider(c for c in candidates) == expected


@given(facts=st.lists(_WS_FACT_ST, max_size=6, unique_by=lambda f: f.session_id))
def test_aggregate_workspace_is_order_independent_for_unique_sessions(facts: list[SessionWorkspaceFact]) -> None:
    """For unique ``session_id``s, streaming ``aggregate_workspace`` is order-independent and computes exact bounds."""
    span = aggregate_workspace(f for f in facts)
    assert span == aggregate_workspace(f for f in reversed(facts))
    if not facts:
        assert span is None
        return
    assert span is not None
    assert span.first_seen_at == min(f.started_at for f in facts)
    assert span.last_seen_at == max((f.ended_at or f.started_at) for f in facts)
    cands = [RemoteProvider(f.session_id, f.git_remote) for f in facts if f.git_remote]
    assert span.remote_provider == select_remote_provider(c for c in cands)


@given(
    before_facts=st.lists(_WS_FACT_ST, max_size=5, unique_by=lambda f: f.session_id),
    deleted_sids=st.sets(st.sampled_from(["s_1", "s_2", "s_3", "s_4", "s_5"]), max_size=3),
    upserted_specs=st.lists(
        st.tuples(
            st.sampled_from(["s_1", "s_2", "s_3", "s_4", "s_5", "s_0"]),
            st.sampled_from(["w_target", "w_other", None]),
            st.sampled_from([None, "", "git@host:org/new-a", "git@host:org/new-b"]),
            _TS_ST,
            st.one_of(st.none(), st.just(""), _TS_ST),
        ),
        max_size=4,
        unique_by=lambda x: x[0],
    ),
)
def test_refresh_workspace_remote_matches_full_aggregation_unless_provider_lost(
    before_facts: list[SessionWorkspaceFact],
    deleted_sids: set[str],
    upserted_specs: list[tuple[str, str | None, str | None, str, str | None]],
) -> None:
    """Incremental ``refresh_workspace_remote`` matches full aggregation whenever the provider is not lost."""
    old_span = aggregate_workspace(before_facts)
    upserted_sids = {sid for sid, *_ in upserted_specs}
    upserted_ws_by_sid = {sid: (wid, rem) for sid, wid, rem, _, _ in upserted_specs}
    upserted_in_target = [
        SessionWorkspaceFact(sid, rem, started, ended)
        for sid, wid, rem, started, ended in upserted_specs
        if wid == "w_target"
    ]
    upserted_candidates = [RemoteProvider(f.session_id, f.git_remote or "") for f in upserted_in_target]
    unchanged = [f for f in before_facts if f.session_id not in deleted_sids and f.session_id not in upserted_sids]
    new_span = aggregate_workspace([*unchanged, *upserted_in_target])

    old_provider = old_span.remote_provider if old_span is not None else None
    lost = is_remote_provider_lost(
        old_provider,
        workspace_id="w_target",
        deleted_sids=deleted_sids,
        upserted_workspace_by_sid=upserted_ws_by_sid,
        upserted_candidates=upserted_candidates,
    )
    if not lost or not unchanged:
        refreshed = refresh_workspace_remote(
            old_provider,
            deleted_sids=deleted_sids,
            upserted_sids=upserted_sids,
            upserted_candidates=upserted_candidates,
        )
        assert refreshed == (new_span.remote_provider if new_span is not None else None)


def test_workspaces_boundary_examples() -> None:
    """Pin boundary cases for ``session_time_bounds``, ``is_remote_provider_lost``, and ``refresh_workspace_remote``."""
    t0, t1 = "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"
    assert aggregate_workspace(iter(())) is None and select_remote_provider(iter(())) is None
    assert session_time_bounds(t0, None) == (t0, t0) and session_time_bounds(t0, "") == (t0, t0)
    assert session_time_bounds(t0, t1) == (t0, t1)

    p2 = RemoteProvider("s_2", "git@host:orig")
    for prov, del_, ws_map, cands, want in (
        (None, {"s_2"}, {}, (), False),
        (p2, set(), {}, (), False),
        (p2, set(), {"s_2": ("w_target", "git@host:updated")}, [RemoteProvider("s_2", "git@host:updated")], False),
        (p2, set(), {"s_2": ("w_other", "git@host:moved")}, (), True),
        (p2, set(), {"s_2": ("w_target", None)}, (), True),
        (p2, {"s_2"}, {}, [RemoteProvider("s_1", ""), RemoteProvider("s_2", "git@host:same")], True),
        (p2, {"s_2"}, {}, [RemoteProvider("s_1", "git@host:smaller")], False),
    ):
        assert (
            is_remote_provider_lost(
                prov,
                workspace_id="w_target",
                deleted_sids=del_,
                upserted_workspace_by_sid=ws_map,
                upserted_candidates=cands,
            )
            is want
        )
    assert (
        refresh_workspace_remote(
            RemoteProvider("s_2", ""), deleted_sids=set(), upserted_sids=set(), upserted_candidates=()
        )
        is None
    )


# --- what harnesslog could not take in (index/ledger.py) ---------------------------------------------------

_LINE_HARNESSES = {h.name: h for h in HARNESSES if h.lines and not h.local_time}
_LOG_AT = {
    "claude_code": "projects/-w/s1.jsonl",
    "codex_cli": "sessions/2026/04/01/rollout-2026-04-01T00-00-00-00000000-0000-4000-8000-000000000001.jsonl",
}
_SAID = "zanzibar quokka, marzipan"  # what somebody said, wherever a log may have it
_KIND = st.from_regex(r"[a-z]{1,8}([-_.][a-zA-Z]{1,8}){0,2}", fullmatch=True)


def _entries(harness: str, log: bytes, *, whole: bool = True) -> tuple[LedgerEntry, ...]:
    bundle = Bundle.of(_LINE_HARNESSES[harness], _LOG_AT.get(harness, f"{harness}/s1.jsonl"), log)
    return ledger_entries(assemble(bundle).ledger, lambda: records(bundle), whole=whole)


@settings(max_examples=150)
@given(
    lines=st.lists(
        st.one_of(
            st.tuples(st.just("said"), st.integers(0, 59)),
            st.tuples(st.just("odd"), _KIND.map(lambda kind: f"new-{kind}") | st.sampled_from([_SAID, f"{_SAID}!"])),
            st.tuples(st.just("odd"), st.sampled_from([None, 7, {"text": _SAID}, [_SAID]])),
            st.tuples(st.just("cut"), st.just(None)),
            st.tuples(st.just("result"), st.integers(0, 3)),
        ),
        max_size=12,
    )
)
def test_a_log_s_ledger_says_how_many_since_when_and_where(lines: list[tuple[str, Any]]) -> None:
    """Of a log of messages, records of new types, lines cut short and results nobody asked for, every one that was not
    taken in is counted once under its reason, with the line of the first and when that was written: by the nearest
    record before it that says when, else the nearest after. An orphan names no line, and is not told of a log that
    lost some. Nothing of what a record says is told."""
    raw: list[bytes] = []
    want: dict[tuple[str, str], tuple[int, int | None, str | None]] = {}
    times = [f"2026-04-01T10:00:{at:02d}Z" if what == "said" else None for what, at in lines]
    begins = next((at for at in times if at), None)

    def count(disposition: str, reason: str, line: int | None, at: str | None) -> None:
        records, *first = want.get((disposition, reason), (0, line, at))
        want[disposition, reason] = (records + 1, *first)

    for n, (what, value) in enumerate(lines, 1):
        at = next((t for t in reversed(times[:n]) if t), begins)
        record: dict[str, Any] = {"type": "user", "sessionId": "s1"}
        if what == "said":
            record |= {"timestamp": at, "message": {"role": "user", "content": _SAID}}
        elif what == "odd":
            record |= {"type": value, "content": _SAID}
            named = UNNAMED if value in (_SAID, f"{_SAID}!") else f"type:{value}"
            count("unknown", named if isinstance(value, str) else "no type", n, at)
        elif what == "result":
            block = {"type": "tool_result", "tool_use_id": f"gone-{value}", "content": _SAID}
            record["message"] = {"role": "user", "content": [block]}
            count("orphan", "tool result with no call", None, begins)
        else:
            count("unknown", "malformed", n, at)
        raw.append(json.dumps(record).encode()[: 30 if what == "cut" else None] + b"\n")

    found = _entries("claude_code", b"".join(raw))
    assert {(e.disposition, e.reason): (e.records, e.line, e.first_at) for e in found} == want
    assert len(found) == len(want) and list(found) == sorted(found, key=lambda e: (e.disposition, e.reason))
    news = {(e.disposition, e.reason) for e in found if is_news(e.disposition, e.reason)}
    assert news == {(d, r) for d, r in want if d == "unknown" and r != "malformed"}
    assert _entries("claude_code", b"".join(raw), whole=False) == tuple(e for e in found if e.disposition == "unknown")


@pytest.mark.parametrize(
    ("dated", "since"),
    [
        ([Session(external_id="x::1", started_at="2026-04-01T12:00:00+02:00")], "2026-04-01T10:00:00Z"),
        ([Meta(at="2026-04-01T10:00:00Z"), Meta(at=_SAID)], "2026-04-01T10:00:00Z"),
        ([Meta(at="9999-12-31T23:00:00-05:00")], None),
        ([Meta(at=cast(Any, 1775037600))], None),
        ([], None),
    ],
)
def test_since_when_is_an_instant_or_nothing(dated: list[Any], since: str | None) -> None:
    """A log in which only the session says when it began has a time (Aider's, OpenCode's), and what stands in the
    place of a time and is none is not told, and stops nothing."""
    at = At("unit", 0, 1, 0, 0)
    ledger = Ledger()
    ledger.record(Unknown(reason="type:odd"), Disposition.UNKNOWN, "type:odd")
    log = [(at, record, None) for record in (*dated, Unknown(reason="type:odd"))]
    assert ledger_entries(ledger, lambda: log, whole=True) == (LedgerEntry("unknown", "type:odd", 1, since, 1),)


@settings(max_examples=300)
@given(text=st.text(max_size=100) | st.from_regex(r"[A-Za-z0-9_.:/ @{}'-]{1,90}", fullmatch=True), before=_KIND)
@example(text="ada@example.org", before="type")
@example(text="/home/ada/plan.md", before="type")
@example(text="550e8400-e29b-41d4-a716-446655440000", before="type")
@example(text="sk-ant-api03-Zm9vYmFy", before="type")
@example(text="2026-04-01", before="type")
@example(text="one\n", before="type")
def test_a_reason_is_told_whole_and_only_when_it_is_a_name(text: str, before: str) -> None:
    """What a log has in the place of a kind is told when it is formed as a name: words of letters, a few digits at
    most at their end, joined by one mark. Anything else is not told, and no part of it is either."""
    told = reason_name(f"{before}:{text}")
    assert told in (f"{before}:{text}", UNNAMED)
    assert reason_name(told) in (told, UNNAMED)
    if told != UNNAMED:
        assert len(told) <= 80 and re.fullmatch(r"[A-Za-z0-9_.:/-]+", told)
        assert not re.search(r"[0-9]{4}|[0-9][A-Za-z]|[-_.:/]{3}", told)


def test_harnesslog_s_own_reasons_are_told() -> None:
    """Each reason that harnesslog has in words of its own, and not from a log, is told as it stands. One that a new
    release adds and that is no name is to be listed in ``siftd.index.ledger``."""
    own: set[str] = set()
    for path in Path(harnesslog.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            called = getattr(node.func, "id", getattr(node.func, "attr", None))
            given_as = [k.value for k in node.keywords if k.arg == "reason"] if called == "Unknown" else []
            orphan = called == "record" and any(getattr(a, "attr", None) == "ORPHAN" for a in node.args)
            for arg in (*given_as, *(node.args[2:] if orphan else ())):
                if isinstance(arg, ast.Constant):
                    own.add(str(arg.value))
    assert {"no type", "tool result with no call", "part:tool:state"} <= own
    assert {reason for reason in own if reason_name(reason) != reason} == set()


@settings(max_examples=200)
@given(harness=st.sampled_from(sorted(_LINE_HARNESSES)), data=st.data())
def test_no_ledger_tells_what_a_record_says(harness: str, data: st.DataObject) -> None:
    """Whatever stands in the places a decoder makes its reasons of, in any harness: a sentence, an object with one in
    it, a list. Only names come out, and instants."""
    said = st.sampled_from([_SAID, {"text": _SAID}, [_SAID], f"{_SAID}:odd", f"odd:{_SAID}"])
    known = st.sampled_from(["system", "message", "response_item", "event_msg", "usage", "user", "assistant", "text"])
    places = st.sampled_from(["type", "role", "subtype", "kind", "timestamp", "id", "customType"])
    inner = st.dictionaries(places, said | known, min_size=1, max_size=4)
    holds = st.sampled_from(["message", "payload", "data"])
    record = st.builds(
        lambda kind, outer, within: {**outer, "type": kind, **within},
        said | known,
        inner,
        st.dictionaries(holds, inner | said, max_size=3),
    )
    log = b"".join(json.dumps(r).encode() + b"\n" for r in data.draw(st.lists(record, min_size=1, max_size=5)))
    try:
        found = _entries(harness, log)
    except (harnesslog.DecodeError, TypeError, AttributeError):
        reject()  # no conversation can be made of it, and the index never hears of its ledger
    event("a reason was not told" if any(entry.reason == UNNAMED for entry in found) else "all were told")
    for entry in found:
        assert not re.search("zanzibar|quokka|marzipan", f"{entry.reason} {entry.first_at}")
