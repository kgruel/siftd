"""CLI entrypoint (``siftd = "siftd.cli:main"``)."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import socket
import sys
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, TextIO

import harnesslog
from faceplate import Caller, Faces, Failure, Op
from faceplate import call as faceplate_call
from faceplate import cli as faceplate_cli
from harnesslog import Harness

from siftd import __version__
from siftd.cli import auth as cli_auth
from siftd.cli import config as cli_config
from siftd.cli import db as cli_db
from siftd.cli import install as cli_install
from siftd.cli import project as cli_project
from siftd.cli import tag as cli_tag
from siftd.cli.progress import Line, looks_on
from siftd.config import auth_config as load_auth_config
from siftd.config import embeds_new, given_device_name, harnesses
from siftd.config import serve_config as load_serve_config
from siftd.index import (
    IndexBusyError,
    NotAnIndexError,
    StoresGoneError,
    refuse_early,
    require_stores,
    resolve_embedder,
)
from siftd.index.embedder import sent_to
from siftd.keys import as_minutes, as_port, as_switch
from siftd.paths import config_file
from siftd.peek import (
    LAST_TURNS,
    RECENT,
    AmbiguousSessionError,
    FollowTurn,
    find_live_session,
    follow_live_session,
    list_live_sessions,
    read_live_session,
)
from siftd.progress import nobody
from siftd.surface import journal
from siftd.surface.backup import in_backup
from siftd.surface.doctor import no_such_keys
from siftd.surface.mcp_server import run_mcp_stdio
from siftd.surface.ops import CallContext, build_faces, changes_the_archive, default_call_context
from siftd.surface.outline import render_show
from siftd.surface.render import (
    emit,
    print_rendered,
    render_follow_turn,
    render_json,
    resolve_ansi,
)

# The flags by which the command line names another archive than this machine's own. A config says where one lies too.
_STORES = ("index_path", "vault_dir", "annotations_dir", "accounts_dir", "vectors_dir", "legacy_db", "config_path")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_UNKNOWN = "the command line is not one that this siftd knows"
_OP_ALIASES: dict[str, tuple[str, ...]] = {"tag": ("annotate",)}


def _add_common_flags(parser: argparse.ArgumentParser, *, of_a_command: bool) -> None:
    """The options that stand before a command or after it. The help of a command names two of them, and `siftd --help`
    them all: an agent that asks for help reads it whole."""
    d: Any = argparse.SUPPRESS if of_a_command else None
    bd: Any = argparse.SUPPRESS if of_a_command else False
    g = parser.add_argument_group(
        "options of every command; siftd --help has more" if of_a_command else "global options"
    )

    def said(text: str) -> str:
        return argparse.SUPPRESS if of_a_command else text

    for flag, dest, meta, help_txt in (
        ("--index", "index_path", "PATH", "Override index.db path"),
        ("--vault", "vault_dir", "PATH", "Override vault directory"),
        ("--annotations", "annotations_dir", "PATH", "Override annotations dir"),
        ("--accounts", "accounts_dir", "PATH", "Override the folder of accounts on a server"),
        ("--vectors", "vectors_dir", "PATH", "Override vectors directory"),
        ("--legacy-db", "legacy_db", "PATH", "Override legacy siftd.db path"),
        ("--config", "config_path", "PATH", "Go by this config file, and by no other"),
        ("--device", "device", "NAME", "Override local device name"),
    ):
        g.add_argument(flag, dest=dest, metavar=meta, default=d, help=said(help_txt))
    g.add_argument("--json", dest="out_json", action="store_true", default=bd, help="Emit JSON output")
    g.add_argument("--md", "--markdown", dest="out_md", action="store_true", default=bd, help="Emit Markdown output")
    g.add_argument("-q", "--quiet", action="store_true", default=bd, help=said("Print nothing when a command succeeds"))
    when = said("Print in colour: auto, where a terminal reads it and NO_COLOR is not set; always; or never")
    g.add_argument("--color", choices=("auto", "always", "never"), default=d or "auto", help=when)


def _build_parser(catalog: Faces) -> tuple[argparse.ArgumentParser, dict[str, Op]]:
    parser = argparse.ArgumentParser(
        prog="siftd",
        description="Personal LLM session capture, live inspection, search, and analytics.",
        epilog="For an agent: `siftd skill` says in a page how to find, read and tag.",
    )
    # harnesslog is what reads the logs, so its version says which kinds of record siftd knows.
    versions = f"siftd {__version__} (harnesslog {harnesslog.__version__})"
    parser.add_argument("--version", action="version", version=versions)
    _add_common_flags(parser, of_a_command=False)
    shared = argparse.ArgumentParser(add_help=False)
    _add_common_flags(shared, of_a_command=True)

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")
    ops_by_cmd: dict[str, Op] = {}
    for op in catalog.ops:
        aliases = _OP_ALIASES.get(op.name, ())
        sub = subparsers.add_parser(
            op.name,
            aliases=aliases,
            help=(op.doc.splitlines()[0] if op.doc else op.name),
            description=op.doc,
            parents=[shared],
        )
        if op.name == "tag":
            cli_tag.add_args(sub)
        elif op.name == "project":  # which also says things, as no other face of siftd does
            cli_project.add_arguments(sub)
        else:
            faceplate_cli.add_args(op, sub)
        if op.name != "tag" and any(p.name == "tag" for p in op.params):
            sub.add_argument("-l", dest="tag", action="append", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        if op.name == "show":
            sub.add_argument("--full", action="store_true", help="Print all of it, however long it is")
        ops_by_cmd[op.name] = op
        for alias in aliases:
            ops_by_cmd[alias] = op

    p_peek = subparsers.add_parser(
        "peek", help="Show the sessions that run now, from their logs, or follow one", parents=[shared]
    )
    p_peek.add_argument("session_id", nargs="?", help="Session ID, canonical ref, or prefix for detail/follow")
    p_peek.add_argument("-w", "--workspace", metavar="SUBSTR", help="Filter live sessions by workspace substring")
    p_peek.add_argument("--branch", metavar="SUBSTR", help="Filter live sessions by branch substring")
    p_peek.add_argument("--harness", metavar="NAME", help="Restrict live discovery to one harness")
    p_peek.add_argument("-n", "--limit", type=int, default=20, metavar="N", help="Maximum live sessions to list")
    p_peek.add_argument(
        "--all", dest="include_all", action="store_true", help="Include inactive sessions (no time window)"
    )
    p_peek.add_argument(
        "--exchanges", type=int, default=LAST_TURNS, metavar="N", help="Number of recent turns to display"
    )
    p_peek.add_argument("-f", "--follow", action="store_true", help="Follow a live session in real time")
    p_peek.add_argument("--from-end", action="store_true", help="Attach --follow at current end of file")
    p_peek.add_argument("--timeout", type=float, metavar="SECONDS", help="Stop --follow after SECONDS")
    p_peek.add_argument(
        "--poll-interval", type=float, default=0.5, metavar="SECONDS", help="Poll interval for --follow"
    )
    p_peek.add_argument("--last-response", action="store_true", help="Print only the last assistant response text")
    p_peek.add_argument("--last-prompt", action="store_true", help="Print only the last user prompt text")

    p_serve = subparsers.add_parser("serve", help="Run the web page and the HTTP JSON API", parents=[shared])
    p_serve.add_argument("--host", metavar="ADDR", help="Bind address (default: serve.host or 127.0.0.1)")
    p_serve.add_argument("--port", type=int, metavar="PORT", help="Listen port (default: serve.port or 8484)")
    p_serve.add_argument("--ui", metavar="DIR", help="Serve the web page in DIR and not the one in this siftd")
    p_serve.add_argument(
        "--ingest-every",
        type=float,
        metavar="MINUTES",
        help="Take in this machine's logs so often, 0 for never (default: serve.ingest_every, else 5, but never with "
        "sign-in, for a backup, or with --config or a store named here, such as --vault)",
    )
    p_serve.add_argument("--no-auth", action="store_true", help="Disable authentication middleware")
    p_serve.add_argument(
        "--unsafe-public-no-auth", action="store_true", help="Allow binding a public address without auth"
    )

    cli_config.add_parser(subparsers, shared)
    cli_auth.add_parser(subparsers, shared)
    cli_db.add_parser(subparsers, shared)
    cli_install.add_parsers(subparsers)

    p_mcp = subparsers.add_parser("mcp", help="Run the MCP stdio server", parents=[shared])
    p_mcp.add_argument("--read-only", action="store_true", help="Expose only read-only query tools")
    return parser, ops_by_cmd


def _opt_path(ns: argparse.Namespace, name: str) -> Path | None:
    val = getattr(ns, name, None)
    return Path(val).expanduser() if val else None


def _context_from_args(ns: argparse.Namespace) -> CallContext:
    return default_call_context(
        index_path=_opt_path(ns, "index_path"),
        vault_dir=_opt_path(ns, "vault_dir"),
        annotations_dir=_opt_path(ns, "annotations_dir"),
        accounts_dir=_opt_path(ns, "accounts_dir"),
        vectors_dir=_opt_path(ns, "vectors_dir"),
        legacy_db=_opt_path(ns, "legacy_db"),
        actor="cli",
        device=getattr(ns, "device", None),
        config_path=_opt_path(ns, "config_path"),
    )


def _environs() -> Iterator[Mapping[str, str]]:
    """The environment of this command, then of each process that started it, as far up as Linux shows them;
    on another system the first alone."""
    yield os.environ
    with contextlib.suppress(OSError):
        if os.readlink("/proc/self") != str(os.getpid()):
            return  # /proc of another PID namespace: the same numbers are other processes there
        pid = os.getppid()
        while pid:
            entries = (entry.partition(b"=") for entry in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"))
            yield {os.fsdecode(name): os.fsdecode(value) for name, _, value in entries}
            status = Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="replace")
            pid = int(status.partition("\nPPid:")[2].split()[0])


def _output_format(ns: argparse.Namespace) -> str:
    return "json" if getattr(ns, "out_json", False) else ("md" if getattr(ns, "out_md", False) else "terminal")


def _err(message: str, *, stderr: TextIO) -> None:
    stderr.write(f"error: {message}\n")
    stderr.flush()


def _run_peek(
    ns: argparse.Namespace, there: tuple[Harness, ...], *, stdout: TextIO, stderr: TextIO, use_ansi: bool
) -> int:
    if ns.last_response and ns.last_prompt:
        _err("--last-response and --last-prompt are mutually exclusive", stderr=stderr)
        return 2
    if ns.follow and (ns.last_response or ns.last_prompt):
        _err("--follow is mutually exclusive with --last-response and --last-prompt", stderr=stderr)
        return 2
    if ns.limit < 1 or ns.exchanges < 1:
        _err("--limit and --exchanges must be >= 1", stderr=stderr)
        return 2

    fmt, since_s = _output_format(ns), (None if ns.include_all else RECENT)
    if not ns.session_id and not ns.follow and not ns.last_response and not ns.last_prompt:
        sessions = list_live_sessions(
            there, limit=ns.limit, workspace=ns.workspace, branch=ns.branch, since_seconds=since_s
        )
        emit(sessions, fmt=fmt, stream=stdout, use_ansi=use_ansi)
        return 0

    if ns.session_id:
        try:
            found = find_live_session(ns.session_id, there)
        except AmbiguousSessionError as exc:
            _err(str(exc), stderr=stderr)
            return 1
        if found is None:
            _err(f"live session not found: {ns.session_id}", stderr=stderr)
            return 1
        harness, session = found
    else:
        sessions = list_live_sessions(there, limit=1, workspace=ns.workspace, branch=ns.branch, since_seconds=since_s)
        if not sessions:
            _err("no live sessions found", stderr=stderr)
            return 1
        session = sessions[0]
        harness = next(h for h in there if h.name == session.harness)

    if ns.last_response or ns.last_prompt:
        _sess, turns = read_live_session(harness, session.path, target_session_id=session.session_id)
        role = "assistant" if ns.last_response else "user"
        matched = [t.text for t in turns if t.role == role and t.text]
        if not matched:
            _err(f"no {role} text found in session {session.session_id}", stderr=stderr)
            return 1
        stdout.write(matched[-1] + "\n")
        stdout.flush()
        return 0

    if ns.follow:

        def on_turn(turn: FollowTurn) -> None:
            if fmt == "json":
                stdout.write(render_json(turn, indent=None) + "\n")
            elif fmt == "md":
                stdout.write(f"### {turn.role}\n\n{turn.text or ''}\n\n")
            else:
                print_rendered(render_follow_turn(turn), stream=stdout, use_ansi=use_ansi)
            stdout.flush()

        try:
            follow_live_session(
                harness,
                session.path,
                on_turn=on_turn,
                from_end=ns.from_end,
                poll_interval=ns.poll_interval,
                timeout=ns.timeout,
            )
        except ValueError as exc:
            _err(str(exc), stderr=stderr)
            return 2
        return 0

    sess, turns = read_live_session(harness, session.path, last_n=ns.exchanges, target_session_id=session.session_id)
    emit({"session": sess, "turns": turns}, fmt=fmt, stream=stdout, use_ansi=use_ansi)
    return 0


def serves_live(cfg: Mapping[str, Any], *, host: str, no_auth: bool, sign_in: bool) -> bool:
    """Whether the server reads this machine's running sessions: ``serve.live`` decides, else only a server without
    sign-in that nobody else can reach, or that is told to trust everybody who can.

    With sign-in (``[serve.auth]``) it takes ``serve.live = true``, on loopback too, where such a server stands behind
    a reverse proxy. It shows every session this machine runs, as it runs, to whoever may read: also projects nobody
    pushed, and a log does not say whose it is. Until siftd 1.0 it reads none either where the config of a 0.17 says no
    under the name the setting had there, ``serve.allow_live_endpoints``.
    """
    if (said := cfg.get("live")) is not None:
        return as_switch(said)
    if str(cfg.get("allow_live_endpoints", True)).strip().lower() not in ("true", "1", "yes", "on"):  # yes, to 0.17
        return False
    return not sign_in and (host in _LOOPBACK_HOSTS or no_auth)


def ingests_every(cfg: Mapping[str, Any], *, given: float | None, own_archive: bool) -> float:
    """After how many minutes the server takes in this machine's logs again, 0 for never: as ``--ingest-every`` says,
    or ``serve.ingest_every``. Unsaid it is 5 for this machine's ``own_archive``, and 0 for any other: a server that
    people sign in to holds what they push to it, a backup takes in nothing of its own, and whoever names a store on
    the command line, or a config, which says where the stores are, is looking at a copy, or trying something out. No
    real log is to get into that unasked.
    """
    every = given if given is not None else cfg.get("ingest_every", 5 if own_archive else 0)
    return as_minutes(every)


def _python(code: str, *given: str) -> list[str]:
    """The command that runs ``code`` of siftd's as another process, with the arguments ``given``. Told to stop, it
    clears away what it was making first."""
    stop = "signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))"
    return [sys.executable, "-P", "-c", f"import signal, sys; {stop}; {code}", *given]


def _siftd(ctx: CallContext, *command: str) -> list[str]:
    """The siftd ``command`` that does its work in the stores of ``ctx``, and says nothing unless it fails."""
    paths = {
        "--index": ctx.index_path,
        "--vault": ctx.vault_dir,
        "--annotations": ctx.annotations_dir,
        "--accounts": ctx.accounts_dir,
        "--vectors": ctx.vectors_dir,
        "--legacy-db": ctx.legacy_db,
        "--config": ctx.config_path,
        "--device": ctx.device,
    }
    given = [f"{flag}={value}" for flag, value in paths.items() if value is not None]
    run = "from siftd.cli import main; sys.exit(main())"
    return _python(run, *given, "--quiet", *command)


def _due_survey(ctx: CallContext) -> list[str]:
    """The command that surveys the atlas of the index anew where that is due."""
    run = "from pathlib import Path; from siftd.index.update import make_due_survey; make_due_survey(Path(sys.argv[1]))"
    return _python(run, str(ctx.index_path))


def _run_serve(
    ns: argparse.Namespace, ctx: CallContext, *, command: Sequence[str] | None = None, stderr: TextIO
) -> int:
    import uvicorn

    from siftd.peek.board import LiveBoard
    from siftd.serve.app import create_app
    from siftd.serve.auth import validate_auth_config
    from siftd.serve.origin import configured_hosts
    from siftd.serve.refresh import Refresher, Replaced
    from siftd.serve.ui_static import NO_PAGE, packaged_page
    from siftd.surface.live import LiveDesk

    cfg = load_serve_config(ctx.config_path)
    host = ns.host or str(cfg.get("host") or "127.0.0.1")
    auth_cfg = None if ns.no_auth else load_auth_config(ctx.config_path)
    if host not in _LOOPBACK_HOSTS and not auth_cfg and not ns.unsafe_public_no_auth:
        _err(
            (
                f"refusing to bind public address {host!r} with authentication disabled; configure [serve.auth] or "
                "pass --unsafe-public-no-auth"
            ),
            stderr=stderr,
        )
        return 2

    problems, port = [], 0
    try:
        port = as_port(ns.port if ns.port is not None else (cfg.get("port") or 8484))
    except ValueError as exc:
        problems.append(str(exc))
    if auth_cfg:
        try:
            validate_auth_config(auth_cfg)
        except ValueError as exc:
            problems.append(str(exc))
        if given_device_name(ns.device, path=ctx.config_path) is None:
            problems.append(
                "a server with sign-in needs a name that stays. What is tagged and erased on it is kept under that "
                f"name, and says who did it only while the server still has it; now it would be the host name, "
                f"{ctx.device!r}. Write name = {json.dumps(ctx.device)} under [device], or another, and keep it"
            )
    hosts: tuple[str, ...] = ()
    try:
        hosts = configured_hosts(cfg.get("hosts"))
    except ValueError as exc:
        problems.append(str(exc))
    every, live = 0.0, False
    own_archive = not (auth_cfg or in_backup(ctx.vault_dir) or any(_opt_path(ns, store) for store in _STORES))
    try:
        every = ingests_every(cfg, given=ns.ingest_every, own_archive=own_archive)
    except ValueError as exc:
        problems.append(f"ingest_every: {exc}")
    try:
        live = serves_live(cfg, host=host, no_auth=bool(ns.no_auth), sign_in=bool(auth_cfg))
    except ValueError as exc:
        problems.append(f"live: {exc}")
    if problems:
        for problem in problems:
            _err(f"invalid serve configuration: {problem}", stderr=stderr)
        return 2
    try:  # before anybody can push to a server whose disk is not there
        refuse_early(ctx.index_path)
        with contextlib.suppress(IndexBusyError):
            require_stores(
                ctx.index_path,
                vault_dir=ctx.vault_dir,
                annotations_dir=ctx.annotations_dir,
                accounts_dir=ctx.accounts_dir,
                legacy_db=ctx.legacy_db,
            )
    except (NotAnIndexError, StoresGoneError) as exc:
        _err(f"siftd serve does not start: {exc}", stderr=stderr)
        return 1

    ui_raw = ns.ui or cfg.get("ui_dir")
    ui_dir = Path(str(ui_raw)).expanduser() if ui_raw else packaged_page()
    replaced = Replaced(command) if command else None
    try:
        app = create_app(
            index_path=ctx.index_path,
            vault_dir=ctx.vault_dir,
            annotations_dir=ctx.annotations_dir,
            accounts_dir=ctx.accounts_dir,
            vectors_dir=ctx.vectors_dir,
            legacy_db=ctx.legacy_db,
            device=ctx.device,
            auth_config=auth_cfg,
            ui_dir=ui_dir,
            config_path=ctx.config_path,
            live=LiveDesk(LiveBoard(harnesses(ctx.config_path))) if live else None,
            refresher=Refresher(
                _siftd(ctx, "ingest", "--skip-capture", "--no-survey"),  # who waits for it waits for no new survey
                survey=_due_survey(ctx),
                capture=_siftd(ctx, "capture"),
                every=60 * every,
                at_start=True,
            ),
            replaced=replaced,
            names=(host, socket.gethostname(), *hosts),
        )
    except ValueError as exc:
        _err(f"invalid serve configuration: {exc}", stderr=stderr)
        return 2
    if auth_cfg and ctx.accounts_dir is not None:
        # Before anybody can tag: a tag set while there are no accounts stays behind when its session is somebody's.
        ctx.accounts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    if ui_dir is None:
        stderr.write(f"{NO_PAGE}\n")
    for left in no_such_keys(ctx.config_path):  # its own ingests say nothing
        stderr.write(f"{left.note}\n")
    stderr.write(f"siftd serve listening on http://{host}:{port}/\n")
    try:
        if sent := sent_to(resolve_embedder(ctx.config_path), texts=embeds_new(ctx.config_path)):
            stderr.write(f"{sent}\n")
    except ValueError as exc:  # its own ingests do not say that either
        stderr.write(f"nothing is made ready for search by meaning: {exc}\n")
    if every:
        often = "every minute" if every == 1 else f"every {every:g} minutes"
        stderr.write(f"taking in this machine's logs {often}; --ingest-every 0 turns that off\n")
    stderr.flush()
    uvicorn.run(app, host=host, port=port, log_level="info")
    if replaced is not None and replaced.by_another:
        # Not left to whoever minds the process: a service may be told to start it again only when it fails, and a
        # person in a terminal starts nothing.
        os.execv(replaced.command[0], replaced.command)
    return 0


def _as_it_was_typed() -> list[str]:
    """The command that this process was started with. It goes by the name of siftd, where it has one: behind that may
    be another one by now, with a Python of its own, and this one's gone."""
    if os.path.isfile(sys.argv[0]) and os.access(sys.argv[0], os.X_OK):
        return [os.path.abspath(sys.argv[0]), *sys.argv[1:]]
    return [sys.executable, *sys.orig_argv[1:]]


def _run_mcp(ns: argparse.Namespace, ctx: CallContext) -> int:
    run_mcp_stdio(
        index_path=ctx.index_path,
        vault_dir=ctx.vault_dir,
        annotations_dir=ctx.annotations_dir,
        accounts_dir=ctx.accounts_dir,
        vectors_dir=ctx.vectors_dir,
        legacy_db=ctx.legacy_db,
        device=ctx.device,
        config_path=ctx.config_path,
        read_only=bool(ns.read_only),
    )
    return 0


def _joined(argv: Sequence[str]) -> list[str]:
    """``argv`` with `--turns -1:+1` as one word: argparse takes a value that begins with a dash for an option."""
    args = list(argv)
    for at, arg in enumerate(args[:-1]):
        if arg == "--turns" and re.match(r"-\d", args[at + 1]):
            return [*args[:at], f"--turns={args[at + 1]}", *args[at + 2 :]]
    return args


def main(argv: list[str] | None = None, *, stdout: TextIO | None = None, stderr: TextIO | None = None) -> int:
    """Dispatch CLI commands (``capture``, ``erase``, ``ingest``/``rebuild``, ``doctor``, ``search``,
    ``query``, ``show``, ``project``, ``tag``/``annotate``, ``export``, ``stats``, ``peek``, ``serve``, ``auth``,
    ``db``, ``mcp``, ``config``, ``skill``, ``install``, ``upgrade``).

    Once nobody reads the output any more, as after `| head`, it ends without a word, with the code a shell gives a
    program that a closed pipe has ended; and so it does at Ctrl-C.
    """
    out, err = (stdout or sys.stdout), (stderr or sys.stderr)
    try:
        with journal.kept() if argv is None else contextlib.nullcontext():
            code = _dispatch(_joined(sys.argv[1:] if argv is None else argv), out, err, is_process=argv is None)
        if not out.closed:  # as the MCP server leaves it
            out.flush()  # here, and not when Python ends, which could only complain
        return code
    except BrokenPipeError:  # of the output: a command deals with any other pipe or connection itself
        nowhere = os.open(os.devnull, os.O_WRONLY)
        for stream in (out, err):
            os.dup2(nowhere, stream.fileno())  # for what is still to be flushed when Python ends
        return 128 + signal.SIGPIPE
    except KeyboardInterrupt:
        return 128 + signal.SIGINT


def _dispatch(args_list: list[str], out: TextIO, err: TextIO, *, is_process: bool) -> int:
    """Run the command. Only one that is its whole process may put another in its place, as a server does."""
    catalog = build_faces()
    parser, ops_by_cmd = _build_parser(catalog)
    if not args_list:
        parser.print_help(out)
        return 0

    def refused(why: str) -> int:
        """The log says it too of what would have changed the archive: a timer's line may have no other reader."""
        what = next((arg for arg in args_list if arg in ops_by_cmd or arg in cli_db.COMMANDS), None)
        if what is not None and (what not in ops_by_cmd or changes_the_archive(ops_by_cmd[what])):
            journal.not_begun(what, why)
        return 2

    try:
        ns, more = parser.parse_known_args(args_list)
        if ns.command == "tag" and not any(word.startswith("-") for word in more):
            ns.words += more  # argparse has done with the words at the first option: `siftd tag remove --current NAME`
        elif more:
            parser.error(f"unrecognized arguments: {' '.join(more)}")
    except SystemExit as exc:
        return refused(_UNKNOWN) if exc.code else 0
    if not ns.command:
        parser.print_help(out)
        return 0

    use_ansi = resolve_ansi(stream=out, force_color={"always": True, "never": False}.get(ns.color))
    config, makes_it = _opt_path(ns, "config_path"), getattr(ns, "config_command", None) in ("set", "path")
    if config is not None and not config.exists() and not makes_it:
        _err(f"there is no config at {config}, and --config says to go by it", stderr=err)
        return refused(f"there is no config at {config}")
    if ns.command == "config":
        return cli_config.run(ns, config, stdout=out, stderr=err)
    if ns.command in cli_install.COMMANDS:
        return cli_install.run(ns, stdout=out, stderr=err)
    try:
        if ns.command == "peek":
            there = harnesses(config, name=ns.harness)
        else:
            ctx = _context_from_args(ns)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError) as exc:
        _err(f"{config or config_file()} cannot be read: {exc}", stderr=err)
        return refused(f"{config or config_file()} cannot be read")
    except ValueError as exc:
        _err(str(exc), stderr=err)
        return refused("something in the config cannot be used")
    if ns.command == "peek":
        return _run_peek(ns, there, stdout=out, stderr=err, use_ansi=use_ansi)
    if ns.command == "auth":
        return cli_auth.run(ns, ctx.config_path, stdout=out, stderr=err)
    if ns.command == "serve":
        return _run_serve(ns, ctx, command=_as_it_was_typed() if is_process else None, stderr=err)
    if ns.command == "mcp":
        return _run_mcp(ns, ctx)

    line = Line(err)
    if not (ns.quiet or ns.out_json):
        ctx = replace(ctx, tell=line.tell, step=line.step if looks_on(err) else nobody)
    if ns.command == "db":
        return cli_db.run(ns, ctx, line, stdout=out, stderr=err)
    op = ops_by_cmd[ns.command]
    if getattr(ns, "current", False):
        ctx = replace(ctx, run_from=_environs())
    if (tagged := getattr(ns, "tagged_project", None)) is not None:
        ctx = replace(ctx, tagged_project=tagged)
    raw = {k: v for k, v in vars(ns).items() if k in op.names}
    if op.name == "tag":
        try:
            raw = cli_tag.asked(ns.words, current=ns.current, project=ns.tagged_project, force=ns.force)
        except ValueError as exc:
            _err(str(exc), stderr=err)
            return refused(_UNKNOWN)
    try:
        with line:
            answer = (
                cli_project.answer(ns, ctx)
                if op.name == "project"
                else faceplate_call(catalog, op, raw, source="text", caller=Caller("cli", ctx))
            )
    except Exception as exc:
        code = faceplate_cli.exit_code(catalog, exc)  # raises again what is no failure but a bug
        failure = exc if isinstance(exc, Failure) else catalog.translate(exc)
        _err(failure.message if failure is not None else str(exc), stderr=err)
        return code

    if ns.quiet and op.kind == "command":
        return 0
    fmt = _output_format(ns)
    if (
        op.name == "export"
        and fmt == "terminal"
        and isinstance(answer.data, dict)
        and isinstance(answer.data.get("content"), str)
    ):
        out.write(answer.data["content"] + "\n")
        out.flush()
        return 0
    if op.name == "show" and fmt == "terminal" and "conversation" in answer.data:
        said = answer.data["conversation"]
        asked = raw.keys() & {"at_turn", "around", "from_end", "turns"}
        part = bool(asked) or len(said["turns"]) < said.get("turn_count", 0)  # of an event, its turn alone
        print_rendered(
            render_show(said, part=part, full=ns.full, tools=raw.get("tools", False), around=raw.get("around") or ""),
            stream=out,
            use_ansi=use_ansi,
        )
        return 0
    emit(answer, fmt=fmt, op_name=op.name, stream=out, use_ansi=use_ansi)
    return 0


__all__ = ["main"]
