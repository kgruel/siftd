"""Real-stdio smoke test for `siftd mcp`."""

import asyncio
import json
import sys
from contextlib import closing
from pathlib import Path

import mcp.server.fastmcp  # noqa: F401
from conftest import make_conversation

from siftd.domain import ContentBlock, Prompt
from siftd.storage.fts import rebuild_fts_index
from siftd.storage.sqlite import create_database, store_conversation
from siftd.storage.usage_rollup import rebuild_rollups


def test_stdio_smoke(tmp_path):
    """Spawn `siftd --db X mcp`, initialize, list tools, run one call, and close stdin cleanly."""
    db = tmp_path / "mcp.db"
    conversation = make_conversation(workspace_path="/test/primary")
    conversation.prompts = [
        Prompt(
            external_id="p0",
            timestamp="2024-01-01T10:00:00Z",
            content=[ContentBlock(block_type="text", content={"text": "Semaphore debugging"})],
        )
    ]
    with closing(create_database(db)) as conn:
        conversation_id = store_conversation(conn, conversation)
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

            try:
                async with asyncio.timeout(15):
                    initialized = await request(
                        "initialize",
                        {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {"name": "siftd-smoke", "version": "1"},
                        },
                    )
                    assert "tools" in initialized["capabilities"]
                    await send("notifications/initialized")

                    tools = await request("tools/list")
                    assert {tool["name"] for tool in tools["tools"]} == {
                        "search", "show", "list_conversations", "tag",
                    }

                    result = await request(
                        "tools/call",
                        {"name": "search", "arguments": {"q": "semaphore"}},
                    )
                    assert not result.get("isError"), result
                    (hit,) = result["structuredContent"]["results"]
                    assert hit["conversation_id"] == conversation_id

                    stdin.close()
                    assert await process.wait() == 0
                    assert await stdout.read() == b""
            finally:
                if process.returncode is None:
                    process.kill()
                    await asyncio.wait_for(process.wait(), timeout=5)

    asyncio.run(exercise_cli())
