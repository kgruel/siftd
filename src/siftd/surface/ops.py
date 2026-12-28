"""``faceplate.Op`` and ``faceplate.Faces`` declarations for siftd's shared command/query surface."""

from __future__ import annotations

import contextlib
import errno
import functools
import json
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from faceplate import (
    Answer,
    Arg,
    BadInput,
    Caller,
    Faces,
    Failure,
    NotFound,
    Op,
    Remainder,
    Unavailable,
    command,
    query,
)
from ftsvec import Embedder, EmbedderUnavailable
from harnesslog import AdapterParseError, Harness
from harnesslog.decoders import HARNESSES
from rawcask import Address, Reader, Vault, VaultError, normalize_device

from siftd import paths as siftd_paths
from siftd.capture import vault as capture_vault
from siftd.capture.exchange import Store
from siftd.config import auth_config, embeds_new, harnesses
from siftd.config import device_name as default_device_name
from siftd.ids import parse_session_ref
from siftd.index import (
    EmbedderConfigError,
    IndexBusyError,
    IndexUnavailableError,
    NewerIndexError,
    NotAnIndexError,
    SearchEmbedder,
    refuse_early,
    resolve_embedder,
)
from siftd.index import query as idx_query
from siftd.index import rebuild as idx_rebuild
from siftd.index import tagmut as idx_tagmut
from siftd.index import update as idx_update
from siftd.index._db import ran_out
from siftd.index._rules import ASIDE_TAGS
from siftd.index.embedder import HOW_TO_SET_UP, goes_to
from siftd.index.fingerprints import UnreadableAccount, reading
from siftd.index.reading import LogReader
from siftd.index.schema import run_folder
from siftd.index.stamp import WholeReason
from siftd.index.tags import NO_TAGS_ASKED, TagFilter
from siftd.paths import local_tz
from siftd.peek import LAST_TURNS, RECENT, find_live_session, read_live_session
from siftd.progress import Step, nobody
from siftd.surface import journal
from siftd.surface.backup import BACKUP_DEVICE, MARKER, in_backup
from siftd.surface.current import Environ, current_session
from siftd.surface.doctor import (
    after_the_first_index,
    before_the_whole_index,
    examine,
    left_out,
    no_account,
    no_such_keys,
    no_vault_there,
    not_captured,
    not_recognized,
    unread,
    unsure_copies,
    why_the_whole_index,
)
from siftd.surface.erase import CannotErase, erase_conversation
from siftd.surface.projects import projects, tag_project
from siftd.surface.render import counted, render_markdown
from siftd.surface.when import bound

_SINCE = "Active on this day or later: 2026-12-15, today, yesterday, 7d or 2w, or a time, 2026-12-15T10:00"
_BEFORE = "Active before this day or time, written as for since"
_TAKES_IN = "`siftd ingest` takes a session in once it has been quiet for 15 minutes"
_TAG = "Has this tag, or one of several; shell: is every tag that begins so"
_ALL_TAGS = "Has all of these tags"
_NO_TAG = "Has none of these tags"
_EMBED = "Make vectors, for search by meaning, for all that has none; or make none (else as embed.auto_index says)"
_SURVEY = "Go on with what takes long: vectors for all that has none yet, and the atlas anew once that is due"


@dataclass(frozen=True)
class CallContext:
    """Host context injected via :class:`faceplate.Caller` (never exposed on any wire).

    ``run_from`` is there when the command is for the conversation it runs in: its environment, and that of each
    process that started it. Only a command line has that: an MCP server keeps the environment it was started with,
    also when the harness has gone on to another conversation. And only a command line tags a project,
    ``tagged_project``.

    ``tell`` says a line to a person before work that takes long. A command line has it unless its output is for a
    program (``--json``) or nobody (``--quiet``). Where there is one, an answer also has the little that only its words
    need. ``step`` is told how far that work is; a command line shows it to who sits at a terminal.
    """

    index_path: Path
    vault_dir: Path
    annotations_dir: Path
    vectors_dir: Path
    legacy_db: Path | None = None
    accounts_dir: Path | None = None
    actor: str = "local"
    device: str = "local"
    config_path: Path | None = None
    run_from: Iterable[Environ] | None = None
    tagged_project: str | None = None
    tell: Callable[[str], None] | None = None
    step: Step = nobody


def default_call_context(
    *,
    index_path: Path | None = None,
    vault_dir: Path | None = None,
    annotations_dir: Path | None = None,
    accounts_dir: Path | None = None,
    vectors_dir: Path | None = None,
    legacy_db: Path | None = None,
    actor: str = "local",
    device: str | None = None,
    config_path: Path | None = None,
) -> CallContext:
    """Resolve a :class:`CallContext`: each value as it is given, else as the config file says, else where siftd keeps
    it by default. ``config_path`` is that file, and no other is read then; without it, it is the one of whoever runs
    siftd."""
    return CallContext(
        index_path=index_path if index_path is not None else siftd_paths.index_db_path(config_path),
        vault_dir=vault_dir if vault_dir is not None else siftd_paths.vault_dir(config_path),
        annotations_dir=(annotations_dir if annotations_dir is not None else siftd_paths.annotations_dir(config_path)),
        vectors_dir=vectors_dir if vectors_dir is not None else siftd_paths.vectors_dir(config_path),
        legacy_db=legacy_db if legacy_db is not None else siftd_paths.legacy_db_path(config_path),
        accounts_dir=accounts_dir if accounts_dir is not None else siftd_paths.accounts_dir(config_path),
        actor=actor,
        device=default_device_name(device, path=config_path),
        config_path=config_path,
    )


def _vault_to_capture_into(ctx: CallContext) -> Vault:
    """This machine's vault. A backup takes in what its source captures, and nothing of its own: that would be another
    history of the same logs, and the next backup would refuse to go on from it."""
    if in_backup(ctx.vault_dir):
        raise BadInput(
            f"{ctx.vault_dir} is in a backup, and nothing is captured into one. `siftd rebuild`, or `siftd ingest "
            f"--skip-capture`, indexes it as it is; in a folder restored from a backup, delete {MARKER} first"
        )
    return Vault(ctx.vault_dir, normalize_device(ctx.device))


def _nothing_found(data: dict[str, Any], ctx: CallContext, *notes: Remainder) -> Answer[dict[str, Any]]:
    """An answer with nothing in it says what of this machine's logs siftd has not taken in, so that nobody takes "not
    here yet" for "never": what is not captured, and what is captured and not in the index. But nothing where no log is
    captured into the vault, in a backup or on a server, nor where nobody can say, as where the vault is damaged."""
    if in_backup(ctx.vault_dir) or not (ctx.vault_dir / "vault.json").is_file():
        return Answer(data=data, remainder=notes)
    try:
        there = harnesses(ctx.config_path)
    except ValueError as exc:  # and so nothing is taken in
        return Answer(data=data, remainder=(*notes, Remainder(kind="harness-settings", note=str(exc))))
    device = normalize_device(ctx.device)
    waiting, running = capture_vault.logs_since_capture(there, ctx.vault_dir, device, now=time.time())
    lacks: dict[str, Any] = {"logs": waiting, "still_written": running}
    try:
        lacks["not_indexed"], lacks["unreadable"] = idx_query.logs_not_in(ctx.index_path, ctx.vault_dir, ctx.device)
    except NewerIndexError as exc:
        lacks["made_with"] = exc.made_with
    except (IndexUnavailableError, VaultError, OSError):
        return Answer(data=data, remainder=notes)
    return Answer(data={**data, "not_taken_in": lacks}, remainder=notes)


def _tags_that_wait(ctx: CallContext, tags: TagFilter = NO_TAGS_ASKED) -> tuple[Remainder, ...]:
    """What a list of tags, or of what ``tags`` keep, leaves out: a conversation can be tagged before it is indexed."""
    try:
        count = idx_tagmut.tagged_and_not_indexed(
            ctx.index_path, ctx.annotations_dir, ctx.device, tags=tags, since=datetime.now(UTC) - timedelta(days=1)
        )
    except UnreadableAccount:  # which `siftd doctor` tells of
        return ()
    if not count:
        return ()
    more = "1 more tagged conversation is" if count == 1 else f"{count:,} more tagged conversations are"
    note = f"{more} not in the index yet: {_TAKES_IN}"
    return (Remainder(kind="not-indexed", note=note, count=count),)


def _require_stores(ctx: CallContext, *, include_legacy: bool = True) -> None:
    idx_update.require_stores(
        ctx.index_path,
        vault_dir=ctx.vault_dir,
        annotations_dir=ctx.annotations_dir,
        accounts_dir=ctx.accounts_dir,
        legacy_db=ctx.legacy_db if include_legacy else None,
    )


def _harness_of(ctx: CallContext, path: Path) -> Harness:
    """The harness that wrote ``path``. One that is turned off is not passed over for another that would do."""
    if (name := next((harness.name for harness in HARNESSES if harness.claims(path)), None)) is None:
        raise BadInput(f"could not infer harness for {path}; pass --harness explicitly")
    return harnesses(ctx.config_path, name=name)[0]


def _cap_summary(vault: Vault, results: list[capture_vault.CaptureResult]) -> dict[str, Any]:
    """How many logs were looked at, and of those with something new or still being written, what came of each."""
    return {
        "vault_dir": str(vault.root),
        "device": vault.device,
        "captured": len(results),
        "new": sum(r.primary.bytes > 0 for r in results),
        "results": [
            {
                "source": r.source,
                "address": str(r.address),
                "reason": r.primary.reason,
                "lines": r.primary.lines,
                "bytes": r.primary.bytes,
                "held": r.primary.held,
            }
            for r in results
            if r.primary.reason != "unchanged"
        ],
    }


def _spread_erasures(ctx: CallContext, unreadable: dict[str, str]) -> Iterator[Remainder]:
    """Let what was erased in one copy of a log be erased in the others: in this machine's vault, and on a server in
    each account's, by itself. First of all what a push or an erasure still owes that was cut off there. Says which
    copies it could not be sure of, and which folders are no account's. An account it cannot do that for is put with
    those ``unreadable``: its copies may hold what was erased."""
    stores: dict[str | None, tuple[Path, Path]] = {None: (ctx.vault_dir, ctx.annotations_dir)}
    unknown: list[Path] = []
    if ctx.accounts_dir is not None:
        accounts, unknown = siftd_paths.list_accounts(ctx.accounts_dir)
        stores |= {account: siftd_paths.account_dirs(ctx.accounts_dir, account) for account in accounts}
    vaults = {account: vault_dir for account, (vault_dir, _) in stores.items()}
    for vault_dir, annotations_dir in stores.values():
        with contextlib.suppress(OSError):  # of a folder that may not be opened, whoever reads it says so
            Store(vault_dir, annotations_dir, normalize_device(ctx.device)).tidy()
    erased_from: dict[str | None, Path] = {}
    for account, vault_dir in vaults.items():
        try:
            with reading(account, vault_dir):
                if capture_vault.has_erasures(vault_dir) and siftd_paths.is_there(vault_dir / "vault.json"):
                    erased_from[account] = vault_dir
        except UnreadableAccount as exc:
            unreadable[exc.account] = exc.why
    if erased_from:
        with run_folder(ctx.index_path) as folder, LogReader(folder) as reader:
            for account, vault_dir in erased_from.items():
                device = BACKUP_DEVICE if in_backup(vault_dir) else normalize_device(ctx.device)
                try:
                    with reading(account, vault_dir):
                        found = reader.erased_copies(vault_dir)
                        unsure = capture_vault.erase_copies(Vault(vault_dir, device), *found).held_by
                except UnreadableAccount as exc:
                    unreadable[exc.account] = exc.why
                except TimeoutError as exc:
                    yield Remainder(kind="erasure-unsure", note=f"{exc.filename}: {exc.strerror}")
                else:
                    yield from unsure_copies(account, unsure, vault_dir)
    yield from map(no_account, unknown)


def _must_embed(ctx: CallContext) -> None:
    """Refuse ``--embed`` before anything is done where there is nothing that makes vectors."""
    if resolve_embedder(ctx.config_path) is None:
        raise BadInput(f"nothing makes vectors yet. Set it up with {HOW_TO_SET_UP}")


def _only_by_words(conversations: int) -> str:
    return f"{counted(conversations, 'conversation')} cannot be found by meaning yet, only by words"


def _of_vectors(res: idx_rebuild.RebuildResult) -> Iterator[Remainder]:
    """What a run that makes vectors says of those it could not have."""
    if res.without_vectors:
        without, why = _only_by_words(res.without_vectors), res.vectors_stopped
        if why is not None:
            note = f"{without}: {why}. What was made is kept, and `siftd ingest` goes on from there"
            yield Remainder(kind="embed-unavailable", note=note, ids=(why,))
        else:
            rest = "the next ingest makes the rest of the vectors"
            note = f"{without}: {rest}, and `siftd ingest` makes them now"
            yield Remainder(kind="embed-later", note=note, ids=(rest,))
    if refused := res.texts_refused:
        note = f"{counted(refused, 'text')} got no vector, however short it was cut: found by words only"
        yield Remainder(kind="embed-refused", note=note, count=refused)


def begin_accounts(ctx: CallContext) -> None:
    """Make the folder of the accounts, on a server with sign-in that has none yet. An index is over accounts where it
    is: without it, everything that people had pushed to this server up to siftd 0.17 would be taken for its own."""
    if ctx.accounts_dir is not None and auth_config(ctx.config_path) and not ctx.accounts_dir.is_dir():
        ctx.accounts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)


def _run_rebuild(
    ctx: CallContext,
    *,
    atlas: bool,
    include_legacy: bool,
    embed: bool | None = None,
    incremental: bool = False,
    survey: bool = False,
) -> tuple[dict[str, Any], tuple[Remainder, ...]]:
    begin_accounts(ctx)
    unreadable: dict[str, str] = {}
    remainders = tuple(_spread_erasures(ctx, unreadable))
    embedder: Embedder | None = None
    try:
        embedder = resolve_embedder(ctx.config_path, allow_download=True)
    except EmbedderConfigError as exc:
        remainders += (Remainder(kind="embed-unavailable", note=str(exc)),)
    try:
        embed_new = embeds_new(ctx.config_path) if embed is None else embed
    except ValueError as exc:
        embed_new = False  # nobody's text goes anywhere on a guess
        remainders += (Remainder(kind="embed-unavailable", note=str(exc)),)
    if embed_new and ctx.tell is not None and (where := goes_to(embedder, ctx.vectors_dir)):
        ctx.tell(where)
    legacy_db = ctx.legacy_db if include_legacy else None
    legacy_vectors = siftd_paths.legacy_vectors_path(legacy_db, ctx.config_path) if legacy_db is not None else None
    on_whole = None
    if (tell := ctx.tell) is not None:
        old = legacy_db if legacy_db is not None and legacy_db.is_file() else None

        def on_whole(reason: WholeReason) -> None:
            tell(why_the_whole_index(reason, legacy_db=old))

    if incremental:
        res = idx_update.update_index(
            index_path=ctx.index_path,
            vault_dir=ctx.vault_dir,
            annotations_dir=ctx.annotations_dir,
            legacy_db=legacy_db,
            legacy_vectors=legacy_vectors,
            vectors_dir=ctx.vectors_dir,
            embedder=embedder,
            embed_new=embed_new,
            accounts_dir=ctx.accounts_dir,
            device=ctx.device,
            leave_out=unreadable,
            build_atlas=atlas,
            survey=survey,
            on_whole=on_whole,
            step=ctx.step,
        )
    else:
        res = idx_rebuild.rebuild_index(
            index_path=ctx.index_path,
            vault_dir=ctx.vault_dir,
            annotations_dir=ctx.annotations_dir,
            legacy_db=legacy_db,
            legacy_vectors=legacy_vectors,
            vectors_dir=ctx.vectors_dir,
            embedder=embedder,
            embed_new=embed_new,
            accounts_dir=ctx.accounts_dir,
            device=ctx.device,
            leave_out=unreadable,
            build_atlas=atlas,
            over_newer=True,  # `siftd rebuild`, which a person types
            step=ctx.step,
        )
    remainders += tuple(left_out(account, why) for account, why in sorted(res.accounts_left_out.items()))
    if res.unread:
        remainders += (unread(res.unread),)
    remainders += tuple(_of_vectors(res))
    if res.old_vectors_note is not None:  # may have sqlite's words in it, so that it names what it is about
        remainders += (Remainder(kind="old-vectors", note=res.old_vectors_note, ids=(str(legacy_vectors),)),)
    return (
        {
            "index_path": str(res.index_path),
            "logs_read": res.logs_read,
            "sessions_indexed": res.sessions_indexed,
            "from_vault": res.from_vault,
            "from_legacy": res.from_legacy,
            # Conversations with nothing in them: counted, by why, and never dropped in silence.
            "not_indexed": sum(res.not_indexed.values()),
            **{f"not_indexed_{why}": count for why, count in res.not_indexed.items()},
            "not_recognized": res.not_recognized,  # records in the logs, of kinds harnesslog does not know
            "logs_left_out": len(res.unread),  # as they could not be read
            "annotations_applied": res.annotations_applied,
            "chunks_with_vectors": res.chunks_with_vectors,
            "vectors_taken_over": res.vectors_taken_over,
            "vectors_embedded": res.vectors_embedded,
            "atlas_status": res.atlas_status,
        },
        remainders,
    )


def _tell_before(ctx: CallContext, *, include_legacy: bool, captures: bool, over_newer: bool = False) -> Path | None:
    """Tell a person, if the whole index is about to be made, that it is and why. Answers with the siftd.db that the
    first index here is about to be made with, for what is to be said at the end."""
    if ctx.tell is None:
        return None
    old = ctx.legacy_db if include_legacy and ctx.legacy_db is not None and ctx.legacy_db.is_file() else None
    if note := before_the_whole_index(ctx.index_path, legacy_db=old, captures=captures, over_newer=over_newer):
        ctx.tell(note)
    return None if ctx.index_path.is_file() else old


def _with_not_captured(failed: Sequence[capture_vault.NotCaptured]) -> tuple[Remainder, ...]:
    return (not_captured(failed),) if failed else ()


def _with_not_recognized(index: dict[str, Any], remainders: tuple[Remainder, ...]) -> tuple[Remainder, ...]:
    """Only an ingest and a rebuild say it: to who erases or pulls something it is beside the point."""
    return (*remainders, not_recognized(count)) if (count := index["not_recognized"]) else remainders


_IN_OLD_DATABASE = (
    "siftd shows it nowhere any more, but siftd.db, the database of siftd 0.17, still holds the text, and siftd never "
    "changes that file: delete it to be rid of the text, once `siftd db import` says that nothing else needs it"
)


_NOT_ERASED = "what it says and siftd has not taken in yet is not erased, and comes in as new"
_WRITTEN_ANEW = "the harness writes all of a chat anew when it goes on, so siftd takes in nothing more of this one"
_MAY_STILL_SHOW = "the index was not made of this vault alone, so it may show the text until the next `siftd ingest`"


def _left_out(count: int) -> Remainder:
    it = "it" if count == 1 else f"the {count:,} conversations"
    note = f"OpenCode itself still has {it}, but siftd takes in nothing more of {'it' if count == 1 else 'them'}"
    return Remainder(kind="no-more-of-it", note=note, count=count)


def update_index_of(ctx: CallContext) -> tuple[Remainder, ...]:
    """Bring the index up to date with the stores of ``ctx``, as an ingest without its capture does. What takes long is
    left to the next ingest, the vectors of a whole archive and a new survey of the atlas: whoever takes something in or
    erases it does not wait for that."""
    return _run_rebuild(ctx, atlas=True, include_legacy=True, incremental=True)[1]


def _tag_current(
    ctx: CallContext, run_from: Iterable[Environ], action: str, tags: tuple[str, ...]
) -> Answer[dict[str, Any]]:
    own = current_session(run_from)
    data = idx_tagmut.apply_tag_mutation(
        index_path=ctx.index_path,
        annotations_dir=ctx.annotations_dir,
        accounts_dir=ctx.accounts_dir,
        device=ctx.device,
        actor=ctx.actor,
        action=action,
        tags=tags,
        own_ref=own,
    )
    if data["indexed"]:
        return Answer(data=data)
    note = "the conversation is not in the index yet; the next 'siftd ingest' that finds it shows it with its tags"
    try:
        harnesses(ctx.config_path, name=parse_session_ref(own)[0])
    except ValueError as exc:
        note = f"the conversation is not in the index, and siftd does not take it in: {exc}"
    return Answer(data=data, remainder=(Remainder(kind="not-indexed", note=note),))


_TURNS = re.compile(r"(?=.*\d)([+-]?\d+)?:([+-]?\d+)?")
_ALL = 10**9  # turns, further than any conversation goes


def _window(*, at_turn: int | None, around: str | None, from_end: bool, turns: str | None) -> dict[str, Any]:
    """Which turns `show` is asked for, as the index takes it; empty for all of them."""
    anchors = {"at_turn": at_turn, "around": around, "from_end": from_end or None}
    given = [name for name, value in anchors.items() if value is not None]
    if len(given) > 1:
        raise BadInput(f"{' and '.join(given)} each say which turns to show: give one of them")
    if not given:
        return _turns_alone(turns) if turns is not None else {}
    if turns is None:
        first, last = (-2, 0) if from_end else (-1, 1)
    else:
        first, last = _from_to(turns)
    return {"anchor": given[0], "anchor_value": anchors[given[0]], "window_start": first, "window_end": last}


def _from_to(turns: str) -> tuple[int, int]:
    if (asked := _TURNS.fullmatch(turns.strip())) is None:
        raise BadInput(f"turns are given as A:B, such as 4:9, or -2:+2 with at_turn, around or from_end; not {turns!r}")
    return int(asked[1] or -_ALL), int(asked[2] or _ALL)


def _turns_alone(turns: str) -> dict[str, Any]:
    """The turns from one number to another; `-3:` is the last three, as in Python."""
    first, last = _from_to(turns)
    if -_ALL < first < 0 and last == _ALL:
        return {"anchor": "from_end", "window_start": first + 1, "window_end": 0}
    if last < 0 or -_ALL < first < 0:
        raise BadInput(f"turns {turns!r} count from one of them: say which with at_turn, around or from_end")
    return {"anchor": "from_start", "window_start": first, "window_end": last}


def _show_running(ctx: CallContext, session_id: str) -> Answer[dict[str, Any]]:
    """How the log of a session ends that is not in the index, as `siftd peek` reads it."""
    if (found := find_live_session(session_id, harnesses(ctx.config_path), since_seconds=RECENT)) is None:
        raise NotFound(f"conversation not found: {session_id}")
    harness, session = found
    session, turns = read_live_session(harness, session.path, last_n=LAST_TURNS, target_session_id=session.session_id)
    more = f"`siftd peek {session.session_id[:12]} --exchanges {4 * LAST_TURNS}` prints more"
    note = f"this is how its log ends now, as it is not in the index yet: {more}, and {_TAKES_IN}"
    return Answer(
        data={"session": {**asdict(session), "path": str(session.path)}, "turns": [asdict(turn) for turn in turns]},
        remainder=(Remainder("not-indexed", note),),
    )


def _tag_project(
    ctx: CallContext, project: str, action: str, entity_id: str | None, tags: tuple[str, ...]
) -> Answer[dict[str, Any]]:
    if entity_id is not None or ctx.run_from is not None:
        raise BadInput("--project tags a project, and an ID or --current a conversation; give one of them")
    if action not in ("apply", "remove"):
        raise BadInput(f"--project puts tags on a project or takes them off, and {action!r} changes a tag everywhere")
    if not tags:
        raise BadInput("say which tag: `siftd tag --project NAME review`")
    return tag_project(ctx, project, tags, "apply" if action == "apply" else "remove")


def translate_error(exc: Exception) -> Failure | None:
    """Translate domain exceptions into :class:`faceplate.Failure`."""
    if isinstance(exc, IndexBusyError):
        return Unavailable("index is busy; retry shortly", retry_after=1)
    if isinstance(exc, (IndexUnavailableError, EmbedderUnavailable)):
        return Unavailable(str(exc))
    if isinstance(exc, VaultError):
        if exc.code in ("source-unknown", "generation-unknown", "line-unknown"):
            return NotFound(str(exc))
        if exc.code in ("address-invalid", "shape-mismatch", "path-conflict", "erased"):
            return BadInput(str(exc))
        return Unavailable(str(exc))
    if isinstance(exc, OSError) and exc.filename and exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return Unavailable(f"siftd may not open {exc.filename} ({exc.strerror}); a sandbox has to allow it that folder")
    if ran_out(exc) or (isinstance(exc, OSError) and exc.errno in (errno.EIO, errno.ESTALE)):  # a disk, or a mount
        told = (exc.strerror, exc.filename) if isinstance(exc, OSError) else (exc,)
        return Unavailable(": ".join(str(said) for said in told if said))
    if isinstance(exc, (FileNotFoundError, LookupError)):
        return NotFound(str(exc))
    if isinstance(exc, (ValueError, AdapterParseError, NotAnIndexError)):
        return BadInput(str(exc))
    return None


def changes_the_archive(op: Op) -> bool:
    return op.kind == "command"


def build_faces(default_context: CallContext | None = None) -> Faces:
    """Construct the siftd :class:`faceplate.Faces` catalog.

    Each catalog lazily resolves its search embedder at most once per ``config_path``;
    long-lived callers (such as ``siftd mcp``) must restart to pick up ``[embed]`` changes.
    """
    embedders_lock = threading.Lock()
    search_embedders: dict[Path | None, SearchEmbedder] = {}

    def _search_embedder(config_path: Path | None) -> SearchEmbedder:
        with embedders_lock:
            holder = search_embedders.get(config_path)
            if holder is None:
                holder = SearchEmbedder(config_path)
                search_embedders[config_path] = holder
            return holder

    def _ctx(caller: Caller) -> CallContext:
        if isinstance(caller.context, CallContext):
            return caller.context
        return default_context if default_context is not None else default_call_context(actor=caller.face)

    def noted(op: Op) -> Op:
        """``op``, with each run of it in the log of what siftd did, whichever face runs it."""

        @functools.wraps(op.fn)
        def does(**given: Any) -> Answer[Any]:
            if op.name == "tag" and not any(given[name] for name in op.names - {"action"}):
                return op.fn(**given)  # it lists the tags
            with journal.run(op.name, _ctx(given[op.caller or ""]).index_path) as run:
                answer = op.fn(**given)
                run.did(answer.data, answer.remainder)
            return answer

        return replace(op, fn=does)

    def capture_op(
        harness: Annotated[str | None, Arg(help="Restrict capture to one harness name")] = None,
        path: Annotated[str | None, Arg(help="Capture one specific session file path")] = None,
        idle_after: Annotated[float, Arg(help="Seconds of inactivity before sealing held lines")] = 900.0,
        force: Annotated[bool, Arg(help="Force sealing held complete lines immediately")] = False,
        caller: Caller = Caller("python"),
    ) -> Answer[dict[str, Any]]:
        """Capture raw harness session logs into the durable vault."""
        ctx = _ctx(caller)
        idx_update.require_stores(ctx.index_path, vault_dir=ctx.vault_dir, same_place=True)
        vault = _vault_to_capture_into(ctx)
        failed: list[capture_vault.NotCaptured] = []
        if path is not None:
            target = Path(path).expanduser()
            wrote = harnesses(ctx.config_path, name=harness)[0] if harness else _harness_of(ctx, target)
            res = capture_vault.capture_source(vault, wrote, target, idle_after=idle_after, force=force)
            return Answer(data=_cap_summary(vault, [res]))
        return Answer(
            data=_cap_summary(
                vault,
                capture_vault.capture_all(
                    vault,
                    harnesses=harnesses(ctx.config_path, name=harness or None),
                    idle_after=idle_after,
                    force=force,
                    failed=failed,
                    step=ctx.step,
                ),
            ),
            remainder=_with_not_captured(failed),
        )

    def erase_op(
        address: Annotated[
            str,
            Arg(help="A conversation as `show` takes it, or a capture address cap:<device>/<source>[@<gen>[:<line>]]"),
        ],
        reason: Annotated[str, Arg(short="-r", help="Audit reason recorded in the erasure log")] = "",
        agents: Annotated[
            bool | None,
            Arg(help="Erase the agents the conversation sent too, or leave them; one is asked for if it sent any"),
        ] = None,
        settle: Annotated[bool, Arg(help="Rewrite or sweep affected chunks immediately")] = True,
        gc: Annotated[bool, Arg(help="Run chunk garbage collection after settling")] = False,
        caller: Caller = Caller("python"),
    ) -> Answer[dict[str, Any]]:
        """Erase a conversation for good, or a captured line, generation, or source.

        What is said in the conversation after that is kept: one that goes on, or is resumed, is listed again with
        that alone. An address is of what the vault has, and not of what a log says since. Where a file keeps several
        conversations, as Aider's and OpenCode's do, the vault notes which something was erased from, as it reads them
        there: what `siftd.db` says of these stays out as well, and what it says of the others does not. Of a chat of
        VS Code, or a conversation in OpenCode's database, nothing more is taken in once it was erased.
        """
        ctx = _ctx(caller)
        if not address.startswith("cap:"):
            try:
                done = erase_conversation(
                    address,
                    index_path=ctx.index_path,
                    vault_dir=ctx.vault_dir,
                    accounts_dir=ctx.accounts_dir,
                    device=ctx.device,
                    legacy_db=ctx.legacy_db,
                    agents=agents,
                    by=ctx.actor,
                    reason=reason,
                    own_harnesses=functools.partial(harnesses, ctx.config_path),
                )
            except CannotErase as exc:
                raise BadInput(f"{exc} (--agents or --no-agents)" if exc.kind == "has_agents" else str(exc)) from exc
            kept = [Remainder(kind="log-not-read", note=f"{why}: {_NOT_ERASED}") for why in done.not_read]
            if done.elsewhere:
                where = f"a log of it is on {' and '.join(done.elsewhere)}"
                kept.append(Remainder(kind="log-elsewhere", note=f"{where}: {_NOT_ERASED}"))
            if done.in_old_database:
                kept.append(Remainder(kind="old-database", note=_IN_OLD_DATABASE, count=len(done.in_old_database)))
            if done.also_kept_by:
                others = ", ".join(who or "the server's own store" for who in done.also_kept_by)
                kept.append(Remainder(kind="also-kept", note=f"kept by others who have it too: {others}"))
            sources = {source for one in done.erasing for _, source in one.logs}
            if any(map(capture_vault.written_anew, sources)):
                kept.append(Remainder(kind="no-more-of-it", note=_WRITTEN_ANEW))
            if any(map(capture_vault.leaves_out, sources)):
                kept.append(_left_out(len(done.ids)))
            remainders = update_index_of(ctx)
            return Answer(
                data={"erased": list(done.ids)},
                remainder=(*kept, *remainders),
            )
        addr = Address.parse(address)
        left_out = capture_vault.left_out(Reader(ctx.vault_dir), addr.source)
        erased = capture_vault.erase_source(
            Vault(ctx.vault_dir, normalize_device(ctx.device)), addr, reason=reason, settle=settle, gc=gc
        )
        remainders: tuple[Remainder, ...] = ()
        if idx_query.is_made_of(ctx.index_path, ctx.vault_dir):
            _, remainders = _run_rebuild(ctx, atlas=True, include_legacy=True, incremental=True)
        elif ctx.index_path.exists():  # it may be over other logs, and those of an account beside them
            remainders = (Remainder(kind="index-behind", note=_MAY_STILL_SHOW),)
        if gone := capture_vault.left_out(Reader(ctx.vault_dir), addr.source) - left_out:
            remainders = (_left_out(len(gone)), *remainders)
        return Answer(
            data={
                "address": str(addr),
                "removed_chunks": list(erased.removed),
                "held_by": [str(a) for a in erased.held_by],
            },
            remainder=remainders,
        )

    def rebuild_op(
        atlas: Annotated[bool, Arg(help="Build 2-D atlas projection and neighbour index")] = True,
        include_legacy: Annotated[bool, Arg(help="Read an old siftd.db and embeddings.db when present")] = True,
        embed: Annotated[bool | None, Arg(help=_EMBED)] = None,
        caller: Caller = Caller("python"),
    ) -> Answer[dict[str, Any]]:
        """Rebuild the disposable SQLite index from durable vault, legacy DB, and annotations."""
        ctx = _ctx(caller)
        if embed:
            _must_embed(ctx)
        refuse_early(ctx.index_path)
        first_with = _tell_before(ctx, include_legacy=include_legacy, captures=False, over_newer=True)
        data, remainders = _run_rebuild(ctx, atlas=atlas, include_legacy=include_legacy, embed=embed)
        had = idx_rebuild.had_logs(idx_rebuild.meta_by(ctx.index_path))
        if (lost := idx_rebuild.lost_vault(had, ctx.vault_dir)) is not None:
            remainders += (no_vault_there(lost, ctx.legacy_db if data["from_legacy"] else None),)
        elif first_with:
            remainders += (after_the_first_index(data["from_legacy"], first_with, captured=False),)
        return Answer(data=data, remainder=_with_not_recognized(data, remainders))

    def ingest_op(
        harness: Annotated[str | None, Arg(help="Restrict capture to one harness name")] = None,
        force: Annotated[bool, Arg(help="Force sealing held complete lines immediately")] = False,
        skip_capture: Annotated[bool, Arg(help="Skip raw log capture and only rebuild the index")] = False,
        atlas: Annotated[bool, Arg(help="Build 2-D atlas projection and neighbour index")] = True,
        survey: Annotated[bool, Arg(help=_SURVEY)] = True,
        include_legacy: Annotated[bool, Arg(help="Read an old siftd.db and embeddings.db when present")] = True,
        embed: Annotated[bool | None, Arg(help=_EMBED)] = None,
        caller: Caller = Caller("python"),
    ) -> Answer[dict[str, Any]]:
        """Take in what is new: capture the harnesses' logs, and bring the index up to date."""
        ctx, cap_summary = _ctx(caller), None
        if embed:
            _must_embed(ctx)
        refuse_early(ctx.index_path)
        failed: list[capture_vault.NotCaptured] = []
        if not skip_capture:  # and begin no other vault where the disk with this one is not mounted
            _require_stores(ctx, include_legacy=include_legacy)
            vault = _vault_to_capture_into(ctx)
            looked_for = harnesses(ctx.config_path, name=harness or None)
        first = not ctx.index_path.exists()
        first_with = _tell_before(ctx, include_legacy=include_legacy, captures=not skip_capture)
        if not skip_capture:
            cap_summary = _cap_summary(
                vault,
                capture_vault.capture_all(vault, harnesses=looked_for, force=force, failed=failed, step=ctx.step),
            )
        index_data, remainders = _run_rebuild(
            ctx, atlas=atlas, include_legacy=include_legacy, embed=embed, incremental=True, survey=survey
        )
        if first_with:
            remainders += (after_the_first_index(index_data["from_legacy"], first_with, captured=not skip_capture),)
        if first and ctx.tell is not None:
            index_data["first_index"] = True
        return Answer(
            data={"capture": cap_summary, "index": index_data},
            remainder=(
                *_with_not_captured(failed),
                *_with_not_recognized(index_data, remainders),
                *no_such_keys(ctx.config_path),
            ),
        )

    def doctor_op(caller: Caller = Caller("python")) -> Answer[dict[str, Any]]:
        """Say what siftd could not read, and what else is worth knowing of the archive. It changes nothing."""
        ctx = _ctx(caller)
        return Answer(
            data=examine(
                index_path=ctx.index_path,
                vault_dir=ctx.vault_dir,
                annotations_dir=ctx.annotations_dir,
                accounts_dir=ctx.accounts_dir,
                legacy_db=ctx.legacy_db,
                device=ctx.device,
                config_path=ctx.config_path,
            )
        )

    def query_op(
        project: Annotated[str | None, Arg(short="-p", help="Filter by project, by its whole name")] = None,
        workspace: Annotated[str | None, Arg(short="-w", help="Filter by workspace path substring")] = None,
        model: Annotated[str | None, Arg(short="-m", help="Filter by model name")] = None,
        harness: Annotated[str | None, Arg(help="Filter by harness name")] = None,
        owner: Annotated[str | None, Arg(help="Filter by whose conversations they are")] = None,
        tag: Annotated[tuple[str, ...], Arg(short="-t", help=_TAG)] = (),
        all_tags: Annotated[tuple[str, ...], Arg(help=_ALL_TAGS)] = (),
        no_tag: Annotated[tuple[str, ...], Arg(help=_NO_TAG)] = (),
        since: Annotated[str | None, Arg(help=_SINCE)] = None,
        before: Annotated[str | None, Arg(help=_BEFORE)] = None,
        search: Annotated[str | None, Arg(short="-s", help="Filter by FTS query")] = None,
        wrote: Annotated[
            str | None, Arg(help="Only those that changed this file: the end of its path, as retry.py or core/retry.py")
        ] = None,
        n: Annotated[int, Arg(short="-n", help="Maximum conversations to return")] = 20,
        visible: Annotated[tuple[str, ...], Arg(help="Extra sections (opening,harness,lineage,timing,economy)")] = (),
        set_aside: Annotated[bool, Arg(help="List warm-ups, prompt guesses and unanswered prompts too")] = False,
        caller: Caller = Caller("python"),
    ) -> Answer[dict[str, Any]]:
        """List conversations, the newest first: when, in which project, and what each is called."""
        if n < 0:
            raise BadInput(f"n must be >= 0, got {n}")
        ctx, tags = _ctx(caller), TagFilter(tag, all_tags, no_tag)
        listed = functools.partial(
            idx_query.list_conversations,
            ctx.index_path,
            project=project,
            workspace=workspace,
            model=model,
            harness=harness,
            owner=owner,
            tags=tags,
            since=bound(since, local_tz()),
            before=bound(before, local_tz()),
            active=True,
            search=search,
            wrote=wrote,
        )

        def titled(**of: Any) -> dict[str, Any]:
            """The rows with their titles, and without the opening words that come with them, unless asked for."""
            data = listed(n=n + 1 if n else 0, visible=frozenset({*visible, "opening", "ended"}), **of)
            for row in data["conversations"] if "opening" not in visible else ():
                row.pop("opening", None)
            return data

        def answer(data: dict[str, Any], *notes: Remainder) -> Answer[dict[str, Any]]:
            rows = data["conversations"]
            if not rows:
                return _nothing_found(data, ctx, *notes)
            if n and len(rows) > n:
                more = f"these are the newest {n} and there are more: -n {5 * n} lists more, -n 0 all"
                return Answer(data={**data, "conversations": rows[:n]}, remainder=(Remainder("more", more), *notes))
            return Answer(data=data, remainder=notes)

        # A tag filter that one of theirs answers to asks for them.
        waiting = _tags_that_wait(ctx, tags) if any(tags) else ()
        if set_aside or any(TagFilter((name,)).keeps(ASIDE_TAGS) for name in (*tag, *all_tags)):
            return answer(titled(), *waiting)
        hidden = len(listed(n=0, aside=True, fields=frozenset({"id"}))["conversations"])
        note = f"{hidden:,} set aside: warm-ups, prompt guesses and unanswered prompts; --set-aside lists them too"
        aside = (Remainder(kind="set-aside", note=note, count=hidden),) if hidden else ()
        return answer(titled(aside=False), *aside, *waiting)

    def project_op(
        name: Annotated[str | None, Arg(positional=True, help="Only the project of this name")] = None,
        caller: Caller = Caller("python"),
    ) -> Answer[dict[str, Any]]:
        """List the projects, or say which one conversations, folders and repositories are in.

        This lists them: how many conversations each has and by what they are known to be in it, its tags, and the
        folders and repositories that are said to be in it. ``siftd project`` has ``say_project`` for the rest."""
        return projects(_ctx(caller), name)

    def show_op(
        session_id: Annotated[
            str, Arg(help="A conversation's ID, or the beginning of one; the ID of an event shows the turn it is in")
        ],
        thinking: Annotated[bool, Arg(help="Include model thinking blocks")] = False,
        tools: Annotated[bool, Arg(help="Include tool call inputs and outputs")] = False,
        metrics: Annotated[bool, Arg(help="Include per-turn metrics and shell tool tags")] = False,
        at_turn: Annotated[
            int | None, Arg(help="Only this turn, as `search` and `show` number them from 0, and the ones beside it")
        ] = None,
        around: Annotated[
            str | None,
            Arg(help="Only the first turn that says this phrase, or else best holds its words, and the ones beside it"),
        ] = None,
        from_end: Annotated[bool, Arg(help="Only the last three turns")] = False,
        turns: Annotated[
            str | None,
            Arg(help="How many turns before and after with one of the three above, as -2:+2; else which turns, as 4:9"),
        ] = None,
        caller: Caller = Caller("python"),
    ) -> Answer[dict[str, Any]]:
        """Read a conversation, or a few turns of it, by its ID or the beginning of one."""
        ctx = _ctx(caller)
        window = _window(at_turn=at_turn, around=around, from_end=from_end, turns=turns)
        detail = functools.partial(
            idx_query.get_conversation_detail,
            ctx.index_path,
            include_thinking=thinking,
            include_tool_content=tools,
            visible=frozenset({"lineage", "metrics"} if metrics else {"lineage"}),
        )
        data = detail(session_id, **window)
        if data is None and (event := idx_query.turn_of_event(ctx.index_path, session_id)):
            if at_turn is not None or around is not None or from_end:
                raise BadInput(f"{session_id} is an event, in turn {event[1]} of {event[0]}: it says itself which turn")
            window = _window(at_turn=event[1], around=None, from_end=False, turns=turns)
            data = detail(event[0], **window)
        if data is None:
            return _show_running(ctx, session_id)
        if window and not data["conversation"]["turns"]:
            raise BadInput(f"no turns in {turns}: the conversation has 0 to {data['conversation']['turn_count'] - 1}")
        return Answer(data=data)

    def search_op(
        q: Annotated[
            str,
            Arg(
                positional=True,
                help='A few telling words, "a phrase" in quotes, or prefix*; OR and NEAR are words like others',
            ),
        ] = "",
        mode: Annotated[
            Literal["auto", "fts", "semantic", "hybrid"],
            Arg(
                help="fts goes by the words, semantic by the meaning alone, hybrid by both; auto finds by the words "
                "and orders by the meaning, where siftd is set up for it"
            ),
        ] = "auto",
        view: Annotated[Literal["conversations", "chunks"], Arg(help="Result grouping view")] = "conversations",
        n: Annotated[
            int | None,
            Arg(
                short="-n",
                help="Maximum results to return; else 10, and where some have all of the words, only those",
            ),
        ] = None,
        project: Annotated[str | None, Arg(short="-p", help="Filter by project, by its whole name")] = None,
        workspace: Annotated[str | None, Arg(short="-w", help="Filter by workspace path substring")] = None,
        model: Annotated[str | None, Arg(short="-m", help="Filter by model")] = None,
        harness: Annotated[str | None, Arg(help="Filter by harness")] = None,
        owner: Annotated[str | None, Arg(help="Filter by whose conversations they are")] = None,
        tag: Annotated[tuple[str, ...], Arg(short="-t", help=_TAG)] = (),
        all_tags: Annotated[tuple[str, ...], Arg(help=_ALL_TAGS)] = (),
        no_tag: Annotated[tuple[str, ...], Arg(help=_NO_TAG)] = (),
        since: Annotated[str | None, Arg(help=_SINCE)] = None,
        before: Annotated[str | None, Arg(help=_BEFORE)] = None,
        caller: Caller = Caller("python"),
    ) -> Answer[dict[str, Any]]:
        """Find conversations by what was asked and said in them, and the turn it was said in."""
        if not q.strip():
            raise BadInput("search query cannot be empty")
        if n is not None and n < 0:
            raise BadInput(f"n must be >= 0, got {n}")
        ctx = _ctx(caller)
        embedder, note = _search_embedder(ctx.config_path).for_mode(mode)
        remainders = (Remainder(kind="embed-unavailable", note=note),) if note is not None else ()
        found = idx_query.search_index(
            ctx.index_path,
            q,
            vectors_dir=ctx.vectors_dir,
            mode=mode,
            view=view,
            n=10 if n is None else n,
            project=project,
            workspace=workspace,
            model=model,
            harness=harness,
            owner=owner,
            tags=TagFilter(tag, all_tags, no_tag),
            since=bound(since, local_tz()),
            before=bound(before, local_tz()),
            log=True,
            embedder=embedder,
            to_read=True,
        )
        if why := found.pop("by_words_as", None):
            remainders += (Remainder(kind="embed-unavailable", note=f"this went by words, not by meaning: {why}"),)
        if waiting := found.pop("without_vectors", 0):
            note = f"{_only_by_words(waiting)}: `siftd ingest --embed` makes their vectors"
            remainders += (Remainder(kind="embed-later", note=note),)
        hits = found["results"]
        if not hits:
            return _nothing_found(found, ctx, *remainders)
        whole = [hit for hit in hits if hit.get("all_words", True)]
        if n is None and len(whole) < len(hits) and any(not hit.get("searched_siftd") for hit in whole):
            found |= {"results": whole, "result_count": len(whole)}
            remainders += (Remainder("some-words", "others have only some of the words: -n 20 shows them too"),)
        return Answer(data=found, remainder=remainders)

    def tag_op(
        action: Annotated[Literal["apply", "remove", "rename", "delete"], Arg(help="Annotation action")] = "apply",
        entity_id: Annotated[str | None, Arg(help="Target session ID, canonical ref, or prefix")] = None,
        tags: Annotated[tuple[str, ...], Arg(help="Tag name(s) to apply or remove")] = (),
        old_name: Annotated[str | None, Arg(help="Existing tag name (for rename)")] = None,
        new_name: Annotated[str | None, Arg(help="Replacement tag name (for rename)")] = None,
        tag_name: Annotated[str | None, Arg(help="Tag name (for delete)")] = None,
        force: Annotated[bool, Arg(help="Delete a tag also where conversations have it")] = False,
        caller: Caller = Caller("python"),
    ) -> Answer[dict[str, Any]]:
        """Put tags on a conversation or take them off, or rename or delete a tag; with nothing named, list the tags."""
        ctx = _ctx(caller)
        if ctx.tagged_project is not None:
            return _tag_project(ctx, ctx.tagged_project, action, entity_id, tags)
        if ctx.run_from is not None:
            return _tag_current(ctx, ctx.run_from, action, tags)
        if action == "apply" and not (entity_id or tags):
            return Answer(data=idx_query.list_tags(ctx.index_path), remainder=_tags_that_wait(ctx))
        if action in ("apply", "remove") and (not entity_id or not tags):
            raise BadInput(f"action {action!r} requires entity_id and tags")
        if action == "rename" and (not old_name or not new_name):
            raise BadInput("action 'rename' requires old_name and new_name")
        if action == "delete" and not tag_name:
            raise BadInput("action 'delete' requires tag_name")
        if action == "delete" and not force:
            there = {row["name"]: row["conversation_count"] for row in idx_query.list_tags(ctx.index_path)["tags"]}
            if has := there.get(tag_name):
                have = f"{counted(has, 'conversation')} {'has' if has == 1 else 'have'}"
                raise BadInput(f"{have} the tag {tag_name}: --force deletes it")
        data = dict(
            idx_tagmut.apply_tag_mutation(
                index_path=ctx.index_path,
                annotations_dir=ctx.annotations_dir,
                accounts_dir=ctx.accounts_dir,
                device=ctx.device,
                actor=ctx.actor,
                action=action,
                tags=tags,
                entity_id=entity_id,
                old_name=old_name,
                new_name=new_name,
                tag_name=tag_name,
            )
        )
        if ctx.tell is not None and action in ("apply", "remove") and entity_id:
            data["named"] = entity_id
            with contextlib.suppress(IndexBusyError, IndexUnavailableError):  # the tag is written by now
                data["named"] = idx_query.resolve_session_id(ctx.index_path, entity_id) or entity_id
        return Answer(data=data)

    def export_op(
        ids: Annotated[tuple[str, ...], Arg(positional=True, help="Session ID(s) or prefixes to export")] = (),
        format: Annotated[Literal["md", "json"], Arg(short="-f", help="Export format")] = "md",
        project: Annotated[str | None, Arg(short="-p", help="Filter by project when no IDs are given")] = None,
        workspace: Annotated[str | None, Arg(short="-w", help="Filter by workspace when no IDs are given")] = None,
        tag: Annotated[tuple[str, ...], Arg(short="-t", help=f"When no IDs are given: {_TAG}")] = (),
        all_tags: Annotated[tuple[str, ...], Arg(help=_ALL_TAGS)] = (),
        no_tag: Annotated[tuple[str, ...], Arg(help=_NO_TAG)] = (),
        since: Annotated[str | None, Arg(help=_SINCE)] = None,
        before: Annotated[str | None, Arg(help=_BEFORE)] = None,
        n: Annotated[int, Arg(short="-n", help="Maximum conversations to export when filtering")] = 10,
        thinking: Annotated[bool, Arg(help="Include thinking blocks")] = False,
        tools: Annotated[bool, Arg(help="Include tool call inputs and outputs")] = False,
        caller: Caller = Caller("python"),
    ) -> Answer[dict[str, Any]]:
        """Export one or more conversations as Markdown or JSON."""
        ctx = _ctx(caller)
        target_ids = list(ids) or [
            str(r["id"])
            for r in (
                idx_query.list_conversations(
                    ctx.index_path,
                    n=n,
                    project=project,
                    workspace=workspace,
                    tags=TagFilter(tag, all_tags, no_tag),
                    since=bound(since, local_tz()),
                    before=bound(before, local_tz()),
                    active=True,
                ).get("conversations")
                or ()
            )
            if r.get("id")
        ]
        conversations: list[dict[str, Any]] = []
        for sid in target_ids:
            detail = idx_query.get_conversation_detail(
                ctx.index_path,
                sid,
                include_thinking=thinking,
                include_tool_content=tools,
            )
            if detail is None:
                if ids:
                    raise NotFound(f"conversation not found: {sid}")
                continue
            conv = detail.get("conversation", detail)
            if isinstance(conv, dict):
                conversations.append(conv)
        content = (
            render_markdown({"conversations": conversations})
            if format == "md"
            else json.dumps({"conversations": conversations}, indent=2, ensure_ascii=False)
        )
        return Answer(
            data={"format": format, "count": len(conversations), "conversations": conversations, "content": content}
        )

    def stats_op(
        economy: Annotated[bool, Arg(help="Show token/cost economy breakdown")] = False,
        model: Annotated[str | None, Arg(short="-m", help="Filter economy breakdown by model")] = None,
        workspace_id: Annotated[str | None, Arg(short="-w", help="Filter economy breakdown by workspace ID")] = None,
        caller: Caller = Caller("python"),
    ) -> Answer[dict[str, Any]]:
        """Show archive statistics or token/cost economy breakdown."""
        ctx = _ctx(caller)
        return Answer(
            data=(
                idx_query.get_stats_economy(ctx.index_path, model=model, workspace_id=workspace_id)
                if (economy or model or workspace_id)
                else idx_query.get_stats(ctx.index_path)
            )
        )

    ops: tuple[Op, ...] = (
        command(capture_op, name="capture", idempotent=True, destructive=False),
        command(erase_op, name="erase", idempotent=True, destructive=True),
        command(ingest_op, name="ingest", idempotent=True, destructive=False),
        command(rebuild_op, name="rebuild", idempotent=True, destructive=False),
        query(doctor_op, name="doctor"),
        query(search_op, name="search"),
        query(query_op, name="query"),
        query(show_op, name="show"),
        query(project_op, name="project"),
        command(tag_op, name="tag", idempotent=True, destructive=False),
        query(export_op, name="export"),
        query(stats_op, name="stats"),
    )
    return Faces(
        name="siftd", ops=tuple(noted(op) if changes_the_archive(op) else op for op in ops), translate=translate_error
    )


__all__ = ["CallContext", "build_faces", "changes_the_archive", "default_call_context", "translate_error"]
