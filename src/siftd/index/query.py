"""Read-only query boundary over the disposable SQLite index."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, NamedTuple

from ftsvec import Embedder, EmbedderUnavailable, Hit, Role, VectorStore, matches, parse_query, search
from ftsvec import Index as SearchIndex
from harnesslog.tree import CONTAINMENT_KINDS
from rawcask import Reader, normalize_device

from siftd.annotations import AnnotationEvent, fold_annotations
from siftd.capture.journal import journaled
from siftd.capture.vault import as_it_was, conversation_named, erased_from, last_kept, received_logs
from siftd.ids import canonical_sid, imported_ref, session_id, session_ref
from siftd.index._atlas import read_atlas, read_related
from siftd.index._db import (
    AmbiguousPrefixError,
    IndexBusyError,
    IndexUnavailableError,
    Kept,
    NewerIndexError,
    file_identity,
    leave_a_newer,
    newer_index,
    read_index_meta,
    resolve_event_row,
    resolve_session_row,
    ro_connection,
)
from siftd.index._files import files_sql, names_like, touched_by
from siftd.index._query_detail import (
    best_passages,
    build_conversation_detail,
    build_conversation_files,
    build_event_detail,
    event_turns,
    find_moments,
    told_of,
)
from siftd.index._query_stats import (
    UnreadLog,
    build_ledger,
    build_projects_list,
    build_stats,
    build_stats_economy,
    build_tags_list,
    build_workspace_detail,
    build_workspaces_list,
    unread_logs,
)
from siftd.index._rules import (
    ASIDE_TAGS,
    DERIVATIVE_TAG,
    NO_MODEL,
    Saying,
    as_dict,
    is_search_of_siftd,
    parse_date_bound,
    said_only_in,
)
from siftd.index.changes import (
    OldNames,
    OldPlace,
    SessionRank,
    SourceEntry,
    beside_a_log,
    decode_source_entry,
    inc_state_key,
    join_old_names,
    parse_inc_state,
    parse_inc_states,
    rank_for_folded,
    should_replace_existing,
    source_fingerprints_from_state,
    source_key,
    split_source_key,
)
from siftd.index.embedder import HOW_TO_SET_UP, EmbedderConfigError
from siftd.index.fingerprints import (
    Log,
    UnreadableAccount,
    compute_build_stamp,
    fold_old_conversation,
    harness_versions,
    legacy_digest,
    scan_account,
    scan_vault_fingerprints,
)
from siftd.index.folds import FoldedSession, said_in
from siftd.index.ledger import UNREAD
from siftd.index.lineage import candidate_parent_refs
from siftd.index.placing import (
    came_from,
    facts_by,
    facts_in,
    facts_of,
    project_fields,
    rows_of_facts,
    touched_by_each,
)
from siftd.index.projects import Facts, Placed, Said, Touched, place_all, places_over
from siftd.index.reading import LogReader
from siftd.index.rebuild import (
    docs_without_vectors,
    erased_up_to,
    had_logs,
    kept_out,
    left_out_in_doubt,
    refused_texts,
    tag_events,
)
from siftd.index.schema import INDEX_SCHEMA_VERSION, read_schema_version, run_folder
from siftd.index.stamp import FOLD_VERSION
from siftd.index.tags import NO_TAGS_ASKED, TagFilter, legacy_tags_to_events
from siftd.legacy.reader import LegacySession, read_legacy_watermark
from siftd.paths import account_dirs, is_there, pricing_override_file
from siftd.pricing import PricingTable, load_pricing_reference

__all__ = [
    "AmbiguousPrefixError",
    "IndexBusyError",
    "IndexState",
    "IndexUnavailableError",
    "UnreadLog",
    "get_atlas",
    "get_conversation_detail",
    "get_conversation_files",
    "get_event_detail",
    "get_health",
    "get_index_state",
    "get_related",
    "get_stats",
    "get_stats_economy",
    "get_workspace_detail",
    "list_conversations",
    "list_projects",
    "list_tags",
    "list_workspaces",
    "places_of_running",
    "resolve_session_id",
    "search_index",
]


def resolve_session_id(index_path: Path, ref_or_id: str) -> str | None:
    with ro_connection(index_path) as conn:
        row = resolve_session_row(conn, ref_or_id)
        return str(row["id"]) if row is not None else None


def get_health(index_path: Path, *, include_counts: bool = True) -> dict[str, Any]:
    """What stands there, whoever made it. ``migration_pending``: an older siftd did, and the next ingest makes it anew.
    ``made_with`` is there where a newer one did, and this one leaves it as it is."""
    db_id = hashlib.sha256(str(index_path.resolve()).encode("utf-8")).hexdigest()
    size_bytes, conversations, unread, migration_pending, newer = 0, 0, 0, False, None
    if index_path.is_file():
        size_bytes = index_path.stat().st_size
        with ro_connection(index_path, any_version=True) as conn:
            other = read_schema_version(conn) != INDEX_SCHEMA_VERSION
            newer = newer_index(read_index_meta(conn))
            migration_pending = other and newer is None
            row = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()
            conversations = int(row[0]) if row is not None else 0
            if not other:
                row = conn.execute("SELECT COUNT(*) FROM source_ledger WHERE disposition = ?", (UNREAD,)).fetchone()
                unread = int(row[0])
    return {
        "service": "siftd",
        "status": "ok",
        "db_id": db_id,
        "migration_pending": migration_pending,
        **({"made_with": newer.made_with} if newer else {}),
        **({"logs_left_out": unread} if unread else {}),
        **({"db_size_bytes": size_bytes, "conversations": conversations} if include_counts else {}),
    }


@dataclass(frozen=True)
class IndexState:
    """Whether this siftd can answer from the index, whose files are in it, what harnesslog left out of them, and which
    of them are left out themselves."""

    standing: Literal["current", "missing", "unreadable", "newer", "other-siftd", "other-harnesslog"]
    newer: NewerIndexError | None = None  # what to say of one that a newer siftd made
    accounts: frozenset[str | None] | None = None  # None where it does not say
    ledger: tuple[dict[str, Any], ...] = ()
    unread: tuple[UnreadLog, ...] = ()
    from_old_database: int = 0  # the conversations it takes from siftd.db, which nothing else has
    unpriced: tuple[dict[str, Any], ...] = ()  # the models with tokens and no price, the most tokens first
    without_vectors: int = 0  # the conversations that search by meaning does not find, where it is set up
    erased_up_to: dict[str, int] | None = None  # what is gone from its pages too (rebuild.told_to_erase)
    had_logs: frozenset[str] = frozenset()  # the accounts, also one whose vault is lost since (rebuild.had_logs)
    #: The logs of conversations that something was erased from by no word of the vault (rebuild.left_out_in_doubt).
    in_doubt: tuple[tuple[str, str], ...] = ()


def _unpriced_models(conn: sqlite3.Connection) -> tuple[dict[str, Any], ...]:
    """Each model and who served it, where a conversation has tokens of it and no cost. What a log gives no model
    name for, or a harness wrote itself, needs no price."""
    rows = conn.execute(
        "SELECT model, provider, COUNT(*) AS conversations, SUM(input_tokens + output_tokens) AS tokens "
        "FROM session_model_usage "
        "WHERE cost IS NULL AND input_tokens + output_tokens > 0 AND model NOT IN ('unknown', ?) "
        "GROUP BY model, provider ORDER BY tokens DESC, conversations DESC, model, provider",
        (NO_MODEL,),
    )
    return tuple(dict(row) for row in rows)


def own_stamp() -> str:
    """The build stamp of an index that this siftd would make of no stores: what it is made with, and nothing else."""
    nowhere: dict[str, Any] = dict.fromkeys(("vault_dir", "accounts_dir", "vectors_dir", "embedder"))
    return compute_build_stamp(pricing_entries=load_pricing_reference(), legacy_watermark=None, **nowhere)


def require_none_newer(index_path: Path) -> None:
    """Raise :class:`NewerIndexError` where a newer siftd made the index, so that this one's next update leaves it."""
    leave_a_newer(index_path, own_stamp())


def damaged_logs(index_path: Path, owner: str | None) -> frozenset[tuple[str, str]]:
    """The logs of ``owner``'s, by device and source, that were not read as a part of them is damaged or gone; none
    where no index can say."""
    try:
        with ro_connection(index_path) as conn:
            logs = [log for log in unread_logs(conn) if log.owner == owner]
    except (IndexBusyError, IndexUnavailableError):
        return frozenset()
    return frozenset((log.at.device, log.at.source) for log in logs if log.kind.startswith("chunk-"))


def logs_not_in(index_path: Path, vault_dir: Path, device: str) -> tuple[int, int]:
    """How many logs of ``vault_dir`` the index does not have as they are there, and how many it leaves out because
    they cannot be read. ``device`` is this machine's name.

    An index that a newer siftd made has nothing that came since, whatever is captured: :class:`NewerIndexError`.
    IndexUnavailableError when the index could not note what it was made from, and so cannot say.
    Somebody waits for the answer, so each log is looked at, which takes a second for some thousands, only where the
    vault was told of something since the index was made from it, or it was made from another.
    """
    with ro_connection(index_path) as conn:
        meta = read_index_meta(conn)
        unread = {source_key(log.at.device, log.at.source) for log in unread_logs(conn) if log.owner is None}
    if newer := newer_index(meta, own_stamp()):
        raise newer
    if _is_made_of(meta, vault_dir) and meta.get("vault_as_of") == str(last_kept(vault_dir)):
        return 0, len(unread)
    if (state := parse_inc_state(meta.get(inc_state_key(None)))) is None:
        raise IndexUnavailableError(_UNNOTED)
    noted = source_fingerprints_from_state(state["sources"])
    there = scan_vault_fingerprints(vault_dir, device=device).fingerprints
    return sum(noted.get(key) != now for key, now in there.items() if key not in unread), len(unread)


def _is_made_of(meta: Mapping[str, str], vault_dir: Path) -> bool:
    return json.loads(meta["build_stamp"])["vault_key"] == str(vault_dir.resolve())


def is_made_of(index_path: Path, vault_dir: Path) -> bool:
    """Whether this siftd's index stands there, with the logs of ``vault_dir`` as this machine's own."""
    with contextlib.suppress(IndexUnavailableError, sqlite3.DatabaseError, LookupError, ValueError):
        with ro_connection(index_path) as conn:
            return _is_made_of(read_index_meta(conn), vault_dir)
    return False


def get_index_state(index_path: Path) -> IndexState:
    """Look at the index, whatever stands there. IndexBusyError alone is raised: then nobody can say."""
    if not index_path.is_file():
        return IndexState("missing")
    try:
        with ro_connection(index_path, any_version=True) as conn:
            meta = read_index_meta(conn)
            if newer := newer_index(meta, own_stamp()):
                return IndexState("newer", newer)
            if read_schema_version(conn) != INDEX_SCHEMA_VERSION or meta.get("fold_version") != str(FOLD_VERSION):
                return IndexState("other-siftd")
            states = parse_inc_states(meta)
            read_alike = json.loads(meta["build_stamp"])["harness_versions"] == harness_versions()
            return IndexState(
                "current" if read_alike else "other-harnesslog",
                accounts=frozenset(states) if states is not None else None,
                ledger=tuple(build_ledger(conn)),
                unread=unread_logs(conn),
                from_old_database=int(meta["from_legacy"]),
                unpriced=_unpriced_models(conn),
                without_vectors=len(docs_without_vectors(conn, space, refused_texts(meta)))
                if (space := meta.get("vectors_space"))
                else 0,
                erased_up_to=erased_up_to(meta),
                had_logs=frozenset(had_logs(meta)),
                in_doubt=tuple(left_out_in_doubt(meta)),
            )
    except (IndexUnavailableError, sqlite3.DatabaseError, LookupError, ValueError):
        return IndexState("unreadable")


_HAS_A_TAG = (
    "(EXISTS (SELECT 1 FROM session_tags st WHERE st.session_id = s.id AND st.tag GLOB ?) OR EXISTS "
    "(SELECT 1 FROM session_tool_tags stt WHERE stt.session_id = s.id AND stt.tag GLOB ?))"
)


def _tag_pattern(tag: str) -> str:
    """The GLOB pattern of ``tag`` to the letter, or of every tag that begins so where it ends in ":"."""
    return re.sub(r"([*?[])", r"[\1]", tag) + ("*" if tag.endswith(":") else "")


def _build_session_filters(
    *,
    owner: str | None = None,
    project: str | None = None,
    workspace: str | None = None,
    workspace_id: str | None = None,
    model: str | None = None,
    harness: str | None = None,
    tags: TagFilter = NO_TAGS_ASKED,
    since: str | None = None,
    before: str | None = None,
    file: str | None = None,
    wrote: str | None = None,
    files_recorded: bool | None = None,
    aside: bool | None = None,
    active: bool = False,
) -> tuple[list[str], list[Any]]:
    """The conditions a listed session meets. ``since`` and ``before`` go by when it began; with ``active``, by when
    anything was said or done in it."""
    clauses: list[str] = []
    params: list[Any] = []
    if workspace:
        clauses.append(
            "(s.workspace_path LIKE ? OR EXISTS (SELECT 1 FROM workspaces w WHERE w.id = s.workspace_id AND "
            "w.git_remote LIKE ?))"
        )
        params.extend((f"%{workspace}%", f"%{workspace}%"))
    if model:
        clauses.append(
            "(s.model LIKE ? OR EXISTS (SELECT 1 FROM session_model_usage m WHERE m.session_id = s.id AND m.model "
            "LIKE ?))"
        )
        params.extend((f"%{model}%", f"%{model}%"))
    for sql, val in (
        ("s.owner = ?", owner),
        ("s.project = ?", project),
        ("s.workspace_id = ?", workspace_id),
        ("s.harness = ?", harness),
        (
            "COALESCE(s.ended_at, s.started_at) >= ?" if active else "s.started_at >= ?",
            first := parse_date_bound(since),
        ),
        ("s.started_at < ?", last := parse_date_bound(before)),
    ):
        if val:
            clauses.append(sql)
            params.append(val)
    if active and first and last:
        clauses.append(
            "EXISTS (SELECT 1 FROM events e WHERE e.session_id = s.id AND e.timestamp >= ? AND e.timestamp < ?)"
        )
        params.extend((first, last))
    for names, joined, none in (
        (tags.any_of, " OR ", False),
        (tags.all_of, " AND ", False),
        (tags.none_of, " OR ", True),
    ):
        if names:
            clauses.append(f"{'NOT ' if none else ''}({joined.join(_HAS_A_TAG for _ in names)})")
            params.extend(pattern for name in names for pattern in (_tag_pattern(name),) * 2)
    for name, changed in ((file, False), (wrote, True)):
        if name:
            means, m_params = files_sql(name, wrote=changed)
            clauses.append(f"s.id IN (SELECT session_id FROM session_files WHERE {means})")
            params.extend(m_params)
    if files_recorded is not None:
        clauses.append("s.files_recorded = ?")
        params.append(int(files_recorded))
    if aside is not None:  # Only what is set aside, or none of it.
        clauses.append(
            f"{'' if aside else 'NOT '}EXISTS (SELECT 1 FROM session_tags st WHERE st.session_id = s.id AND st.tag IN "
            "(SELECT value FROM json_each(?)))"
        )
        params.append(json.dumps(ASIDE_TAGS))
    return clauses, params


# Past this many rows, a side table is read whole and its other sessions' rows dropped here: 21,000 ids through
# ``json_each`` cost more than the few rows they save.
_READ_WHOLE = 2000

_CATALOG = (
    "s.id, s.owner, s.workspace_id, s.workspace_path, s.model, s.started_at, s.prompts, s.responses, s.total_tokens, "
    "s.preamble, s.title, s.opening, s.harness, s.agent_type, s.agent_description, s.ended_at, s.branch, "
    "s.error_count, s.input_tokens, s.output_tokens, s.cache_read_tokens, s.cache_write_tokens, s.cache_write_5m, "
    "s.cache_write_1h, s.reasoning_tokens, s.project, s.received, s.source_device, e.cost, "
    "e.cost_uncached_input, e.cost_cache_read, e.cost_cache_write, e.cost_output, e.cache_dividend"
)


def _list_conversations_conn(
    conn: sqlite3.Connection,
    *,
    owner: str | None = None,
    n: int = 50,
    project: str | None = None,
    workspace: str | None = None,
    workspace_id: str | None = None,
    model: str | None = None,
    harness: str | None = None,
    tags: TagFilter = NO_TAGS_ASKED,
    since: str | None = None,
    before: str | None = None,
    file: str | None = None,
    wrote: str | None = None,
    files_recorded: bool | None = None,
    aside: bool | None = None,
    active: bool = False,
    search_q: str | None = None,
    visible: frozenset[str] = frozenset(),
    omit: frozenset[str] = frozenset(),
    fields: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    if omit and not (omit <= {"token_coverage"}):
        raise ValueError(f"omit must be 'token_coverage', got {sorted(omit)!r}")
    if fields and not ("id" in fields <= {"id", "touched"}):
        raise ValueError(f"fields must be 'id' or 'id,touched', got {sorted(fields)!r}")
    if "touched" in fields and not (file or wrote):
        raise ValueError("fields 'touched' says what was done to a file: name it in 'file' or 'wrote'")
    clauses, params = _build_session_filters(
        owner=owner,
        project=project,
        workspace=workspace,
        workspace_id=workspace_id,
        model=model,
        harness=harness,
        tags=tags,
        since=since,
        before=before,
        file=file,
        wrote=wrote,
        files_recorded=files_recorded,
        aside=aside,
        active=active,
    )
    if search_q is not None and search_q.strip():
        if parse_query(search_q) is None or not (matched := matches(SearchIndex(conn), search_q)):
            return []
        clauses.append("s.id IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(sorted(matched)))

    where, limit_sql = (f" WHERE {' AND '.join(clauses)}" if clauses else ""), (f" LIMIT {int(n)}" if n > 0 else "")
    # Plain tuples: a list of the whole archive reads half a million values, and ``sqlite3.Row`` finds each by name.
    cur = conn.cursor()
    cur.row_factory = None
    if "id" in fields:
        ids = [
            sid
            for (sid,) in cur.execute(
                f"SELECT s.id FROM sessions s{where} ORDER BY s.started_at DESC, s.id ASC{limit_sql}", params
            )
        ]
        if "touched" not in fields:
            return [{"id": sid} for sid in ids]
        touched = touched_by(conn, ids, str(wrote or file), wrote=bool(wrote))
        return [{"id": sid, "touched": touched[sid]} for sid in ids]
    rows = cur.execute(
        (
            f"SELECT {_CATALOG} FROM sessions s LEFT JOIN session_economy e ON e.session_id = s.id{where} "
            f"ORDER BY s.started_at DESC, s.id ASC{limit_sql}"
        ),
        params,
    ).fetchall()
    if not rows:
        return []

    everything = not clauses and not limit_sql
    ids = {r[0] for r in rows}
    ids_json = "" if len(ids) > _READ_WHOLE else json.dumps(sorted(ids))

    def beside(select: str, table: str, *, where: str = "", tail: str = "") -> Iterator[tuple[Any, ...]]:
        """``table``'s rows for the listed sessions; the first column of ``select`` is the session's id."""
        tests = [t for t in (where, "" if not ids_json else "session_id IN (SELECT value FROM json_each(?))") if t]
        found = cur.execute(
            f"SELECT {select} FROM {table}{' WHERE ' + ' AND '.join(tests) if tests else ''}{tail}",
            (ids_json,) if ids_json else (),
        )
        return found if ids_json or everything else (r for r in found if r[0] in ids)

    remotes = dict(cur.execute("SELECT id, git_remote FROM workspaces").fetchall())
    tags_by_sid: dict[str, list[str]] = {}
    for sid, name in beside("session_id, tag", "session_tags", tail=" ORDER BY tag"):
        tags_by_sid.setdefault(sid, []).append(name)
    cov_by_sid = (
        {
            sid: {"responses": resp, "with_input": w_in, "with_output": w_out, "with_tokens": w_any}
            for sid, resp, w_in, w_out, w_any in beside(
                "session_id, COUNT(*), COUNT(input_tokens), COUNT(output_tokens), "
                "COUNT(COALESCE(input_tokens, output_tokens))",
                "events",
                where="kind = 'response'",
                tail=" GROUP BY session_id",
            )
        }
        if "token_coverage" not in omit
        else {}
    )

    links_by_sid: dict[str, list[dict[str, Any]]] = {}
    sub_parent: dict[str, str | None] = {}
    if "lineage" in visible:
        for sid, kind, pid in beside(
            "session_id, kind, parent_session_id",
            "session_links",
            tail=" ORDER BY (CASE WHEN kind = 'subagent' THEN 0 ELSE 1 END), kind",
        ):
            links_by_sid.setdefault(sid, []).append({"kind": kind, "parent_id": pid})
            if kind in CONTAINMENT_KINDS and sid not in sub_parent:
                sub_parent[sid] = pid

    tools_by_sid: dict[str, dict[str, int]] = {}
    errors_by_sid: dict[str, dict[str, int]] = {}
    tool_tags_by_sid: dict[str, dict[str, int]] = {}
    if "timing" in visible:
        for sid, name, calls, errors in beside(
            "session_id, tool_name, call_count, error_count",
            "session_tools",
            tail=" ORDER BY call_count DESC, tool_name",
        ):
            tools_by_sid.setdefault(sid, {})[name] = calls
            if errors > 0:
                errors_by_sid.setdefault(sid, {})[name] = errors
        for sid, name, calls in beside(
            "session_id, tag, call_count", "session_tool_tags", tail=" ORDER BY call_count DESC, tag"
        ):
            tool_tags_by_sid.setdefault(sid, {})[name] = calls

    present_by_sid = (
        dict(
            beside(
                "session_id, value",
                "session_attributes",
                where="key = 'detail_tokens_present' AND scope = 'internal'",
            )
        )
        if "economy" in visible
        else {}
    )

    counted = "token_coverage" not in omit
    named, lineage, timing, economy = (v in visible for v in ("opening", "lineage", "timing", "economy"))
    with_harness, with_remote = "harness" in visible, "remote" in visible
    out: list[dict[str, Any]] = []
    for (
        sid, whose, workspace_id, workspace_path, model_name, started, prompts, responses, total,
        preamble, title, opening, harness_name, agent_type, agent_description, ended, branch, errors, tokens_in,
        tokens_out, read, written, written_5m, written_1h,
        reasoning, project, received, device, cost, cost_uncached, cost_read, cost_write, cost_output,
        dividend,
    ) in rows:  # fmt: skip
        item: dict[str, Any] = {
            "id": sid,
            "workspace": workspace_path,
            "project": project,
            **came_from({"received": received, "source_device": device}),
            "model": model_name,
            "started_at": started,
            "prompts": prompts,
            "responses": responses,
            "tokens": total,
            "cost": cost,
            "tags": tags_by_sid.get(sid, []),
        }
        if counted:
            item["token_coverage"] = cov_by_sid.get(
                sid, {"responses": 0, "with_input": 0, "with_output": 0, "with_tokens": 0}
            )
        if whose is not None:
            item["owner"] = whose
        if preamble:
            item["preamble"] = True
        if named:
            if opening:
                item["opening"] = opening
            item["title"] = title
        if with_harness and harness_name:
            item["harness"] = harness_name
        if with_remote and (remote := remotes.get(workspace_id)):
            item["git_remote"] = remote
        if lineage:
            if (parent := sub_parent.get(sid)) is not None:
                item["parent_id"] = parent
            if agent_type is not None:
                item["agent_type"] = agent_type
            if agent_description is not None:
                item["agent_description"] = agent_description
            if sid in links_by_sid:
                item["links"] = links_by_sid[sid]
        if (timing or "ended" in visible) and ended is not None:
            item["ended_at"] = ended
        if timing:
            if branch is not None:
                item["branch"] = branch
            item["error_count"] = errors
            item["tool_calls"] = tools_by_sid.get(sid, {})
            item["tool_errors"] = dict(sorted(errors_by_sid[sid].items())) if sid in errors_by_sid else {}
            item["tool_tags"] = tool_tags_by_sid.get(sid, {})
        if economy:
            present = present_by_sid.get(sid, "").split(",")
            item["input_tokens"] = tokens_in
            item["cache_read_tokens"] = read
            item["cache_creation_tokens"] = written
            item["cache_creation_5m_tokens"] = written_5m if written_5m > 0 or "cache_write_5m" in present else None
            item["cache_creation_1h_tokens"] = written_1h if written_1h > 0 or "cache_write_1h" in present else None
            item["output_tokens"] = tokens_out
            item["reasoning_tokens"] = reasoning if reasoning > 0 or "reasoning" in present else None
            item["cost_uncached_input"] = cost_uncached
            item["cost_cache_read"] = cost_read
            item["cost_cache_write"] = cost_write
            item["cost_output"] = cost_output
            item["cache_dividend"] = dividend
        out.append(item)
    return out


def list_conversations(
    index_path: Path,
    *,
    owner: str | None = None,
    n: int = 50,
    project: str | None = None,
    workspace: str | None = None,
    workspace_id: str | None = None,
    model: str | None = None,
    harness: str | None = None,
    tags: TagFilter = NO_TAGS_ASKED,
    since: str | None = None,
    before: str | None = None,
    file: str | None = None,
    wrote: str | None = None,
    files_recorded: bool | None = None,
    aside: bool | None = None,
    active: bool = False,
    search: str | None = None,
    visible: frozenset[str] = frozenset(),
    omit: frozenset[str] = frozenset(),
    fields: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    with ro_connection(index_path) as conn:
        return {
            "conversations": _list_conversations_conn(
                conn,
                owner=owner,
                n=n,
                project=project,
                workspace=workspace,
                workspace_id=workspace_id,
                model=model,
                harness=harness,
                tags=tags,
                since=since,
                before=before,
                file=file,
                wrote=wrote,
                files_recorded=files_recorded,
                aside=aside,
                active=active,
                search_q=search,
                visible=visible,
                omit=omit,
                fields=fields,
            )
        }


def get_conversation_detail(
    index_path: Path,
    session_id: str,
    *,
    include_thinking: bool = False,
    include_tool_content: bool = False,
    visible: frozenset[str] = frozenset(),
    anchor: str | None = None,
    anchor_value: str | None = None,
    window_start: int | None = None,
    window_end: int | None = None,
) -> dict[str, Any] | None:
    with ro_connection(index_path) as conn:
        row = resolve_session_row(conn, session_id)
        return (
            build_conversation_detail(
                conn,
                row,
                include_thinking=include_thinking,
                include_tool_content=include_tool_content,
                visible=visible,
                anchor=anchor,
                anchor_value=anchor_value,
                window_start=window_start,
                window_end=window_end,
            )
            if row is not None
            else None
        )


def get_event_detail(index_path: Path, event_id: str, *, neighbors: bool = False) -> dict[str, Any] | None:
    with ro_connection(index_path) as conn:
        row = resolve_event_row(conn, event_id)
        return build_event_detail(conn, row, neighbors=neighbors) if row is not None else None


def turn_of_event(index_path: Path, event_id: str) -> tuple[str, int] | None:
    """The conversation and the turn that an event is in, by its ID, the one it had with siftd 0.17, or the beginning of
    either."""
    with ro_connection(index_path) as conn:
        row = resolve_event_row(conn, event_id)
        return (str(row["session_id"]), int(row["turn"])) if row is not None else None


def _apply_marks(text: str, marks: tuple[tuple[int, int], ...]) -> str:
    if not marks:
        return text
    parts, pos = [], 0
    for start, end in marks:
        if start >= pos:
            parts.extend((text[pos:start], ">>>", text[start:end], "<<<"))
            pos = end
    return "".join([*parts, text[pos:]])


def _spent_on_a_search(conn: sqlite3.Connection, turns: Collection[tuple[str, int]]) -> set[tuple[str, int]]:
    """Which of ``turns``, each a conversation and its turn, were spent on a search of siftd."""
    calls: dict[tuple[str, int], list[tuple[str, dict[str, Any] | None]]] = {}
    tagged = "SELECT 1 FROM session_tags st WHERE st.session_id = e.session_id AND st.tag = ?"
    for r in conn.execute(
        "SELECT e.session_id, e.turn, e.tool_name, "
        "CASE WHEN e.tool_name IN ('shell.execute', 'skill.invoke') THEN e.tool_input END AS given "
        "FROM json_each(?) t JOIN events e ON e.session_id = t.value ->> 0 AND e.turn = t.value ->> 1 "
        f"WHERE e.kind = 'tool_call' AND EXISTS ({tagged})",
        (json.dumps(sorted(turns)), DERIVATIVE_TAG),
    ):
        at = str(r["session_id"]), int(r["turn"])
        calls.setdefault(at, []).append((str(r["tool_name"]), as_dict(r["given"])))
    return {at for at, of_turn in calls.items() if is_search_of_siftd(of_turn)}


SEARCH_VIEWS = frozenset({"conversations", "chunks", "passages", "hits", "files", "wrote"})


def _search_names(index_path: Path, part: str, *, view: str, n: int) -> dict[str, Any]:
    """File names that hold ``part`` (``lib/corp``), the most touched first, each with the conversations that touched
    it; with view ``wrote``, that changed it."""

    def build(conn: sqlite3.Connection) -> dict[str, Any]:
        found = names_like(conn, part, wrote=view == "wrote", n=n)
        return {
            "mode": "fts",
            "view": view,
            "n_skipped": 0,
            "empty_reason": None if found else "no matches",
            "result_count": len(found),
            "results": found,
        }

    if not part.strip():  # everybody's first question, and a sum of the whole table
        return _summed(index_path, ("names", view, n), build)
    with ro_connection(index_path) as conn:
        return build(conn)


def _search_named(index_path: Path, q: str, *, view: str, ids: Collection[str]) -> dict[str, Any]:
    """Look inside the conversations ``ids`` names (whole session ids), at a cost that follows them, not the archive.

    ``passages`` gives each its best passage, for a list whose rows are already chosen: every row that holds all the
    words has one, where a search of the archive ranks only its first ``n`` and falls back to any of the words.
    ``hits`` gives every moment of one conversation that holds them, in reading order, tool calls and thinking
    included, and under ``words`` the words as they are written there.
    """
    if view == "hits" and len(ids) != 1:
        raise ValueError("view 'hits' looks inside one conversation: name it, and only it, in ids")
    with ro_connection(index_path) as conn:
        known = [
            str(r["id"])
            for r in conn.execute(
                "SELECT id FROM sessions WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(ids)),)
            )
        ]
        words: list[str] = []
        found: list[dict[str, Any]] = []
        if view == "hits":
            for sess_id in known:
                found, words = find_moments(conn, sess_id, q)
        else:
            found = [
                {"conversation_id": sess_id, "best_excerpt": excerpt, "event_id": event_id, "turn": turn}
                for sess_id, (event_id, excerpt, turn) in best_passages(conn, known, q).items()
            ]
    return {
        "mode": "fts",
        "view": view,
        "n_skipped": 0,
        "empty_reason": None if found else "no matches",
        "result_count": len(found),
        "results": found,
        **({"words": words} if view == "hits" else {}),
    }


def _to_read(
    conn: sqlite3.Connection,
    index: SearchIndex,
    q: str,
    hits: Iterable[Hit],
    turns: Mapping[str, int],
    *,
    loosened: bool,
) -> list[tuple[Hit, dict[str, Any]]]:
    """``hits`` in the order :func:`search_index` has them in for a reader, each with what sets it back."""
    found = [(h, (h.doc, turns.get(h.anchor, -1))) for h in hits]
    searches = _spent_on_a_search(conn, {at for _, at in found})
    whole = matches(index, q, scope={h.doc for h, _ in found}) if loosened else frozenset()
    said = [
        (
            h,
            {
                **({"searched_siftd": True} if at in searches else {}),
                **({"all_words": h.doc in whole} if loosened else {}),
            },
        )
        for h, at in found
    ]
    return sorted(said, key=lambda hit: ("searched_siftd" in hit[1], not hit[1].get("all_words", True)))


class _Asked:
    """An embedder that has had ``q`` embedded, before the index is read, and answers every question with that.

    So whoever writes to the index waits for no slow answer. And where a search has no word to go by, ftsvec goes by the
    vectors alone, over everything in scope, and has even a question without words embedded once (its ``DESIGN.md``,
    "narrow", and ``docs/api.md``, "search"): one that asks for no word, with this embedder, is a search for ``q`` by
    its meaning alone."""

    def __init__(self, embedder: Embedder, q: str) -> None:
        self.identity, self._answer = embedder.identity, embedder.embed([q], "query")

    def embed(self, texts: Sequence[str], role: Role) -> Any:
        return self._answer


# Why a search went by the words alone though it can ask for the meaning.
_NO_VECTORS = "no conversation is ready for search by meaning yet: `siftd ingest --embed` says why, or makes them so"
_ANOTHER_LENGTH = (
    "the model gives vectors of another length now than those in the index: set the model that made them, or delete "
    "the folder of the vectors and run `siftd rebuild --embed`"
)


def search_index(
    index_path: Path,
    q: str,
    *,
    owner: str | None = None,
    vectors_dir: Path | None = None,
    mode: str = "auto",
    view: str = "conversations",
    n: int = 20,
    project: str | None = None,
    workspace: str | None = None,
    model: str | None = None,
    harness: str | None = None,
    tags: TagFilter = NO_TAGS_ASKED,
    since: str | None = None,
    before: str | None = None,
    file: str | None = None,
    wrote: str | None = None,
    log: bool = True,
    embedder: Embedder | None = None,
    ids: Collection[str] | None = None,
    to_read: bool = False,
) -> dict[str, Any]:
    """Search the archive: its best ``n`` conversations (or chunks) that pass the filters; with ``view`` ``passages`` or
    ``hits``, inside the conversations ``ids`` names (see :func:`_search_named`); with ``files`` or ``wrote``, the names
    of the files it touched (see :func:`_search_names`).

    ``mode``: "fts" goes by the words of ``q``, "semantic" by its meaning (:class:`_AsksOnly`), "hybrid" by both, each
    ranked by itself and then joined. "auto" finds by the words and puts what it found in order by the meaning, or by
    the words where no meaning can be had; ``by_words_as`` says then why not, unless nothing was set up for it.

    ``to_read`` is for whoever reads the answer as it is, as an agent does, and not on a page that asks further. What
    was found in a turn that itself searched siftd (:func:`is_search_of_siftd`) comes behind everything else, so that it
    is left out where there is enough else, and is marked ``searched_siftd``. Where the words were loosened, those that
    say ``all_words`` come first. A result has the time it was said, ``said_at``, and under a prompt the ``reply``.
    ``without_vectors`` counts the conversations that a search by meaning could only find by words, if any."""
    del log
    if mode not in ("auto", "fts", "hybrid", "semantic") or view not in SEARCH_VIEWS or n < 1:
        raise ValueError(f"invalid search params: mode={mode!r}, view={view!r}, n={n}")
    if (ids is not None) != (view in ("passages", "hits")):
        raise ValueError("ids goes with view 'passages' or 'hits', and each of them needs it")
    if ids is not None:
        return _search_named(index_path, q, view=view, ids=ids)
    if view in ("files", "wrote"):
        return _search_names(index_path, q, view=view, n=n)
    store: VectorStore | None = None
    words, fusion = q, "rrf" if mode == "hybrid" else "narrow"
    why: str | None = None
    if mode != "fts":
        if vectors_dir is not None and embedder is not None:
            store = VectorStore(vectors_dir, embedder)
            try:
                if q.strip() and store.dir.exists() and index_path.is_file():  # else there is nothing to find with it
                    store = VectorStore(vectors_dir, _Asked(embedder, q))
                    words = "" if mode == "semantic" else q
            except EmbedderConfigError as exc:
                if mode != "auto":
                    raise
                store, why = None, str(exc)
            except EmbedderUnavailable as exc:
                if mode != "auto":
                    raise IndexUnavailableError(f"search by meaning cannot be had now: {exc}") from None
                store, why = None, str(exc)
        elif mode in ("hybrid", "semantic"):
            if embedder is None:
                raise ValueError(f"mode {mode!r} requires configured embeddings. Set it up with {HOW_TO_SET_UP}")
            raise ValueError(f"mode {mode!r} requires a vectors directory")

    with ro_connection(index_path) as conn:
        clauses, params = _build_session_filters(
            owner=owner,
            project=project,
            workspace=workspace,
            model=model,
            harness=harness,
            tags=tags,
            since=since,
            before=before,
            file=file,
            wrote=wrote,
            active=to_read,
        )
        scope = (
            {str(r[0]) for r in conn.execute(f"SELECT s.id FROM sessions s WHERE {' AND '.join(clauses)}", params)}
            if clauses
            else None
        )
        if not q or not q.strip():
            return {
                "mode": mode if mode != "auto" else "hybrid" if store is not None else "fts",
                "view": view,
                "n_skipped": 0,
                "empty_reason": "empty query",
                "result_count": 0,
                "results": [],
            }
        search_idx = SearchIndex(conn)
        wanted = 2 * n if to_read else n
        try:
            hits, rem = search(search_idx, words, n=wanted, scope=scope, store=store, fusion=fusion)
        except ValueError:
            if store is None:
                raise
            if mode != "auto":
                raise ValueError(f"mode {mode!r}: {_ANOTHER_LENGTH}") from None
            why = _ANOTHER_LENGTH
            hits, rem = search(search_idx, words, n=wanted, scope=scope, store=None, fusion=fusion)
        if (
            rem.reason == "no-vectors"
            and search_idx.present
            and conn.execute("SELECT 1 FROM searchidx_chunks LIMIT 1").fetchone() is not None
        ):
            if mode != "auto":
                raise ValueError(f"mode {mode!r}: {_NO_VECTORS}")
            why = _NO_VECTORS
        because: dict[str, Any] = {"by_words_as": why} if why is not None else {}
        if to_read and store is not None and rem.engine == "hybrid" and rem.unvectored:
            if waiting := len(docs_without_vectors(conn, store.space, refused_texts(read_index_meta(conn)))):
                because["without_vectors"] = waiting
        executed = "semantic" if mode == "semantic" else "hybrid" if rem.engine == "hybrid" else "fts"
        if not hits:
            return {
                "mode": executed,
                "view": view,
                **because,
                "n_skipped": 0,
                "empty_reason": "no matches",
                "result_count": 0,
                "results": [],
            }
        turns = event_turns(conn, {h.anchor for h in hits})
        best: list[tuple[Hit, dict[str, Any]]] = [(h, {}) for h in hits]
        if to_read:
            best = _to_read(conn, search_idx, q, hits, turns, loosened=rem.or_fallback and executed == "fts")[:n]
            told = told_of(conn, {h.anchor for h, _ in best})
            best = [(h, {**said, **told.get(h.anchor, {})}) for h, said in best]
        sess_meta = {
            str(r["id"]): {
                "started_at": r["started_at"],
                "workspace": r["workspace_path"],
                "project": r["project"],
                **came_from(r),
            }
            for r in conn.execute(
                "SELECT id, started_at, workspace_path, project, received, source_device FROM sessions "
                "WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(sorted({h.doc for h, _ in best})),),
            )
        }
        no_meta = dict.fromkeys(("started_at", "workspace", "project"))
        if view == "conversations":
            rows_out = [
                {
                    "conversation_id": h.doc,
                    "max_score": round(float(h.score), 4),
                    "mean_score": round(float(h.score), 4),
                    "chunk_count": max(1, len(h.anchors)),
                    **sess_meta.get(h.doc, no_meta),
                    "best_excerpt": _apply_marks(h.text, h.marks),
                    "event_id": h.anchor or None,
                    "turn": turns.get(h.anchor),
                    **said,
                }
                for h, said in best
            ]
        else:
            rows_out = [
                {
                    "conversation_id": h.doc,
                    "score": round(float(h.score), 4),
                    "chunk_type": h.kind or "exchange",
                    "text": _apply_marks(h.text, h.marks),
                    "conversation": sess_meta.get(h.doc, no_meta),
                    "chunk_id": f"{h.doc}:{h.anchor}",
                    "source_ids": list(h.anchors),
                    "turn_index": turns.get(h.anchor),
                    "display_label": "",
                    **({"event_id": h.anchor} if h.anchor else {}),
                    **said,
                }
                for h, said in best
            ]
        return {
            "mode": executed,
            "view": view,
            **because,
            "n_skipped": 0,
            "empty_reason": None,
            "result_count": len(rows_out),
            "results": rows_out,
        }


# Answers that sum the whole archive (up to 0.1 MB each): made once for each state of the index and question.
_SUMS: Kept[dict[str, Any]] = Kept(16)


def _summed(
    index_path: Path,
    question: tuple[Any, ...],
    build: Callable[[sqlite3.Connection], dict[str, Any]],
    *,
    beside: Sequence[Path] = (),
) -> dict[str, Any]:
    """``beside`` the index, the files that the answer is made from."""

    def make() -> dict[str, Any]:
        with ro_connection(index_path) as conn:
            return build(conn)

    made_from = tuple(map(file_identity, (index_path, pricing_override_file(), *beside)))
    return _SUMS.ask((str(index_path), *question), made_from, make)


def get_stats(index_path: Path) -> dict[str, Any]:
    return _summed(index_path, ("stats",), lambda conn: build_stats(conn, index_path))


def get_stats_economy(index_path: Path, *, model: str | None = None, workspace_id: str | None = None) -> dict[str, Any]:
    return _summed(
        index_path,
        ("economy", model, workspace_id),
        lambda conn: build_stats_economy(conn, model=model, workspace_id=workspace_id),
    )


def get_atlas(index_path: Path, *, dial: bool = False) -> dict[str, Any]:
    with ro_connection(index_path) as conn:
        return read_atlas(conn, dial=dial)


def get_related(index_path: Path, session_id: str, *, n: int = 12, kin: str = "include") -> dict[str, Any] | None:
    with ro_connection(index_path) as conn:
        row = resolve_session_row(conn, session_id)
        return read_related(conn, str(row["id"]), n=n, kin=kin) if row is not None else None


def get_conversation_files(
    index_path: Path, session_id: str, *, file: str | None = None, wrote: str | None = None
) -> dict[str, Any] | None:
    with ro_connection(index_path) as conn:
        row = resolve_session_row(conn, session_id)
        if row is None:
            return None
        return build_conversation_files(conn, row, name=wrote or file, wrote=bool(wrote))


def list_tags(
    index_path: Path,
    *,
    since: str | None = None,
    before: str | None = None,
    visible: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    def build(conn: sqlite3.Connection) -> dict[str, Any]:
        return build_tags_list(conn, since=since, before=before, visible=visible)

    if since or before:  # a bound such as "7d" is another question tomorrow
        with ro_connection(index_path) as conn:
            return build(conn)
    return _summed(index_path, ("tags", visible), build)


def list_projects(index_path: Path, *, name: str | None = None, owner: str | None = None) -> dict[str, Any]:
    return _summed(
        index_path, ("projects", name, owner), lambda conn: build_projects_list(conn, name=name, owner=owner)
    )


def list_workspaces(index_path: Path, *, n: int = 10000) -> dict[str, Any]:
    return _summed(index_path, ("workspaces", n), lambda conn: build_workspaces_list(conn, n=n))


def places_of_running(
    index_path: Path, running: Collection[Facts], *, annotations_dir: Path, device: str
) -> dict[str, dict[str, Any]]:
    """The project of each of this machine's ``running`` conversations by its reference, as the index has it, or would
    have it if it were in there: by what people say, and by all that the archive knows of the folders. With it the git
    remote, the tags that come with the project, and those that people have put on it or taken off (``said_tags``).
    While there is no archive to ask, by what is said and the logs themselves."""

    def placed(conn: sqlite3.Connection | None) -> dict[str, Any]:
        here = facts_of(conn, None, device=device) if conn is not None else {}
        ids = {session_id(one.ref): one for one in running}
        events = tag_events(None, annotations_dir, (), server=device)
        said, tagged = Said.of(events), fold_annotations(events)
        places = place_all({**ids, **here}, said, lambda sids: touched_by_each(conn, sids) if conn else {}, only=ids)
        told = {}
        for sid, one in ids.items():
            place, one = places[sid], here.get(sid, one)
            said_tags = {tag: ev.state for (target, tag), ev in tagged.items() if tag and target == one.ref}
            told[one.ref] = {
                **project_fields(place, one.ref, account=None),
                "git_remote": one.remote,
                "project_tags": sorted(said.tags.get(place.project or "", ())),
                "said_tags": said_tags,
            }
        return told

    logs = sorted(annotations_dir.glob("*.jsonl")) if annotations_dir.is_dir() else []
    question = ("running", *sorted(running, key=lambda one: one.ref))
    with contextlib.suppress(IndexUnavailableError, IndexBusyError):  # A page asks every few seconds: place them once.
        return _summed(index_path, question, placed, beside=logs)
    return placed(None)


_NO_PRICES = PricingTable(())
_UNNOTED = "the index does not say where its conversations came from; run 'siftd ingest'"


@dataclass(frozen=True)
class Logged:
    """A conversation, and what is kept of it where."""

    id: str
    ref: str
    owner: str | None
    logs: tuple[tuple[str, str], ...]  # every copy of its log in its owner's vault, by device and source
    shares: frozenset[str]  # the other conversations that go with it, but for a journal, which can lose one alone
    only_in_old_database: bool  # the index has it from siftd.db, and no vault has what was said in it
    old_ids: tuple[str, ...]  # those it had in a siftd.db: this machine's, or one it was imported from
    kept_by: frozenset[str | None]  # who else has the conversation; None is the server's own store


def logs_of_conversation(index_path: Path, ref_or_id: str) -> list[Logged] | None:
    """A conversation, then every agent it sent and that they sent, each with its logs. None when there is no such one.

    A log that was captured by several devices is there for each. IndexUnavailableError when the index could not note
    where its conversations came from: the next ingest does.
    """
    with ro_connection(index_path) as conn:
        if (first := resolve_session_row(conn, ref_or_id)) is None:
            return None
        family = {str(first["id"]): first}
        level = list(family)
        while level:
            rows = conn.execute(
                "SELECT s.* FROM sessions s JOIN session_links l ON l.session_id = s.id "
                "WHERE l.parent_session_id IN (SELECT value FROM json_each(?)) "
                "AND l.kind IN (SELECT value FROM json_each(?)) ORDER BY s.id",
                (json.dumps(level), json.dumps(sorted(CONTAINMENT_KINDS))),
            ).fetchall()
            level = [str(row["id"]) for row in rows if str(row["id"]) not in family]
            family |= {str(row["id"]): row for row in rows if str(row["id"]) in level}
        record = conn.execute("SELECT value FROM index_meta WHERE key = ?", (inc_state_key(first["owner"]),)).fetchone()
        if (state := parse_inc_state(str(record[0]) if record else None)) is None:
            raise IndexUnavailableError(_UNNOTED)
        logs: dict[str, list[tuple[str, str]]] = {}
        holds: dict[tuple[str, str], tuple[str, ...]] = {}
        for key, entry in state["sources"].items():
            at = split_source_key(key)
            holds[at] = decode_source_entry(at[1], entry).refs
            for ref in holds[at]:
                logs.setdefault(ref, []).append(at)
        old_ids: dict[str, list[str]] = {}
        for row in conn.execute(
            "SELECT session_id, alias FROM session_aliases WHERE session_id IN (SELECT value FROM json_each(?)) "
            "AND alias NOT LIKE 's\\_%' ESCAPE '\\' ORDER BY alias",
            (json.dumps(sorted(family)),),
        ):
            old_ids.setdefault(str(row["session_id"]), []).append(str(row["alias"]))
        ids = {str(row["canonical_ref"]): sid for sid, row in family.items()}
        kept_by: dict[str, set[str | None]] = {}
        for row in conn.execute(
            "SELECT canonical_ref, owner FROM sessions "
            "WHERE canonical_ref IN (SELECT value FROM json_each(?)) AND owner IS NOT ?",
            (json.dumps(sorted(ids)), first["owner"]),
        ):
            kept_by.setdefault(str(row["canonical_ref"]), set()).add(row["owner"])
        return [
            Logged(
                id=sid,
                ref=str(row["canonical_ref"]),
                owner=row["owner"],
                logs=tuple(sorted(logs.get(str(row["canonical_ref"]), ()))),
                shares=frozenset(
                    ids.get(ref, ref)
                    for at in logs.get(str(row["canonical_ref"]), ())
                    if not journaled(at[1])
                    for ref in holds[at]
                )
                - {sid},
                only_in_old_database=row["source_kind"] == "legacy",
                old_ids=tuple(old_ids.get(sid, ())),
                kept_by=frozenset(kept_by.get(str(row["canonical_ref"]), ())),
            )
            for sid, row in family.items()
        ]


@dataclass(frozen=True)
class CapturedLog:
    """What the index knows of one log that this machine captured."""

    source: str
    #: Where each conversation in it is that something is said in. It is ``elsewhere`` that says so when the index goes
    #: by another copy of the log, unless a person said it: that one may have been written in another folder. What was
    #: imported from siftd.db is where its conversation is, whichever copy that goes by.
    places: tuple[Placed, ...]
    refs: tuple[str, ...]  # and the references of these
    current: bool  # whether that is what the vault holds of the log now, all of it: not of one that cannot be read


@dataclass(frozen=True)
class OwnConversation:
    """A conversation of this machine's own index, for whoever sends some of them to a server."""

    place: Placed
    facts: Facts  # that the rule goes by
    title: str = ""
    logs: tuple[tuple[str, str], ...] = ()  # by device and source, the copies of it here; first the one that was read
    ran_in: frozenset[str] = frozenset()  # the references of the folders and repositories that a rule may name
    sent_by: frozenset[str] = frozenset()  # what its log calls the conversation that sent it, by reference
    given_by: frozenset[str] = frozenset()  # the servers that all there is of it here came from, by their names here


def _ran_in(one: Facts) -> frozenset[str]:
    """What a rule for a conversation may be about, by its own log. One that is about what another log says of its
    folder goes with that log. Where its log is from a server that is sent some projects only, that would be what the
    server says."""
    return frozenset(() if one.elsewhere else places_over(one.folder, one.repository, one.remote))


def _given_by(received: Mapping[tuple[str, str], str], copies: Iterable[tuple[str, str]]) -> frozenset[str]:
    """The servers that are sent some projects only and that all these ``copies`` came from: of a conversation of which
    that can be said of any (:func:`received_logs`)."""
    servers = [frozenset({received[at]} if at in received else ()) for at in copies]
    return frozenset.intersection(*servers) if servers else frozenset()


def _copies(sources: Mapping[str, Any]) -> dict[str, list[tuple[str, str]]]:
    """The logs of each conversation, by its reference: each log by its device and its source."""
    copies: dict[str, list[tuple[str, str]]] = {}
    for key, kept in sources.items():
        at = split_source_key(key)
        for ref in decode_source_entry(at[1], kept).refs:
            copies.setdefault(ref, []).append(at)
    return copies


def _noted(conn: sqlite3.Connection) -> dict[str, Any]:
    """What the index noted of the logs of this machine's own store."""
    record = conn.execute("SELECT value FROM index_meta WHERE key = ?", (inc_state_key(None),)).fetchone()
    if (state := parse_inc_state(str(record[0]) if record else None)) is None:
        raise IndexUnavailableError(_UNNOTED)
    return state


def conversations_in(index_path: Path, logs: Collection[tuple[str, str]]) -> frozenset[str]:
    """The conversations that are in ``logs``, each of these by its device and its source: as the index has read it, and
    of one that it has not read, the one that it is named after. None is in a log that is erased altogether."""
    sources: Mapping[str, Any] = {}
    with contextlib.suppress(IndexUnavailableError, IndexBusyError), ro_connection(index_path) as conn:
        sources = _noted(conn)["sources"]
    found: set[str] = set()
    for device, source in logs:
        read = sources.get(source_key(device, source))
        entry = decode_source_entry(source, read) if read is not None else SourceEntry("", (), erased=False)
        if not entry.erased:
            found.update(entry.refs or (conversation_named(source),))
    return frozenset(found)


type _At = tuple[str, str]  # a log, by its device and its source
#: The same, as it is here by now; or as it was once, by how long the manifest was of each source that it consists of.
type _AsOf = tuple[_At, frozenset[tuple[str, int]] | None]


class _Copy(NamedTuple):
    """What one log says of a conversation that is in it."""

    rank: SessionRank
    row: Mapping[str, Any]  # that the index would have, if it went by this one
    touched: Touched

    @classmethod
    def of(cls, folded: FoldedSession) -> _Copy:
        sent_by = next((link["parent_external_id"] for link in folded.links if link["kind"] == "subagent"), None)
        touched = tuple((str(at["path"]), at["edits"] + at["writes"] > 0) for at in folded.files)
        rank = replace(rank_for_folded(folded), received=False)  # whoever gave it here, there it is a log like any
        return cls(rank, {**folded.catalog, "received": None, "sent_by": sent_by}, touched)


class Copies:
    """The copies that are here of each conversation, for whoever asks what a siftd makes of it that gets only some.

    The index has what the best copy says, and with it what siftd.db had of where the conversation ran, by whichever
    sources say that. It does not keep which one does, nor what the other copies say: few ever ask. So these are read
    for it, each once, and only where what the index has may not be what the other one finds."""

    def __init__(
        self,
        index_path: Path,
        rows: Iterable[sqlite3.Row],
        sources: Mapping[str, Sequence[_At]],
        logs: Mapping[_At, Log],
    ) -> None:
        self._index_path, self._sources, self._logs = index_path, sources, logs
        self._rows = {str(row["canonical_ref"]): row for row in rows}
        self._read: dict[_AsOf, tuple[tuple[_Copy, ...], tuple[OldNames, ...]]] = {}

    def places(
        self,
        has: Collection[_At],
        said: Said,
        *,
        device: str,
        before: Mapping[_At, Mapping[str, int]] | None = None,
        without: Collection[str] = (),
        of: str | None = None,
    ) -> dict[str, Placed]:
        """The project of each conversation, by reference, as ``device`` finds out by the rule when it ``has`` these of
        the copies that are here, and has heard what is ``said``: of those that one of these is a copy of, but for the
        ones to do ``without``. Of a copy that went on here since, it has what there was ``before``, when the manifests
        of its sources were so long.

        With ``of``, this machine: what is known of one by another machine's log, and not as somebody says it of the
        conversation, is known ``elsewhere``. That goes by what else ran on that machine, which nobody here may have."""
        there, asked = dict[str, list[_At]](), dict[str, list[_At]]()
        as_of = {at: (at, frozenset(was.items())) for at, was in (before or {}).items()}
        for ref in self._rows.keys() - without:
            ats = [at for at in self._sources.get(ref, ()) if at in has and at in self._logs]
            if not all(beside_a_log(source) for _, source in ats):
                there[ref] = ats
                asked[ref] = self._not_in_the_index(ref, ats) if as_of.keys().isdisjoint(ats) else ats
        self._read_all({as_of.get(at, (at, None)) for ats in asked.values() for at in ats} - self._read.keys())
        read_of = {at: self._read[as_of.get(at, (at, None))] for ats in asked.values() for at in ats}
        facts, touched = dict[str, Facts](), dict[str, Touched]()
        for ref, ats in asked.items():
            best: _Copy | None = None
            if (read := self._read_from(ref)) in ats or read not in there[ref]:
                for copy in (copy for at in ats for copy in read_of[at][0] if copy.row["canonical_ref"] == ref):
                    best = copy if should_replace_existing(copy.rank, best.rank if best else None) else best
                if best is None:
                    continue  # What is there of it cannot be read, or not any more.
            names = join_old_names((said for at in ats for said in read_of[at][1] if said.ref == ref), {ref})
            old = names[ref].place(normalize_device(device)) if names else OldPlace()
            row = best.row if best else {**dict(self._rows[ref]), "received": None}  # nobody's doubtful word there
            facts[sid := session_id(ref)] = facts_by(row, old, device=device)
            if best is not None:
                touched[sid] = best.touched

        def files_of(sids: Collection[str]) -> dict[str, Touched]:
            with ro_connection(self._index_path) as conn:
                return {**touched_by_each(conn, set(sids) - touched.keys()), **touched}

        places = place_all(facts, said, files_of)
        if of is not None:
            others = (
                sid for sid, one in facts.items() if one.device != of and places[sid].by in ("place", "repository")
            )
            places |= {sid: replace(places[sid], by="elsewhere") for sid in others}
        return {one.ref: places[sid] for sid, one in facts.items()}

    def _not_in_the_index(self, ref: str, ats: list[_At]) -> list[_At]:
        """Which of these copies of a conversation have to be read to say what somebody who has no others goes by. All
        of them, where the best one there may be another than here. And else those with what siftd.db had of it, if that
        is asked for: where the log itself says nothing."""
        row, others = self._rows[ref], [at for at in ats if at != self._read_from(ref)]
        received = [at for at in others if self._logs[at].received is not None]  # which come last here, and not there
        if len(others) == len(ats) or not all(beside_a_log(source) for _, source in received):
            return ats
        own, old = OldPlace(row["git_remote"], row["said_branch"]), OldPlace(row["old_remote"], row["old_branch"])
        if row["source_kind"] == "imported":
            return ats if others or old != own else []
        if not any(said is None and (was is not None or received) for said, was in zip(own, old, strict=True)):
            return []
        return [at for at in others if imported_ref(at[1]) is not None]

    def _read_from(self, ref: str) -> tuple[str | None, str | None]:
        """The copy that the index goes by."""
        return self._rows[ref]["source_device"], self._rows[ref]["source_ref"]

    def _read_all(self, wanted: Collection[_AsOf]) -> None:
        if not wanted:
            return
        self._read |= dict.fromkeys(wanted, ((), ()))
        with run_folder(self._index_path) as folder, LogReader(folder) as reader:
            earlier = self._earlier({at: was for at, was in wanted if was is not None}, folder / "earlier")
            logs = {one: earlier.get(one[0]) if one[1] is not None else self._logs[one[0]] for one in wanted}
            logs = {one: log for one, log in sorted(logs.items(), key=lambda item: item[0][0]) if log is not None}
            reads = reader.read(logs.values(), _NO_PRICES, account=None, of=len(logs))
            for one, read in zip(logs, reads, strict=True):
                self._read[one] = tuple(map(_Copy.of, read.sessions)), read.old_names

    def _earlier(self, before: Mapping[_At, Iterable[tuple[str, int]]], folder: Path) -> dict[_At, Log]:
        """These logs as they were."""
        if not before:
            return {}
        sources = {(device, source): size for (device, _), was in before.items() for source, size in was}
        (vault_dir,) = {self._logs[at].vault_dir for at in before}
        scan = scan_vault_fingerprints(as_it_was(vault_dir, folder, sources), device=min(before)[0])
        return {split_source_key(key): log for key, log in scan.logs.items()}


class Captured(NamedTuple):
    """What of all that is here may go to a server that is sent some projects only."""

    logs: list[CapturedLog]
    conversations: dict[str, OwnConversation]
    copies: Copies


def captured_logs(index_path: Path, vault_dir: Path, annotations_dir: Path, device: str) -> Captured:
    """The logs that ``device``, this machine, holds in its vault, and each conversation of the index by the reference
    that tags name it by. A log that is erased altogether is left out. Where they are goes by what people have said by
    now, which the index may not have yet.

    IndexUnavailableError when the index could not note where its conversations came from: the next ingest does.
    """
    said, received = Said.of(tag_events(None, annotations_dir, (), server=device)), received_logs(vault_dir)
    with ro_connection(index_path) as conn:
        state = _noted(conn)
        facts = facts_in(rows := [*rows_of_facts(conn, None)], device=device)
        places = place_all(facts, said, lambda sids: touched_by_each(conn, sids))
        unread = {(log.at.device, log.at.source) for log in unread_logs(conn) if log.owner is None}
    titles = {str(row["id"]): str(row["title"]) for row in rows}
    read_from = {str(row["canonical_ref"]): (row["source_device"], row["source_ref"]) for row in rows}
    copies = _copies(state["sources"])
    placed = {
        one.ref: OwnConversation(
            places[sid],
            one,
            titles[sid],
            tuple(sorted(copies.get(one.ref, ()), key=lambda at: at != read_from[one.ref])),
            _ran_in(one),
            frozenset(candidate_parent_refs(one.harness, one.sent_by) if one.sent_by and not one.elsewhere else ()),
            _given_by(received, copies.get(one.ref, ())),
        )
        for sid, one in facts.items()
    }

    def place_in(source: str, ref: str) -> Placed:
        place = placed[ref].place if ref in placed else Placed()
        by_this = place.by == "said" or read_from.get(ref) == (device, source) or imported_ref(source) is not None
        return place if by_this or place.by is None else replace(place, by="elsewhere")

    logs, scan = [], scan_vault_fingerprints(vault_dir, device=device)
    for key, now in scan.fingerprints.items():
        at, source = split_source_key(key)
        if at != device:
            continue
        entry = decode_source_entry(source, state["sources"][key]) if key in state["sources"] else None
        if entry is None or not entry.erased or (at, source) in unread:
            named = entry.refs if entry is not None and not entry.erased else ()
            refs = tuple(ref for ref in named if ref not in state["unsaid"])
            current = entry is not None and entry.fingerprint == now and (at, source) not in unread
            logs.append(CapturedLog(source, tuple(place_in(source, ref) for ref in refs), refs, current))
    at_hand = {split_source_key(key): log for key, log in scan.logs.items()}
    return Captured(logs, placed, Copies(index_path, rows, copies, at_hand))


@dataclass(frozen=True)
class OldShare:
    """What an account's part of the index has to do with ``siftd.db``: its conversations, by reference."""

    only_there: frozenset[str]  # the index takes them from it, as nothing else has them
    in_vault: frozenset[str]  # a log is about them, or what was imported before, also of what siftd.db never knew
    erased: frozenset[str]  # something was erased from a source that is about them, or all of it
    empty: frozenset[str]  # nobody said anything in them or tagged them, so they are not in the index
    imported: frozenset[str]  # the vault sources that this machine imported, also those erased since
    unread: frozenset[str]  # what it imported of them cannot be read
    logs: Mapping[tuple[str, str], tuple[str, ...]]  # the sources, by device and name, each with what it is about
    tags: tuple[AnnotationEvent, ...]  # what it says of the tags of all but the last


def shares_of_old_database(
    index_path: Path, legacy_db: Path, *, vault_dir: Path, accounts_dir: Path | None, device: str
) -> dict[str | None, OldShare] | None:
    """What each account's part of the index takes from ``siftd.db``, by account; None when the index does not say, or
    says it of another state of ``siftd.db`` and the vaults than they are in.

    What ``device`` has imported since the index was made does not count as another state: an import that was cut off
    goes on where it was.
    """
    over = accounts_dir if accounts_dir is not None and is_there(accounts_dir) else None
    with ro_connection(index_path) as conn:
        meta = read_index_meta(conn)
        only_there: dict[str | None, set[str]] = {}
        for ref, owner in conn.execute("SELECT canonical_ref, owner FROM sessions WHERE source_kind = 'legacy'"):
            only_there.setdefault(owner, set()).add(ref)
    states, made_from = parse_inc_states(meta), json.loads(meta.get("build_stamp", "{}"))
    if states is None or [made_from.get(key) for key in ("legacy_watermark", "vault_key", "accounts_key")] != [
        legacy_digest(read_legacy_watermark(legacy_db)),
        str(vault_dir.resolve()),
        str(over.resolve()) if over is not None else None,
    ]:
        return None
    shares, left_there = {}, kept_out(meta)
    for account, state in states.items():
        vault = vault_dir
        if account is None or over is None:
            now = scan_vault_fingerprints(vault, device=device).fingerprints
        else:
            try:
                vault, tags = account_dirs(over, account)
            except ValueError:
                continue  # Only siftd.db names it, and no folder can be called that.
            try:
                now = scan_account(account, vault, tags, device=device).fingerprints
            except UnreadableAccount:
                return None  # It could be read then.
        noted = source_fingerprints_from_state(state["sources"])
        # Of a log whose files are damaged none is noted, for every ingest is to try it: nothing in it was taken for so.
        now = {key: "" if noted.get(key) == "" else fingerprint for key, fingerprint in now.items()}
        at = {key: split_source_key(key) for key in now}
        imported = {key: source for key, (by, source) in at.items() if by == device and imported_ref(source)}
        if any(key in noted or key not in imported for key, _ in now.items() ^ noted.items()):
            return None
        entries = {at[key]: decode_source_entry(at[key][1], raw) for key, raw in state["sources"].items()}
        in_vault = {ref for entry in entries.values() if not entry.erased for ref in entry.refs}
        there = only_there.get(account, set())
        shares[account] = OldShare(
            only_there=frozenset(there),
            in_vault=frozenset(in_vault - there),
            erased=frozenset(_with_something_erased(vault, entries)) | left_there.get(account or "", set()),
            empty=frozenset(ref for ref, (_why, _old, kept) in state["unsaid"].items() if not kept) - in_vault,
            imported=frozenset(imported.values()),
            unread=frozenset(
                ref
                for (by, source), entry in entries.items()
                if by == device and (ref := imported_ref(source)) and not entry.erased and not entry.refs
            ),
            logs={at: tuple(entry.refs) for at, entry in entries.items() if not entry.erased},
            tags=tuple(e for e in legacy_tags_to_events(state["legacy_tags"]) if e.target in there | in_vault),
        )
    return shares


def _with_something_erased(vault_dir: Path, entries: Mapping[tuple[str, str], SourceEntry]) -> Iterator[str]:
    """The conversations that a source says something of, by ``entries``, from which something was erased."""
    for at in erased_from(Reader(vault_dir)) if is_there(vault_dir / "vault.json") else ():
        yield from entries[at].refs if at in entries else ()
        if (ref := imported_ref(at[1])) is not None:
            yield ref


_Rows = Sequence[Mapping[str, Any] | sqlite3.Row]


def only_in_old_database(
    index_path: Path,
    copies: Iterable[LegacySession],
    *,
    account: str | None,
    besides: Callable[[str], Sequence[LegacySession]],
) -> Iterator[str]:
    """Of ``copies``, what ``siftd.db`` has of conversations that ``account`` has a log of, those that say or count
    something that the index does not, nor what the vault has ``besides`` of the conversation: the reference of each.
    That is so where a harness cut its log, or wrote it anew, before siftd kept it."""
    with ro_connection(index_path) as conn:
        for copy in copies:
            ref = session_ref(copy.harness, canonical_sid(copy.harness, copy.conversation.external_id))

            def fold(one: LegacySession, ref: str = ref) -> FoldedSession:
                return fold_old_conversation(one, _NO_PRICES, ref=ref, kind="legacy", at=(None, ""), account=account)

            old = fold(copy)
            said, counts = [*said_in(copy.conversation)], _counted_in_fold(old)
            shown, known = _said_in_index(conn, old.session_id), _counted_in_index(conn, old.session_id)
            if old.nothing_in or not (said_only_in(said, shown) or counts - known):
                continue
            before = besides(ref)
            for one in before:
                known |= _counted_in_fold(fold(one))
            told = [saying for one in before for saying in said_in(one.conversation)]
            if said_only_in(said, shown, told) or counts - known:
                yield ref


def _said_in_index(conn: sqlite3.Connection, sess_id: str) -> list[Saying]:
    """What the index says in a conversation, as :func:`siftd.index.folds.said_in` gives it for one that was read."""
    blocks: dict[str, list[str]] = {}
    for eid, content in conn.execute(
        "SELECT c.event_id, c.content FROM event_content c JOIN events e ON e.id = c.event_id WHERE e.session_id = ?",
        (sess_id,),
    ):
        blocks.setdefault(eid, []).append(content)
    events = conn.execute(
        "SELECT id, external_id, timestamp, kind, tool_input, tool_result FROM events WHERE session_id = ?", (sess_id,)
    )
    return [
        Saying(name, at, kind == "prompt", (*blocks.get(eid, ()), *(told for told in tool if told is not None)))
        for eid, name, at, kind, *tool in events
    ]


def _counted(catalog: _Rows, usage: _Rows, events: _Rows, links: _Rows, attributes: _Rows) -> Counter[tuple[str, str]]:
    """What the index notes of a conversation besides what is said in it: how much, or how often, of what, by what that
    is about. So two copies are told apart by subtraction. Not what it costs, which is made from the rest."""
    counts: Counter[tuple[str, str]] = Counter()
    tokens = ("input_tokens", "output_tokens")
    for rows, about, numbers in (
        (catalog, "id", ("cache_write_5m", "cache_write_1h", "reasoning_tokens")),
        (usage, "model", (*tokens, "cache_read_tokens", "cache_write_tokens")),
        (events, "timestamp", (*tokens, "cache_read", "cache_creation")),
    ):
        for row in rows:
            counts.update({(row[about], number): row[number] or 0 for number in numbers})
    counts.update((said["timestamp"], said["model"]) for said in events if said["model"])
    counts.update((link["kind"], link["parent_external_id"]) for link in links)
    counts.update((said["scope"], said["key"]) for said in attributes if said["scope"] != "internal")
    return counts


def _counted_in_fold(copy: FoldedSession) -> Counter[tuple[str, str]]:
    replies = [event for event in copy.events if event["kind"] == "response"]
    return _counted([copy.catalog], copy.model_usage, replies, copy.links, copy.attributes)


def _counted_in_index(conn: sqlite3.Connection, sess_id: str) -> Counter[tuple[str, str]]:
    return _counted(
        *(
            conn.execute(f"SELECT * FROM {table} WHERE {which}", (sess_id,)).fetchall()
            for table, which in (
                ("sessions", "id = ?"),
                ("session_model_usage", "session_id = ?"),
                ("events", "session_id = ? AND kind = 'response'"),
                ("session_links", "session_id = ?"),
                ("session_attributes", "session_id = ?"),
            )
        )
    )


def get_workspace_detail(index_path: Path, workspace_id: str) -> dict[str, Any] | None:
    with ro_connection(index_path) as conn:
        return build_workspace_detail(
            conn,
            workspace_id,
            recent_loader=lambda c, wid: _list_conversations_conn(c, workspace_id=wid, n=10),
        )
