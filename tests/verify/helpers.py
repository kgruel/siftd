"""Shared helpers for the Phase B adversarial verification suite."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import traceback
import warnings
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import numpy as np
from ftsvec import EmbedderUnavailable
from harnesslog.decoders import HARNESSES
from rawcask import Address, Vault
from rawcask.address import disk_name

from siftd.capture.vault import capture_source
from siftd.ids import imported_source
from siftd.index import schema as idx_schema
from siftd.paths import account_dirs

REPO_ROOT = Path(__file__).resolve().parents[2]
LEGACY_REPO = Path.home() / "code" / "siftd"
LEGACY_PY = LEGACY_REPO / ".venv" / "bin" / "python"
LOCAL_V16_DB = Path.home() / ".local" / "share" / "siftd" / "siftd.db"
V16_SCHEMA_SQL = REPO_ROOT / "tests" / "fixtures" / "schemas" / "v16.sql"
UI_DIST_DIR = REPO_ROOT / "src" / "siftd" / "serve" / "page"
CHECK_WIRE_SCRIPT = REPO_ROOT / "ui" / "tools" / "check-wire.ts"
SIFTD_BIN = Path(sys.executable).parent / "siftd"


def find_bun() -> str | None:
    """Locate the bun executable used for ``ui/tools/check-wire.ts``."""
    pinned = Path.home() / ".bun-1.4.2" / "bin" / "bun"
    if pinned.is_file():
        return str(pinned)
    return shutil.which("bun")


def free_port() -> int:
    """Allocate an ephemeral loopback TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def file_sha256(path: Path) -> str:
    """Return SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class HeldBuild:
    """A build of the whole index in a thread of its own, stopped where it has read everything and is about to put what
    it made in place, until it is told to ``go_on``. Every other build meanwhile goes on as always."""

    def __init__(self, make: Callable[[], Any]) -> None:
        self._stopped, self._goes_on = threading.Event(), threading.Event()
        self._pool = ThreadPoolExecutor(1)
        self._thread = self._pool.submit(threading.get_ident).result()
        self._swap = idx_schema.finalize_and_swap_index
        self._patch = patch.object(idx_schema, "finalize_and_swap_index", self._hold)
        self._patch.start()
        self._made = self._pool.submit(make)
        self._made.add_done_callback(lambda _made: self._stopped.set())
        assert self._stopped.wait(timeout=120)

    def _hold(self, *args: Any, **kwargs: Any) -> None:
        if threading.get_ident() == self._thread:
            self._stopped.set()
            assert self._goes_on.wait(timeout=600)
        self._swap(*args, **kwargs)

    def go_on(self) -> Any:
        """What it makes in the end, or raises."""
        self._goes_on.set()
        try:
            return self._made.result(timeout=120)
        finally:
            self._pool.shutdown()
            self._patch.stop()


class DeterministicHashEmbedder:
    """Pure, deterministic unit-norm embedder implementing ``ftsvec.Embedder``."""

    identity = "verify-hash-v1"
    dim = 32

    def embed(self, texts: list[str], role: str = "document") -> np.ndarray:
        del role
        rows: list[np.ndarray] = []
        for text in texts:
            vec = np.zeros(self.dim, dtype=np.float32)
            for token in text.lower().split()[:128]:
                digest = int(hashlib.blake2b(token.encode("utf-8"), digest_size=4).hexdigest(), 16)
                vec[digest % self.dim] += 1.0 if (digest & self.dim) == 0 else -1.0
            norm = float(np.linalg.norm(vec))
            if norm == 0.0:
                vec[0] = 1.0
            else:
                vec /= norm
            rows.append(vec)
        if not rows:
            return np.zeros((0, self.dim), dtype=np.float32)
        return np.asarray(rows, dtype=np.float32)


class _Quiet(ThreadingHTTPServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        """siftd hangs up on an answer that is too long."""


class EmbeddingServer:
    """OpenAI's ``POST /embeddings`` over real HTTP, with vectors drawn from each text's hash.

    ``answers`` says how it behaves: given the number of the request and what was asked, None for a good answer, or
    ``(status, headers, body)`` for another. ``asked`` has every request, and ``paid`` counts the texts of good answers.
    """

    def __init__(self, *, dimension: int = 8) -> None:
        self.dimension = dimension
        self.answers: Callable[[int, dict[str, Any]], tuple[int, dict[str, str], bytes] | None] = (
            lambda _nr, _asked: None
        )
        self.asked: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.paid: Counter[str] = Counter()
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:
                asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                server.asked.append((self.path, dict(self.headers), asked))
                other = server.answers(len(server.asked), asked)
                if other is not None and other[0] == 0:  # it hangs up
                    self.close_connection = True
                    return
                status, headers, body = other or (200, {}, server.good(asked))
                if other is None:
                    server.paid.update(asked["input"])
                self.send_response(status)
                for name, value in {"Content-Length": str(len(body)), **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                with contextlib.suppress(OSError):  # nobody has to read it to the end
                    self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                """Nobody is told."""

        self._http = _Quiet(("127.0.0.1", 0), Handler)
        self.port = self._http.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/v1"

    def vector(self, text: str) -> list[float]:
        seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")
        drawn = np.random.default_rng(seed).normal(size=self.dimension)
        return [float(x) for x in drawn / np.linalg.norm(drawn)]

    def good(self, asked: Mapping[str, Any]) -> bytes:
        rows = [{"index": nr, "embedding": self.vector(text)} for nr, text in enumerate(asked["input"])]
        return json.dumps({"data": rows[::-1], "model": asked["model"]}).encode()  # in any order

    def __enter__(self) -> EmbeddingServer:
        threading.Thread(target=self._http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._http.shutdown()
        self._http.server_close()


class ConceptStubEmbedder:
    """Deterministic concept-axis embedder enabling zero-keyword-overlap semantic search tests."""

    _AXES: tuple[frozenset[str], ...] = (
        frozenset({"kubernetes", "helm", "pods", "ingress", "container", "containers", "orchestration", "cluster"}),
        frozenset({"sqlite", "btree", "wal", "fts5", "relational", "storage", "database"}),
        frozenset({"css", "react", "viewport", "canvas", "browser", "styling", "layout"}),
        frozenset({"rust", "borrow", "tokio", "cargo", "memory", "ownership", "async"}),
    )

    def __init__(self, identity: str = "stub:concept-v1", *, fail: bool = False) -> None:
        self.identity = identity
        self.fail = fail
        self.dim = 8

    def embed(self, texts: Sequence[str], role: str = "document") -> np.ndarray:
        del role
        if self.fail:
            raise EmbedderUnavailable("local weights missing")
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            for w in re.findall(r"[a-z0-9]+", text.lower()):
                for axis, vocab in enumerate(self._AXES):
                    if w in vocab:
                        out[i, axis] += 4.0
                out[i, 4 + (sum(w.encode("utf-8")) % 4)] += 0.25
            norm = float(np.linalg.norm(out[i]))
            if norm > 0:
                out[i] /= norm
            else:
                out[i, 0] = 1.0
        return out


TOPIC_SESSIONS: tuple[tuple[str, str, str, str], ...] = (
    ("k8s", "/work/ops", "Deploy kubernetes pods with helm ingress", "Cluster deployment verified."),
    ("db", "/work/db", "Optimize sqlite btree query plan and wal", "Verified fts5 database index latency."),
    ("ui", "/work/ui", "Refine react css grid layout and viewport", "Fixed browser canvas styling."),
    ("rs", "/work/rs", "Resolve rust async borrow tokio error", "Cargo test suite passes."),
)


def own_home(folder: Path) -> dict[str, str]:
    """The environment of somebody whose home is under ``folder`` and has nothing in it: for a siftd that runs by itself
    and would else open the archive of whoever runs the tests, or take in their logs."""
    home = folder / "home"
    places = {"HOME": home, **{f"XDG_{kind}_HOME": home / kind for kind in ("DATA", "CONFIG", "CACHE", "STATE")}}
    for place in places.values():
        place.mkdir(parents=True, exist_ok=True)
    return {name: str(place) for name, place in places.items()}


def seed_topic_vault(vault_dir: Path, logs_dir: Path, *, prefix: str = "cc", device: str = "dev-embed") -> Vault:
    """Write and capture the 4-topic ``claude_code`` corpus into ``vault_dir``."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    cc_harness = next(h for h in HARNESSES if h.name == "claude_code")
    vault = Vault(vault_dir, device)
    for idx, (slug, workspace, prompt, reply) in enumerate(TOPIC_SESSIONS, start=1):
        sid, ts = f"{prefix}-{slug}", f"2026-07-0{idx}T10:00:00Z"
        rows = [
            {
                "type": "user",
                "sessionId": sid,
                "cwd": workspace,
                "timestamp": ts,
                "uuid": f"{sid}-u1",
                "message": {"role": "user", "content": [{"type": "text", "text": prompt}]},
            },
            {
                "type": "assistant",
                "sessionId": sid,
                "timestamp": ts,
                "uuid": f"{sid}-a1",
                "message": {
                    "role": "assistant",
                    "model": "claude-sonnet-4-5-20250929",
                    "content": [{"type": "text", "text": reply}],
                    "usage": {"input_tokens": 100, "output_tokens": 30},
                },
            },
        ]
        log_path = logs_dir / f"{sid}.jsonl"
        log_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        capture_source(vault, cc_harness, log_path, force=True)
    return vault


#: What a damaged line says. No report of the damage may repeat it.
SAID = "what-somebody-said"
#: The ways a store can be one of which nobody can say what is whole in it, so that all of it is left out.
STORE_DAMAGES = (
    *(
        "tag log",
        "tag of nothing",
        "vault.json",
        "erasures",
        "erasure of nothing",
        "erased manifest",
        "chunks",
        "no folder",
    ),
    *(() if os.geteuid() == 0 else ("locked",)),
)
#: The ways a log can be one that nobody can read, though all the others can be; and the name for what comes of it.
LOG_DAMAGES = {
    "manifest": "format-unknown",
    "facts": "AttributeError",
    "log": "UnicodeEncodeError",
    "no time": "AssemblyError",
    "old rows": "RowsError",
    "chunk": "chunk-missing",
    "altered chunk": "chunk-altered",
    "wrong shape": "shape-mismatch",
    "strange harness": "unknown-harness",
}
DAMAGES = (*STORE_DAMAGES, *LOG_DAMAGES)


def damage_account(accounts: Path, name: str, how: str) -> Callable[[], None]:
    """Damage what an account with a captured log keeps, one of ``DAMAGES``; returns what mends it and nothing else."""
    return damage_store(*account_dirs(accounts, name), how)


def vault_clock(now: Callable[[], float]) -> Any:
    """Have every vault note the time that ``now`` gives, and not that of the machine: by it a copy that is older goes
    with a conversation that is erased whole, and it counts seconds. To be started and stopped, or gone into."""
    return patch.dict(cast(dict[str, Any], Vault.__init__.__kwdefaults__), now=now)


def _rewrite(path: Path, *, add: bytes = b"", now: bytes | None = None) -> Callable[[], None]:
    was = path.read_bytes() if path.exists() else None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((was or b"") + add if now is None else now)
    return path.unlink if was is None else lambda: path.write_bytes(was) and None


def _set_aside(path: Path) -> Callable[[], None]:
    aside = path.rename(path.with_name(f"{path.name}.aside"))
    return lambda: aside.rename(path) and None


def damage_store(vault_dir: Path, annotations: Path, how: str) -> Callable[[], None]:
    """:func:`damage_account` of any store: a machine's own is damaged in the same ways."""
    device = min(vault_dir.glob("devices/*"))
    if how in LOG_DAMAGES:
        return _damage_log(Vault(vault_dir, device.name), how)
    if how == "tag log":
        return _rewrite(annotations / "laptop.jsonl", add=f"{{{SAID}\n".encode())
    if how == "tag of nothing":
        return _rewrite(annotations / "laptop.jsonl", add=json.dumps({"tag": SAID}).encode() + b"\n")
    if how == "vault.json":
        return _rewrite(vault_dir / "vault.json", now=SAID.encode())
    if how == "erasures":
        return _rewrite(device / "erasures.jsonl", add=f"{SAID}\n".encode())
    if how == "erasure of nothing":
        return _rewrite(device / "erasures.jsonl", add=json.dumps({"erase": "cap:x/y/z@1:1"}).encode() + b"\n")
    if how == "erased manifest":  # What was erased there nobody can follow to its other copies.
        vault = Vault(vault_dir, device.name)
        source, goes = _another_log(vault, "erased")
        vault.erase(Address(vault.device, source), reason="gone")
        _rewrite(device / "sources" / f"{disk_name(source)}.jsonl", add=f"{SAID}\n".encode())
        return goes
    if how in ("vault", "chunks"):
        return _set_aside(vault_dir if how == "vault" else vault_dir / "chunks")
    if how == "no folder":
        mend = _set_aside(vault_dir)
        vault_dir.write_text(SAID)
        return lambda: (vault_dir.unlink(), mend()) and None
    assert how == "locked", how
    device.chmod(0)
    return lambda: device.chmod(0o755)


def _another_log(vault: Vault, name: str, *said: Mapping[str, Any]) -> tuple[str, Callable[[], None]]:
    """Capture one more log, which says ``said``; its source, and what takes it out of the vault again."""
    records = said or [{"type": "user", "timestamp": "2026-04-02T10:00:00Z", "cwd": f"/{SAID}", "message": {}}]
    log = vault.root.parent / f"{name}.jsonl"
    log.write_text("".join(json.dumps({**record, "uuid": SAID}) + "\n" for record in records))
    harness = next(h for h in HARNESSES if h.name == "claude_code")
    source = capture_source(vault, harness, log, force=True).source
    log.unlink()
    manifest = vault.root / "devices" / vault.device / "sources" / f"{disk_name(source)}.jsonl"
    return source, lambda: (manifest.unlink(), shutil.rmtree(manifest.with_suffix(""))) and None


def _damage_log(vault: Vault, how: str) -> Callable[[], None]:
    device = vault.root / "devices" / vault.device / "sources"
    if how in ("manifest", "facts"):  # of a log that is whole, if there is one: the index has read it before
        logs = [at for at in vault.sources(device=vault.device) if at.source.count("/") == 1]
        whole = [at.source for at in logs if not at.source.startswith("siftd.db") and not vault.generation(at).erased]
        source, goes = (whole[0], None) if whole else _another_log(vault, "whole")
        manifest = device / f"{disk_name(source)}.jsonl"
        if how == "manifest":
            mend = _rewrite(manifest, add=f"{SAID}\n".encode())
        else:
            mend = _rewrite(manifest.with_suffix("") / "facts.json.jsonl")
            vault.put(f"{source}/facts.json", json.dumps([SAID]).encode())
        return goes or mend
    if how in ("chunk", "altered chunk"):
        source, goes = _another_log(vault, "chunk")
        (chunk,) = vault.generation(Address(vault.device, source)).chunks
        packed = vault.root / "chunks" / chunk.sha256[:2] / f"{chunk.sha256}.zst"
        mend = _set_aside(packed) if how == "chunk" else _rewrite(packed, now=SAID.encode())
        return lambda: (mend(), goes()) and None
    if how == "log":  # half of a surrogate pair, which JSON can say and no table can hold
        said = {"type": "user", "timestamp": "2026-04-02T10:00:00Z", "cwd": f"/{SAID}"}
        return _another_log(vault, "half", {**said, "message": {"role": "user", "content": "\ud800"}})[1]
    if how == "no time":
        return _another_log(vault, "timeless", {"type": "user", "message": {"role": "user", "content": SAID}})[1]
    source, said = {
        "old rows": (imported_source("session:claude_code/half"), json.dumps({"v": 1, "tables": {SAID: {}}})),
        "wrong shape": ("claude_code/blob", SAID),
        "strange harness": ("harness-of-tomorrow/log", SAID),
    }[how]
    vault.put(source, said.encode())
    return (device / f"{disk_name(source)}.jsonl").unlink


def build_rich_v16_db(db_path: Path) -> dict[str, Any]:
    """Build a deterministic synthetic v16 SQLite DB exercising all wire, auth, and legacy features.

    Covers:
    - Multiple owners (``alice`` and ``bob``) + shared workspace + Bob-only workspace
    - Multiple harnesses (``claude_code``, ``codex_cli``, ``gemini_cli``, ``pi_agent``)
    - Pre-v13 NULL-``sequence`` events with same-timestamp ties broken by ``(timestamp, id)``
    - Parent/subagent lineage, session-billed ``conversation_model_usage``, unpriced model,
      priced cache-aware turns (with 5m/1h cache writes + reasoning tokens), prompt-only turn,
      context cliff, ``shell:*`` tool calls, shared touched files + unrecorded shell-only harness
    - User tags, shared tags, and derived ``siftd:derivative`` tag
    """
    conn = sqlite3.connect(db_path)
    conn.executescript(V16_SCHEMA_SQL.read_text(encoding="utf-8"))

    conn.executemany(
        "INSERT INTO harnesses (id, name, source, log_format) VALUES (?, ?, ?, ?)",
        [
            ("h_cc", "claude_code", "anthropic", "jsonl"),
            ("h_cx", "codex_cli", "openai", "jsonl"),
            ("h_gm", "gemini_cli", "google", "json"),
            ("h_pi", "pi_agent", "multi", "jsonl"),
        ],
    )
    conn.executemany(
        "INSERT INTO models (id, raw_name, name, creator) VALUES (?, ?, ?, ?)",
        [
            ("m_sonnet", "claude-sonnet-4-5-20250929", "claude-sonnet-4-5", "anthropic"),
            ("m_gpt", "gpt-5", "gpt-5", "openai"),
            ("m_gemini", "gemini-2.5-pro", "gemini-2.5-pro", "google"),
            ("m_local", "local-unpriced-7b", "local-unpriced-7b", None),
        ],
    )
    conn.executemany(
        "INSERT INTO providers (id, name) VALUES (?, ?)",
        [("p_anth", "anthropic"), ("p_oai", "openai"), ("p_goog", "google"), ("p_loc", "local")],
    )
    conn.executemany(
        "INSERT INTO tools (id, name) VALUES (?, ?)",
        [
            ("t_read", "file.read"),
            ("t_edit", "file.edit"),
            ("t_write", "file.write"),
            ("t_sh", "shell.execute"),
        ],
    )
    conn.executemany(
        "INSERT INTO workspaces (id, path, git_remote, discovered_at) VALUES (?, ?, ?, ?)",
        [
            ("w_shared", "/proj/shared", "git@github.com:org/shared.git", "2026-06-01T00:00:00Z"),
            ("w_alice", "/proj/alice-lab", "git@github.com:alice/lab.git", "2026-06-01T00:00:00Z"),
            ("w_bob", "/proj/bob-secret", None, "2026-06-01T00:00:00Z"),
        ],
    )
    conn.executemany(
        "INSERT INTO tags (id, name, created_at) VALUES (?, ?, ?)",
        [
            ("tg_shared", "shared-tag", "2026-06-01T00:00:00Z"),
            ("tg_alice", "alice-only", "2026-06-01T00:00:00Z"),
            ("tg_bob", "bob-secret-tag", "2026-06-01T00:00:00Z"),
            ("tg_deriv", "siftd:derivative", "2026-06-01T00:00:00Z"),
        ],
    )

    def _add_turn(
        cid: str,
        turn_idx: int,
        prompt_ts: str,
        prompt_text: str,
        *,
        resp_ts: str | None = None,
        model_id: str = "m_sonnet",
        prov_id: str = "p_anth",
        in_tok: int = 1000,
        out_tok: int = 200,
        cache_read: int | None = None,
        cache_create: int | None = None,
        thinking: str | None = None,
        reply: str | None = None,
        tool_calls: list[tuple[str, str, dict[str, Any], str, str]] | None = None,
        null_sequence: bool = False,
        seq_base: int = 0,
    ) -> tuple[str, str | None, list[str]]:
        pid = f"{cid}P{turn_idx:02d}"
        conn.execute(
            (
                "INSERT INTO events (id, kind, conversation_id, parent_id, timestamp, sequence) VALUES (?, 'prompt', "
                "?, NULL, ?, ?)"
            ),
            (pid, cid, prompt_ts, None if null_sequence else seq_base),
        )
        conn.execute(
            "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES (?, ?, 0, 'text', ?)",
            (f"{pid}C0", pid, json.dumps({"text": prompt_text})),
        )
        if resp_ts is None:
            return pid, None, []
        rid = f"{cid}R{turn_idx:02d}"
        conn.execute(
            (
                "INSERT INTO events (id, kind, conversation_id, parent_id, timestamp, sequence) VALUES (?, "
                "'response', ?, ?, ?, ?)"
            ),
            (rid, cid, pid, resp_ts, None if null_sequence else seq_base + 1),
        )
        conn.execute(
            (
                "INSERT INTO event_response (event_id, model_id, provider_id, input_tokens, output_tokens) VALUES (?, "
                "?, ?, ?, ?)"
            ),
            (rid, model_id, prov_id, in_tok, out_tok),
        )
        if cache_read is not None:
            conn.execute(
                (
                    "INSERT INTO attributes (id, target_kind, target_id, key, value, scope) VALUES (?, 'response', ?, "
                    "'cache_read_input_tokens', ?, 'provider')"
                ),
                (f"{rid}CR", rid, str(cache_read)),
            )
        if cache_create is not None:
            conn.execute(
                (
                    "INSERT INTO attributes (id, target_kind, target_id, key, value, scope) VALUES (?, 'response', ?, "
                    "'cache_creation_input_tokens', ?, 'provider')"
                ),
                (f"{rid}CC", rid, str(cache_create)),
            )
            conn.execute(
                (
                    "INSERT INTO attributes (id, target_kind, target_id, key, value, scope) VALUES (?, 'response', ?, "
                    "'cache_creation_ephemeral_5m_input_tokens', ?, 'provider')"
                ),
                (f"{rid}C5", rid, str(cache_create)),
            )
        bidx = 0
        if thinking:
            conn.execute(
                (
                    "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES (?, ?, ?, "
                    "'thinking', ?)"
                ),
                (f"{rid}B{bidx}", rid, bidx, json.dumps({"thinking": thinking})),
            )
            bidx += 1
        tc_ids: list[str] = []
        for k, (tool_id, status, tc_in, tc_ts, tc_end) in enumerate(tool_calls or ()):
            tcid = f"{cid}T{turn_idx:02d}{k:02d}"
            tc_ids.append(tcid)
            conn.execute(
                (
                    "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES (?, ?, ?, "
                    "'tool_use', ?)"
                ),
                (f"{rid}B{bidx}", rid, bidx, json.dumps({"id": tcid, "name": tool_id})),
            )
            bidx += 1
            conn.execute(
                (
                    "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
                    "VALUES (?, 'tool_call', ?, ?, ?, ?, ?)"
                ),
                (tcid, cid, rid, tcid, tc_ts, None if null_sequence else seq_base + 2 + k),
            )
            res_json = json.dumps({"output": f"ok:{k}"})
            rhash = hashlib.sha256(res_json.encode("utf-8")).hexdigest()
            conn.execute(
                "INSERT OR IGNORE INTO content_blobs (hash, content, ref_count, created_at) VALUES (?, ?, 1, ?)",
                (rhash, res_json, tc_ts),
            )
            conn.execute(
                "INSERT INTO event_tool_call (event_id, tool_id, input, result_hash, status) VALUES (?, ?, ?, ?, ?)",
                (tcid, tool_id, json.dumps(tc_in), rhash, status),
            )
            conn.execute(
                (
                    "INSERT INTO attributes (id, target_kind, target_id, key, value, scope) VALUES (?, 'tool_call', "
                    "?, 'completed_at', ?, NULL)"
                ),
                (f"{tcid}END", tcid, tc_end),
            )
        if reply:
            conn.execute(
                (
                    "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES (?, ?, ?, "
                    "'text', ?)"
                ),
                (f"{rid}B{bidx}", rid, bidx, json.dumps({"text": reply})),
            )
        return pid, rid, tc_ids

    # 1. Alice parent conversation (claude_code, 4 turns: cache, shell tags, context cliff, unanswered prompt!)
    a1 = "01ALICE0000000000000000001"
    conn.execute(
        (
            "INSERT INTO conversations (id, external_id, harness_id, workspace_id, branch, started_at, ended_at) "
            "VALUES (?, ?, 'h_cc', 'w_shared', 'main', '2026-06-01T10:00:00Z', '2026-06-01T10:15:00Z')"
        ),
        (a1, "claude_code::alice-parent"),
    )
    conn.execute(
        (
            "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, 'alice', "
            "'2026-06-01T10:00:00Z')"
        ),
        (a1,),
    )
    _add_turn(
        a1,
        0,
        "2026-06-01T10:00:00Z",
        "Inspect sqlite schema and run pytest",
        resp_ts="2026-06-01T10:01:00Z",
        in_tok=5000,
        out_tok=400,
        cache_read=40000,
        cache_create=10000,
        thinking="Check schema.py before running tests.",
        reply="The sqlite schema uses DELETE mode cleanly.",
        tool_calls=[
            (
                "t_read",
                "success",
                {"file_path": "/proj/shared/schema.py"},
                "2026-06-01T10:00:20Z",
                "2026-06-01T10:00:25Z",
            ),
            (
                "t_sh",
                "success",
                {"command": "pytest tests/test_contracts.py"},
                "2026-06-01T10:00:30Z",
                "2026-06-01T10:00:50Z",
            ),
        ],
        seq_base=0,
    )
    _add_turn(
        a1,
        1,
        "2026-06-01T10:02:00Z",
        "Edit query module and inspect git diff",
        resp_ts="2026-06-01T10:03:00Z",
        in_tok=6000,
        out_tok=500,
        cache_read=60000,
        cache_create=5000,
        reply="Updated query filters and verified sqlite index.",
        tool_calls=[
            (
                "t_edit",
                "success",
                {"file_path": "/proj/shared/query.py"},
                "2026-06-01T10:02:20Z",
                "2026-06-01T10:02:25Z",
            ),
            ("t_sh", "error", {"command": "git status"}, "2026-06-01T10:02:30Z", "2026-06-01T10:02:45Z"),
        ],
        seq_base=10,
    )
    # Turn 2: context cliff (much smaller input after compaction)
    _add_turn(
        a1,
        2,
        "2026-06-01T10:05:00Z",
        "Summarize sqlite migration results",
        resp_ts="2026-06-01T10:06:00Z",
        in_tok=2000,
        out_tok=300,
        cache_read=2000,
        cache_create=0,
        reply="All migration checks pass with zero regressions.",
        seq_base=20,
    )
    # Turn 3: unanswered prompt (no response, no tool calls)
    _add_turn(a1, 3, "2026-06-01T10:10:00Z", "Follow up later on compaction", resp_ts=None, seq_base=30)
    conn.executemany(
        (
            "INSERT INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at) VALUES (?, 'conversation', "
            "?, ?, '2026-06-01T10:15:00Z')"
        ),
        [("ta_a1_s", a1, "tg_shared"), ("ta_a1_a", a1, "tg_alice")],
    )

    # 2. Alice subagent child of a1 (claude_code, touches shared file schema.py)
    a2 = "01ALICE0000000000000000002"
    conn.execute(
        (
            "INSERT INTO conversations (id, external_id, harness_id, workspace_id, started_at, ended_at) VALUES (?, "
            "?, 'h_cc', 'w_shared', '2026-06-01T10:04:00Z', '2026-06-01T10:05:00Z')"
        ),
        (a2, "claude_code::alice-parent::agent::a101"),
    )
    conn.execute(
        (
            "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, 'alice', "
            "'2026-06-01T10:04:00Z')"
        ),
        (a2,),
    )
    conn.execute(
        (
            "INSERT INTO conversation_links (conversation_id, kind, parent_external_id) VALUES (?, 'subagent', "
            "'claude_code::alice-parent')"
        ),
        (a2,),
    )
    conn.execute(
        (
            "INSERT INTO attributes (id, target_kind, target_id, key, value, scope) VALUES ('att_a2_t', "
            "'conversation', ?, 'subagent_type', 'Explore', 'analyzer')"
        ),
        (a2,),
    )
    conn.execute(
        (
            "INSERT INTO attributes (id, target_kind, target_id, key, value, scope) VALUES ('att_a2_d', "
            "'conversation', ?, 'agent_description', 'Audit sqlite schema', 'analyzer')"
        ),
        (a2,),
    )
    _add_turn(
        a2,
        0,
        "2026-06-01T10:04:00Z",
        "Explore sqlite schema triggers",
        resp_ts="2026-06-01T10:04:40Z",
        in_tok=3000,
        out_tok=250,
        reply="Verified sqlite foreign keys and triggers.",
        tool_calls=[
            (
                "t_read",
                "success",
                {"file_path": "/proj/shared/schema.py"},
                "2026-06-01T10:04:10Z",
                "2026-06-01T10:04:15Z",
            )
        ],
        seq_base=0,
    )

    # 3. Alice codex_cli conversation (shell-only -> coverage.recorded == False!)
    a3 = "01ALICE0000000000000000003"
    conn.execute(
        (
            "INSERT INTO conversations (id, external_id, harness_id, workspace_id, started_at, ended_at) VALUES (?, "
            "?, 'h_cx', 'w_alice', '2026-06-02T11:00:00Z', '2026-06-02T11:05:00Z')"
        ),
        (a3, "codex_cli::alice-codex"),
    )
    conn.execute(
        (
            "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, 'alice', "
            "'2026-06-02T11:00:00Z')"
        ),
        (a3,),
    )
    _add_turn(
        a3,
        0,
        "2026-06-02T11:00:00Z",
        "Run sqlite3 check and rg search",
        resp_ts="2026-06-02T11:01:00Z",
        model_id="m_gpt",
        prov_id="p_oai",
        in_tok=8000,
        out_tok=600,
        cache_read=4000,
        reply="Checked sqlite3 pragmas via shell.",
        tool_calls=[
            ("t_sh", "success", {"command": "sqlite3 index.db .tables"}, "2026-06-02T11:00:20Z", "2026-06-02T11:00:30Z")
        ],
        seq_base=0,
    )
    _add_turn(
        a3,
        1,
        "2026-06-02T11:02:00Z",
        "Check ruff lint status",
        resp_ts="2026-06-02T11:03:00Z",
        model_id="m_gpt",
        prov_id="p_oai",
        in_tok=9000,
        out_tok=500,
        cache_read=5000,
        reply="Ruff lint passed cleanly.",
        tool_calls=[
            ("t_sh", "success", {"command": "ruff check src/"}, "2026-06-02T11:02:20Z", "2026-06-02T11:02:40Z")
        ],
        seq_base=10,
    )

    # 4. Alice gemini_cli conversation (pre-v13 NULL sequence + session-billed conversation_model_usage!)
    a4 = "01ALICE0000000000000000004"
    conn.execute(
        (
            "INSERT INTO conversations (id, external_id, harness_id, workspace_id, started_at, ended_at) VALUES (?, "
            "?, 'h_gm', 'w_alice', '2026-06-03T12:00:00Z', '2026-06-03T12:05:00Z')"
        ),
        (a4, "gemini_cli::alice-gemini"),
    )
    conn.execute(
        (
            "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, 'alice', "
            "'2026-06-03T12:00:00Z')"
        ),
        (a4,),
    )
    conn.execute(
        (
            "INSERT INTO conversation_model_usage (conversation_id, model_id, input_tokens, output_tokens, "
            "cache_read_tokens, cache_creation_tokens) VALUES (?, 'm_gemini', 12000, 1500, 6000, 0)"
        ),
        (a4,),
    )
    # Two prompts with IDENTICAL timestamp and NULL sequence: id '01ALICE...P00' sorts before '01ALICE...P01'!
    # Keep resp_ts at the same instant so turn 1's started_at >= turn 0's ended_at for check-wire.ts.
    _add_turn(
        a4,
        0,
        "2026-06-03T12:00:00Z",
        "First pre-v13 prompt about vector embeddings",
        resp_ts="2026-06-03T12:00:00Z",
        model_id="m_gemini",
        prov_id="p_goog",
        in_tok=6000,
        out_tok=700,
        reply="Embeddings use cosine similarity.",
        null_sequence=True,
    )
    _add_turn(
        a4,
        1,
        "2026-06-03T12:00:00Z",
        "Second pre-v13 prompt same timestamp tiebreak",
        resp_ts="2026-06-03T12:02:00Z",
        model_id="m_gemini",
        prov_id="p_goog",
        in_tok=6000,
        out_tok=800,
        reply="Tie broken deterministically by event id.",
        null_sequence=True,
    )

    # 5. Alice pi_agent unpriced local model conversation (cost == None!)
    a5 = "01ALICE0000000000000000005"
    conn.execute(
        (
            "INSERT INTO conversations (id, external_id, harness_id, workspace_id, started_at, ended_at) VALUES (?, "
            "?, 'h_pi', 'w_shared', '2026-06-04T13:00:00Z', '2026-06-04T13:05:00Z')"
        ),
        (a5, "pi_agent::alice-local"),
    )
    conn.execute(
        (
            "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, 'alice', "
            "'2026-06-04T13:00:00Z')"
        ),
        (a5,),
    )
    _add_turn(
        a5,
        0,
        "2026-06-04T13:00:00Z",
        "Run local llama architecture check",
        resp_ts="2026-06-04T13:01:00Z",
        model_id="m_local",
        prov_id="p_loc",
        in_tok=4000,
        out_tok=300,
        reply="Local model response has null cost.",
        tool_calls=[
            (
                "t_read",
                "success",
                {"file_path": "/proj/shared/schema.py"},
                "2026-06-04T13:00:20Z",
                "2026-06-04T13:00:25Z",
            )
        ],
        seq_base=0,
    )
    _add_turn(
        a5,
        1,
        "2026-06-04T13:02:00Z",
        "Verify local unpriced second turn",
        resp_ts="2026-06-04T13:03:00Z",
        model_id="m_local",
        prov_id="p_loc",
        in_tok=5000,
        out_tok=400,
        reply="Still unpriced, never zero.",
        seq_base=10,
    )
    conn.execute(
        (
            "INSERT INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at) VALUES ('ta_a5_d', "
            "'conversation', ?, 'tg_deriv', '2026-06-04T13:05:00Z')"
        ),
        (a5,),
    )

    # 6. Bob conversation in shared workspace (touches /proj/shared/schema.py AND carries shared-tag!)
    b1 = "01BOB000000000000000000001"
    conn.execute(
        (
            "INSERT INTO conversations (id, external_id, harness_id, workspace_id, started_at, ended_at) VALUES (?, "
            "?, 'h_cc', 'w_shared', '2026-06-05T14:00:00Z', '2026-06-05T14:05:00Z')"
        ),
        (b1, "claude_code::bob-shared"),
    )
    conn.execute(
        (
            "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, 'bob', "
            "'2026-06-05T14:00:00Z')"
        ),
        (b1,),
    )
    b1_p, _, _ = _add_turn(
        b1,
        0,
        "2026-06-05T14:00:00Z",
        "Bob rotates secret credentials in shared repo",
        resp_ts="2026-06-05T14:01:00Z",
        in_tok=3500,
        out_tok=250,
        reply="Rotated secret vault keys.",
        tool_calls=[
            (
                "t_read",
                "success",
                {"file_path": "/proj/shared/schema.py"},
                "2026-06-05T14:00:20Z",
                "2026-06-05T14:00:25Z",
            )
        ],
        seq_base=0,
    )
    conn.execute(
        (
            "INSERT INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at) VALUES ('ta_b1_s', "
            "'conversation', ?, 'tg_shared', '2026-06-05T14:05:00Z')"
        ),
        (b1,),
    )

    # 7. Bob private conversation in bob-only workspace with bob-secret-tag
    b2 = "01BOB000000000000000000002"
    conn.execute(
        (
            "INSERT INTO conversations (id, external_id, harness_id, workspace_id, started_at, ended_at) VALUES (?, "
            "?, 'h_cc', 'w_bob', '2026-06-06T15:00:00Z', '2026-06-06T15:05:00Z')"
        ),
        (b2, "claude_code::bob-private"),
    )
    conn.execute(
        (
            "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, 'bob', "
            "'2026-06-06T15:00:00Z')"
        ),
        (b2,),
    )
    _add_turn(
        b2,
        0,
        "2026-06-06T15:00:00Z",
        "Bob audits confidential payroll spreadsheet",
        resp_ts="2026-06-06T15:01:00Z",
        in_tok=4200,
        out_tok=300,
        reply="Payroll numbers verified.",
        tool_calls=[
            (
                "t_write",
                "success",
                {"file_path": "/proj/bob-secret/payroll.csv"},
                "2026-06-06T15:00:20Z",
                "2026-06-06T15:00:25Z",
            )
        ],
        seq_base=0,
    )
    conn.execute(
        (
            "INSERT INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at) VALUES ('ta_b2_b', "
            "'conversation', ?, 'tg_bob', '2026-06-06T15:05:00Z')"
        ),
        (b2,),
    )

    conn.commit()
    conn.close()
    return {
        "alice_legacy_ids": [a1, a2, a3, a4, a5],
        "bob_legacy_ids": [b1, b2],
        "bob_prompt_legacy_id": b1_p,
        "pre_v13_legacy_id": a4,
        "unpriced_legacy_id": a5,
        "codex_legacy_id": a3,
    }


def asks_of_every_data_route(
    app: Any, *, session: str, event: str, workspace: str, running: str
) -> list[dict[str, Any]]:
    """One ask of each route siftd serves that shows the pool, as ``httpx`` takes it, from the app's own route table.

    A path parameter this does not know how to fill fails here, so a new route cannot go unasked.
    """
    said = {
        "/api/v1/projects/conversations": {"conversations": [session], "project": "asked"},
        "/api/v1/projects/places": {"folder": "/asked", "project": "asked"},
        "/api/v1/projects/tags": {"project": "asked", "tags": ["asked"]},
    }
    known = {
        "/api/v1/conversations/{id:str}": session,
        "/api/v1/events/{event_id:str}": event,
        "/api/v1/workspaces/{id:str}": workspace,
        "/api/v1/live/{id:str}": running,
    }
    asks = []
    for route in app.routes:
        for handler in getattr(route, "route_handlers", ()):
            fn = getattr(handler.fn, "func", handler.fn)
            if handler.opt.get("no_auth") or not fn.__module__.startswith("siftd."):
                continue
            if route.path.startswith("/api/v1/sync/") or route.path == "/api/v1/me":
                continue  # These are about the caller, not the pool: they answer whoever signed in, reader or not.
            url = route.path
            for pattern, value in known.items():
                url = url.replace(pattern, f"{pattern.partition('{')[0]}{value}")
            assert "{" not in url, f"say what to ask {route.path} for"
            body = {"json": said.get(url, {"action": "apply", "entity_id": session, "tags": ["asked"]})}
            asks += [
                {"method": method, "url": url, **(body if method == "POST" else {})}
                for method in sorted(handler.http_methods - {"OPTIONS"})
            ]
    return asks


def is_read(ask: Mapping[str, Any]) -> bool:
    """Whether everybody who may read gets the same answer. What an erasure would meet is told to who may erase."""
    return ask["method"] == "GET" and not ask["url"].endswith("/erase")


class RoamSession:
    """A session of Pi Roam as its worker writes one: the database, and what harnesslog reads of it. A name it gives a
    row is the row's in the journal. Agents are the numbers of their conversations; the main one is 1. A row is a second
    after the one before it, or made at ``now``."""

    TABLES = ("conversations", "entries", "tasks", "submissions")

    def __init__(
        self,
        workers: Path,
        sid: str,
        *,
        folder: str = "/work/roam",
        machine: str = "shed",
        now: Callable[[], float] | None = None,
    ) -> None:
        self.path = workers / sid / "store.sqlite"
        self.path.parent.mkdir(parents=True)
        self.folder, self.machine, self._next = folder, machine, 1
        self._now, self._made = now, dict[int, int]()
        with self._commit() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE chord_store_schema (singleton INTEGER PRIMARY KEY, version INTEGER)")
            conn.execute("INSERT INTO chord_store_schema VALUES (1, 4)")
            conn.execute("CREATE TABLE chord_tables (name TEXT PRIMARY KEY, definition TEXT)")
            conn.execute("CREATE TABLE chord_documents (id INTEGER PRIMARY KEY, owner, namespace, kind)")
            conn.execute("CREATE TABLE chord_revisions (document_id INTEGER, seq INTEGER, kind, content)")
            for table in self.TABLES:
                conn.execute(
                    f'CREATE TABLE "pi.harness.durable:{table}" (id INTEGER PRIMARY KEY, conversation_id, record)'
                )
        self.send_agent(None)

    @contextlib.contextmanager
    def _commit(self) -> Iterator[sqlite3.Connection]:
        with contextlib.closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("PRAGMA synchronous=OFF")
            yield conn

    def _put(self, table: str, conversation: int | None, record: dict[str, Any], row: int | None = None) -> int:
        row, self._next = (self._next, self._next + 1) if row is None else (row, self._next)
        with self._commit() as conn:
            conn.execute(
                f'INSERT OR REPLACE INTO "pi.harness.durable:{table}" VALUES (?, ?, ?)',
                (row, conversation, json.dumps(record)),
            )
        return row

    def _at(self, row: int) -> int:
        made = 1796637600000 + 1000 * row if self._now is None else int(1000 * self._now())
        return self._made.setdefault(row, made)

    def send_agent(self, by: int | None) -> int:
        """Begin a conversation: the main one, or an agent's that ``by`` sent."""
        number = self._next
        self._put("conversations", None, {"id": number, **({"owner": {"conversationId": by}} if by else {})})
        where = f"<machine>\nTools run on {self.machine}, in {self.folder}.\n</machine>"
        message = {"role": "system", "content": "", "sections": {"machine": where}, "timestamp": self._at(self._next)}
        self._put("entries", number, {"kind": "pi.system", "model": [message]})
        return number

    def ask(self, conversation: int, text: str, row: int | None = None) -> str:
        """What a person says, anew or in place of what they said in ``row``."""
        author = {"kind": "person", "person": "p", "name": "Ada"}
        parts = [{"type": "text", "text": part} for part in ("<sender>…</sender>", text)]
        message = {"role": "user", "content": parts, "timestamp": self._at(row or self._next)}
        record = {"kind": "pi.harness.input", "data": {"author": author}, "model": [message]}
        return f"entries/{self._put('entries', conversation, record, row)}"

    def answer(self, conversation: int, text: str) -> str:
        """What the agent says, and what the conversation has cost by now."""
        spent = {"input": 5, "output": 7, "cacheRead": 0, "cacheWrite": 0}
        message = {"role": "assistant", "content": [{"type": "text", "text": text}], "model": "claude-sonnet-4-5"}
        message |= {"usage": spent, "stopReason": "stop", "timestamp": self._at(self._next)}
        row = self._put("entries", conversation, {"kind": "pi.assistant", "model": [message]})
        with self._commit() as conn:
            said = json.dumps({"models": {"p/claude-sonnet-4-5": {part: n * row for part, n in spent.items()}}})
            number = 1000 + conversation
            conn.execute("DELETE FROM chord_revisions WHERE document_id = ?", (number,))
            conn.execute("INSERT INTO chord_revisions VALUES (?, ?, 'base', ?)", (number, row, said))
            document = (number, "pi.harness.durable", f"conversation:{conversation}", "pi.usage")
            conn.execute("INSERT OR IGNORE INTO chord_documents VALUES (?, ?, ?, ?)", document)
        return f"entries/{row}"


_STEPS = frozenset({"open", "os.mkdir", "os.link", "os.rename", "os.remove", "os.truncate", "fcntl.flock"})


def stopped_at(step: int, under: Path, work: Callable[[], object], *, killed: bool = True) -> bool:
    """Do ``work`` in a process of its own, and stop it just before it touches a file ``under`` a folder for the
    ``step``-th time: the process is ``killed`` there, with nothing cleared up, or told that the disk is full. Whether
    it came to that; otherwise all of it is done."""
    left = step

    def stop(event: str, args: tuple[Any, ...]) -> None:
        nonlocal left
        if event in _STEPS and (event == "fcntl.flock" or str(args[0]).startswith(str(under))):
            left -= 1
            if left == 0 and killed:
                os._exit(9)
            if left == 0:
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)  # of a fork beside threads, which this child never uses
        child = os.fork()
    if child == 0:
        try:
            tempfile.tempdir = tempfile.mkdtemp(dir=under.parent)  # it may leave something there
            sys.addaudithook(stop)
            work()
        except BaseException:
            if left > 0:
                traceback.print_exc()
                os._exit(1)
        finally:
            os._exit(9 if left <= 0 else 0)
    ended = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    assert ended in (0, 9)
    return ended == 9
