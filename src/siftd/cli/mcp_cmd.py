"""Command-line entry point for the local MCP stdio server."""

from siftd.cli._common import resolve_db
from siftd.output import status


def cmd_mcp(args) -> int:
    """Start an MCP server for the selected database."""
    from siftd.cli.install import mcp_installed

    if not mcp_installed():
        status.error("MCP dependencies are missing.", hint="Run siftd install mcp.")
        return 1

    from siftd.mcp.server import create_mcp_server

    db = resolve_db(args)
    server = create_mcp_server(
        db,
        instructions="Search past coding sessions and follow a hit with show.",
    )
    server.run(transport="stdio")
    return 0


def build_mcp_parser(subparsers) -> None:
    """Register the local MCP server command."""
    parser = subparsers.add_parser("mcp", help="Serve agent search tools over stdio")
    parser.set_defaults(func=cmd_mcp)
