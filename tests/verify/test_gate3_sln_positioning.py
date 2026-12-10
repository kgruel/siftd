"""Gate 3: sln positioning gate — deterministic ``loops`` record IDs + clean ``loops check``.

Verifies that siftd's canonical session catalog (whole numbers + UTC ``Z``) and
annotation edges (``edge:tagged:session:<h>/<sid>:<tag>``) emit bit-for-bit
identical ``r:`` record IDs across two independent fresh ``.loops`` stores when
given fixed ``emitted`` time and deterministic RFC 4648 base32hex 16-byte ``salt``,
and that ``loops check`` reports zero altered, refused, or unbound records.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from harnesslog.decoders import HARNESSES
from rawcask import Vault

from siftd.annotations import append_annotation, fold_annotations, read_annotations
from siftd.capture.vault import capture_source
from siftd.ids import annotation_edge_ref, parse_session_ref
from siftd.index.builder import rebuild_index
from siftd.index.schema import open_index_ro
from verify.helpers import REPO_ROOT, build_rich_v16_db

FIXTURES = REPO_ROOT / "tests" / "fixtures"
UTC_Z_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\Z")
FIXED_EMITTED = "2026-12-09T12:00:00Z"


def _rfc3339_whole_second_z(ts: str) -> str:
    """Normalize a UTC Z timestamp to ``YYYY-MM-DDTHH:MM:SSZ`` required by ``loops emit``."""
    assert UTC_Z_RE.fullmatch(ts), f"not UTC Z timestamp: {ts!r}"
    return ts[:19] + "Z"


def _deterministic_salt(domain_key: str) -> str:
    """16-byte deterministic salt encoded in lowercase RFC 4648 base32hex (no padding)."""
    raw16 = hashlib.sha256(f"siftd:sln-gate:v1:{domain_key}".encode()).digest()[:16]
    return base64.b32hexencode(raw16).decode("ascii").rstrip("=").lower()


def _assert_whole_numbers_only(obj: Any, path: str = "$") -> None:
    """Assert payload contains zero IEEE floats (whole integers/strings/bools/lists/dicts only)."""
    assert not isinstance(obj, float), f"forbidden float at {path}: {obj!r}"
    if isinstance(obj, dict):
        for k, v in obj.items():
            _assert_whole_numbers_only(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _assert_whole_numbers_only(v, f"{path}[{i}]")


def _build_sln_drafts(index_path: Path, annotations_dir: Path) -> list[dict[str, Any]]:
    drafts: list[dict[str, Any]] = []
    conn = open_index_ro(index_path)
    try:
        rows = conn.execute(
            """
            SELECT canonical_ref, id, harness, started_at, ended_at, duration_ms,
                   prompts, responses, tool_calls, error_count,
                   input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
                   cache_write_5m, cache_write_1h, reasoning_tokens, total_tokens
            FROM sessions
            ORDER BY canonical_ref
            """
        ).fetchall()
        for r in rows:
            cref = str(r["canonical_ref"])
            parse_session_ref(cref)  # enforces canonical session:<harness>/<sid>
            started_z = _rfc3339_whole_second_z(str(r["started_at"]))
            ended_z = _rfc3339_whole_second_z(str(r["ended_at"])) if r["ended_at"] else None
            payload: dict[str, Any] = {
                "session_id": str(r["id"]),
                "harness": str(r["harness"]),
                "started_at": started_z,
                "prompts": int(r["prompts"]),
                "responses": int(r["responses"]),
                "tool_calls": int(r["tool_calls"]),
                "error_count": int(r["error_count"]),
                "input_tokens": int(r["input_tokens"]),
                "output_tokens": int(r["output_tokens"]),
                "cache_read_tokens": int(r["cache_read_tokens"]),
                "cache_write_tokens": int(r["cache_write_tokens"]),
                "cache_write_5m": int(r["cache_write_5m"]),
                "cache_write_1h": int(r["cache_write_1h"]),
                "reasoning_tokens": int(r["reasoning_tokens"]),
                "total_tokens": int(r["total_tokens"]),
            }
            if ended_z is not None:
                payload["ended_at"] = ended_z
            if r["duration_ms"] is not None:
                payload["duration_ms"] = int(r["duration_ms"])
            _assert_whole_numbers_only(payload, path=cref)
            drafts.append(
                {
                    "kind": "siftd.session.v1",
                    "of": cref,
                    "occurred": started_z,
                    "emitted": FIXED_EMITTED,
                    "salt": _deterministic_salt(f"session:{cref}"),
                    "payload": payload,
                }
            )
    finally:
        conn.close()

    folded = fold_annotations(read_annotations(annotations_dir))
    for (target, tag), ev in sorted(folded.items()):
        assert ev.edge == annotation_edge_ref(target, tag)
        occurred_z = _rfc3339_whole_second_z(ev.at)
        payload = {
            "target": ev.target,
            "tag": ev.tag,
            "state": ev.state,
            "by": ev.by,
            "at": occurred_z,
        }
        _assert_whole_numbers_only(payload, path=ev.edge)
        drafts.append(
            {
                "kind": "siftd.annotation.v1",
                "of": ev.edge,
                "about": [ev.target],
                "occurred": occurred_z,
                "emitted": FIXED_EMITTED,
                "salt": _deterministic_salt(f"edge:{ev.edge}:{ev.state}:{occurred_z}:{ev.by}"),
                "payload": payload,
            }
        )
    return drafts


def _emit_and_check(loops_bin: str, store_dir: Path, drafts: list[dict[str, Any]]) -> dict[str, str]:
    store_dir.mkdir(parents=True, exist_ok=True)
    init = subprocess.run([loops_bin, "-C", str(store_dir), "init"], capture_output=True, text=True, check=False)
    assert init.returncode == 0, f"loops init failed: {init.stderr}"

    jsonl = "\n".join(json.dumps(d, sort_keys=True, separators=(",", ":")) for d in drafts) + "\n"
    emitted = subprocess.run(
        [loops_bin, "-C", str(store_dir), "emit", "-"],
        input=jsonl,
        capture_output=True,
        text=True,
        check=False,
    )
    assert emitted.returncode == 0, f"loops emit failed: {emitted.stdout}\n{emitted.stderr}"
    emitted_doc = json.loads(emitted.stdout)
    recs = emitted_doc["records"]
    assert len(recs) == len(drafts)

    chk = subprocess.run([loops_bin, "-C", str(store_dir), "check"], capture_output=True, text=True, check=False)
    assert chk.returncode == 0, f"loops check failed: {chk.stdout}\n{chk.stderr}"
    chk_doc = json.loads(chk.stdout)
    assert chk_doc["altered"] == [], chk_doc
    assert chk_doc["refused"] == [], chk_doc
    assert chk_doc["unbound"] == 0, chk_doc
    assert chk_doc["records"] == len(drafts), chk_doc

    id_by_key: dict[str, str] = {}
    for draft, rec in zip(drafts, recs, strict=True):
        rid = str(rec["id"])
        assert rid.startswith("r:"), rid
        id_by_key[f"{draft['kind']}|{draft['of']}"] = rid
    return id_by_key


def test_gate3_sln_deterministic_id_and_loops_check(tmp_path: Path) -> None:
    """Emit catalog + multi-device annotation edges into two fresh ``.loops`` stores -> identical ``r:`` IDs."""
    loops_bin = shutil.which("loops")
    if loops_bin is None:
        pytest.skip("loops CLI not installed on host")

    # Combine vault capture + legacy v16 sessions + multi-device LWW annotations
    cc = next(h for h in HARNESSES if h.name == "claude_code")
    vault_dir = tmp_path / "vault"
    ann_dir = tmp_path / "annotations"
    leg_db = tmp_path / "rich_v16.db"
    build_rich_v16_db(leg_db)

    src = tmp_path / "sess-sln.jsonl"
    shutil.copy2(FIXTURES / "claude_code_minimal.jsonl", src)
    capture_source(Vault(vault_dir, "laptop"), cc, src, force=True)

    target_a = "session:claude_code/alice-parent"
    target_b = "session:claude_code/sess-sln"
    # Multi-device LWW including exact timestamp tiebreak (add-wins) and removal
    append_annotation(
        ann_dir, "laptop", target=target_a, tag="sln:verified", state="absent", by="alice", at="2026-12-09T10:00:00Z"
    )
    append_annotation(
        ann_dir, "bench", target=target_a, tag="sln:verified", state="present", by="bob", at="2026-12-09T10:00:00Z"
    )
    append_annotation(
        ann_dir, "laptop", target=target_b, tag="sln:vault", state="present", by="ada", at="2026-12-09T10:05:00Z"
    )
    append_annotation(
        ann_dir, "bench", target=target_b, tag="sln:retracted", state="present", by="ada", at="2026-12-09T10:06:00Z"
    )
    append_annotation(
        ann_dir, "bench", target=target_b, tag="sln:retracted", state="absent", by="ada", at="2026-12-09T10:07:00Z"
    )

    idx_path = tmp_path / "index.db"
    rb = rebuild_index(
        index_path=idx_path, vault_dir=vault_dir, annotations_dir=ann_dir, legacy_db=leg_db, build_atlas=False
    )
    assert rb.sessions_indexed == 8

    drafts = _build_sln_drafts(idx_path, ann_dir)
    assert len(drafts) == 8 + 3  # 8 sessions + 3 folded annotation edges

    ids_store_1 = _emit_and_check(loops_bin, tmp_path / "store_a", drafts)
    # Emit in reversed order into a second independent store -> MUST yield identical r: IDs per key!
    ids_store_2 = _emit_and_check(loops_bin, tmp_path / "store_b", list(reversed(drafts)))
    assert ids_store_1 == ids_store_2
    assert len(set(ids_store_1.values())) == len(drafts)
