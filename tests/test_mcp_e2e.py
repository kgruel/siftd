"""Drive the MCP retrieval tools over the CLI's real stdio transport."""

import asyncio
import json
import sys
from contextlib import closing
from pathlib import Path

import pytest
from conftest import make_conversation

from siftd.domain import ContentBlock, Prompt
from siftd.paths import db_path, embeddings_db_path
from siftd.storage.fts import rebuild_fts_index
from siftd.storage.sqlite import create_database, store_conversation
from siftd.storage.usage_rollup import rebuild_rollups


@pytest.mark.parametrize("alternate", [False, True], ids=["configured", "alternate"])
def test_stdio_search_and_follow(tmp_path, alternate):
    pytest.importorskip("mcp.server.fastmcp")
    db = tmp_path / "mcp.db" if alternate else db_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    if alternate:
        # The index for the configured corpus must never be opened for an alternate database.
        index = embeddings_db_path()
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_bytes(b"unrelated index")

    prompts = ["Prelude", "Before the match", "Semaphore debugging", "After the match", "Follow-up " * 8000]
    conversation = make_conversation(workspace_path="/test/primary")
    conversation.prompts = [
        Prompt(
            external_id=f"p{index}",
            timestamp=f"2024-01-01T10:00:0{index}Z",
            content=[ContentBlock(block_type="text", content={"text": prompt})],
        )
        for index, prompt in enumerate(prompts)
    ]
    decoy = make_conversation(
        external_id="decoy",
        workspace_path="/test/other",
        prompt_text=prompts[2],
    )
    with closing(create_database(db)) as conn:
        conversation_id = store_conversation(conn, conversation)
        decoy_id = store_conversation(conn, decoy)
        rebuild_rollups(conn)
        rebuild_fts_index(conn)
        conn.commit()

    async def exercise_cli():
        with (tmp_path / "mcp.stderr").open("w+") as stderr:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                str(Path(sys.executable).with_name("siftd")),
                "--db",
                str(db),
                "mcp",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=stderr,
            )
            stdin, stdout = process.stdin, process.stdout
            assert stdin is not None and stdout is not None

            async def send(method, params=None, *, request_id=None):
                message = {"jsonrpc": "2.0", "method": method}
                if params is not None:
                    message["params"] = params
                if request_id is not None:
                    message["id"] = request_id
                stdin.write(json.dumps(message).encode() + b"\n")
                await stdin.drain()

            request_id = 0

            async def request(method, params=None):
                nonlocal request_id
                request_id += 1
                await send(method, params, request_id=request_id)
                line = await stdout.readline()
                if not line:
                    stderr.seek(0)
                    raise AssertionError(f"MCP server closed stdout during {method}\n{stderr.read()}")
                response = json.loads(line)
                assert response["jsonrpc"] == "2.0"
                assert response["id"] == request_id
                assert "error" not in response, response
                return response["result"]

            async def call(name, **arguments):
                return await request("tools/call", {"name": name, "arguments": arguments})

            async def content(name, **arguments):
                result = await call(name, **arguments)
                assert not result.get("isError"), result
                return result["structuredContent"]

            try:
                async with asyncio.timeout(15):
                    initialized = await request(
                        "initialize",
                        {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {"name": "siftd-acceptance", "version": "1"},
                        },
                    )
                    assert "tools" in initialized["capabilities"]
                    await send("notifications/initialized")

                    tools = await request("tools/list")
                    assert {tool["name"] for tool in tools["tools"]} == {
                        "search", "show", "list_conversations",
                    }

                    search = await content("search", q="semaphore", workspace="/test/primary")
                    assert search["mode"] == "fts"
                    (hit,) = search["results"]
                    assert hit["conversation_id"] == conversation_id
                    assert hit["turn_index"] == 2
                    assert "semaphore" in hit["text"].lower()

                    detail = await content(
                        "show", id=hit["conversation_id"], at_turn=hit["turn_index"], turns="-1:+1",
                    )
                    assert detail["id"] == conversation_id
                    assert [turn["prompt"] for turn in detail["turns"]] == prompts[1:4]
                    assert detail["turns"][1]["prompt_id"] == hit["event_id"]

                    event = await content("show", id=hit["event_id"])
                    assert event["kind"] == "prompt"
                    assert event["conversation_id"] == conversation_id

                    thread = await content("search", q="semaphore", view="thread", n=1)
                    assert thread["view"] == "thread"
                    assert thread["result_count"] == 1
                    (thread_hit,) = [*thread["tier1"], *thread["tier2"]]
                    assert thread_hit["conversation_id"] in {conversation_id, decoy_id}

                    large = await content(
                        "search", q="semaphore", workspace="/test/primary",
                        around="semaphore", turns="0:+2",
                    )
                    assert large["truncated"]
                    assert large["results"][0]["event_id"] == hit["event_id"]

                    if alternate:
                        unavailable = await call("search", q="semaphore", mode="semantic")
                        assert unavailable["isError"]
                        assert "db.path" in unavailable["content"][0]["text"]

                    unsupported = await call("search", tag=["topic"], no_tag=["topic"])
                    assert unsupported["isError"]

                    listed = await content("list_conversations")
                    assert {row["id"] for row in listed["conversations"]} == {conversation_id, decoy_id}

                    empty = await content("search", q="nonexistentkeyword")
                    assert empty["results"] == []
                    invalid = await call("show", id=conversation_id, at_turn=99, turns="-1:+1")
                    assert invalid["isError"], invalid

                    stdin.close()
                    assert await process.wait() == 0
                    assert await stdout.read() == b""
            finally:
                if process.returncode is None:
                    process.kill()
                    await asyncio.wait_for(process.wait(), timeout=5)

    asyncio.run(exercise_cli())
