"""Disposable SQLite index schema, single-door openers, hot-journal recovery, and swap protocol.

Everything in this database is derived from durable inputs (``rawcask``,
``annotations/*.jsonl``, on a server those of every account, optional read-only legacy v16 ``siftd.db``, and
``pricing.toml``) and can be deleted and rebuilt identically at any time.

Schema combines:
- Session catalog (whole numbers + UTC ``Z`` instants, sln-positioned),
  lineage, aliases (legacy ULIDs), workspaces, the project of each session and
  what is said of projects, transcript events, pure folds
  (economy, tools, files, turn_metrics, shell:* tags), and folded user
  annotations.
- What harnesslog could not take in of each log, and which logs could not be read at all (``source_ledger``).
- ``ftsvec`` search tables (``searchidx_*`` via :meth:`ftsvec.Index.ensure_schema`).
- ``platmap`` cache (``atlas_cache`` storing ``sheet/v1`` and
  ``neighbours/v1`` bytes plus index-generation provenance).

On a server that several people push to, the index is the disjoint union of
what each account's index would be: every session and workspace has an
``owner``, the account it is of (NULL for the server's own), and an id made of
the account and the reference, so two people's copies of one session are two
rows. What the tables below say of a session they say of that copy. Only the
search tables, the vectors behind them and the atlas are of the whole pool.

Concurrency & crash-safety protocols (verified in ``specs/index_swap.spock`` and
``specs/index_inplace.spock``):
- The live ``index.db`` stays in ``PRAGMA journal_mode=DELETE`` (zero persistent
  ``-wal``/``-shm`` sidecars), so active ``mode=ro`` readers pin their open
  inode cleanly while ``os.replace(staged, live)`` atomically publishes a
  complete, self-contained new inode.
- Full rebuilds stage into a temporary WAL DB, acquire exclusive ``flock`` on
  ``<live>.lock``, make sure that the live index knows nothing of the stores that
  the staged one does not, replay annotations appended during the build, checkpoint and
  switch to ``journal_mode=DELETE`` + ``fsync``, recover any hot rollback
  journal into its owning ``live_path`` inode via :func:`recover_hot_journal`,
  and only then ``os.replace(staged, live)`` + ``fsync(parent)``.
- Incremental updates (:func:`siftd.index.update.update_index`) and live tag
  mutations (:func:`siftd.index.tagmut.apply_tag_mutation`) serialize on
  ``<live>.lock``, recover any hot rollback journal into its owning inode first,
  open ``index.db`` in ``DELETE`` mode with ``ensure_schema=False`` (``mode=rw``
  so missing files are never created as 0-byte stubs), and commit once.
"""

from __future__ import annotations

import contextlib
import fcntl
import glob
import json
import mmap
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from ftsvec import Index as SearchIndex

from siftd.legacy.reader import Connection
from siftd.paths import index_lock_path, survey_lock_path

if TYPE_CHECKING:
    from siftd.index.folds import FoldedSession

INDEX_SCHEMA_VERSION = 7

#: The tables by which an index is known for one, of whichever version, so they stay. No other database has all of them:
#: siftd 0.17's ``embeddings.db`` too has an ``index_meta``, with a ``schema_version`` in it.
_MARKS = frozenset({"index_meta", "sessions", "searchidx_meta"})

_DDL = """
CREATE TABLE IF NOT EXISTS index_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- A folder of one account: the same path on two people's machines is two folders.
CREATE TABLE IF NOT EXISTS workspaces (
    id            TEXT PRIMARY KEY,          -- deterministic w_<24 base32>
    owner         TEXT,                      -- the account, NULL without one
    path          TEXT NOT NULL,             -- normalized absolute path
    git_remote    TEXT,
    first_seen_at TEXT NOT NULL,             -- UTC Z
    last_seen_at  TEXT NOT NULL              -- UTC Z
);
CREATE INDEX IF NOT EXISTS idx_workspaces_owner ON workspaces(owner, path);
CREATE INDEX IF NOT EXISTS idx_workspaces_remote ON workspaces(git_remote);

-- Catalog row: whole numbers only (tokens, turns, errors, duration_ms) + UTC Z instants.
-- Never stores USD cost (cost lives in derived session_economy / session_model_usage).
CREATE TABLE IF NOT EXISTS sessions (
    id                 TEXT PRIMARY KEY,          -- deterministic s_<24 base32>
    owner              TEXT,                      -- the account whose copy it is, NULL without one
    canonical_ref      TEXT NOT NULL,             -- session:<harness>/<sid>: one row an owner
    harness            TEXT NOT NULL,             -- claude_code, codex_cli, ...
    harness_source     TEXT,                      -- anthropic, openai, google, multi, ...
    sid                TEXT NOT NULL,             -- per-harness canonical sid
    external_id        TEXT NOT NULL,             -- harnesslog Conversation.external_id
    source_kind        TEXT NOT NULL,             -- 'vault' | 'imported' (rows of siftd.db in it) | 'legacy'
    source_device      TEXT,                      -- capturing or importing device, NULL (legacy)
    source_ref         TEXT,                      -- vault source name or legacy file/db path
    received           TEXT,                      -- the server it came from, if that is sent some projects only
    cache_key          TEXT,                      -- harnesslog cache_key (NULL for imported/legacy/uncacheable)
    workspace_id       TEXT REFERENCES workspaces(id) ON DELETE SET NULL,
    workspace_path     TEXT,
    git_remote         TEXT,                      -- of its repository, by its log or as git said at capture
    old_remote         TEXT,                      -- and what siftd.db had for it
    repository         TEXT,                      -- the folder that is at, as git said at capture; '' for none
    said_branch        TEXT,                      -- by its log or as git said at capture
    old_branch         TEXT,                      -- and what siftd.db had for it
    branch             TEXT AS (COALESCE(said_branch, old_branch)),
    project            TEXT,                      -- the one it is in (index/projects.py), NULL for none
    project_by         TEXT,                      -- by what that is known: said, place, repository, ...
    project_at         TEXT,                      -- the reference of what says so
    model              TEXT,                      -- primary/display model name
    started_at         TEXT NOT NULL,             -- UTC Z
    ended_at           TEXT,                      -- UTC Z or NULL
    duration_ms        INTEGER,                   -- whole ms or NULL
    title              TEXT NOT NULL DEFAULT '',  -- what a person would call it, one line of at most 160 characters
    opening            TEXT NOT NULL DEFAULT '',  -- how it opens, on one line
    preamble           INTEGER NOT NULL DEFAULT 0 CHECK (preamble IN (0, 1)),
    prompts            INTEGER NOT NULL DEFAULT 0,
    responses          INTEGER NOT NULL DEFAULT 0,
    tool_calls         INTEGER NOT NULL DEFAULT 0,
    error_count        INTEGER NOT NULL DEFAULT 0,
    input_tokens       INTEGER NOT NULL DEFAULT 0,
    output_tokens      INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_5m     INTEGER NOT NULL DEFAULT 0,
    cache_write_1h     INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens   INTEGER NOT NULL DEFAULT 0,
    total_tokens       INTEGER NOT NULL DEFAULT 0,
    parent_id          TEXT,                      -- resolved parent session id (if known)
    parent_kind        TEXT,                      -- 'subagent' | 'fork' | 'resume' | 'branch' | NULL
    agent_type         TEXT,
    agent_description  TEXT,
    files_recorded     INTEGER NOT NULL DEFAULT 1 CHECK (files_recorded IN (0, 1)),
    erased_lines       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_harness ON sessions(harness);
CREATE INDEX IF NOT EXISTS idx_sessions_workspace ON sessions(workspace_id);
CREATE INDEX IF NOT EXISTS idx_sessions_ref ON sessions(canonical_ref, owner);
CREATE INDEX IF NOT EXISTS idx_sessions_external ON sessions(external_id, harness);
CREATE INDEX IF NOT EXISTS idx_sessions_owner ON sessions(owner, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_parent ON sessions(parent_id);
CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project, owner);

-- What people say of projects, each account of its own, as far as it is in effect: which project a folder or a
-- repository's address is in, and what a project is tagged. What is said of one session stands with the session.
CREATE TABLE IF NOT EXISTS project_lines (
    owner   TEXT,                                 -- the account, NULL without one
    target  TEXT NOT NULL,                        -- folder:..., repository:... or project:...
    tag     TEXT,                                 -- of a project; NULL where a project is named instead
    project TEXT,
    at      TEXT NOT NULL,                        -- UTC Z
    by      TEXT NOT NULL
);

-- The other ids a session is found by: a legacy ULID, and for an account's copy the id it has on that person's own
-- machine. Two accounts' copies of one session share both.
CREATE TABLE IF NOT EXISTS session_aliases (
    alias      TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    PRIMARY KEY (alias, session_id)
);
CREATE INDEX IF NOT EXISTS idx_session_aliases_session ON session_aliases(session_id);

-- Lineage edges (one per kind per session; parent_external_id resolved to parent_session_id).
CREATE TABLE IF NOT EXISTS session_links (
    session_id         TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    kind               TEXT NOT NULL,             -- subagent | fork | resume | branch
    parent_external_id TEXT NOT NULL,
    parent_session_id  TEXT,
    anchor             TEXT,
    PRIMARY KEY (session_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_session_links_parent ON session_links(parent_session_id);

-- Derived USD economy per session (recomputable from pricing.toml).
CREATE TABLE IF NOT EXISTS session_economy (
    session_id           TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    cost_basis           TEXT NOT NULL,           -- 'responses' | 'session'
    cost                 REAL,                    -- NULL = unpriced, never $0
    cost_uncached_input  REAL,
    cost_cache_read      REAL,
    cost_cache_write     REAL,
    cost_output          REAL,
    cache_dividend       REAL
);

-- Token & cost rollup within a session per model and who served it, for each of them has a price of its own.
CREATE TABLE IF NOT EXISTS session_model_usage (
    session_id          TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    model               TEXT NOT NULL,
    provider            TEXT,
    responses           INTEGER NOT NULL DEFAULT 0,
    input_tokens        INTEGER NOT NULL DEFAULT 0,
    output_tokens       INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens   INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens  INTEGER NOT NULL DEFAULT 0,
    cost                REAL,                         -- NULL = unpriced, never $0; and its parts, as of the session
    cost_uncached_input REAL,
    cost_cache_read     REAL,
    cost_cache_write    REAL,
    cost_output         REAL,
    cache_dividend      REAL,
    PRIMARY KEY (session_id, model, provider)
);
CREATE INDEX IF NOT EXISTS idx_session_model_usage_model ON session_model_usage(model);

-- Per-session tool counts and error counts.
CREATE TABLE IF NOT EXISTS session_tools (
    session_id  TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    tool_name   TEXT NOT NULL,
    call_count  INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (session_id, tool_name)
);

-- Derived shell:* tags folded from tool calls (never persisted in annotations.jsonl).
CREATE TABLE IF NOT EXISTS session_tool_tags (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    tag        TEXT NOT NULL,
    call_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (session_id, tag)
);

-- Folded durable user annotations (from annotations/*.jsonl + legacy user tags), those that come with a session's
-- project, and derived session-level tags ('siftd:derivative', 'siftd:warmup', 'siftd:suggestion', 'siftd:unanswered').
CREATE TABLE IF NOT EXISTS session_tags (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    tag        TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('user', 'project', 'derived')),
    applied_at TEXT NOT NULL,                     -- UTC Z
    applied_by TEXT NOT NULL,
    PRIMARY KEY (session_id, tag)
);
CREATE INDEX IF NOT EXISTS idx_session_tags_tag ON session_tags(tag, session_id);

-- Session-level attributes preserved from decoders or legacy DB (e.g. custom title).
CREATE TABLE IF NOT EXISTS session_attributes (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    key        TEXT NOT NULL,
    value      TEXT NOT NULL,
    scope      TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (session_id, key, scope)
);

-- Per-session touched file summaries (backing GET /api/v1/conversations/{id}/files).
CREATE TABLE IF NOT EXISTS session_files (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    path       TEXT NOT NULL,                     -- absolute path
    basename   TEXT NOT NULL,
    reads      INTEGER NOT NULL DEFAULT 0,
    edits      INTEGER NOT NULL DEFAULT 0,
    writes     INTEGER NOT NULL DEFAULT 0,
    turns_json TEXT NOT NULL,                     -- ascending JSON array of turn ordinals
    first_at   TEXT NOT NULL,                     -- UTC Z
    last_at    TEXT NOT NULL,                     -- UTC Z
    PRIMARY KEY (session_id, path)
);
CREATE INDEX IF NOT EXISTS idx_session_files_path ON session_files(path, session_id);

-- Per-turn metrics fold (backing ?visible=metrics on GET /api/v1/conversations/{id}).
CREATE TABLE IF NOT EXISTS turn_metrics (
    session_id            TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    turn                  INTEGER NOT NULL,       -- 0-based turn ordinal
    started_at            TEXT NOT NULL,          -- UTC Z
    ended_at              TEXT,                   -- UTC Z or NULL
    duration_ms           INTEGER,                -- whole ms or NULL
    responses             INTEGER NOT NULL DEFAULT 0,
    input_tokens          INTEGER NOT NULL DEFAULT 0,
    output_tokens         INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens     INTEGER NOT NULL DEFAULT 0,
    cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
    context_tokens        INTEGER,                -- last response input tokens or NULL
    cost                  REAL,
    cumulative_cost       REAL,
    cumulative_tokens     INTEGER NOT NULL DEFAULT 0,
    models_json           TEXT NOT NULL DEFAULT '[]',
    tool_calls            INTEGER NOT NULL DEFAULT 0,
    tool_errors           INTEGER NOT NULL DEFAULT 0,
    tool_tags_json        TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (session_id, turn)
);

-- Ordered transcript events (prompts, responses, tool_calls).
CREATE TABLE IF NOT EXISTS events (
    id              TEXT PRIMARY KEY,             -- deterministic e_<24 base32>
    session_id      TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    kind            TEXT NOT NULL CHECK (kind IN ('prompt', 'response', 'tool_call')),
    turn            INTEGER NOT NULL,             -- 0-based turn ordinal
    seq             INTEGER NOT NULL,             -- strict total order within session
    parent_event_id TEXT,
    external_id     TEXT,
    timestamp       TEXT NOT NULL,                -- UTC Z
    model           TEXT,
    provider        TEXT,
    input_tokens    INTEGER,
    output_tokens   INTEGER,
    cache_read      INTEGER,
    cache_creation  INTEGER,
    tool_name       TEXT,
    raw_tool_name   TEXT,
    tool_status     TEXT,                         -- success | error | pending | NULL
    tool_input      TEXT,                         -- JSON text
    tool_result     TEXT,                         -- JSON text
    tool_tags_json  TEXT NOT NULL DEFAULT '[]',   -- derived shell:* tags for this tool_call
    legacy_id       TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_session_seq ON events(session_id, seq);
CREATE INDEX IF NOT EXISTS idx_events_session_turn ON events(session_id, turn, seq);
CREATE INDEX IF NOT EXISTS idx_events_legacy ON events(legacy_id) WHERE legacy_id IS NOT NULL;
-- The few responses with no token counts: what GET /api/v1/stats needs of the events, without reading them all.
CREATE INDEX IF NOT EXISTS idx_events_untokened ON events(session_id)
    WHERE kind = 'response' AND input_tokens IS NULL AND output_tokens IS NULL;

CREATE TABLE IF NOT EXISTS event_content (
    event_id    TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    block_index INTEGER NOT NULL,
    block_type  TEXT NOT NULL,                    -- text | thinking | tool_use | tool_result | ...
    content     TEXT NOT NULL,                    -- JSON-encoded block payload
    PRIMARY KEY (event_id, block_index)
);

-- What harnesslog could not take in of a log, by reason: records of a kind it does not know, and records it knows and
-- found no place for. The rows of a log are of that log alone, each copy by itself, also when no conversation came of
-- it. A reason is a name and never what a record says (index/ledger.py). An 'unread' log is left out altogether: it has
-- this one row, of no records, and the reason says what became of the reading (index/reading.py).
CREATE TABLE IF NOT EXISTS source_ledger (
    owner       TEXT,                             -- the account whose log it is, NULL without one
    device      TEXT NOT NULL,                    -- the log in the vault: cap:<device>/<source>@<generation>
    source      TEXT NOT NULL,
    generation  INTEGER,                          -- NULL where its files do not even say that
    harness     TEXT NOT NULL,
    disposition TEXT NOT NULL CHECK (disposition IN ('unknown', 'orphan', 'unread')),
    reason      TEXT NOT NULL,
    records     INTEGER NOT NULL,
    first_at    TEXT,                             -- UTC Z, or NULL in a log that never says when
    line        INTEGER                           -- of the first of them, or NULL when no line is to be named
);
CREATE INDEX IF NOT EXISTS idx_source_ledger_source ON source_ledger(owner, device, source);

-- Cached platmap artifacts (sheet/v1 + neighbours/v1) paired with this index.
CREATE TABLE IF NOT EXISTS atlas_cache (
    key                TEXT PRIMARY KEY,          -- default, stop:<pull>, doc_vectors or due (siftd.index._atlas)
    status             TEXT NOT NULL,             -- of default: ready | empty | building; else internal
    index_generation   INTEGER NOT NULL,
    model              TEXT NOT NULL,
    dimension          INTEGER NOT NULL,
    built_at           TEXT NOT NULL,             -- UTC Z
    surveyed_at        TEXT NOT NULL,             -- UTC Z
    sheet_digest       TEXT NOT NULL,
    sheet_blob         BLOB NOT NULL,             -- platmap.dumps() (sheet/v1)
    neighbours_digest  TEXT,
    neighbours_blob    BLOB,                      -- platmap.dumps_neighbours() (neighbours/v1)
    meta_json          TEXT NOT NULL DEFAULT '{}' -- the survey as an atlas answer shows it
);
"""


def _sqlite_ro_uri(path: Path) -> str:
    return f"file:{quote(str(path.resolve()), safe='/')}?mode=ro"


def _sqlite_rw_uri(path: Path) -> str:
    return f"file:{quote(str(path.resolve()), safe='/')}?mode=rw"


def ensure_index_schema(conn: sqlite3.Connection) -> SearchIndex:
    """Create all siftd index tables and ftsvec ``searchidx_*`` tables idempotently."""
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(_DDL)
    conn.execute(
        "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('schema_version', ?)",
        (str(INDEX_SCHEMA_VERSION),),
    )
    return SearchIndex.ensure_schema(conn)


def read_schema_version(conn: sqlite3.Connection) -> int | None:
    """Return the index schema version, or None if the database is uninitialized. Where a damaged file says something
    that is no number, that is version 0, which no siftd wrote."""
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'index_meta'").fetchone()
    if row is None:
        return None
    ver = conn.execute("SELECT value FROM index_meta WHERE key = 'schema_version'").fetchone()
    if ver is None:
        return None
    return int(ver[0]) if str(ver[0]).isdecimal() else 0


class NotAnIndexError(FileExistsError):
    """Raised instead of writing to a file that is not siftd's index, or in its place."""


def _is_an_index(path: Path) -> bool:
    if not path.is_file():
        return False
    if (size := path.stat().st_size) == 0:
        return True
    conn = open_index_ro(path)
    try:
        tables = {str(name) for (name,) in conn.execute("SELECT name FROM sqlite_master")}
        # An empty database is one page. A damaged one may look empty, and be anything.
        return tables >= _MARKS or (not tables and size <= conn.execute("PRAGMA page_size").fetchone()[0])
    except sqlite3.DatabaseError as exc:
        if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
    finally:
        conn.close()
    # Damaged, or a write to it was cut off. The rows in which SQLite keeps its tables' names may still be there.
    with path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        return all(raw.find(f"table{name}{name}".encode()) >= 0 for name in _MARKS)


def require_an_index(path: Path) -> None:
    """Refuse to write to what stands at ``path`` unless that is siftd's index: of any version, empty, or damaged but
    still to be known for one. siftd makes its index anew whenever it has to, and a path given by mistake may be that
    of somebody's only copy of something else. The caller holds :func:`index_write_lock`: SQLite says that it is busy
    while somebody writes there, and then nobody can tell."""
    if path.exists() and not _is_an_index(path):
        link = f", which is {path.resolve()}," if path.is_symlink() else ""
        raise NotAnIndexError(
            f"{path}{link} is not siftd's index, or is too damaged to be known for one, and siftd writes its index "
            "there. It was left as it is: move it away, or name another path for the index (--index, or index.path in "
            "the config)"
        )


def refuse_early(path: Path) -> None:
    """:func:`require_an_index` for whoever does not hold the index yet: before any work is done, or anything is put
    beside it. While somebody else writes there it lets pass, and whoever goes on asks again once they hold it."""
    with contextlib.suppress(sqlite3.OperationalError):
        require_an_index(path)


def open_index_ro(path: Path) -> sqlite3.Connection:
    """Single door for read-only index connections (serve & read CLI/MCP queries)."""
    conn = sqlite3.connect(_sqlite_ro_uri(path), uri=True, check_same_thread=False, factory=Connection)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
    except BaseException:
        conn.close()
        raise
    return conn


def open_index_rw(path: Path, *, ensure_schema: bool = True) -> sqlite3.Connection:
    """Open the live index for locked in-place updates, tag mutations, or hot-journal recovery.

    Keeps the live database in ``PRAGMA journal_mode=DELETE`` (zero persistent
    ``-wal``/``-shm`` sidecars) and installs ``PRAGMA busy_timeout=5000`` before
    touching the pager so hot-journal recovery waits for active ``SHARED``
    readers instead of failing immediately with ``SQLITE_BUSY``.

    When ``ensure_schema=False``, opens via URI ``?mode=rw`` so a missing path
    raises :class:`sqlite3.OperationalError` instead of creating a 0-byte file
    and an existing schema version is never overwritten.

    What a transaction changes stays in memory until it commits, however much that is. By itself SQLite writes to the
    file as soon as its cache is full, 2 MB, and no reader gets in from then on until the commit.

    A file that is not an index is refused (:func:`require_an_index`).
    """
    require_an_index(path)
    if ensure_schema:
        path.parent.mkdir(parents=True, exist_ok=True)
        orphan_journal = Path(f"{path}-journal")
        if not path.is_file() and orphan_journal.exists():
            orphan_journal.unlink(missing_ok=True)
            _fsync_path(path.parent)
        target, use_uri = str(path), False
    else:
        target, use_uri = _sqlite_rw_uri(path), True

    conn = sqlite3.connect(target, uri=use_uri, check_same_thread=False, factory=Connection)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.execute("PRAGMA cache_spill = OFF")
        conn.execute("PRAGMA secure_delete = ON")  # or an erased text would stay in the file for others to read
        conn.execute("PRAGMA foreign_keys = ON")
        if ensure_schema:
            ensure_index_schema(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def open_staging_index(staged_path: Path | None) -> sqlite3.Connection:
    """Open a fresh staging index for bulk rebuild (caller finalizes via ``finalize_and_swap_index``). Without a path it
    is in memory, to try on it whether the tables take a session's rows."""
    if staged_path is not None:
        staged_path.parent.mkdir(parents=True, exist_ok=True)
        for ext in ("", "-wal", "-shm", "-journal"):
            Path(f"{staged_path}{ext}").unlink(missing_ok=True)
    conn = sqlite3.connect(str(staged_path or ":memory:"), check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        ensure_index_schema(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def insert_many(
    conn: sqlite3.Connection, table: str, rows: Sequence[Mapping[str, Any]], *, or_replace: bool = False
) -> None:
    """Insert a non-empty sequence of uniform dict rows into ``table``."""
    if rows:
        cols = tuple(rows[0])
        conn.executemany(
            (
                f"{'INSERT OR REPLACE' if or_replace else 'INSERT'} INTO {table} ({', '.join(cols)}) VALUES "
                f"({', '.join(f':{c}' for c in cols)})"
            ),
            rows,
        )


def insert_folded_session(conn: sqlite3.Connection, folded: FoldedSession) -> None:
    """Insert one folded session's catalog row and all child tables."""
    for table, rows, rep in (
        ("sessions", (folded.catalog,), False),
        ("session_aliases", folded.aliases, False),
        ("session_links", folded.links, False),
        ("session_economy", (folded.economy,), False),
        ("session_model_usage", folded.model_usage, False),
        ("session_tools", folded.tools, False),
        ("session_tool_tags", folded.tool_tags, False),
        ("session_attributes", folded.attributes, True),
        ("session_files", folded.files, False),
        ("turn_metrics", folded.turn_metrics, False),
        ("events", folded.events, False),
        ("event_content", folded.event_content, False),
    ):
        insert_many(conn, table, rows, or_replace=rep)


def insert_workspace(conn: sqlite3.Connection, workspace: Mapping[str, Any]) -> None:
    """Insert a folded session's workspace unless it is there."""
    conn.execute(
        "INSERT OR IGNORE INTO workspaces (id, owner, path, git_remote, first_seen_at, last_seen_at) "
        "VALUES (:id, :owner, :path, :git_remote, :first_seen_at, :last_seen_at)",
        workspace,
    )


def refresh_workspaces(conn: sqlite3.Connection, owner: str | None, only: Collection[str] | None = None) -> None:
    """Have each folder of ``owner``'s, or ``only`` some, say what its conversations do: from when to when they ran
    there, and the git remote of the first by id that has one. A folder with none left goes."""
    these = "owner IS ?" if only is None else "owner IS ? AND id IN (SELECT value FROM json_each(?))"
    args = (owner,) if only is None else (owner, json.dumps(sorted(only)))
    in_it = "FROM sessions s WHERE s.workspace_id = workspaces.id"
    conn.execute(f"DELETE FROM workspaces WHERE {these} AND NOT EXISTS (SELECT 1 {in_it})", args)
    conn.execute(
        "UPDATE workspaces SET (first_seen_at, last_seen_at) = "
        f"(SELECT MIN(s.started_at), MAX(COALESCE(NULLIF(s.ended_at, ''), s.started_at)) {in_it}), "
        f"git_remote = (SELECT s.git_remote {in_it} AND s.git_remote != '' ORDER BY s.id LIMIT 1) WHERE {these}",
        args,
    )


def is_hot_journal_error(exc: BaseException, live_path: Path) -> bool:
    """Return True when ``exc`` indicates a read-only open hit a hot rollback journal at ``live_path``."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if code == getattr(sqlite3, "SQLITE_READONLY_ROLLBACK", 776):
        return True
    journal_exists = Path(f"{live_path}-journal").exists()
    if code is not None and (code & 0xFF) == sqlite3.SQLITE_READONLY and journal_exists:
        return True
    return journal_exists and "readonly" in str(exc).lower()


def recover_hot_journal(live_path: Path) -> bool:
    """Recover a leftover rollback journal into its owning ``live_path`` inode.

    Caller MUST hold :func:`index_write_lock` on ``live_path``. Returns ``True``
    if a sibling ``<live_path>-journal`` existed and was recovered (or unlinked
    as an orphan when ``live_path`` is absent), ``False`` when no journal was
    present. SQLite errors propagate so callers decide how to handle busy vs
    corrupt states.
    """
    journal_path = Path(f"{live_path}-journal")
    if not journal_path.exists():
        return False
    if not live_path.is_file():
        journal_path.unlink(missing_ok=True)
        _fsync_path(live_path.parent)
        return True
    conn = open_index_rw(live_path, ensure_schema=False)
    try:
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    finally:
        conn.close()
    if journal_path.exists():
        journal_path.unlink(missing_ok=True)
    _fsync_path(live_path.parent)
    return True


@contextlib.contextmanager
def index_write_lock(live_path: Path) -> Iterator[None]:
    """Exclusive flock serializing live index swaps, incremental updates, and live tag mutations."""
    refuse_early(live_path)
    lock_file = index_lock_path(live_path)
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


@contextlib.contextmanager
def run_folder(live_path: Path) -> Iterator[Path]:
    """A folder beside the index for what one run of an ingest makes and nobody needs after it: an index that is not
    whole yet, the copy of a database it is reading. A run that is killed leaves its folder, and the next one clears it
    away: whose run is alive holds a lock on it."""
    refuse_early(live_path)
    live_path.parent.mkdir(parents=True, exist_ok=True)
    for left in live_path.parent.glob(f".{glob.escape(live_path.name)}.*.run"):
        if (lock := _lock_folder(left)) is not None:
            shutil.rmtree(left, ignore_errors=True)
            os.close(lock)
    lock = None
    while lock is None:  # Before it was locked, another run may have taken it for one that was left.
        folder = Path(tempfile.mkdtemp(prefix=f".{live_path.name}.", suffix=".run", dir=live_path.parent))
        lock = _lock_folder(folder)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        os.close(lock)


def _lock_folder(folder: Path) -> int | None:
    """The only lock on ``folder``, None when somebody else has it, or took the folder away, or keeps it closed."""
    try:
        fd = os.open(folder, os.O_RDONLY)
    except (FileNotFoundError, PermissionError):
        return None
    with contextlib.suppress(BlockingIOError):
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if folder.is_dir():
            return fd
    os.close(fd)
    return None


@contextlib.contextmanager
def survey_turn(live_path: Path) -> Iterator[bool]:
    """Whether the atlas of ``live_path`` is this process's to survey, for as long as it is held. A second one gets
    False at once instead of a wait: the first is making the survey it would."""
    fd = os.open(survey_lock_path(live_path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def _fsync_path(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def finalize_and_swap_index(
    staged_conn: sqlite3.Connection,
    staged_path: Path,
    live_path: Path,
    *,
    on_before_swap: Callable[[sqlite3.Connection], None] | None = None,
) -> None:
    """Finalize a staging index to a self-contained single file and atomically swap it into ``live_path``.

    Protocol (proven in ``specs/index_swap.spock`` and ``specs/index_inplace.spock``):
    1. Acquire exclusive ``index_write_lock(live_path)`` so no in-place update,
       live annotation write, or competing rebuild races the swap.
    2. Run ``on_before_swap(staged_conn)`` (replaying any ``annotations/*.jsonl``
       events appended during the build) and commit. Where the live index has moved
       on since the staged one was made, it raises: the lock is let go, nothing has
       changed, and ``staged_conn`` is still open for another try.
    3. Checkpoint WAL and switch ``staged_conn`` to ``PRAGMA journal_mode=DELETE``,
       eliminating ``-wal``/``-shm`` sidecars completely, then close and ``fsync``.
    4. Call :func:`recover_hot_journal` on ``live_path`` BEFORE ``os.replace`` so
       any leftover rollback journal is always rolled back into its own inode and
       never applied to the incoming staged inode. Only if ``live_path`` itself is
       ``SQLITE_NOTADB`` or ``SQLITE_CORRUPT`` are ``live_path`` and its journal
       unlinked in durable order (``live_path`` -> fsync -> ``-journal`` -> fsync).
       By then :func:`require_an_index` has seen that it is siftd's index: whatever
       else stands there is not replaced.
    5. Atomically ``os.replace(staged_path, live_path)`` and ``fsync`` the parent dir.
    """
    live_path.parent.mkdir(parents=True, exist_ok=True)
    with index_write_lock(live_path):
        require_an_index(live_path)
        if on_before_swap is not None:
            on_before_swap(staged_conn)
        staged_conn.commit()
        staged_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        staged_conn.execute("PRAGMA journal_mode = DELETE")
        staged_conn.commit()
        staged_conn.close()
        _fsync_path(staged_path)
        try:
            recover_hot_journal(live_path)
        except sqlite3.DatabaseError as exc:
            base = (getattr(exc, "sqlite_errorcode", 0) or 0) & 0xFF
            if base in (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT):
                live_path.unlink(missing_ok=True)
                _fsync_path(live_path.parent)
                Path(f"{live_path}-journal").unlink(missing_ok=True)
                _fsync_path(live_path.parent)
            else:
                raise
        os.replace(staged_path, live_path)
        _fsync_path(live_path.parent)
