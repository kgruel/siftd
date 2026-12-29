"""Pure build-stamp and source-fingerprint digests for the disposable index."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from siftd.pricing import PriceEntry

# What a rebuild writes, by version; an index of another version is rebuilt in full at the next ingest.
# 2: each owner's own survey in atlas_cache, and idx_events_untokened.
# 3: a workspace's name is its project's, siftd:warmup, siftd:suggestion and siftd:unanswered, and nothing for a
#    conversation with nothing in it.
# 4: an opening is two lines where a conversation is not called by its first words, and `<synthetic>` is no model.
# 5: a title is a column of its own and an opening one line, and an image's closing tag alone opens nothing.
# 6: one survey in atlas_cache, everyone's.
# 7: whose a conversation is is a column, and on a server with accounts a part of every id; a record an account.
# 8: what harnesslog could not take in of each log, in source_ledger.
# 9: and the logs that could not be read, which are left out.
# 10: what a conversation says after it was erased together with what was imported of it.
# 11: no cost, and not $0, for what states no token counts.
# 12: siftd:derivative for each command and MCP tool that reads other conversations, and not for the skill.
# 13: the files that a patch names, and those that OpenCode and Antigravity name their own way.
# 14: the project of each conversation is a column of its own, by a rule that people can speak to, with what git and
#     siftd.db say of its repository; and an event without an id of its own goes by its time, no longer by its place.
#     What came from a server that is sent some projects only comes after every other copy, and says which that was.
# 15: a folder that was gone when git was asked is in the project of the repository at its address, and what siftd.db
#     says of the branch where nothing else does.
FOLD_VERSION = 15


def canonical_json(obj: Any) -> str:
    """Serialize ``obj`` deterministically with sorted keys and compact separators."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def pricing_digest(entries: Sequence[PriceEntry]) -> str:
    """Order-independent SHA-256 hex digest over effective pricing entries."""
    rows = sorted(
        ((e.model, e.provider, e.effective_rates()) for e in entries),
        key=lambda r: (r[0], r[1], r[2] is not None, r[2] or ()),
    )
    return hashlib.sha256(canonical_json(rows).encode("utf-8")).hexdigest()


def _span_sort_key(
    span: tuple[str, int, int | None, int | None, float],
) -> tuple[str, int, bool, int, bool, int, float]:
    table, count, min_id, max_id, total = span
    return (table, count, min_id is not None, min_id or 0, max_id is not None, max_id or 0, total)


def legacy_watermark_digest(
    *,
    status: str,
    schema_version: int = 0,
    user_version: int = 0,
    has_sequence: bool = False,
    tables: Sequence[str] = (),
    table_hashes: Sequence[tuple[str, str]] = (),
    table_spans: Sequence[tuple[str, int, int | None, int | None, float]] = (),
) -> str:
    """Order-independent 32-hex digest of a legacy watermark.

    Covers any change in the 13 hashed metadata tables plus ``schema_version``/``user_version``
    and rowid-span appends/deletes in the 6 event/content tables (not in-place ``UPDATE``s of
    existing rows in those 6 span tables when no hashed table changes).
    """
    payload = {
        "status": status,
        "schema_version": schema_version,
        "user_version": user_version,
        "has_sequence": has_sequence,
        "tables": sorted(tables),
        "table_hashes": [list(pair) for pair in sorted(table_hashes)],
        "table_spans": [list(span) for span in sorted(table_spans, key=_span_sort_key)],
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()[:32]


def build_stamp(
    *,
    schema_version: int,
    fold_version: int,
    pricing_sha: str,
    ir_version: int | str,
    harness_versions: Mapping[str, int | str],
    legacy_digest: str | None,
    vault_key: str | None,
    accounts_key: str | None,
    vectors_cfg: Sequence[Any] | None,
) -> str:
    """Canonical JSON stamp capturing every global input that invalidates incremental updates.

    ``accounts_key`` is the folder of accounts an index is over, None when it is over none. Which accounts are there
    and what they hold is no part of it: they come, grow and go in place.
    """
    return canonical_json(
        {
            "schema_version": schema_version,
            "fold_version": fold_version,
            "pricing_digest": pricing_sha,
            "harness_versions": {
                "ir": ir_version,
                "harnesses": dict(harness_versions),
            },
            "legacy_watermark": legacy_digest,
            "vault_key": vault_key,
            "accounts_key": accounts_key,
            "vectors_cfg": list(vectors_cfg) if vectors_cfg is not None else None,
        }
    )


#: Why an update makes the whole index, of what nobody can tell without beginning it.
WholeReason = Literal["moved", "prices", "embeddings", "old-database", "many-logs"]


def made_otherwise(made_from: str, now: str) -> WholeReason | None:
    """What makes ``made_from``, the build stamp of an index, no longer the stamp of what there is ``now``: where the
    vault or the accounts are, prices, how search by meaning is set up, or siftd.db. None where they agree, or differ in
    what is told from the index itself (another siftd, another harnesslog). Where the folders are comes first: with them
    goes what is beside them."""
    was, is_ = json.loads(made_from), json.loads(now)
    differs = {key for key in was.keys() | is_.keys() if was.get(key) != is_.get(key)}
    if differs & {"schema_version", "fold_version", "harness_versions"}:
        return None
    if differs & {"vault_key", "accounts_key"}:
        return "moved"
    if "pricing_digest" in differs:
        return "prices"
    if "vectors_cfg" in differs:
        return "embeddings"
    return "old-database" if "legacy_watermark" in differs else None


_RELEASE = re.compile(r"(\d+(?:\.\d+)*)(?:(a|b|rc)(\d+))?(?:\.post(\d+))?(?:\.dev(\d+))?")


def release_order(version: str) -> tuple[Any, ...]:
    """A key by which versions sort as they were released: ``0.18.0.dev0``, ``0.18.0rc1``, ``0.18.0``, ``0.18.1``. What
    is written in no such way comes before them all."""
    if (found := _RELEASE.fullmatch(version)) is None:
        return ()
    numbers, stage, nth, post, dev = found.groups()
    counted = [int(number) for number in numbers.split(".")]
    while counted and counted[-1] == 0:
        counted.pop()  # 0.18 is 0.18.0
    before = (0, stage, int(nth)) if stage else (-1 if dev and not post else 1, "", 0)
    return tuple(counted), before, int(post) if post else -1, int(dev) if dev else math.inf


def made_with_newer(
    made: Mapping[str, str], *, stamp: str, releases: Mapping[str, str]
) -> Literal["siftd", "harnesslog"] | None:
    """Whether an index, by its ``index_meta``, was ``made`` with a newer siftd or harnesslog than those whose
    ``stamp`` and ``releases`` are given, and is therefore another than they would make. They leave it as it is: if
    they made it anew, the newer would do so in turn, for as long as both run.

    The tables and what is in them have numbers that only grow. Other prices, and another reading of the logs, have no
    order, so there the release decides that brought them; a ``stamp`` that does not have them does not ask. What a
    person or a store makes different is nobody's.
    """
    own, theirs = json.loads(stamp), json.loads(made.get("build_stamp") or "{}")
    numbers = [(int(said["schema_version"]), int(said["fold_version"])) for said in (made, own)]
    if numbers[0] != numbers[1]:
        return "siftd" if numbers[0] > numbers[1] else None
    by = json.loads(made.get("made_by") or "{}")
    brought: dict[str, Literal["siftd", "harnesslog"]] = {"pricing_digest": "siftd", "harness_versions": "harnesslog"}
    for what, name in brought.items():
        differs = what in own and theirs.get(what) != own[what]
        if differs and release_order(by.get(name, "")) > release_order(releases[name]):
            return name
    return None


def source_fingerprint(
    *,
    primary_input_key: str,
    primary_path: str | None,
    primary_terminated: bool,
    primary_generation: int | None,
    facts_input_key: str | None = None,
    side_input_keys: Mapping[str, str] | Sequence[tuple[str, str]] = (),
) -> str:
    """Order-independent 32-hex fingerprint for one vault primary source and its side inputs."""
    pairs = sorted(side_input_keys.items()) if isinstance(side_input_keys, Mapping) else sorted(side_input_keys)
    payload = [
        primary_input_key,
        primary_path,
        primary_terminated,
        primary_generation,
        facts_input_key,
        [[k, v] for k, v in pairs],
    ]
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()[:32]
