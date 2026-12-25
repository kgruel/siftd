"""Gate 2: Real booted ``siftd serve`` + ``check-wire.ts`` + every route over HTTP/OIDC, CLI, MCP, and the wheel."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import rawcask._zstd as rawcask_zstd

from siftd.annotations import read_annotations
from siftd.cli import main
from siftd.ids import session_id
from siftd.index import index_write_lock
from siftd.index import query as idx_query
from siftd.index.rebuild import rebuild_index
from verify.helpers import (
    CHECK_WIRE_SCRIPT,
    REPO_ROOT,
    SIFTD_BIN,
    UI_DIST_DIR,
    DeterministicHashEmbedder,
    asks_of_every_data_route,
    build_rich_v16_db,
    find_bun,
    free_port,
    is_read,
    own_home,
)

FIXTURES = REPO_ROOT / "tests" / "fixtures"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


@pytest.fixture
def held() -> Iterator[contextlib.ExitStack]:
    """What a test enters here is held until it is over."""
    with contextlib.ExitStack() as stack:
        yield stack


def _wait_health(base_url: str, *, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/api/v1/health", timeout=1.0) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last_err = exc
            time.sleep(0.15)
    raise AssertionError(f"siftd serve failed to become healthy at {base_url}: {last_err}")


def _http_get(url: str) -> tuple[int, dict[str, str], bytes]:
    with urllib.request.urlopen(url, timeout=5.0) as resp:
        headers = {k.lower(): v for k, v in resp.headers.items()}
        return int(resp.status), headers, resp.read()


def _extend_for_wire_atlas(db_path: Path) -> int:
    """Append topic-clustered conversations + 3rd prompt on gemini_cli so check-wire exercises every branch."""
    import sqlite3

    conn = sqlite3.connect(db_path)
    # Give the session-billed gemini_cli conversation a 3rd prompt so check-wire selects it in detailIds
    gm_cid = "01ALICE0000000000000000004"
    conn.execute(
        "INSERT INTO events (id, kind, conversation_id, parent_id, timestamp, sequence) "
        "VALUES ('01ALICE0000000000000000004P02', 'prompt', ?, NULL, '2026-06-03T12:03:00Z', NULL)",
        (gm_cid,),
    )
    conn.execute(
        "INSERT INTO event_content (id, event_id, block_index, block_type, content) "
        "VALUES ('01ALICE0000000000000000004P02C0', '01ALICE0000000000000000004P02', 0, 'text', ?)",
        (json.dumps({"text": "Third pre-v13 prompt summarizing session billed usage"}),),
    )
    conn.execute(
        "INSERT INTO events (id, kind, conversation_id, parent_id, timestamp, sequence) "
        "VALUES ('01ALICE0000000000000000004R02', 'response', ?, '01ALICE0000000000000000004P02', "
        "'2026-06-03T12:04:00Z', NULL)",
        (gm_cid,),
    )
    conn.execute(
        "INSERT INTO event_response (event_id, model_id, provider_id, input_tokens, output_tokens) "
        "VALUES ('01ALICE0000000000000000004R02', 'm_gemini', 'p_goog', 4000, 500)",
    )
    conn.execute(
        "INSERT INTO event_content (id, event_id, block_index, block_type, content) "
        "VALUES ('01ALICE0000000000000000004R02B0', '01ALICE0000000000000000004R02', 0, 'text', ?)",
        (json.dumps({"text": "Session-level billing aggregates all model usage."}),),
    )

    # Add 9 conversations across two elongated topic poles (sqlite/storage vs oauth/tokens)
    # so PCA long axis is cleanly x
    topics = [
        ("sqlite schema migration trigger index wal checkpoint", "Validated sqlite storage schema and index."),
        ("sqlite fts5 virtual table tokenizer query plan", "Benchmarked fts5 query latency on sqlite."),
        ("sqlite staging swap lock delete journal mode", "Verified atomic staging swap in sqlite."),
        ("sqlite pragma foreign keys busy timeout readonly", "Enforced readonly pragma on legacy sqlite."),
        ("sqlite vacuum page size btree integrity check", "Passed sqlite integrity check cleanly."),
        ("oauth oidc jwks rs256 signature audience issuer", "Verified oidc jwks rs256 token validation."),
        ("oauth bearer token scope claims roles permission", "Enforced scope claims policy on bearer token."),
        ("oauth introspection cache ttl revocation expiry", "Tested introspection ttl cache bounds."),
        ("oauth pkce browser redirect session cookie csp", "Validated pkce browser oauth csp headers."),
    ]
    for i, (prompt_txt, reply_txt) in enumerate(topics, start=10):
        cid = f"01WIRE00000000000000000{i:03d}"
        ts_p = f"2026-06-{i:02d}T09:00:00Z"
        ts_r = f"2026-06-{i:02d}T09:01:00Z"
        conn.execute(
            "INSERT INTO conversations (id, external_id, harness_id, workspace_id, started_at, ended_at) "
            "VALUES (?, ?, 'h_cc', 'w_alice', ?, ?)",
            (cid, f"claude_code::wire-topic-{i}", ts_p, ts_r),
        )
        conn.execute(
            "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, 'alice', ?)",
            (cid, ts_p),
        )
        conn.execute(
            "INSERT INTO events (id, kind, conversation_id, parent_id, timestamp, sequence) "
            "VALUES (?, 'prompt', ?, NULL, ?, 0)",
            (f"{cid}P0", cid, ts_p),
        )
        conn.execute(
            "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES (?, ?, 0, 'text', ?)",
            (f"{cid}P0C0", f"{cid}P0", json.dumps({"text": prompt_txt})),
        )
        conn.execute(
            "INSERT INTO events (id, kind, conversation_id, parent_id, timestamp, sequence) "
            "VALUES (?, 'response', ?, ?, ?, 1)",
            (f"{cid}R0", cid, f"{cid}P0", ts_r),
        )
        conn.execute(
            "INSERT INTO event_response (event_id, model_id, provider_id, input_tokens, output_tokens) "
            "VALUES (?, 'm_sonnet', 'p_anth', 2500, 300)",
            (f"{cid}R0",),
        )
        conn.execute(
            "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES (?, ?, 0, 'text', ?)",
            (f"{cid}R0B0", f"{cid}R0", json.dumps({"text": reply_txt})),
        )
    conn.commit()
    total = int(conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0])
    conn.close()
    return total


@pytest.mark.serve
@pytest.mark.slow
@pytest.mark.parametrize("with_page", [True, False])
def test_an_installed_siftd_serves_the_page_it_was_packed_with(tmp_path: Path, with_page: bool) -> None:
    """The archives of a release, made of a copy of the sources with a page of two files, and the wheel installed into
    an empty environment. Without a page siftd is made and serves all the same, and says what it lacks. It fills itself
    with the one log of its home. Neither archive takes in what else lies in the folder."""
    tree, home = tmp_path / "siftd", own_home(tmp_path)
    ours = subprocess.run(["git", "ls-files", "-z"], cwd=REPO_ROOT, check=True, capture_output=True).stdout.decode()
    packed = [name for name in ours.split("\0") if name.startswith("src/") or "/" not in name]
    for name in filter(None, packed):
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / name, tree / name)
    strays = ("ui/target/notes.txt", "ui/dist/app.js", "notes.txt", "tests/mine.db", ".env.local")
    for name in strays:
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text("words of somebody's own")
    page = {"shell.html": "<!doctype html><title>the page</title>", "assets/fonts/A.ttf": "a font"}
    page["routes.json"] = json.dumps({"routes": [{"pattern": "/"}, {"pattern": "/c/:id"}]})
    for name, content in page.items() if with_page else ():
        (tree / "src/siftd/serve/page" / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / "src/siftd/serve/page" / name).write_text(content)

    def run(*command: str | Path) -> None:
        subprocess.run([str(part) for part in command], cwd=tmp_path, check=True, capture_output=True, timeout=300)

    run("uv", "build", "--out-dir", tmp_path / "out", tree)
    (sdist,), (wheel,) = (tmp_path / "out").glob("*.tar.gz"), (tmp_path / "out").glob("*.whl")
    with tarfile.open(sdist) as tar, zipfile.ZipFile(wheel) as archive:
        inside = {member.name.partition("/")[2] for member in tar if member.isfile()}
        assert not inside & set(strays) and inside <= {
            *packed,
            "PKG-INFO",
            *(f"src/siftd/serve/page/{n}" for n in page),
        }
        for names in (inside, {f"src/{name}" for name in archive.namelist()}):
            assert {name for name in names if "/serve/page/" in name} == (
                {f"src/siftd/serve/page/{name}" for name in page} if with_page else set()
            )

    run("uv", "venv", "--python", sys.executable, tmp_path / "venv")
    run("uv", "pip", "install", "--python", tmp_path / "venv", str(wheel))
    port = free_port()
    base, env = f"http://127.0.0.1:{port}", {"PATH": os.environ["PATH"], **home}
    # An installed siftd opens the archive of whoever runs it: this one is asked where it would look before it does.
    where = ["data_dir", "config_dir", "cache_dir", "state_dir", "vault_dir", "annotations_dir", "accounts_dir"]
    where += ["vectors_dir", "index_db_path", "legacy_db_path"]
    ask = (
        f"import pathlib; from siftd import paths; print(pathlib.Path.home(), *(getattr(paths, p)() for p in {where}))"
    )
    python = tmp_path / "venv" / "bin" / "python"
    said = subprocess.run([python, "-c", ask], cwd=tmp_path, env=env, check=True, capture_output=True, text=True).stdout
    assert len(said.split()) == 1 + len(where)
    assert all(Path(place).is_relative_to(home["HOME"]) for place in said.split()), f"not in the empty home: {said}"
    log = Path(home["HOME"]) / ".claude" / "projects" / "-w" / "s-made-up.jsonl"
    log.parent.mkdir(parents=True)
    turn = {"type": "user", "sessionId": "s-made-up", "uuid": "u1", "timestamp": "2026-12-08T13:00:00Z", "cwd": "/w"}
    log.write_text(json.dumps({**turn, "message": {"role": "user", "content": "Hold the lease"}}) + "\n")
    os.utime(log, (0, 0))  # nobody writes to it any more
    server = subprocess.Popen(
        [tmp_path / "venv" / "bin" / "siftd", "serve", "--port", str(port)],
        cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        assert _wait_health(base, timeout=30)["status"] == "ok"
        deadline = time.monotonic() + 60
        while _wait_health(base).get("conversations") != 1:  # it takes in the logs of its machine by itself
            assert time.monotonic() < deadline
            time.sleep(0.1)
        if with_page:
            for path, name in (("/", "shell.html"), ("/c/x", "shell.html"), ("/assets/fonts/A.ttf",) * 2):
                assert _http_get(base + path)[::2] == (200, page[name.lstrip("/")].encode())
        else:
            with pytest.raises(urllib.error.HTTPError) as none:
                _http_get(base + "/")
            assert none.value.code == 404 and "no web page in it" in none.value.read().decode()
    finally:
        server.terminate()
        _out, err = server.communicate(timeout=30)
    assert ("no web page in it" in err) is not with_page and f"listening on {base}/" in err


@pytest.mark.serve
@pytest.mark.slow
def test_gate2_booted_serve_ui_and_check_wire(tmp_path: Path, held: contextlib.ExitStack) -> None:
    """Boot real ``siftd serve`` with its page; verify UI, headers, ``bun ui/tools/check-wire.ts`` (0 failed)."""
    bun = find_bun()
    if bun is None:
        pytest.skip("bun executable not found for ui/tools/check-wire.ts")
    if not (UI_DIST_DIR / "shell.html").is_file():
        pytest.skip(f"prebuilt Sieve UI missing at {UI_DIST_DIR} (run ./dev ui)")

    leg_db = tmp_path / "rich_v16.db"
    meta = build_rich_v16_db(leg_db)
    total_convs = _extend_for_wire_atlas(leg_db)
    idx_path = tmp_path / "index.db"
    ann_dir = tmp_path / "annotations"
    vec_dir = tmp_path / "vectors"
    rb = rebuild_index(
        index_path=idx_path,
        annotations_dir=ann_dir,
        legacy_db=leg_db,
        vectors_dir=vec_dir,
        embedder=DeterministicHashEmbedder(),
        build_atlas=True,
    )
    assert rb.sessions_indexed == total_convs
    assert rb.atlas_status == "ready"
    alice_sid = idx_query.resolve_session_id(idx_path, meta["alice_legacy_ids"][0])
    assert alice_sid is not None

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    # The update that a server begins with would make this index anew, and has no embedder: it does not get its turn
    held.enter_context(index_write_lock(idx_path))
    proc = subprocess.Popen(
        [
            str(SIFTD_BIN),
            "serve",
            "--index",
            str(idx_path),
            "--annotations",
            str(ann_dir),
            "--vectors",
            str(vec_dir),
            "--legacy-db",
            str(leg_db),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-auth",
        ],
        env={**os.environ, **own_home(tmp_path)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        health = _wait_health(base)
        assert health["status"] == "ok"
        assert health["conversations"] == total_convs

        # Root Sieve UI + SPA fallback + static OIDC helper + /auth/config + security headers
        st, hdrs, body = _http_get(f"{base}/")
        assert st == 200
        assert b"<html" in body.lower()
        assert hdrs.get("x-content-type-options") == "nosniff"
        assert hdrs.get("x-frame-options") == "DENY"
        assert hdrs.get("referrer-policy") == "same-origin"
        assert "'wasm-unsafe-eval'" in hdrs.get("content-security-policy", "")

        st_spa, _, body_spa = _http_get(f"{base}/c/{alice_sid}")
        assert st_spa == 200 and b"<html" in body_spa.lower()

        st_oidc, _, body_oidc = _http_get(f"{base}/static/oidc.js")
        assert st_oidc == 200 and len(body_oidc) > 100

        st_cfg, _, body_cfg = _http_get(f"{base}/auth/config")
        assert st_cfg == 200 and json.loads(body_cfg) == {"enabled": False}

        # Run Sieve's real wire-contract checker against the live server!
        wire = subprocess.run(
            [bun, str(CHECK_WIRE_SCRIPT), base, "--sample", "16"],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert wire.returncode == 0, f"check-wire.ts failed (rc={wire.returncode}):\n{wire.stdout}\n{wire.stderr}"
        assert "0 failed" in wire.stdout, f"expected 0 failed in check-wire.ts output:\n{wire.stdout}"
        assert "(atlas not ready)" not in wire.stdout, f"atlas was not ready:\n{wire.stdout}"
        for expected_flag in (
            "a shared row seen: true",
            "a recorded:false harness seen: true",
            "session true",
            "a null cost true",
            "a context cliff true",
            "shell tags true",
            "a prompt with no response true",
        ):
            assert expected_flag in wire.stdout, f"missing check-wire coverage {expected_flag!r}:\n{wire.stdout}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


@pytest.mark.serve
def test_gate2_every_route_oidc_scope_policy_and_one_pool(tmp_path: Path) -> None:
    """Every route over HTTP with real RS256 JWKS sign-ins: who may read gets everybody's, and nobody else anything."""
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from litestar.testing import TestClient

    from siftd.serve.app import create_app

    leg_db = tmp_path / "rich_v16.db"
    meta = build_rich_v16_db(leg_db)
    idx_path = tmp_path / "index.db"
    ann_dir, accounts = tmp_path / "annotations", tmp_path / "accounts"
    accounts.mkdir()
    vec_dir = tmp_path / "vectors"
    rb = rebuild_index(
        index_path=idx_path,
        annotations_dir=ann_dir,
        accounts_dir=accounts,
        device="serve-host",
        legacy_db=leg_db,
        vectors_dir=vec_dir,
        embedder=DeterministicHashEmbedder(),
        build_atlas=True,
    )
    assert rb.sessions_indexed == 7 and rb.atlas_status == "ready"

    alice_ids, bob_ids = (
        {str(idx_query.resolve_session_id(idx_path, lid)) for lid in meta[f"{who}_legacy_ids"]}
        for who in ("alice", "bob")
    )
    assert (len(alice_ids), len(bob_ids), len(alice_ids | bob_ids)) == (5, 2, 7)
    b1 = str(idx_query.resolve_session_id(idx_path, meta["bob_legacy_ids"][0]))
    all_ws = {(w["owner"], w["path"]): w["id"] for w in idx_query.list_workspaces(idx_path)["workspaces"]}

    # Spin up local RS256 OIDC discovery + JWKS server
    priv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(priv_key.public_key()))
    jwk_dict["kid"] = "verify-key-1"
    jwk_dict["alg"] = "RS256"
    jwk_dict["use"] = "sig"
    jwks_body = json.dumps({"keys": [jwk_dict]}).encode("utf-8")

    idp_port = free_port()
    issuer = f"http://127.0.0.1:{idp_port}"
    disco_body = json.dumps({"issuer": issuer, "jwks_uri": f"{issuer}/jwks.json"}).encode("utf-8")

    class _IdpHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/.well-known/openid-configuration":
                payload = disco_body
            elif self.path == "/jwks.json":
                payload = jwks_body
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            del format, args

    idp_server = ThreadingHTTPServer(("127.0.0.1", idp_port), _IdpHandler)
    idp_thread = threading.Thread(target=idp_server.serve_forever, daemon=True)
    idp_thread.start()

    def _mint(sub: str, *, roles: list[str] | None = None, scope: str | None = None) -> dict[str, str]:
        now = datetime.now(UTC)
        claims: dict[str, Any] = {
            "sub": sub,
            "iss": issuer,
            "aud": "siftd",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        }
        if roles is not None:
            claims["roles"] = roles
        if scope is not None:
            claims["scope"] = scope
        token = jwt.encode(claims, priv_key, algorithm="RS256", headers={"kid": "verify-key-1"})
        return {"Authorization": f"Bearer {token}"}

    auth_cfg = {
        "issuer": issuer,
        "audience": "siftd",
        "scope_claims": ["roles"],
        "required_scopes": ["siftd:access"],
        "read_scopes": ["siftd:read"],
        "write_scopes": ["siftd:write"],
        "annotate_scopes": ["siftd:annotate"],
        "browser_client_id": "sieve-browser",
    }

    try:
        app = create_app(
            index_path=idx_path,
            annotations_dir=ann_dir,
            accounts_dir=accounts,
            vectors_dir=vec_dir,
            device="serve-host",
            auth_config=auth_cfg,
        )
        with TestClient(app=app) as client:
            # 0. Public / no-auth routes (health MUST hide archive counts when auth is on)
            h = client.get("/api/v1/health")
            assert h.status_code == 200
            assert "conversations" not in h.json() and "db_size_bytes" not in h.json()
            cfg = client.get("/auth/config")
            assert (
                cfg.status_code == 200 and cfg.json()["enabled"] is True and cfg.json()["client_id"] == "sieve-browser"
            )
            assert client.get("/static/oidc.js").status_code == 200

            # 1. 401 checks: missing token, wrong claim (scope instead of roles), missing required scope,
            # reserved anonymous
            assert client.get("/api/v1/conversations").status_code == 401
            for nobody in (
                _mint("alice", scope="siftd:access siftd:read"),
                _mint("alice", roles=[]),
                _mint("alice", roles=["siftd:read"]),
                _mint("anonymous", roles=["siftd:access", "siftd:read"]),
            ):
                assert client.get("/api/v1/conversations", headers=nobody).status_code == 401

            # 2. 403 on every route: signed in without the permission to read, and with the permission to push alone
            place = all_ws["bob", "/proj/bob-secret"]
            names = {"session": b1, "event": meta["bob_prompt_legacy_id"], "workspace": place}
            asks = asks_of_every_data_route(app, **names, running="s_nosuch")
            assert len(asks) >= 15
            for roles in (["siftd:access"], ["siftd:access", "siftd:write", "siftd:annotate"]):
                kept_out = _mint("bob", roles=roles)
                for ask in asks:
                    refused = client.request(**ask, headers=kept_out)
                    assert refused.status_code == 403 and "you may not read" in refused.text, ask

            # 3. Two who may read, one with conversations here and one without, get the same bytes: everybody's
            alice = _mint("alice", roles=["siftd:access", "siftd:read"])
            auditor = _mint("auditor", roles=["siftd:access", "siftd:read", "siftd:annotate"])
            for ask in asks:
                if is_read(ask):
                    mine, theirs = (client.request(**ask, headers=who) for who in (alice, auditor))
                    assert (mine.status_code, mine.content) == (theirs.status_code, theirs.content), ask
                    assert mine.status_code == (404 if "/live/" in ask["url"] else 200), ask

            def read(path: str) -> Any:
                answer = client.get(f"/api/v1/{path}", headers=alice)
                assert answer.status_code == 200, path
                return answer.json()

            def listed(query: str) -> set[str]:
                return {c["id"] for c in read(f"conversations?n=50&{query}")["conversations"]}

            assert listed("") == alice_ids | bob_ids and read("stats")["counts"]["conversations"] == 7
            assert set(read("atlas")["points"]["ids"]) == alice_ids | bob_ids
            assert {t["name"]: t["conversation_count"] for t in read("tags")["tags"]}["shared-tag"] == 2
            # A path that two people have is two folders
            shared = [read(f"workspaces/{all_ws[whose, '/proj/shared']}")["sessions"] for whose in ("alice", "bob")]
            assert shared == [3, 1]
            # Whose they are is a filter
            assert listed("owner=bob") == bob_ids and listed("owner=nobody") == set()
            assert {h["conversation_id"] for h in read("search?q=payroll")["results"]} <= bob_ids
            assert read("search?q=payroll&owner=bob")["results"] and not read("search?q=payroll&owner=alice")["results"]

            # 4. Tagging: a permission of its own, looked at before the target is; it reaches everybody's conversations
            def tag(who: dict[str, str], **body: Any) -> Any:
                return client.post("/api/v1/tag", headers=who, json=body)

            for target in (b1, "s_nonexistent00000000000000"):
                refused = tag(alice, action="apply", entity_id=target, tags=["nope"])
                assert refused.status_code == 403 and "tagging" in refused.text
            assert tag(auditor, action="apply", entity_id=b1, tags=["audit:ok"]).status_code == 200
            assert tag(auditor, action="remove", entity_id=b1, tags=["audit:ok"]).status_code == 200
            assert tag(auditor, action="rename", old_name="shared-tag", new_name="team").status_code == 200
            assert len(listed("tag=team")) == 2 and listed("tag=shared-tag") == set()
            assert tag(auditor, action="delete", tag_name="bob-secret-tag").status_code == 200
            assert tag(auditor, action="delete", tag_name="bob-secret-tag").status_code == 404
            # What was said is kept with whoever's conversation it is, in the server's log, and says who said it
            assert not ann_dir.exists()
            logs = {whose: accounts / whose / "annotations" for whose in ("alice", "bob")}
            assert [p.name for log in logs.values() for p in log.iterdir()] == ["serve-host.jsonl"] * 2
            for (whose, log), theirs in zip(logs.items(), (alice_ids, bob_ids), strict=True):
                said = read_annotations(log, account=whose, server="serve-host")
                assert {e.by for e in said} == {"auditor"}
                assert {session_id(e.target, account=whose) for e in said} <= theirs
    finally:
        idp_server.shutdown()
        idp_server.server_close()


def test_gate2_cli_e2e_and_defect3_regression(tmp_path: Path) -> None:
    """Real ``siftd`` CLI E2E across all verbs + ``--no-color`` ANSI check + Defect #3 Markdown text regression."""
    vault_dir = tmp_path / "vault"
    ann_dir = tmp_path / "annotations"
    vec_dir = tmp_path / "vectors"
    idx_path = tmp_path / "index.db"
    cfg_path = tmp_path / "config.toml"
    cfg_path.touch()
    absent_legacy = tmp_path / "no-legacy.db"
    common = [
        "--vault",
        str(vault_dir),
        "--annotations",
        str(ann_dir),
        "--accounts",
        str(tmp_path / "accounts"),
        "--vectors",
        str(vec_dir),
        "--index",
        str(idx_path),
        "--legacy-db",
        str(absent_legacy),
        "--config",
        str(cfg_path),
        "--device",
        "verify-cli",
    ]

    def _run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(SIFTD_BIN), *common, *args], capture_output=True, text=True, check=False)

    # 1. capture + rebuild
    r_cap = _run(
        "capture",
        "--harness",
        "claude_code",
        "--path",
        str(FIXTURES / "claude_code_minimal.jsonl"),
        "--force",
        "--json",
    )
    assert r_cap.returncode == 0, r_cap.stderr
    cap_data = json.loads(r_cap.stdout)
    assert cap_data["captured"] == 1
    cap_addr = cap_data["results"][0]["address"]

    # As if alice had pushed it; and beside her folder one that nobody's is called
    alices = tmp_path / "accounts" / "alice" / "vault"
    shutil.copytree(vault_dir, tmp_path / "accounts" / "Not An Account" / "vault")
    shutil.copytree(vault_dir, alices)
    shutil.rmtree(vault_dir)
    r_rb = _run("rebuild", "--no-atlas", "--no-include-legacy", "--json")
    assert r_rb.returncode == 0, r_rb.stderr
    told = json.loads(r_rb.stdout)
    assert told["sessions_indexed"] == 1 and "Not An Account is not named as an" in json.dumps(told["remainder"])

    # 2. query + show (--no-color terminal & --md Defect #3 regression) + export --format md
    r_q = _run("query", "--json")
    assert r_q.returncode == 0, r_q.stderr
    sid = json.loads(r_q.stdout)["conversations"][0]["id"]

    r_show_term = _run("show", sid, "--thinking", "--no-color")
    assert r_show_term.returncode == 0, r_show_term.stderr
    assert not ANSI_RE.search(r_show_term.stdout), "ANSI escape leaked under --no-color"
    assert "README" in r_show_term.stdout

    r_show_md = _run("show", sid, "--thinking", "--md")
    assert r_show_md.returncode == 0, r_show_md.stderr
    assert "### Assistant" in r_show_md.stdout
    assert "minimal" in r_show_md.stdout.lower() or "readme" in r_show_md.stdout.lower()
    # Explicitly confirm assistant narrative text survived (Defect #3 dropped content blocks!)
    detail = idx_query.get_conversation_detail(idx_path, sid, include_thinking=True)
    assert detail is not None
    text_blocks = [
        b["content"]
        for t in detail["conversation"]["turns"]
        for b in t.get("narrative", [])
        if b.get("type") == "text" and b.get("content")
    ]
    assert text_blocks, "fixture must contain at least one assistant text block"
    assert text_blocks[0].strip() in r_show_md.stdout

    r_exp = _run("export", sid, "--format", "md", "--thinking")
    assert r_exp.returncode == 0, r_exp.stderr
    assert text_blocks[0].strip() in r_exp.stdout

    # 3. search + tag + annotate alias + stats + stats --economy + config
    r_srch = _run("search", "README", "--json")
    assert r_srch.returncode == 0 and len(json.loads(r_srch.stdout)["results"]) == 1
    for whose, count in (("alice", 1), ("bob", 0)):
        assert len(json.loads(_run("query", "--owner", whose, "--json").stdout)["conversations"]) == count
        assert len(json.loads(_run("search", "README", "--owner", whose, "--json").stdout)["results"]) == count
    assert _run("show", sid, "--owner", "alice").returncode == 2, "whose they are is a filter of the lists alone"

    assert _run("tag", "-a", "apply", "-e", sid, "-t", "cli-smoke", "--json").returncode == 0
    assert _run("annotate", "-a", "remove", "-e", sid, "-t", "cli-smoke", "--json").returncode == 0
    assert json.loads(_run("stats", "--json").stdout)["counts"]["conversations"] == 1
    assert "tokens" in json.loads(_run("stats", "--economy", "--json").stdout)
    assert _run("config", "verify.key", "--value", "42", "--json").returncode == 0
    assert json.loads(_run("config", "verify.key", "--json").stdout)["value"] == 42

    # 4. peek (live read-only list)
    r_peek = _run("peek", "--harness", "claude_code", "--all", "--json")
    assert r_peek.returncode == 0 and isinstance(json.loads(r_peek.stdout), list)

    # 5. erase + rebuild -> session gone
    shutil.copytree(alices, vault_dir)
    shutil.rmtree(alices)
    assert _run("erase", cap_addr, "-r", "verify-cleanup", "--json").returncode == 0
    r_rb2 = _run("rebuild", "--no-atlas", "--no-include-legacy", "--json")
    assert r_rb2.returncode == 0 and json.loads(r_rb2.stdout)["sessions_indexed"] == 0


def _claude_log(home: Path, sid: str, turns: int, *, agent: str | None = None) -> None:
    """A log as Claude Code writes it into ``home``, which nobody writes to any more."""
    folder = home / ".claude" / "projects" / "-work-alpha"
    path = folder / sid / "subagents" / f"agent-{agent}.jsonl" if agent else folder / f"{sid}.jsonl"
    who = {"sessionId": sid, "cwd": "/work/alpha", **({"agentId": agent, "isSidechain": True} if agent else {})}
    name, lines = f"{sid}-{agent}" if agent else sid, []
    for n in range(turns):
        asks = {"role": "user", "content": f"{name} asks {n}"}
        answers = {"id": f"{name}-m{n}", "role": "assistant", "model": "claude-sonnet-4-5"}
        answers |= {"content": [{"type": "text", "text": f"{name} answers {n}"}]}
        answers |= {"usage": {"input_tokens": 1000 + n, "output_tokens": 100}}
        for kind, message, second in (("user", asks, 0), ("assistant", answers, 30)):
            at = {"timestamp": f"2026-12-08T13:{n:02}:{second:02}Z", "uuid": f"{name}-{kind}-{n}"}
            lines.append(json.dumps({"type": kind, **who, **at, "message": message}) + "\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(lines))
    os.utime(path, (0, 0))


@pytest.mark.serve
@pytest.mark.slow
def test_what_a_person_was_told_to_keep_is_all_that_siftd_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: contextlib.ExitStack
) -> None:
    """Two machines of one person and a server, with the commands as they are typed. After each command siftd begins
    again: with the index gone; from the backup, copied into an empty home as ``siftd db backup --help`` says; and on a
    new machine that pulls. Each time it says what it said before of every conversation, its text, tags, project and
    cost, and every count; and of what was erased nothing, on no disk. ``of_the_machine`` is what may be otherwise."""
    port, secret = free_port(), "made-up"
    of_the_machine = {
        "query": ["not_taken_in"],  # logs of the harnesses there
        "stats": ["db_path", "db_size_bytes"],  # where the index is, and how many of its pages are free just now
        "doctor": ["index"],
    }
    gone: set[str] = set()  # what was said and is erased

    def siftd(place: str, *command: str) -> Any:
        for name, folder in own_home(tmp_path / place).items():
            monkeypatch.setenv(name, folder)
        out, err = io.StringIO(), io.StringIO()
        assert main([*command, "--json"], stdout=out, stderr=err) == 0, (place, command, err.getvalue())
        return json.loads(out.getvalue())

    def data(place: str) -> Path:
        return Path(own_home(tmp_path / place)["XDG_DATA_HOME"]) / "siftd"

    def config(place: str, name: str = "config.toml") -> Path:
        path = Path(own_home(tmp_path / place)["XDG_CONFIG_HOME"]) / "siftd" / name
        path.parent.mkdir(exist_ok=True)
        return path

    def of(place: str, sid: str) -> str:
        """The id a person copies from the list."""
        (row,) = [r for r in siftd(place, "query", "-n", "0")["conversations"] if r["title"].startswith(f"{sid} ")]
        return row["id"]

    def says(place: str) -> Any:
        said = {"query": siftd(place, "query", "-n", "0", "--set-aside"), "tags": siftd(place, "tag")}
        said |= {what: siftd(place, what) for what in ("stats", "doctor")}
        said |= {"search": siftd(place, "search", "answers", "-n", "50")}
        said |= {row["id"]: siftd(place, "show", row["id"], "--full") for row in said["query"]["conversations"]}
        for what, parts in of_the_machine.items():
            for part in parts:
                said[what].pop(part, None)
        text = json.dumps(said)
        assert [words for words in gone if words in text] == []
        for chunk in data(place).rglob("*.zst"):
            assert [words for words in gone if words.encode() in rawcask_zstd.decompress(chunk.read_bytes())] == []
        return json.loads(text.replace(str(tmp_path / place), "~"))

    def begins_again(place: str) -> None:
        before = says(place)
        for index in data(place).glob("index.db*"):
            index.unlink()
        siftd(place, "ingest", *(["--skip-capture"] if place == "hub" else []))
        assert says(place) == before, "the index is gone"

        siftd(place, "db", "backup", str(tmp_path / f"backup-{place}"))
        restored = data("restored")
        shutil.copytree(config(place).parent, config("restored").parent, dirs_exist_ok=True)
        restored.mkdir()
        for kept in (tmp_path / f"backup-{place}").iterdir():
            if kept.name in ("vault", "annotations", "accounts"):
                shutil.copytree(kept, restored / kept.name)
            elif kept.name == "siftd.db":
                shutil.copyfile(kept, restored / kept.name)
        siftd("restored", "rebuild")
        assert says("restored") == before, "from the backup"
        shutil.rmtree(tmp_path / "restored")

    def exchange() -> None:
        for what in ("push", "pull"):
            for place in ("laptop", "bench"):
                siftd(place, "db", what, "home")
        siftd("hub", "ingest", "--skip-capture")  # which the server does by itself, some seconds later

    def pulls(place: str) -> None:
        shutil.copytree(config(place).parent, config("new").parent, dirs_exist_ok=True)
        config("new").write_text(config(place).read_text().replace(f'name = "{place}"', 'name = "new"'))
        siftd("new", "db", "pull", "home")
        assert says("new") == says(place), "on a new machine"
        shutil.rmtree(tmp_path / "new")

    for place in ("laptop", "bench"):
        config(place).write_text(
            f'[device]\nname = "{place}"\n[sync.remotes.home]\npath = "http://127.0.0.1:{port}"\npush = "everything"\n'
            f'[sync.remotes.home.auth]\ntoken = "{secret}"\n'
        )
    config("hub").write_text(
        f'[device]\nname = "hub"\n[serve.auth]\nstatic_token = "{secret}"\nidentity = "ada"\n'
        'read_scopes = ["read"]\nwrite_scopes = ["write"]\n'
    )
    server = subprocess.Popen(
        [SIFTD_BIN, "serve", "--port", str(port)],
        env={"PATH": os.environ["PATH"], **own_home(tmp_path / "hub")},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    held.callback(server.wait, 30)
    held.callback(server.terminate)
    _wait_health(f"http://127.0.0.1:{port}", timeout=30)

    def home(place: str) -> Path:
        return Path(own_home(tmp_path / place)["HOME"])

    def ingest_first() -> None:
        for sid, turns, agent in (("both", 2, None), ("mine", 2, None), ("mine", 1, "a1")):
            _claude_log(home("laptop"), sid, turns, agent=agent)
        siftd("laptop", "ingest")

    def the_other_ingests() -> None:
        _claude_log(home("bench"), "both", 3)
        _claude_log(home("bench"), "theirs", 2)
        siftd("bench", "ingest")

    def upgrade() -> None:
        data("laptop").mkdir(exist_ok=True)
        build_rich_v16_db(data("laptop") / "siftd.db")
        siftd("laptop", "ingest")
        begins_again("laptop")  # what siftd.db alone has is in the backup; no server hears of it before the import
        siftd("laptop", "db", "import")

    def put_the_old_database_away() -> None:
        (data("laptop") / "siftd.db").unlink()
        siftd("laptop", "ingest")

    def a_log_goes_on() -> None:
        _claude_log(home("laptop"), "mine", 4)
        siftd("laptop", "ingest")

    def the_harness_deletes_a_log() -> None:
        (home("bench") / ".claude/projects/-work-alpha/theirs.jsonl").unlink()
        siftd("bench", "ingest")

    def erase(place: str, sid: str, *said: str) -> None:
        siftd(place, "erase", of(place, sid), "--agents")
        gone.update(said)

    def erase_on_the_server() -> None:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/conversations/{of('hub', 'theirs')}/erase",
            data=b"{}", headers={"Authorization": f"Bearer {secret}"},
        )  # fmt: skip
        with urllib.request.urlopen(request, timeout=60) as answer:
            assert answer.status == 200
        gone.update({"theirs asks 0", "theirs answers 1"})

    def the_erased_one_goes_on() -> None:
        _claude_log(home("laptop"), "mine", 5)
        siftd("laptop", "ingest")
        assert "mine asks 4" in json.dumps(siftd("laptop", "show", of("laptop", "mine"), "--full"))

    def prices_change() -> None:
        price = {"name": '"claude-sonnet-4-5"', "provider": '"anthropic"', "input": 7, "output": 9}
        config("laptop", "pricing.toml").write_text(
            "[[model]]\n" + "".join(f"{name} = {value}\n" for name, value in price.items())
        )
        siftd("laptop", "ingest")

    for place, does in (
        ("laptop", ingest_first),
        ("bench", the_other_ingests),
        ("laptop", upgrade),
        ("laptop", put_the_old_database_away),
        ("laptop", lambda: siftd("laptop", "tag", of("laptop", "both"), "keep")),
        ("bench", lambda: siftd("bench", "tag", of("bench", "theirs"), "keep")),
        ("bench", lambda: siftd("bench", "tag", "-a", "rename", "--old-name", "keep", "--new-name", "kept")),
        ("laptop", a_log_goes_on),
        ("bench", the_harness_deletes_a_log),
        ("bench", lambda: erase("bench", "mine", "mine asks 0", "mine answers 3", "mine-a1 asks 0")),
        ("hub", erase_on_the_server),
        ("laptop", lambda: erase("laptop", "First", "First pre-v13 prompt about vector embeddings")),
        ("laptop", the_erased_one_goes_on),
        ("laptop", prices_change),
        ("laptop", lambda: siftd("laptop", "tag", "-a", "delete", "--tag-name", "kept")),
    ):
        does()
        begins_again(place)
        exchange()
        for each in ("laptop", "bench"):
            pulls(each)
        begins_again("hub")


@pytest.mark.slow
def test_gate2_mcp_stdio_e2e(tmp_path: Path) -> None:
    """Real ``siftd mcp --read-only`` JSON-RPC stdio roundtrip."""
    leg_db = tmp_path / "mcp_v16.db"
    build_rich_v16_db(leg_db)
    idx_path = tmp_path / "index.db"
    rebuild_index(index_path=idx_path, legacy_db=leg_db, build_atlas=False)

    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; from siftd.cli import main; sys.exit(main(sys.argv[1:]))",
            "mcp",
            "--read-only",
            "--index",
            str(idx_path),
            "--vault",
            str(tmp_path / "vault"),
            "--annotations",
            str(tmp_path / "annotations"),
            "--vectors",
            str(tmp_path / "vectors"),
            "--legacy-db",
            str(leg_db),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:

        def _send(msg: dict[str, Any]) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()

        def _recv(expected_id: int) -> dict[str, Any]:
            assert proc.stdout is not None
            while True:
                line = proc.stdout.readline()
                assert line, f"MCP server exited early: {proc.stderr.read() if proc.stderr else ''}"
                msg = json.loads(line)
                if msg.get("id") == expected_id:
                    return msg

        _send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "verifier", "version": "1.0"},
                },
            }
        )
        init_res = _recv(1)
        assert "result" in init_res

        _send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools_res = _recv(2)
        tool_names = {t["name"] for t in tools_res["result"]["tools"]}
        assert tool_names == {"doctor", "search", "query", "show", "export", "stats"}

        _send({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "query", "arguments": {"n": 10}}})
        q_res = _recv(3)
        assert not q_res["result"].get("isError", False)
        payload = json.loads(q_res["result"]["content"][0]["text"])
        assert len(payload["conversations"]) == 7
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
