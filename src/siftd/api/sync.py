"""Sync local conversations with a remote siftd database.

Push wraps slice_database + transport (ssh pipe or local copy/merge).
Pull wraps remote send + local receive (the inverse).

SSH pushes stream the slice DB over stdin to ``siftd db receive``
on the remote. SSH pulls stream from ``siftd db send`` on the remote.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shlex
import shutil
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from siftd.domain.progress import ProgressSink

from siftd.dateparse import parse_date
from siftd.domain.sync import (
    SYNC_CAPABILITIES,  # noqa: F401 — re-exported for CLI
    SYNC_HEADER,
    SYNC_PROTOCOL_VERSION,
    PullResult,
    PushResult,
    SyncRemote,
    SyncStatus,
    parse_sync_header,
)
from siftd.errors import DriftError, SiftdError
from siftd.safecall import parse_json
from siftd.storage.push_receipts import PushReceipts
from siftd.storage.sqlite import remove_database

logger = logging.getLogger(__name__)


def __getattr__(name: str) -> Any:
    """Import the optional SSH dependency on first use.

    ``asyncssh`` pulls in its agent, public-key and crypto modules — ~73 ms of
    the CLI's import budget — for a transport most invocations never touch
    (ingest, search, query, show). Keeping it module-level here made every
    ``siftd`` start pay for it. The attribute stays reachable as
    ``siftd.api.sync.asyncssh`` (tests patch it), it is just resolved lazily.
    """
    if name == "asyncssh":
        import asyncssh as _asyncssh

        globals()["asyncssh"] = _asyncssh
        return _asyncssh
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


SYNC_HTTP_CHUNK_SIZE = 1024 * 1024  # 1 MiB
_WINDOW_SAFETY = 0.8  # size headroom: target each window at 80% of the cap


class SyncError(SiftdError):
    """Raised when a sync operation fails."""


class _PushProgress:
    """Emits ``ProgressEvent``\\s for the HTTP push window loop.

    A thin accumulator threaded down the (recursive) window machinery so the CLI
    can render a transfer bar. It centralises the one subtle bit: the windows
    *total* is dynamic — ``_post_window_with_bisect`` splits a window into
    sub-windows on HTTP 413, so the denominator grows mid-flight. Once any
    bisection has happened the fixed total is a lie, so the bar flips to the
    indeterminate sweep (``total=None``); until then it shows ``done/total``.
    The ``conversations``/``bytes`` tally counts up across windows either way.

    Within a window it reports the *phase* as the event message — ``slicing``,
    ``uploading 43%``, ``remote merging`` — because one window (local slice,
    upload, server-side merge) can take minutes, and a bar that only moves at
    window boundaries reads as a hang. Phase events are non-terminal (they ride
    the renderer's throttle); the renderer's heartbeat keeps the spinner turning
    in between.

    Emission is best-effort: a sink that raises must never break a push (the
    transport is the point, the bar is decoration), so ``_emit`` swallows.
    """

    def __init__(self, on_progress: ProgressSink | None, windows_total: int) -> None:
        self._sink = on_progress
        self._total = windows_total
        self._done = 0
        self._convs = 0
        self._bytes = 0
        self._bisected = False
        self._phase: str | None = None

    def _emit(self, *, terminal: bool, status: str = "progress") -> None:
        if self._sink is None:
            return
        from siftd.domain.progress import ByteCount, ProgressEvent

        try:
            self._sink(ProgressEvent(
                group="windows",
                index=self._done,
                total=None if self._bisected else self._total,
                tally={"conversations": self._convs, "bytes": ByteCount(self._bytes)},
                status=status,
                terminal=terminal,
                message=self._phase if status == "progress" else None,
            ))
        except Exception:  # noqa: BLE001 — a rendering fault must not fail the push
            self._sink = None  # stop trying after the first failure

    def start(self) -> None:
        """Paint the empty bar before the first window posts."""
        self._emit(terminal=True)

    def phase(self, text: str | None) -> None:
        """Report the current window's phase (``slicing`` / ``remote merging``)."""
        self._phase = text
        self._emit(terminal=False)

    def uploading(self, sent: int, size: int) -> None:
        """Report upload progress through the current window's slice."""
        pct = int(100 * sent / size) if size else 100
        self.phase(f"uploading {pct}%")

    def bisecting(self) -> None:
        """A window split on 413 — flip to the indeterminate sweep for the rest."""
        self._bisected = True
        self._emit(terminal=True)

    def window_done(self, conversations: int, size_bytes: int) -> None:
        """One top-level window finished; advance the count and tally."""
        self._done += 1
        self._convs += conversations
        self._bytes += size_bytes
        self._phase = None
        self._emit(terminal=True)

    def done(self) -> None:
        """All windows posted — emit the resolved (✓) frame.

        Without this the last event a push emits is a ``window_done`` (status
        ``progress``), so the bar deposited into scrollback resolves to a spinner
        at 100% rather than a check — pull already emits its own done. The fields
        match the final ``window_done`` (same index/total/tally), so the renderer
        just swaps the glyph.
        """
        self._emit(terminal=True, status="done")


class _PullProgress:
    """Emits ``ProgressEvent``\\s for a pull — one indeterminate sweep with phases.

    Pull transfers one streamed blob, so there is no honest denominator and no
    per-window tick; what it does have is a sequence of long stages, and the
    transports report them through :meth:`phase` (``connecting``, ``receiving``,
    ``merging``). Bytes received ride the tally as they grow, so even a long
    single-phase stretch shows motion.

    Best-effort, like ``_PushProgress``: a sink that raises is dropped rather
    than allowed to fail the transfer.
    """

    def __init__(self, sink: ProgressSink | None) -> None:
        self._sink = sink
        self._phase: str | None = None
        self._convs = 0
        self._bytes = 0

    def _emit(self, *, terminal: bool, status: str = "progress") -> None:
        if self._sink is None:
            return
        from siftd.domain.progress import ByteCount, ProgressEvent

        try:
            self._sink(ProgressEvent(
                group="pull", total=None, status=status, terminal=terminal,
                tally={"conversations": self._convs, "bytes": ByteCount(self._bytes)},
                message=self._phase if status == "progress" else None,
            ))
        except Exception:  # noqa: BLE001 — decoration must not fail the pull
            self._sink = None

    def phase(
        self, text: str | None, *, received: int | None = None, terminal: bool = False,
    ) -> None:
        """Report the current stage, optionally with the bytes received so far."""
        self._phase = text
        if received is not None:
            self._bytes = received
        self._emit(terminal=terminal)

    def done(self, conversations: int, size_bytes: int) -> None:
        """The transfer landed — the resolved (✓) frame with the final counts."""
        self._convs = conversations
        self._bytes = size_bytes
        self._emit(terminal=True, status="done")

    def failed(self) -> None:
        """The transfer raised — freeze the sweep with ✗ instead of mid-sweep."""
        self._emit(terminal=True, status="error")


def is_http_target(path: str) -> bool:
    """True if a sync target string is an HTTP(S) URL rather than a host:path pair.

    The one place that knows an HTTP remote stores its URL in ``path`` with
    ``host`` left ``None`` — callers outside this module (the CLI's ``db
    remote add``/``list``) reuse this instead of re-deriving the ``host is
    None`` heuristic, which can't tell "local path" from "URL remote" apart.
    """
    return path.startswith(("http://", "https://"))


def _is_http_remote(remote: SyncRemote) -> bool:
    """Check if remote uses HTTP transport (URL-based detection)."""
    return is_http_target(remote.path)


def _receive_or_sync_error(
    source: Path,
    target: Path,
    *,
    context: str = "Pull merge failed",
) -> None:
    """Call receive_database and convert known storage exceptions to SyncError.

    Re-raises SyncError unchanged. Wraps sqlite3.Error, ValueError,
    RuntimeError, and OSError (including FileNotFoundError, PermissionError)
    with context-specific messages, preserving exception chaining.
    """
    from siftd.api.receive import receive_database

    try:
        receive_database(source, target)
    except ValueError as e:
        raise SyncError(f"Pulled database is invalid: {e}") from e
    except (sqlite3.Error, RuntimeError, OSError, DriftError) as e:
        # DriftError: PreflightError/SchemaUpgradeRequiredError shed their
        # RuntimeError base (slice 5); keep wrapping them so callers get the
        # promised SyncError with merge context.
        raise SyncError(f"{context}: {e}") from e


def sync_push(
    db_path: Path,
    remote: SyncRemote,
    *,
    since: str | None = None,
    push_all: bool = False,
    workspace: str | None = None,
    tag: list[str] | None = None,
    no_tag: list[str] | None = None,
    owner: str | None = None,
    dry_run: bool = False,
    on_progress: ProgressSink | None = None,
) -> PushResult:
    """Push conversations to a remote database.

    Args:
        db_path: Path to the local siftd database.
        remote: The remote to push to.
        since: Only push conversations started after this date.
        push_all: Resend all matching conversations.
        workspace..owner: Filter kwargs (override remote config filters).
        dry_run: If True, slice and report but don't transfer.
        on_progress: Optional ``ProgressEvent`` sink for a live transfer bar.
            Only the HTTP transport (the windowed path) emits; SSH/local pushes
            are a single slice+merge with no per-window granularity to report.

    Returns:
        PushResult with stats.

    Raises:
        SyncError: On transport or merge failure.
        FileNotFoundError: If local database doesn't exist.
    """
    # Strategy "full" forces push_all
    if remote.strategy == "full":
        push_all = True

    # Merge CLI filters with remote config filters (CLI overrides config)
    filters = _merge_filters(remote, workspace=workspace, tag=tag,
                             no_tag=no_tag, owner=owner)

    current_sig = _filter_signature(filters)
    # Re-ingest replaces a conversation under a new ULID. Track exact revisions
    # received, so an old started_at or a write during transfer cannot hide one.
    from siftd.api.slice import check_slice_source, slice_conversation_ids

    check_slice_source(db_path)
    destination = remote.path if remote.host or _is_http_remote(remote) else str(Path(remote.path).resolve())
    scope = json.dumps([str(db_path.resolve()), remote.name, remote.host, destination, current_sig])
    receipts = PushReceipts(hashlib.sha256(scope.encode()).hexdigest()) if since is None else None
    new_local = not remote.host and not _is_http_remote(remote) and not Path(remote.path).exists()
    delivered = receipts.delivered() if receipts and not push_all and not new_local else set()
    if since or any(filters.values()):
        from painted import Fidelity

        from siftd.api.conversations import list_conversations

        matches = list_conversations(fidelity=Fidelity(), db_path=db_path, since=since, n=0, **filters)
        pending = [c.id for c in matches if c.id not in delivered]
    else:
        from contextlib import closing

        from siftd.storage.sqlite import open_database

        with closing(open_database(db_path, read_only=True, auto_upgrade=False)) as conn:
            rows = conn.execute("SELECT id FROM conversations ORDER BY id")
            pending = [row[0] for row in rows if row[0] not in delivered]

    if not pending:
        return PushResult(conversations=0, size_bytes=0, remote_name=remote.name,
                          remote_existed=not new_local, dry_run=dry_run)
    if _is_http_remote(remote):
        return _sync_push_http(db_path, remote, pending, receipts, current_sig, dry_run, on_progress)

    with tempfile.TemporaryDirectory(prefix="siftd-push-") as tmp:
        slice_path = Path(tmp) / "push-slice.db"
        copied, size_bytes = slice_conversation_ids(db_path, slice_path, pending)
        conversations = len(copied)

        if conversations == 0:
            return PushResult(
                conversations=0,
                size_bytes=0,
                remote_name=remote.name,
                remote_existed=True,
                dry_run=dry_run,
                last_push_updated=False,
            )

        if dry_run:
            return PushResult(
                conversations=conversations,
                size_bytes=size_bytes,
                remote_name=remote.name,
                remote_existed=True,
                dry_run=True,
                last_push_updated=False,
            )

        # Negotiate capabilities with the remote
        use_staged = False
        if remote.host:
            status = asyncio.run(_preflight_ssh(remote))
            if status is None:
                raise SyncError(
                    f"Could not negotiate sync capabilities with {remote.host}. "
                    f"Ensure siftd >= 0.6.3 is installed on the remote "
                    f"(needs 'db sync-status' command)."
                )
            if "staged" not in status.capabilities:
                caps = sorted(status.capabilities) if status.capabilities else []
                raise SyncError(
                    f"Remote {remote.host} does not support staged receive "
                    f"(capabilities: {caps}). Upgrade the remote's siftd."
                )
            use_staged = True
            remote_existed = asyncio.run(
                _push_ssh(remote, slice_path, staged=True),
            )
        else:
            remote_existed = _push_local(remote, slice_path, db_path)

    now = datetime.now(UTC).isoformat()
    last_push_updated = False
    if receipts is not None:
        if use_staged:
            # Staged: trigger processing, only advance cursor on confirmation.
            # If processing fails the data is safely staged on the remote;
            # not advancing the cursor means next push may resend (idempotent).
            processing_confirmed = False
            if remote.host:
                try:
                    asyncio.run(_process_remote_ssh(remote))
                    processing_confirmed = True
                except SyncError:
                    pass  # Data is staged; can be processed later

            if processing_confirmed:
                from siftd.config_sync import update_last_sent

                update_last_sent(remote.name, now,
                                 filter_signature=current_sig)
                last_push_updated = True
        else:
            # Blocking: record last_push only after confirmed merge
            from siftd.config_sync import update_last_push

            update_last_push(remote.name, now,
                             filter_signature=current_sig)
            last_push_updated = True

        if last_push_updated:
            receipts.record(copied, reset=not remote_existed and not use_staged)

    return PushResult(
        conversations=conversations,
        size_bytes=size_bytes,
        remote_name=remote.name,
        remote_existed=remote_existed,
        dry_run=False,
        last_push_updated=last_push_updated,
    )


def _normalized_cursor(cursor: str) -> str | None:
    """Normalize a stored pull cursor the same way argparse handles --since."""
    try:
        return parse_date(cursor)
    except ValueError:
        logger.warning(
            "Ignoring unparseable sync cursor %r — syncing from the beginning; "
            "the cursor is rewritten in a readable form when this run finishes.",
            cursor,
        )
        return None


def _filter_signature(filters: dict) -> str:
    """Compute a deterministic signature for an effective filter set.

    Returns a short hex digest. Empty string when no filters are active.
    Used to detect filter changes between sync runs so the cursor can be
    reset (avoiding silently skipping historical data).
    """
    normalized: dict = {}
    for k in sorted(filters):
        v = filters[k]
        if v is None:
            continue
        if isinstance(v, list):
            v = sorted(v)
        normalized[k] = v
    if not normalized:
        return ""
    payload = json.dumps(normalized, sort_keys=True).encode()
    return hashlib.sha256(payload).hexdigest()[:16]


def _merge_filters(
    remote: SyncRemote,
    *,
    workspace: str | None = None,
    tag: list[str] | None = None,
    no_tag: list[str] | None = None,
    owner: str | None = None,
) -> dict:
    """Merge CLI filter kwargs with remote config filters.

    CLI values override config values (replace, not intersect).
    Returns a dict suitable for passing as **kwargs to slice_database().
    """
    result: dict = {}
    cfg = remote.filters

    # For each filter: use CLI value if provided, else fall back to config
    result["workspace"] = workspace if workspace is not None else (cfg.workspace if cfg else None)
    result["tag"] = tag if tag is not None else (cfg.tag if cfg else None)
    result["no_tag"] = no_tag if no_tag is not None else (cfg.no_tag if cfg else None)
    result["owner"] = owner if owner is not None else (cfg.owner if cfg else None)

    return result


async def _push_ssh(
    remote: SyncRemote, slice_path: Path, *, staged: bool = False,
) -> bool:
    """Push via asyncssh to ``siftd db receive`` on the remote.

    Streams the slice DB over stdin in a single SSH connection:
        asyncssh.connect(host, **opts) -> conn.run(cmd, input=data)

    When *staged* is True, uses ``receive --stage --no-fts`` for a fast ACK.

    Returns whether the remote DB already existed (status != "created").
    """
    import asyncssh

    assert remote.host is not None

    remote_db = shlex.quote(remote.path)
    # `--no-fts` is a no-op on servers >= 0.12.2 and still saves an older
    # server a full index rebuild per push. `db receive` keeps accepting it
    # (hidden) for as long as clients send it; see cli/db.py.
    receive_cmd = f"siftd --db {remote_db} db receive --no-fts"
    if staged:
        receive_cmd += " --stage"

    hostname, connect_opts = _build_ssh_options(remote)

    from siftd.config_sync import get_sync_timeouts

    connect_timeout, command_timeout = get_sync_timeouts(remote.name, "ssh")

    if "connect_timeout" not in connect_opts:
        connect_opts["connect_timeout"] = connect_timeout

    slice_data = SYNC_HEADER + slice_path.read_bytes()

    try:
        async with asyncssh.connect(hostname, **connect_opts) as conn:
            result = await conn.run(
                receive_cmd, input=slice_data, encoding=None,
                timeout=command_timeout,
            )
    except asyncssh.PermissionDenied as e:
        raise SyncError(_friendly_os_error(remote.host, "Permission denied")) from e
    except asyncssh.ConnectionLost as e:
        raise SyncError(_friendly_os_error(remote.host, str(e))) from e
    except asyncssh.DisconnectError as e:
        raise SyncError(_friendly_os_error(remote.host, str(e))) from e
    except asyncssh.ChannelOpenError as e:
        raise SyncError(_friendly_os_error(remote.host, str(e))) from e
    except OSError as e:
        if isinstance(e, TimeoutError):
            raise SyncError(
                f"Push to {hostname} timed out after {command_timeout}s. "
                "The remote may be slow or unreachable."
            ) from e
        raise SyncError(_friendly_os_error(remote.host, str(e))) from e

    if result.returncode is not None and result.returncode != 0:
        stderr = (result.stderr.strip() if result.stderr else b"").decode()
        raise SyncError(_friendly_remote_error(remote.host, remote.path, stderr))

    stdout = (result.stdout.strip() if result.stdout else b"").decode()
    try:
        response = json.loads(stdout)
    except (json.JSONDecodeError, ValueError) as e:
        raise SyncError(
            f"Unexpected response from remote: {stdout!r}"
        ) from e

    return response.get("status") != "created"


def _parse_ssh_host(host: str) -> tuple[str, str | None]:
    """Parse ``user@host`` into (hostname, username).

    Returns (host, None) when there is no ``@``.
    """
    if "@" in host:
        username, hostname = host.rsplit("@", 1)
        return hostname, username
    return host, None


def _build_ssh_options(remote: SyncRemote) -> tuple[str, dict[str, Any]]:
    """Build asyncssh connect kwargs from config for this remote.

    Parses ``user@host`` from ``remote.host`` and sets ``username`` unless
    an explicit username is already configured in ``[sync.remotes.<name>.ssh]``.

    Returns (hostname, connect_opts) so callers pass the bare hostname to
    ``asyncssh.connect()``.
    """
    from siftd.config_sync import get_ssh_connect_kwargs

    opts = get_ssh_connect_kwargs(remote.name)

    hostname = remote.host or ""
    if remote.host:
        hostname, parsed_user = _parse_ssh_host(remote.host)
        if parsed_user and "username" not in opts:
            opts["username"] = parsed_user

    return hostname, opts


async def _process_remote_ssh(remote: SyncRemote) -> None:
    """Trigger ``siftd db process`` on the remote to merge staged payloads."""
    import asyncssh

    assert remote.host is not None

    remote_db = shlex.quote(remote.path)
    cmd = f"siftd --db {remote_db} db process"

    hostname, connect_opts = _build_ssh_options(remote)

    from siftd.config_sync import get_sync_timeouts

    connect_timeout, command_timeout = get_sync_timeouts(remote.name, "ssh")
    if "connect_timeout" not in connect_opts:
        connect_opts["connect_timeout"] = connect_timeout

    try:
        async with asyncssh.connect(hostname, **connect_opts) as conn:
            result = await conn.run(cmd, encoding="utf-8", timeout=command_timeout)
    except Exception as e:
        raise SyncError(f"Remote process failed: {e}") from e

    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        raise SyncError(f"Remote process failed: {stderr}")


def _friendly_os_error(host: str, message: str) -> str:
    """Map common OS/SSH errors to user-friendly messages."""
    if "Connection refused" in message:
        return f"Cannot connect to {host}. Is the host running and accepting SSH?"
    if "Permission denied" in message:
        return f"SSH authentication failed for {host}. Check your SSH key or credentials."
    if "Could not resolve" in message or re.search(r"Name.*not known", message):
        return f"Cannot resolve hostname '{host}'. Check the remote address."
    return f"SSH failed for {host}: {message}"


def _friendly_remote_error(host: str, path: str, stderr: str) -> str:
    """Map remote stderr to user-friendly messages."""
    # SSH-level errors (binary missing on remote)
    if "command not found" in stderr or "No such file" in stderr:
        return f"siftd is not installed on {host}. Install with: uv tool install siftd (or pipx install siftd)"

    # Try parsing structured JSON error from cmd_db_receive
    err = parse_json(stderr)
    if isinstance(err, dict):
        error_type = err.get("error_type", "")
        error_msg = err.get("error", stderr)
        if error_type == "database_locked":
            return (
                f"Remote database is locked. Another process may be using "
                f"{path} on {host}. Wait and retry."
            )
        return f"Remote error: {error_msg}"

    # Fall back to first line of raw stderr
    first_line = stderr.split("\n", 1)[0]
    return f"Remote error on {host}: {first_line}"


def _friendly_http_push_error(resp) -> str:
    """Map a failed HTTP push response to a user-friendly message.

    The serve push route returns {error, error_type} on client-fixable failures
    (invalid source, schema mismatch, locked DB). Surface that instead of the
    bare status code so the cause is actionable — a version-mismatched member
    used to fail every push with an opaque "HTTP 500".
    """
    status = resp.status_code
    try:
        body = resp.json()
    except Exception:
        body = None
    if isinstance(body, dict) and body.get("error"):
        error_type = body.get("error_type", "")
        msg = body["error"]
        if error_type == "database_locked":
            return "Remote database is locked; another push may be in progress. Retry shortly."
        if error_type == "schema_mismatch":
            return (
                f"Schema mismatch with the server: {msg}. "
                "Upgrade both client and server to the same version."
            )
        if error_type == "invalid_source":
            return f"Server rejected the slice as invalid: {msg}"
        return f"Push rejected by server (HTTP {status}): {msg}"
    return f"Push failed: HTTP {status}"


# ---------------------------------------------------------------------------
# Pre-flight capability negotiation
# ---------------------------------------------------------------------------


async def _preflight_ssh(remote: SyncRemote) -> SyncStatus | None:
    """Query receiver capabilities via SSH. Returns None if unsupported."""
    import asyncssh

    assert remote.host is not None

    remote_db = shlex.quote(remote.path)
    cmd = f"siftd --db {remote_db} db sync-status"

    hostname, connect_opts = _build_ssh_options(remote)

    from siftd.config_sync import get_sync_timeouts

    connect_timeout, _ = get_sync_timeouts(remote.name, "ssh")
    if "connect_timeout" not in connect_opts:
        connect_opts["connect_timeout"] = connect_timeout

    try:
        async with asyncssh.connect(hostname, **connect_opts) as conn:
            result = await conn.run(cmd, encoding="utf-8", timeout=connect_timeout)
    except Exception:
        return None

    if result.returncode != 0:
        return None

    try:
        data = json.loads(result.stdout.strip())
        return SyncStatus.from_json(data)
    except (json.JSONDecodeError, ValueError, TypeError):
        return None


def _preflight_http(remote: SyncRemote) -> SyncStatus | None:
    """Query receiver capabilities via HTTP. Returns None if unsupported."""
    import httpx

    from siftd.api.auth import resolve_sync_bearer
    from siftd.config_sync import get_sync_remote, get_sync_timeouts

    remote_cfg = get_sync_remote(remote.name)
    auth = remote_cfg.get("auth") if remote_cfg else None
    headers: dict[str, str] = {}
    token, _src = resolve_sync_bearer(auth)
    if token:
        headers["Authorization"] = f"Bearer {token}"

    url = remote.path.rstrip("/") + "/api/v1/sync/status"
    connect_timeout, _ = get_sync_timeouts(remote.name, "http")

    try:
        with httpx.Client(timeout=connect_timeout) as client:
            resp = client.get(url, headers=headers)
            resp.raise_for_status()
        return SyncStatus.from_json(resp.json())
    except Exception:
        return None


def _push_local(remote: SyncRemote, slice_path: Path, db_path: Path) -> bool:
    """Push to a local path. Returns whether the remote DB existed."""
    target = Path(remote.path)
    remote_existed = target.exists()

    if not remote_existed:
        # First push: copy the slice directly
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(slice_path, target)
        return False

    # Subsequent push: merge into the existing DB
    from siftd.api.merge import merge_database

    try:
        merge_database(
            target_db=target,
            source_path=slice_path,
        )
    except (RuntimeError, FileNotFoundError, DriftError) as e:
        # DriftError: see sync_pull_merge — preserves the SyncError wrap for
        # the shed classes.
        raise SyncError(f"Local merge failed: {e}") from e

    return True


def _count_conversations(db_path: Path) -> int:
    """Total conversation count, for the whole-db per-conv byte estimate.

    Cheap COUNT(*) used to size windows for a delta push, where the slice file
    carries only part of the db so ``db_size / len(slice)`` would overestimate.
    """
    from siftd.storage import open_database

    conn = open_database(db_path, read_only=True)
    try:
        return conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    finally:
        conn.close()


def _push_slice_http(
    client: Any,
    url: str,
    headers: dict[str, str],
    slice_path: Path,
    progress: _PushProgress | None = None,
) -> Any:
    """Stream-POST a pre-built slice file. Returns the httpx Response.

    Raises SyncError on ConnectError; callers check status_code for 4xx/5xx.
    With ``progress``, reports upload percentage per chunk and flips to
    ``remote merging`` once the body is fully sent (the server is then working
    on it — the wait that otherwise looks like a hang).
    """
    import httpx

    file_size = slice_path.stat().st_size

    def _body_iter():
        sent = 0
        with slice_path.open("rb") as fh:
            while True:
                chunk = fh.read(SYNC_HTTP_CHUNK_SIZE)
                if not chunk:
                    break
                yield chunk
                sent += len(chunk)
                if progress is not None:
                    progress.uploading(sent, file_size)
        if progress is not None:
            progress.phase("remote merging")

    try:
        return client.post(
            url,
            content=_body_iter(),
            headers={
                **headers,
                "Content-Type": "application/octet-stream",
                "Content-Length": str(file_size),
            },
        )
    except httpx.ConnectError as e:
        raise SyncError(f"Cannot connect to push endpoint: {e}") from e


def _sum_owned(a: int | None, b: int | None) -> int | None:
    """Combine per-window owned counts, preserving "not reported" (None).

    A window with no push (0 conversations) or a server that doesn't report
    ownership yields None; summing must not coerce that to 0, or the CLI would
    print a fake "0 owned" suffix. None + None stays None; otherwise None
    contributes nothing to the sum.
    """
    if a is None:
        return b
    if b is None:
        return a
    return a + b


def _post_window_with_bisect(
    url: str,
    headers: dict[str, str],
    client: Any,
    db_path: Path,
    revisions: list[str],
    receipts: PushReceipts | None,
    token_source: str | None = None,
    progress: _PushProgress | None = None,
) -> tuple[bool, int, int, int | None]:
    """Slice a batch of conversation revisions, POST it, and bisect on 413.

    Returns (remote_existed, conversations, size_bytes, owned). ``owned`` is
    the server-stamped ownership count when the response carries it
    (authenticated push to a server that reports it), else None — never 0,
    so callers can distinguish "not reported" from "zero owned".
    Only 413 triggers bisection; other HTTP errors raise SyncError immediately.
    A 401 on a refreshable ("device-code") token triggers one gated refresh +
    retry before any bisection, so the refreshed bearer propagates into the
    recursive sub-window posts (which close over the rebound ``headers``).
    """
    import httpx

    from siftd.api.slice import slice_conversation_ids

    with tempfile.TemporaryDirectory(prefix="siftd-push-") as tmp:
        slice_path = Path(tmp) / "push-slice.db"
        if progress is not None:
            progress.phase("slicing")
        copied, size_bytes = slice_conversation_ids(db_path, slice_path, revisions)
        conversations = len(copied)

        if conversations == 0:
            return True, 0, 0, None

        resp = _push_slice_http(client, url, headers, slice_path, progress)

        if resp.status_code == 401 and token_source:
            from siftd.api.auth import refresh_bearer_after_401

            rejected = headers.get("Authorization", "").removeprefix("Bearer ")
            new_token = refresh_bearer_after_401(rejected, token_source) if rejected else None
            if new_token:
                headers = {**headers, "Authorization": f"Bearer {new_token}"}
                resp = _push_slice_http(client, url, headers, slice_path, progress)

        if resp.status_code == 413:
            if conversations == 1:
                raise SyncError(
                    "A single conversation exceeds the remote's body size limit "
                    "and cannot be split."
                )
            # The work just grew: this window splits into sub-windows, so the
            # fixed windows-total no longer holds. Flip the bar to the sweep.
            if progress is not None:
                progress.bisecting()
            mid = conversations // 2
            lo_existed, lo_convs, lo_bytes, lo_owned = _post_window_with_bisect(
                url, headers, client, db_path, copied[:mid], receipts, token_source, progress,
            )
            _, hi_convs, hi_bytes, hi_owned = _post_window_with_bisect(
                url, headers, client, db_path, copied[mid:], receipts, token_source, progress,
            )
            return (
                lo_existed,
                lo_convs + hi_convs,
                lo_bytes + hi_bytes,
                _sum_owned(lo_owned, hi_owned),
            )

        try:
            resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            raise SyncError(_friendly_http_push_error(resp)) from e

        body = resp.json()
        if receipts is not None:
            receipts.record(copied)
        owned = body.get("owned")
        return (
            body.get("status") != "created",
            conversations,
            size_bytes,
            owned if isinstance(owned, int) else None,
        )


def _sync_push_http(
    db_path: Path,
    remote: SyncRemote,
    pending: list[str],
    receipts: PushReceipts | None,
    current_sig: str,
    dry_run: bool,
    on_progress: ProgressSink | None = None,
) -> PushResult:
    """Full HTTP push: preflight, windowing, per-window POST, cursor advance."""
    import httpx

    from siftd.api.auth import resolve_sync_bearer
    from siftd.config_sync import get_sync_remote, get_sync_timeouts

    http_status = _preflight_http(remote)
    if http_status is None:
        logger.warning(
            "HTTP sync preflight unavailable for %s; falling back to legacy push",
            remote.name,
        )
    elif http_status.protocol_version > SYNC_PROTOCOL_VERSION:
        raise SyncError(
            f"Remote sync protocol is newer than local "
            f"(remote: {http_status.protocol_version}, local: {SYNC_PROTOCOL_VERSION}); "
            "upgrade local siftd."
        )

    batch_size = len(pending)
    if http_status and http_status.max_body_size is not None:
        bytes_per_conv = db_path.stat().st_size / max(_count_conversations(db_path), 1)
        target_bytes = http_status.max_body_size * _WINDOW_SAFETY
        batch_size = max(1, int(target_bytes / max(bytes_per_conv, 1)))
    batches = [pending[i:i + batch_size] for i in range(0, len(pending), batch_size)]

    if dry_run:
        from siftd.api.slice import slice_conversation_ids

        with tempfile.TemporaryDirectory(prefix="siftd-dry-") as tmp:
            copied, size_bytes = slice_conversation_ids(db_path, Path(tmp) / "push-slice.db", pending)
        return PushResult(
            conversations=len(copied),
            size_bytes=size_bytes,
            remote_name=remote.name,
            remote_existed=True,
            dry_run=True,
            last_push_updated=False,
            windows=len(batches),
        )

    remote_cfg = get_sync_remote(remote.name)
    auth = remote_cfg.get("auth") if remote_cfg else None
    headers: dict[str, str] = {}
    token, token_source = resolve_sync_bearer(auth)
    if token:
        headers["Authorization"] = f"Bearer {token}"

    url = remote.path.rstrip("/") + "/api/v1/push"
    connect_timeout, command_timeout = get_sync_timeouts(remote.name, "http")

    total_conversations = 0
    total_size_bytes = 0
    total_owned: int | None = None
    remote_existed = True
    now = datetime.now(UTC).isoformat()

    progress = _PushProgress(on_progress, len(batches))
    progress.start()

    with httpx.Client(
        timeout=httpx.Timeout(
            connect=connect_timeout,
            read=command_timeout,
            write=command_timeout,
            pool=connect_timeout,
        ),
    ) as client:
        for win_idx, revisions in enumerate(batches):
            win_existed, win_convs, win_bytes, win_owned = _post_window_with_bisect(
                url=url,
                headers=headers,
                client=client,
                db_path=db_path,
                revisions=revisions,
                receipts=receipts,
                token_source=token_source,
                progress=progress,
            )
            if win_idx == 0:
                remote_existed = win_existed
            total_conversations += win_convs
            total_size_bytes += win_bytes
            total_owned = _sum_owned(total_owned, win_owned)
            progress.window_done(win_convs, win_bytes)

            if receipts is not None and win_convs > 0:
                from siftd.config_sync import update_last_push

                update_last_push(remote.name, now, filter_signature=current_sig)

    progress.done()  # resolve the bar to ✓ now that every window has posted

    last_push_updated = receipts is not None and total_conversations > 0
    return PushResult(
        conversations=total_conversations,
        size_bytes=total_size_bytes,
        remote_name=remote.name,
        remote_existed=remote_existed,
        dry_run=False,
        last_push_updated=last_push_updated,
        windows=len(batches),
        owned=total_owned,
    )


# ---------------------------------------------------------------------------
# Pull
# ---------------------------------------------------------------------------


def sync_pull(
    db_path: Path,
    remote: SyncRemote,
    *,
    since: str | None = None,
    pull_all: bool = False,
    workspace: str | None = None,
    tag: list[str] | None = None,
    no_tag: list[str] | None = None,
    owner: str | None = None,
    dry_run: bool = False,
    on_progress: ProgressSink | None = None,
) -> PullResult:
    """Pull conversations from a remote database.

    Args:
        db_path: Path to the local siftd database.
        remote: The remote to pull from.
        since: Only pull conversations started after this date.
        pull_all: Pull all conversations (ignore last_pull).
        workspace..owner: Filter kwargs (override remote config filters).
        dry_run: If True, query remote but don't merge locally.
        on_progress: Optional ``ProgressEvent`` sink for a live transfer bar.
            Pull is a single streamed transfer (no windowing), so this brackets
            it with one indeterminate (sweep) bar that resolves to the count.

    Returns:
        PullResult with stats.

    Raises:
        SyncError: On transport or merge failure.
    """
    # Strategy "full" forces pull_all
    if remote.strategy == "full" and not pull_all:
        pull_all = True

    # Merge CLI filters with remote config filters
    filters = _merge_filters(remote, workspace=workspace, tag=tag,
                             no_tag=no_tag, owner=owner)

    current_sig = _filter_signature(filters)
    effective_since = _resolve_pull_since(since, pull_all, remote, current_sig)
    should_update_last_pull = since is None

    # Pull has no per-window granularity (one streamed blob), so it is one
    # indeterminate sweep that resolves to the count — but the sweep alone said
    # nothing about *which* minutes-long stage was running. The transports now
    # report their phase (connecting / receiving / merging), which is the only
    # honest progress a single streamed transfer has. Best-effort: a rendering
    # fault must not break the transfer (mirrors _PushProgress._emit).
    progress = _PullProgress(on_progress)

    progress.phase("connecting", terminal=True)
    try:
        if _is_http_remote(remote):
            conversations, size_bytes = _pull_http(
                remote, db_path, effective_since, filters, dry_run, progress,
            )
        elif remote.host:
            conversations, size_bytes = asyncio.run(
                _pull_ssh(remote, db_path, effective_since, filters, dry_run, progress)
            )
        else:
            conversations, size_bytes = _pull_local(
                remote, db_path, effective_since, filters, dry_run, progress,
            )
    except Exception:
        progress.failed()
        raise
    progress.done(conversations, size_bytes)

    if conversations == 0:
        return PullResult(
            conversations=0,
            size_bytes=0,
            remote_name=remote.name,
            dry_run=dry_run,
            last_pull_updated=False,
        )

    last_pull_updated = False
    if should_update_last_pull and not dry_run:
        from siftd.config_sync import update_last_pull

        now = datetime.now(UTC).isoformat()
        update_last_pull(remote.name, now,
                         filter_signature=current_sig)
        last_pull_updated = True

    return PullResult(
        conversations=conversations,
        size_bytes=size_bytes,
        remote_name=remote.name,
        dry_run=dry_run,
        last_pull_updated=last_pull_updated,
    )


def _resolve_pull_since(
    explicit: str | None,
    pull_all: bool,
    remote: SyncRemote,
    current_filter_sig: str = "",
) -> str | None:
    """Determine the effective --since value for pull.

    Priority: explicit flag > pull_all (None) > last_pull > None (all).
    Resets cursor when filter signature changes.
    """
    if explicit is not None:
        return explicit
    if pull_all:
        return None

    cursor = remote.last_pull
    if cursor is None:
        return None

    if current_filter_sig != (remote.last_pull_filters or ""):
        return None  # filters changed → full sync

    return _normalized_cursor(cursor)


async def _pull_ssh(
    remote: SyncRemote,
    local_db: Path,
    since: str | None,
    filters: dict,
    dry_run: bool,
    progress: _PullProgress | None = None,
) -> tuple[int, int]:
    """Pull via asyncssh by running ``siftd db send`` on the remote.

    Streams the remote slice DB over stdout:
        asyncssh.connect(host, **opts) -> conn.run(send_cmd)

    Returns (conversations, size_bytes).
    """
    import asyncssh

    assert remote.host is not None

    remote_db = shlex.quote(remote.path)
    send_cmd = f"siftd --db {remote_db} db send --no-fts"
    if since is not None:
        send_cmd += f" --since {shlex.quote(since)}"
    workspace = filters.get("workspace")
    if workspace is not None:
        send_cmd += f" -w {shlex.quote(workspace)}"
    for t in filters.get("tag") or []:
        send_cmd += f" --tag {shlex.quote(t)}"
    for t in filters.get("no_tag") or []:
        send_cmd += f" --no-tag {shlex.quote(t)}"
    owner = filters.get("owner")
    if owner is not None:
        send_cmd += f" --owner {shlex.quote(owner)}"

    progress = progress or _PullProgress(None)
    hostname, connect_opts = _build_ssh_options(remote)

    from siftd.config_sync import get_sync_timeouts

    connect_timeout, command_timeout = get_sync_timeouts(remote.name, "ssh")

    if "connect_timeout" not in connect_opts:
        connect_opts["connect_timeout"] = connect_timeout

    try:
        progress.phase(f"connecting to {hostname}", terminal=True)
        async with asyncssh.connect(hostname, **connect_opts) as conn:
            # One await covers the remote slice and the whole transfer: asyncssh's
            # run() exposes no byte-level granularity, so the phase is the
            # feedback and the renderer's heartbeat keeps it moving.
            progress.phase("receiving", terminal=True)
            result = await conn.run(
                send_cmd, encoding=None, timeout=command_timeout,
            )
    except asyncssh.PermissionDenied as e:
        raise SyncError(_friendly_os_error(remote.host, "Permission denied")) from e
    except asyncssh.ConnectionLost as e:
        raise SyncError(_friendly_os_error(remote.host, str(e))) from e
    except asyncssh.DisconnectError as e:
        raise SyncError(_friendly_os_error(remote.host, str(e))) from e
    except asyncssh.ChannelOpenError as e:
        raise SyncError(_friendly_os_error(remote.host, str(e))) from e
    except OSError as e:
        if isinstance(e, TimeoutError):
            raise SyncError(
                f"Pull from {hostname} timed out after {command_timeout}s. "
                "The remote may be slow or unreachable."
            ) from e
        raise SyncError(_friendly_os_error(remote.host, str(e))) from e

    if result.returncode is not None and result.returncode != 0:
        stderr = (result.stderr.strip() if result.stderr else b"").decode()
        raise SyncError(_friendly_remote_error(remote.host, remote.path, stderr))

    # Parse metadata from stderr (JSON line from db send)
    stderr_text = (result.stderr.strip() if result.stderr else b"").decode()
    meta = _parse_send_metadata(stderr_text)
    conversations = meta.get("conversations", 0)

    if conversations == 0:
        return 0, 0

    # stdout is binary DB data (encoding=None gives us bytes directly).
    # Strip the protocol header if present; validate version.
    raw_bytes = result.stdout or b""
    remote_version = parse_sync_header(raw_bytes)
    if remote_version is not None:
        if remote_version > SYNC_PROTOCOL_VERSION:
            raise SyncError(
                f"Remote {hostname} uses sync protocol version {remote_version}, "
                f"max supported locally is {SYNC_PROTOCOL_VERSION}. "
                "Upgrade the local installation."
            )
        raw_bytes = raw_bytes[8:]

    size_bytes = len(raw_bytes)
    progress.phase("received", received=size_bytes)

    if dry_run:
        return conversations, size_bytes

    # Write to temp file and merge into local DB
    with tempfile.NamedTemporaryFile(
        prefix="siftd-pull-", suffix=".db", delete=False,
    ) as tmp:
        tmp_path = Path(tmp.name)

    try:
        tmp_path.write_bytes(raw_bytes)
        progress.phase("merging", terminal=True)
        _receive_or_sync_error(tmp_path, local_db)
        return conversations, size_bytes
    finally:
        remove_database(tmp_path)


def _pull_local(
    remote: SyncRemote,
    local_db: Path,
    since: str | None,
    filters: dict,
    dry_run: bool,
    progress: _PullProgress | None = None,
) -> tuple[int, int]:
    """Pull from a local-path remote. Returns (conversations, size_bytes)."""
    source = Path(remote.path)
    if not source.exists():
        raise SyncError(f"Remote database not found: {source}")

    from siftd.api.slice import slice_database

    progress = progress or _PullProgress(None)
    with tempfile.TemporaryDirectory(prefix="siftd-pull-") as tmp:
        slice_path = Path(tmp) / "pull-slice.db"
        progress.phase("slicing the remote database", terminal=True)
        result = slice_database(
            source_db=source,
            target_path=slice_path,
            since=since,
            rebuild_fts=False,
            **filters,
        )

        conversations = result["conversations"]
        size_bytes = result["size_bytes"]

        if conversations == 0:
            return 0, 0

        if dry_run:
            return conversations, size_bytes

        progress.phase("merging", received=size_bytes, terminal=True)
        _receive_or_sync_error(slice_path, local_db)
        return conversations, size_bytes


def _pull_http(
    remote: SyncRemote,
    local_db: Path,
    since: str | None,
    filters: dict,
    dry_run: bool,
    progress: _PullProgress | None = None,
) -> tuple[int, int]:
    """Pull via HTTP GET from remote /api/v1/pull endpoint.

    Returns (conversations, size_bytes).
    """
    import httpx

    from siftd.api.auth import resolve_sync_bearer
    from siftd.config_sync import get_sync_remote

    progress = progress or _PullProgress(None)
    remote_cfg = get_sync_remote(remote.name)
    auth = remote_cfg.get("auth") if remote_cfg else None
    headers: dict[str, str] = {}
    token, _src = resolve_sync_bearer(auth)
    if token:
        headers["Authorization"] = f"Bearer {token}"

    url = remote.path.rstrip("/") + "/api/v1/pull"
    params: dict[str, Any] = {}
    if dry_run:
        params["dry_run"] = "1"
    if since is not None:
        params["since"] = since
    workspace = filters.get("workspace")
    if workspace is not None:
        params["workspace"] = workspace
    owner = filters.get("owner")
    if owner is not None:
        params["owner"] = owner
    tag = filters.get("tag")
    if tag:
        params["tag"] = tag
    no_tag = filters.get("no_tag")
    if no_tag:
        params["no_tag"] = no_tag

    from siftd.config_sync import get_sync_timeouts

    connect_timeout, command_timeout = get_sync_timeouts(remote.name, "http")

    try:
        with httpx.Client(
            timeout=httpx.Timeout(
                connect=connect_timeout,
                read=command_timeout,
                write=command_timeout,
                pool=connect_timeout,
            ),
        ) as client:
            progress.phase(f"connecting to {remote.path}", terminal=True)
            with client.stream("GET", url, params=params, headers=headers) as resp:
                resp.raise_for_status()
                conversations = int(resp.headers.get("X-Siftd-Conversations", 0))
                if conversations == 0:
                    return 0, 0

                if dry_run:
                    estimated_size = int(resp.headers.get("X-Siftd-Estimated-Size", 0))
                    return conversations, estimated_size

                tmp_path: Path | None = None
                try:
                    with tempfile.NamedTemporaryFile(
                        prefix="siftd-pull-http-", suffix=".db", delete=False,
                    ) as tmp:
                        tmp_path = Path(tmp.name)
                        size_bytes = 0
                        # The one place a pull has real byte-level progress. These
                        # events are non-terminal, so they ride the renderer's
                        # throttle instead of forcing a paint per MiB.
                        for chunk in resp.iter_bytes(chunk_size=SYNC_HTTP_CHUNK_SIZE):
                            tmp.write(chunk)
                            size_bytes += len(chunk)
                            progress.phase("receiving", received=size_bytes)

                    progress.phase("merging", received=size_bytes, terminal=True)
                    _receive_or_sync_error(tmp_path, local_db)
                    return conversations, size_bytes
                finally:
                    if tmp_path:
                        remove_database(tmp_path)
    except httpx.HTTPStatusError as e:
        raise SyncError(f"Pull from {remote.path} failed: HTTP {e.response.status_code}") from e
    except httpx.ConnectError as e:
        raise SyncError(f"Cannot connect to {remote.path}: {e}") from e


def _parse_send_metadata(stderr_text: str) -> dict:
    """Parse the JSON metadata line from ``siftd db send`` stderr."""
    # db send writes a single JSON line to stderr
    for line in reversed(stderr_text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            result = parse_json(line)
            if isinstance(result, dict):
                return result
    return {}
