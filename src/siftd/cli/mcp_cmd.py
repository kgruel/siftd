"""Command-line entry point for the local MCP stdio server."""

from siftd.cli._common import resolve_db
from siftd.output import status


def cmd_mcp(args) -> int:
    """Start an MCP server for the selected database."""
    from siftd.cli.install import mcp_installed

    if not mcp_installed():
        status.error("MCP dependencies are missing.", hint="Run siftd install mcp.")
        return 1

    from mcp.server.fastmcp import FastMCP

    from siftd.mcp.read import register_reads
    from siftd.mcp.search import register_search
    from siftd.mcp.tags import register_tags

    db = resolve_db(args)
    server = FastMCP("siftd", instructions="Search past coding sessions and follow a hit with show.")
    register_search(server, db)
    register_reads(server, db)
    register_tags(server, db)
    server.run(transport="stdio")
    return 0


def build_mcp_parser(subparsers) -> None:
    """Register the local MCP server command."""
    parser = subparsers.add_parser("mcp", help="Serve agent search tools over stdio")
    parser.set_defaults(func=cmd_mcp)
