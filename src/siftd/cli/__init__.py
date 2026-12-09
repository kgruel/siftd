"""CLI entrypoint (``siftd = "siftd.cli:main"``)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, TextIO

from faces import Caller, Faces, Failure, Op
from faces import call as faces_call
from faces import cli as faces_cli
from harnesslog.decoders import HARNESSES

from siftd.config import auth_config as load_auth_config
from siftd.config import serve_config as load_serve_config
from siftd.peek import (
    AmbiguousSessionError,
    FollowTurn,
    find_live_session,
    follow_live_session,
    list_live_sessions,
    read_live_session,
)
from siftd.surface.mcp_server import run_mcp_stdio
from siftd.surface.ops import CallContext, build_faces, default_call_context
from siftd.surface.render import (
    emit,
    print_rendered,
    render_follow_turn,
    render_json,
    render_live_sessions_block,
    render_markdown,
    resolve_ansi,
)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_OP_ALIASES: dict[str, tuple[str, ...]] = {
    "tag": ("annotate",),
}


def _add_common_flags(parser: argparse.ArgumentParser, *, suppress_defaults: bool) -> None:
    d: Any = argparse.SUPPRESS if suppress_defaults else None
    bd: Any = argparse.SUPPRESS if suppress_defaults else False
    g = parser.add_argument_group("global options")
    g.add_argument("--index", dest="index_path", metavar="PATH", default=d, help="Override index.db path")
    g.add_argument("--vault", dest="vault_dir", metavar="PATH", default=d, help="Override vault directory")
    g.add_argument("--annotations", dest="annotations_dir", metavar="PATH", default=d, help="Override annotations dir")
    g.add_argument("--vectors", dest="vectors_dir", metavar="PATH", default=d, help="Override vectors directory")
    g.add_argument("--legacy-db", dest="legacy_db", metavar="PATH", default=d, help="Override legacy siftd.db path")
    g.add_argument("--config", dest="config_path", metavar="PATH", default=d, help="Override config.toml path")
    g.add_argument("--device", dest="device", metavar="NAME", default=d, help="Override local device name")
    g.add_argument("--owner", dest="owner", metavar="NAME", default=d, help="Override owner filter")
    g.add_argument("--json", dest="out_json", action="store_true", default=bd, help="Emit JSON output")
    g.add_argument("--md", "--markdown", dest="out_md", action="store_true", default=bd, help="Emit Markdown output")
    color = g.add_mutually_exclusive_group()
    color.add_argument("--color", dest="force_color", action="store_true", default=d, help="Force ANSI colors")
    color.add_argument("--no-color", dest="force_color", action="store_false", default=d, help="Disable ANSI colors")


def _build_parser(catalog: Faces) -> tuple[argparse.ArgumentParser, dict[str, Op]]:
    parser = argparse.ArgumentParser(
        prog="siftd",
        description="Personal LLM session capture, live inspection, search, and analytics.",
    )
    _add_common_flags(parser, suppress_defaults=False)

    shared_parent = argparse.ArgumentParser(add_help=False)
    _add_common_flags(shared_parent, suppress_defaults=True)

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")
    ops_by_cmd: dict[str, Op] = {}
    for op in catalog.ops:
        aliases = _OP_ALIASES.get(op.name, ())
        first_line = op.doc.splitlines()[0] if op.doc else op.name
        sub = subparsers.add_parser(
            op.name,
            aliases=aliases,
            help=first_line,
            description=op.doc,
            parents=[shared_parent],
        )
        faces_cli.add_args(op, sub)
        ops_by_cmd[op.name] = op
        for alias in aliases:
            ops_by_cmd[alias] = op

    _build_peek_parser(subparsers, shared_parent)
    _build_serve_parser(subparsers, shared_parent)
    _build_mcp_parser(subparsers, shared_parent)
    return parser, ops_by_cmd


def _build_peek_parser(subparsers: Any, parent: argparse.ArgumentParser) -> None:
    p = subparsers.add_parser(
        "peek",
        help="Inspect or follow live session files directly on disk",
        description="Discover, inspect, or tail live harness session files without touching SQLite.",
        parents=[parent],
    )
    p.add_argument("session_id", nargs="?", help="Session ID, canonical ref, or prefix for detail/follow")
    p.add_argument("-w", "--workspace", metavar="SUBSTR", help="Filter live sessions by workspace substring")
    p.add_argument("--branch", metavar="SUBSTR", help="Filter live sessions by branch substring")
    p.add_argument("--harness", metavar="NAME", help="Restrict live discovery to one harness")
    p.add_argument("-n", "--limit", type=int, default=20, metavar="N", help="Maximum live sessions to list")
    p.add_argument("--all", dest="include_all", action="store_true", help="Include inactive sessions (no time window)")
    p.add_argument("--exchanges", type=int, default=5, metavar="N", help="Number of recent turns to display")
    p.add_argument("-f", "--follow", action="store_true", help="Follow a live session in real time")
    p.add_argument("--from-end", action="store_true", help="Attach --follow at current end of file")
    p.add_argument("--timeout", type=float, metavar="SECONDS", help="Stop --follow after SECONDS")
    p.add_argument("--poll-interval", type=float, default=0.5, metavar="SECONDS", help="Poll interval for --follow")
    p.add_argument("--last-response", action="store_true", help="Print only the last assistant response text")
    p.add_argument("--last-prompt", action="store_true", help="Print only the last user prompt text")


def _build_serve_parser(subparsers: Any, parent: argparse.ArgumentParser) -> None:
    p = subparsers.add_parser(
        "serve",
        help="Run the HTTP JSON API and Sieve web UI server",
        description="Serve siftd's disposable index over HTTP with optional OIDC/static-token auth and Sieve UI.",
        parents=[parent],
    )
    p.add_argument("--host", metavar="ADDR", help="Bind address (default: serve.host or 127.0.0.1)")
    p.add_argument("--port", type=int, metavar="PORT", help="Listen port (default: serve.port or 8484)")
    p.add_argument("--ui", metavar="DIR", help="Serve prebuilt Sieve UI directory (built with ./dev ui)")
    p.add_argument("--no-auth", action="store_true", help="Disable authentication middleware")
    p.add_argument(
        "--unsafe-public-no-auth",
        action="store_true",
        help="Allow binding a non-loopback address without authentication (dangerous)",
    )


def _build_mcp_parser(subparsers: Any, parent: argparse.ArgumentParser) -> None:
    p = subparsers.add_parser(
        "mcp",
        help="Run the MCP stdio server",
        description="Expose siftd operations over the Model Context Protocol on stdio.",
        parents=[parent],
    )
    p.add_argument("--read-only", action="store_true", help="Expose only read-only query tools")


def _opt_path(val: str | None) -> Path | None:
    return Path(val).expanduser() if val else None


def _context_from_args(ns: argparse.Namespace) -> CallContext:
    return default_call_context(
        index_path=_opt_path(getattr(ns, "index_path", None)),
        vault_dir=_opt_path(getattr(ns, "vault_dir", None)),
        annotations_dir=_opt_path(getattr(ns, "annotations_dir", None)),
        vectors_dir=_opt_path(getattr(ns, "vectors_dir", None)),
        legacy_db=_opt_path(getattr(ns, "legacy_db", None)),
        owner=getattr(ns, "owner", None),
        actor="cli",
        device=getattr(ns, "device", None),
        config_path=_opt_path(getattr(ns, "config_path", None)),
    )


def _output_format(ns: argparse.Namespace) -> str:
    if getattr(ns, "out_json", False):
        return "json"
    if getattr(ns, "out_md", False):
        return "md"
    return "terminal"


def _err(message: str, *, stderr: TextIO) -> None:
    stderr.write(f"error: {message}\n")
    stderr.flush()


def _select_peek_harnesses(name: str | None) -> tuple[Any, ...] | None:
    if not name:
        return None
    matches = tuple(h for h in HARNESSES if h.name == name)
    if not matches:
        valid = ", ".join(sorted(h.name for h in HARNESSES))
        raise ValueError(f"unknown harness {name!r}; expected one of: {valid}")
    return matches


def _run_peek(
    ns: argparse.Namespace,
    *,
    stdout: TextIO,
    stderr: TextIO,
    use_ansi: bool,
) -> int:
    if ns.last_response and ns.last_prompt:
        _err("--last-response and --last-prompt are mutually exclusive", stderr=stderr)
        return 2
    if ns.follow and (ns.last_response or ns.last_prompt):
        _err("--follow is mutually exclusive with --last-response and --last-prompt", stderr=stderr)
        return 2
    if ns.limit < 1:
        _err("--limit must be >= 1", stderr=stderr)
        return 2
    if ns.exchanges < 1:
        _err("--exchanges must be >= 1", stderr=stderr)
        return 2

    try:
        harnesses = _select_peek_harnesses(ns.harness)
    except ValueError as exc:
        _err(str(exc), stderr=stderr)
        return 2

    fmt = _output_format(ns)
    since_seconds = None if ns.include_all else 7200.0

    if not ns.session_id and not ns.follow and not ns.last_response and not ns.last_prompt:
        sessions = list_live_sessions(
            harnesses=harnesses, limit=ns.limit, workspace=ns.workspace, branch=ns.branch, since_seconds=since_seconds,
        )
        if fmt == "json":
            stdout.write(render_json(sessions) + "\n")
        elif fmt == "md":
            stdout.write(render_markdown(sessions) + "\n")
        else:
            print_rendered(render_live_sessions_block(sessions), stream=stdout, use_ansi=use_ansi)
        return 0

    if ns.session_id:
        try:
            found = find_live_session(ns.session_id, harnesses=harnesses)
        except AmbiguousSessionError as exc:
            _err(str(exc), stderr=stderr)
            return 1
        if found is None:
            _err(f"live session not found: {ns.session_id}", stderr=stderr)
            return 1
        harness, session = found
    else:
        sessions = list_live_sessions(
            harnesses=harnesses, limit=1, workspace=ns.workspace, branch=ns.branch, since_seconds=since_seconds,
        )
        if not sessions:
            _err("no live sessions found", stderr=stderr)
            return 1
        session = sessions[0]
        harness = next(h for h in HARNESSES if h.name == session.harness)

    if ns.last_response or ns.last_prompt:
        _sess, turns = read_live_session(harness, session.path, target_session_id=session.session_id)
        wanted_role = "assistant" if ns.last_response else "user"
        matched = [t.text for t in turns if t.role == wanted_role and t.text]
        if not matched:
            _err(f"no {wanted_role} text found in session {session.session_id}", stderr=stderr)
            return 1
        stdout.write(matched[-1] + "\n")
        stdout.flush()
        return 0

    if ns.follow:

        def on_turn(turn: FollowTurn) -> None:
            if fmt == "json":
                stdout.write(render_json(turn, indent=None) + "\n")
                stdout.flush()
            elif fmt == "md":
                stdout.write(f"### {turn.role}\n\n{turn.text or ''}\n\n")
                stdout.flush()
            else:
                print_rendered(render_follow_turn(turn), stream=stdout, use_ansi=use_ansi)

        try:
            follow_live_session(
                harness, session.path, on_turn=on_turn, from_end=ns.from_end,
                poll_interval=ns.poll_interval, timeout=ns.timeout,
            )
        except ValueError as exc:
            _err(str(exc), stderr=stderr)
            return 2
        return 0

    sess, turns = read_live_session(harness, session.path, last_n=ns.exchanges, target_session_id=session.session_id)
    payload = {"session": sess, "turns": turns}
    if fmt == "json":
        stdout.write(render_json(payload) + "\n")
    elif fmt == "md":
        stdout.write(render_markdown(payload) + "\n")
    else:
        print_rendered(render_live_sessions_block([sess]), stream=stdout, use_ansi=use_ansi)
        for turn in turns:
            print_rendered(render_follow_turn(turn), stream=stdout, use_ansi=use_ansi)
    return 0


def _run_serve(ns: argparse.Namespace, ctx: CallContext, *, stderr: TextIO) -> int:
    try:
        import uvicorn

        from siftd.serve.app import create_app
    except ImportError as exc:
        _err(f"serve dependencies not installed ({exc}); install with 'uv sync --extra serve'", stderr=stderr)
        return 1

    cfg = load_serve_config(ctx.config_path)
    host = ns.host or str(cfg.get("host") or "127.0.0.1")
    port = int(ns.port if ns.port is not None else (cfg.get("port") or 8484))
    auth_cfg = None if ns.no_auth else load_auth_config(ctx.config_path)

    if host not in _LOOPBACK_HOSTS and not auth_cfg and not ns.unsafe_public_no_auth:
        _err(
            f"refusing to bind public address {host!r} with authentication disabled; "
            "configure [serve.auth] or pass --unsafe-public-no-auth",
            stderr=stderr,
        )
        return 2

    ui_raw = ns.ui or cfg.get("ui_dir")
    ui_dir = Path(str(ui_raw)).expanduser() if ui_raw else None
    try:
        app = create_app(
            index_path=ctx.index_path, annotations_dir=ctx.annotations_dir, vectors_dir=ctx.vectors_dir,
            device=ctx.device, auth_config=auth_cfg, ui_dir=ui_dir,
        )
    except ValueError as exc:
        _err(f"invalid serve configuration: {exc}", stderr=stderr)
        return 2

    stderr.write(f"siftd serve listening on http://{host}:{port}/\n")
    stderr.flush()
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


def _run_mcp(ns: argparse.Namespace, ctx: CallContext, *, stderr: TextIO) -> int:
    try:
        run_mcp_stdio(
            index_path=ctx.index_path, vault_dir=ctx.vault_dir, annotations_dir=ctx.annotations_dir,
            vectors_dir=ctx.vectors_dir, legacy_db=ctx.legacy_db, owner=ctx.owner,
            device=ctx.device, read_only=bool(ns.read_only),
        )
    except RuntimeError as exc:
        _err(str(exc), stderr=stderr)
        return 1
    return 0


def main(
    argv: list[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Dispatch CLI commands (``capture``, ``erase``, ``ingest``/``rebuild``, ``search``,
    ``query``, ``show``, ``tag``/``annotate``, ``export``, ``stats``, ``peek``,
    ``serve``, ``mcp``, ``config``).
    """
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    args_list = list(sys.argv[1:] if argv is None else argv)

    catalog = build_faces()
    parser, ops_by_cmd = _build_parser(catalog)
    if not args_list:
        parser.print_help(out)
        return 0

    try:
        ns = parser.parse_args(args_list)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 2
        return code

    cmd = ns.command
    if not cmd:
        parser.print_help(out)
        return 0

    use_ansi = resolve_ansi(stream=out, force_color=getattr(ns, "force_color", None))

    if cmd == "peek":
        return _run_peek(ns, stdout=out, stderr=err, use_ansi=use_ansi)

    ctx = _context_from_args(ns)

    if cmd == "serve":
        return _run_serve(ns, ctx, stderr=err)

    if cmd == "mcp":
        return _run_mcp(ns, ctx, stderr=err)

    op = ops_by_cmd[cmd]
    raw = {k: v for k, v in vars(ns).items() if k in op.names}
    try:
        answer = faces_call(catalog, op, raw, source="text", caller=Caller("cli", ctx))
    except Exception as exc:
        try:
            code = faces_cli.exit_code(catalog, exc)
        except Exception:
            raise
        msg = exc.message if isinstance(exc, Failure) else str(exc)
        _err(msg, stderr=err)
        return code

    fmt = _output_format(ns)
    if op.name == "export" and fmt == "terminal" and isinstance(answer.data, dict) and isinstance(answer.data.get("content"), str):
        out.write(answer.data["content"] + "\n")
        out.flush()
        return 0

    emit(answer, fmt=fmt, op_name=op.name, stream=out, use_ansi=use_ansi)
    return 0


__all__ = ["main"]
