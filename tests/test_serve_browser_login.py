"""Browser auth-code+PKCE login surface.

The browser is a client like the CLI: GET /auth/config advertises the PUBLIC
OIDC params it needs to acquire a token, and both web UIs load the one
client-side flow, /static/oidc.js: the htmx shell before its own sign-in UI
(/static/auth.js), the Sieve from its app.json head. The server stays a pure
validator — these tests assert the advertisement contract and that each UI
wires the shared script, not the flow itself (that runs in a browser:
``./dev browser-smoke --signin``).
"""

import json
from pathlib import Path

import pytest

pytest.importorskip("litestar")

pytestmark = pytest.mark.serve

from litestar.testing import TestClient

from siftd.serve import app as serve_app
from siftd.storage.sqlite import create_database


def _client(tmp_path, auth_config):
    db = tmp_path / "team.db"
    create_database(db)
    app = serve_app.create_app(db_path=db, auth_config=auth_config)
    return TestClient(app, raise_server_exceptions=False)


def test_auth_config_is_public(tmp_path):
    """/auth/config must be reachable without a bearer (it bootstraps login)."""
    with _client(tmp_path, {"issuer": "https://idp.example.com", "browser_client_id": "pub"}) as c:
        assert c.get("/auth/config").status_code == 200


def test_auth_config_disabled_when_no_auth(tmp_path):
    with _client(tmp_path, None) as c:
        assert c.get("/auth/config").json() == {"enabled": False}


def test_auth_config_disabled_in_static_token_mode(tmp_path):
    """static_token deployments have no browser SSO — UI falls back to paste."""
    with _client(tmp_path, {"static_token": "secret"}) as c:
        assert c.get("/auth/config").json() == {"enabled": False}


def test_auth_config_disabled_without_browser_client_id(tmp_path):
    """Issuer mode alone is not enough; the operator must opt in a public client."""
    with _client(tmp_path, {"issuer": "https://idp.example.com", "audience": "siftd"}) as c:
        assert c.get("/auth/config").json() == {"enabled": False}


def test_auth_config_enabled_advertises_public_params(tmp_path):
    cfg = {"issuer": "https://idp.example.com/app/o/siftd/", "browser_client_id": "public-client"}
    with _client(tmp_path, cfg) as c:
        body = c.get("/auth/config").json()
    assert body["enabled"] is True
    # issuer is normalized (trailing slash stripped) so the browser builds a
    # consistent .well-known URL.
    assert body["issuer"] == "https://idp.example.com/app/o/siftd"
    assert body["client_id"] == "public-client"
    # default scopes include offline_access so the browser gets a refresh token
    assert body["scope"] == "openid profile email offline_access"


def test_auth_config_honors_custom_browser_scopes(tmp_path):
    cfg = {
        "issuer": "https://idp.example.com",
        "browser_client_id": "pub",
        "browser_scopes": ["openid", "email"],
    }
    with _client(tmp_path, cfg) as c:
        assert c.get("/auth/config").json()["scope"] == "openid email"


def test_auth_config_never_leaks_secrets(tmp_path):
    """Only public params are advertised — no client_secret, no static_token."""
    cfg = {
        "issuer": "https://idp.example.com",
        "browser_client_id": "pub",
        "client_secret": "SHOULD-NOT-APPEAR",
        "static_token": "ALSO-SECRET",
    }
    with _client(tmp_path, cfg) as c:
        raw = c.get("/auth/config").text
    assert "SHOULD-NOT-APPEAR" not in raw
    assert "ALSO-SECRET" not in raw


def test_shell_loads_external_auth_script(tmp_path):
    """The shell loads the shared flow, then its own sign-in UI, and inlines no token logic."""
    with _client(tmp_path, {"issuer": "https://idp.example.com", "browser_client_id": "pub"}) as c:
        shell = c.get("/").text
    # cache-busted with a ?v=<mtime> query (the static router ignores it)
    assert '<script src="/static/oidc.js?v=' in shell
    assert '<script src="/static/auth.js?v=' in shell
    # auth.js builds on window.siftdAuth, which oidc.js publishes as it loads
    assert shell.index("/static/oidc.js") < shell.index("/static/auth.js")
    # the old inline token bootstrap is gone (moved to the external file)
    assert "sessionStorage.getItem('siftd_token')" not in shell


def test_oidc_js_is_served_and_csp_clean(tmp_path):
    """oidc.js serves publicly and uses PKCE without any eval/new Function."""
    with _client(tmp_path, {"issuer": "https://idp.example.com", "browser_client_id": "pub"}) as c:
        resp = c.get("/static/oidc.js")
    assert resp.status_code == 200
    js = resp.text
    assert "code_challenge_method" in js and "S256" in js
    # CSP without 'unsafe-eval' forbids these — guard against reintroduction.
    assert "eval(" not in js
    assert "new Function" not in js


STATIC = Path(__file__).resolve().parents[1] / "src" / "siftd" / "serve" / "static"
UI = Path(__file__).resolve().parents[1] / "ui"


def test_one_flow_for_both_uis():
    """There is one PKCE flow and one token store; neither UI grows its own.

    auth.js is the htmx UI's sign-in on top of oidc.js; the Sieve reaches the
    same flow through its page head (its data module cannot touch
    sessionStorage) and its lib/auth.ts reads only ``siftdAuth``.
    """
    auth_js = (STATIC / "auth.js").read_text()
    for flow in ("code_challenge", "grant_type", "siftd_token", "siftd_pkce", "/.well-known/"):
        assert flow not in auth_js, flow
    assert "window.siftdAuth" in auth_js
    head = json.loads((UI / "app.json").read_text())["host"]["web"]["head"]
    assert {"script": {"src": "/static/oidc.js"}} in head
    for path in (UI / "lib").rglob("*.ts"):
        sieve = path.read_text()
        grown = [
            flow
            for flow in ("code_challenge", "grant_type", "siftd_token", "siftd_refresh", "/.well-known/")
            if flow in sieve
        ]
        assert not grown, f"{path.relative_to(UI)} runs its own sign-in: {grown}"


def test_a_built_ui_signs_in_without_a_bearer(tmp_path):
    """With --ui and auth on, what a signed-out page needs to sign in is public, the data is not."""
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "shell.html").write_text('<!doctype html><script src="/static/oidc.js"></script>')
    (dist / "routes.json").write_text(json.dumps({"routes": [{"name": "home", "pattern": "/"}]}))
    db = tmp_path / "team.db"
    create_database(db)
    app = serve_app.create_app(
        db_path=db,
        auth_config={"issuer": "https://idp.example.com", "browser_client_id": "pub"},
        ui_dir=dist,
    )
    with TestClient(app, raise_server_exceptions=False) as c:
        assert c.get("/").status_code == 200
        assert c.get("/static/oidc.js").status_code == 200
        assert c.get("/auth/config").json()["enabled"] is True
        assert c.get("/api/v1/conversations").status_code == 401
