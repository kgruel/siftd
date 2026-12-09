"""Real-browser sign-in check for both web UIs, against a fake OIDC issuer.

Run via ``./dev browser-smoke --signin`` (exit 0 = every check passed, 1 = a
check failed, 2 = harness fault). Like ``smoke.py`` it is a standalone program,
not a pytest lane, and no CI job runs it: the Sieve half needs a built UI
(``./dev ui``, so an Exact checkout) and both halves need Chromium.

Both UIs sign in through one flow, ``/static/oidc.js`` (OIDC auth-code + PKCE in
the page, tokens in sessionStorage). This drives that flow end to end with real
input against an issuer on loopback that speaks just enough OIDC (discovery,
JWKS, an authorize endpoint that approves at once, a token endpoint that checks
PKCE and rotates refresh tokens), and a from-source ``siftd serve`` in issuer
mode whose JWKS validation is the real one:

- the htmx UI: the 401 overlay, SSO round trip, sign-out (it must keep working
  on the shared flow);
- the Sieve with no ``[serve.auth]``: exactly as before (no sign-in, no token,
  no ``/auth/config`` request);
- the Sieve signed out: a sign-in panel, no redirect until it is pressed; the
  round trip back to the deep link it left, with ``code``/``state`` gone; the
  bearer on same-origin ``/api/v1/`` requests and on nothing else; a 401 mended
  by one silent refresh, and one refused refresh ending at the sign-in panel
  with no retry loop; a 403 on tagging said plainly; sign-out.

The fixture's conversations are owned by the signed-in subject (``ada``) except
one pushed by ``svc-push``, which ``ada`` must not see.

``--shots DIR`` saves a desktop-width screenshot of each Sieve state there.
"""

import argparse
import asyncio
import base64
import hashlib
import json
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

import smoke

ROOT = Path(__file__).resolve().parents[2]
SIFTD_PORT = 8391
ISSUER_PORT = 8392
CDP_PORT = 9391
CLIENT_ID = "sieve"
SUBJECT = "ada"
READ_SCOPE = "openid offline_access siftd:read"


# ---------------------------------------------------------------------------
# The issuer: just enough OIDC, on loopback.
# ---------------------------------------------------------------------------


class Issuer:
    """An OIDC provider that approves every sign-in at once.

    ``log`` records each request as ``(method, path, grant_type, authorization)``
    so a check can count refreshes and see that no bearer reached the issuer.
    """

    def __init__(self, port: int, siftd_origin: str):
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa

        self.jwt = jwt
        self.base = f"http://127.0.0.1:{port}"
        self.origin = siftd_origin
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        self.jwks = {"keys": [{**jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]}
        self.codes: dict[str, dict] = {}
        self.refresh_tokens: set[str] = set()
        self.log: list[tuple[str, str, str, str]] = []
        self.refuse_refresh = False
        self.token_delay = 0.0
        issuer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, body=None, headers=None):
                self.send_response(status)
                self.send_header("Access-Control-Allow-Origin", issuer.origin)
                self.send_header("Vary", "Origin")
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                data = b"" if body is None else json.dumps(body).encode()
                if body is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_OPTIONS(self):
                issuer.log.append(("OPTIONS", self.path, "", self.headers.get("Authorization", "")))
                self._send(
                    204,
                    headers={
                        "Access-Control-Allow-Methods": "GET, POST",
                        "Access-Control-Allow-Headers": "Content-Type",
                    },
                )

            def do_GET(self):
                url = urlparse(self.path)
                issuer.log.append(("GET", url.path, "", self.headers.get("Authorization", "")))
                if url.path == "/.well-known/openid-configuration":
                    return self._send(
                        200,
                        {
                            "issuer": issuer.base,
                            "authorization_endpoint": f"{issuer.base}/authorize",
                            "token_endpoint": f"{issuer.base}/token",
                            "jwks_uri": f"{issuer.base}/jwks",
                        },
                    )
                if url.path == "/jwks":
                    return self._send(200, issuer.jwks)
                if url.path == "/authorize":
                    q = {k: v[0] for k, v in parse_qs(url.query).items()}
                    ok = (
                        q.get("client_id") == CLIENT_ID
                        and q.get("response_type") == "code"
                        and q.get("redirect_uri") == issuer.origin + "/"
                        and q.get("code_challenge_method") == "S256"
                        and q.get("code_challenge")
                    )
                    if not ok:
                        return self._send(400, {"error": "invalid_request", "got": q})
                    code = secrets.token_urlsafe(16)
                    issuer.codes[code] = q
                    back = q["redirect_uri"] + "?" + urlencode({"code": code, "state": q.get("state", "")})
                    return self._send(302, headers={"Location": back})
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                form = {
                    k: v[0]
                    for k, v in parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()).items()
                }
                grant = form.get("grant_type", "")
                issuer.log.append(("POST", urlparse(self.path).path, grant, self.headers.get("Authorization", "")))
                if issuer.token_delay:
                    time.sleep(issuer.token_delay)
                if grant == "authorization_code":
                    asked = issuer.codes.pop(form.get("code", ""), None)
                    verifier = form.get("code_verifier", "")
                    challenge = (
                        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
                    )
                    if (
                        not asked
                        or asked["code_challenge"] != challenge
                        or form.get("client_id") != CLIENT_ID
                        or form.get("redirect_uri") != asked["redirect_uri"]
                    ):
                        return self._send(400, {"error": "invalid_grant"})
                    return self._send(200, issuer.tokens(asked.get("scope", READ_SCOPE)))
                if grant == "refresh_token":
                    old = form.get("refresh_token", "")
                    if issuer.refuse_refresh or old not in issuer.refresh_tokens:
                        return self._send(400, {"error": "invalid_grant"})
                    issuer.refresh_tokens.discard(old)
                    return self._send(200, issuer.tokens(READ_SCOPE))
                return self._send(400, {"error": "unsupported_grant_type"})

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def access_token(self, scope: str = READ_SCOPE, ttl: int = 600) -> str:
        now = int(time.time())
        claims = {"iss": self.base + "/", "aud": "siftd", "sub": SUBJECT, "scope": scope, "iat": now, "exp": now + ttl}
        return self.jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "k1"})

    def refresh_token(self) -> str:
        token = secrets.token_urlsafe(24)
        self.refresh_tokens.add(token)
        return token

    def tokens(self, scope: str) -> dict:
        return {
            "access_token": self.access_token(scope),
            "token_type": "Bearer",
            "expires_in": 600,
            "refresh_token": self.refresh_token(),
            "scope": scope,
        }

    def count(self, grant: str) -> int:
        return sum(1 for _, _, g, _ in self.log if g == grant)

    def close(self) -> None:
        self.server.shutdown()


# ---------------------------------------------------------------------------
# Fixture and servers.
# ---------------------------------------------------------------------------


def build_owned_fixture(db: Path) -> tuple[str, int]:
    """The smoke's conversations, the oldest owned by ``svc-push`` and the rest by ``ada``.

    Returns the newest in the ``csp-smoke`` workspace, which ``ada`` owns, and how many she owns.
    """
    smoke.build_fixture(db)
    conn = sqlite3.connect(db)
    ids = [row[0] for row in conn.execute("SELECT id FROM conversations ORDER BY started_at")]
    newest = conn.execute(
        "SELECT c.id FROM conversations c JOIN workspaces w ON w.id = c.workspace_id"
        " WHERE w.path LIKE '%csp-smoke' ORDER BY c.started_at DESC LIMIT 1"
    ).fetchone()[0]
    owners = [(ids[0], "svc-push"), *((cid, SUBJECT) for cid in ids[1:])]
    conn.executemany(
        "INSERT INTO conversation_owners (conversation_id, user_id, push_id, assigned_at) VALUES (?, ?, NULL, ?)",
        [(cid, who, "2024-03-01T00:00:00Z") for cid, who in owners],
    )
    conn.commit()
    conn.close()
    return newest, len(ids) - 1


def write_auth_config(workdir: Path, issuer: Issuer) -> None:
    config = workdir / "home" / ".config" / "siftd"
    config.mkdir(parents=True, exist_ok=True)
    (config / "config.toml").write_text(
        "[serve.auth]\n"
        f'issuer = "{issuer.base}"\n'
        'audience = "siftd"\n'
        f'browser_client_id = "{CLIENT_ID}"\n'
        'browser_scopes = ["openid", "offline_access", "siftd:read"]\n'
        'required_scopes = ["siftd:read"]\n'
        'write_scopes = ["siftd:write"]\n'
    )


class Siftd:
    """A from-source ``siftd serve`` on loopback; restartable with other flags."""

    def __init__(self, workdir: Path, db: Path):
        self.workdir, self.db, self.proc, self.log = workdir, db, None, None

    async def start(self, *flags: str) -> None:
        await self.stop()
        env = smoke.fixture_environment(self.workdir)
        self.log = (self.workdir / "server.log").open("ab")
        siftd = Path(sys.executable).parent / "siftd"
        self.proc = subprocess.Popen(
            [str(siftd), "--db", str(self.db), "serve", "--host", "127.0.0.1", "--port", str(SIFTD_PORT), *flags],
            stdout=self.log,
            stderr=subprocess.STDOUT,
            env=env,
        )
        await smoke.wait_for_fixture(SIFTD_PORT)

    async def stop(self) -> None:
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)
            self.proc = None
        if self.log:
            self.log.close()
            self.log = None


# ---------------------------------------------------------------------------
# The page.
# ---------------------------------------------------------------------------


class Page:
    """One tab (fresh sessionStorage), its network log, real clicks and keys."""

    def __init__(self, cdp: smoke.CDP, base: str):
        self.cdp, self.base = cdp, base

    @classmethod
    async def open(cls, client: httpx.AsyncClient, stack, base: str) -> "Page":
        target = (await client.put(f"http://127.0.0.1:{CDP_PORT}/json/new?about:blank")).json()
        import websockets

        ws = await stack.enter_async_context(
            websockets.connect(target["webSocketDebuggerUrl"], max_size=50 * 1024 * 1024)
        )
        cdp = smoke.CDP(ws)
        for domain in ("Page", "Runtime", "Network"):
            await cdp.cmd(f"{domain}.enable")
        await cdp.cmd(
            "Emulation.setDeviceMetricsOverride",
            {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
        )
        return cls(cdp, base)

    def mark(self) -> int:
        return len(self.cdp.events)

    def requests(self, since: int = 0) -> list[dict]:
        """``{url, method, authorization}`` of every request the page sent since ``since``."""
        out = []
        for event in self.cdp.events[since:]:
            if event.get("method") == "Network.requestWillBeSent":
                request = event["params"]["request"]
                headers = {k.lower(): v for k, v in request.get("headers", {}).items()}
                out.append(
                    {
                        "url": request["url"],
                        "method": request["method"],
                        "authorization": headers.get("authorization", ""),
                    }
                )
        return out

    async def go(self, path: str, ready: str, condition: str) -> None:
        await smoke.navigate(self.cdp, self.base + path, ready, condition)

    async def wait(self, expr: str, condition: str, timeout: float = 20.0):
        return await self.cdp.wait_until(expr, condition, timeout)

    async def eval(self, expr: str):
        return await self.cdp.eval(expr)

    async def click(self, selector: str) -> None:
        box = await self.wait(
            f"(function () {{ var e = document.querySelector({json.dumps(selector)}); if (!e) return null;"
            " var r = e.getBoundingClientRect(); return r.width > 0 ? {x: r.x + r.width / 2, y: r.y + r.height / 2} : null; })()",
            f"{selector} on the page",
        )
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            await self.cdp.cmd(
                "Input.dispatchMouseEvent",
                {"type": kind, "x": box["x"], "y": box["y"], "button": "left", "clickCount": 1},
            )

    async def type(self, text: str) -> None:
        await self.cdp.cmd("Input.insertText", {"text": text})

    async def enter(self) -> None:
        for kind in ("keyDown", "keyUp"):
            await self.cdp.cmd(
                "Input.dispatchKeyEvent",
                {
                    "type": kind,
                    "key": "Enter",
                    "code": "Enter",
                    "windowsVirtualKeyCode": 13,
                    **({"text": "\r"} if kind == "keyDown" else {}),
                },
            )

    async def shot(self, shots: Path | None, name: str) -> None:
        if shots is None:
            return
        await self.cdp.drain(0.4)  # let a 120 ms flourish finish; the picture is for a person
        data = (await self.cdp.cmd("Page.captureScreenshot", {"format": "png"}))["data"]
        (shots / f"{name}.png").write_bytes(base64.b64decode(data))


def testid(name: str) -> str:
    return f'[data-testid="{name}"]'


def present(name: str) -> str:
    return f"!!document.querySelector('{testid(name)}')"


TOKEN = "sessionStorage.getItem('siftd_token')"
ROWS = "document.querySelectorAll('[role=listitem]').length"


# ---------------------------------------------------------------------------
# Scenarios.
# ---------------------------------------------------------------------------


async def old_ui(page: Page, check) -> None:
    print("== htmx UI on the shared flow ==")
    await page.go("/", "!!document.getElementById('siftd-login')", "the 401 overlay")
    sso = await page.eval("[...document.querySelectorAll('#siftd-login .login-btn')].map(b => b.textContent)")
    check("signed out: the overlay offers SSO", "Sign in with SSO" in (sso or []), json.dumps(sso))
    await page.click("#siftd-login .login-btn")
    await page.wait(
        f"{TOKEN} && !!document.querySelector('.nav-auth-btn')", "signed in after the round trip and reload"
    )
    href = await page.eval("location.href")
    check("back at / with code and state gone", href == page.base + "/", href)
    hx = await page.eval("document.body.getAttribute('hx-headers') || ''")
    check("htmx requests carry the bearer", hx.startswith('{"Authorization":"Bearer '), hx[:40])
    await page.click(".nav-auth-btn")
    await page.wait(f"!{TOKEN} && !!document.getElementById('siftd-login')", "signed out to the overlay")
    check("sign-out forgets the token", True)


async def sieve_unauthenticated(page: Page, check) -> None:
    print("== Sieve, no [serve.auth] ==")
    since = page.mark()
    await page.go("/", f"{ROWS} > 0", "rows drawn")
    await page.cdp.drain(1.0)
    sent = page.requests(since)
    check("the list loads", True)
    check("no sign-in panel, no account", not await page.eval(f"{present('signin')} || {present('account')}"))
    check(
        "no request carries a bearer",
        all(r["authorization"] == "" for r in sent),
        json.dumps([r["url"] for r in sent if r["authorization"]]),
    )
    check(
        "no /auth/config request, no redirect",
        not any("/auth/config" in r["url"] for r in sent) and await page.eval("location.href") == page.base + "/",
    )


async def sieve_signin(page: Page, check, issuer: Issuer, own: str, owned: int, shots: Path | None) -> None:
    print("== Sieve, signed out, then in ==")
    deep = f"/c/{own}?m=in:csp-smoke"
    since = page.mark()
    await page.go(deep, present("signin-key"), "the sign-in panel")
    await page.shot(shots, "1-signed-out")
    first = [r for r in page.requests(since) if "/api/v1/" in r["url"]]
    check(
        "signed out: a sign-in panel, and no redirect until it is pressed",
        await page.eval("location.href") == page.base + deep
        and not any(issuer.base in r["url"] for r in page.requests(since)),
    )
    check(
        "signed out: the API was asked without a bearer",
        bool(first) and all(r["authorization"] == "" for r in first),
        json.dumps(first)[:200],
    )
    heading = await page.eval(f"document.querySelector('{testid('signin')} [role=heading]').textContent")
    check("the panel says what to do", heading == "Sign in to siftd.", heading)

    issuer.token_delay = 1.5
    since = page.mark()
    await page.click(testid("signin-key"))
    signing = await page.wait(
        f"(document.querySelector('{testid('pouring')}') || {{}}).textContent === 'signing in'",
        "the exchange shows as signing in",
        timeout=10,
    )
    await page.shot(shots, "2-signing-in")
    issuer.token_delay = 0.0
    check("the code exchange shows as signing in", bool(signing))
    await page.wait(
        f"{TOKEN} && {present('account')} && {present('reader')} && {present('total')}",
        "signed in, back in the conversation",
    )
    await page.shot(shots, "3-signed-in")
    if shots is not None:
        await page.cdp.cmd(
            "Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True}
        )
        await page.shot(shots, "3b-signed-in-narrow")
        await page.cdp.cmd(
            "Emulation.setDeviceMetricsOverride",
            {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
        )
        await page.wait(present("reader"), "the wide reader again")
    href = await page.eval("location.href")
    check("back at the deep link it left, code and state gone", href == page.base + deep, href)
    who = await page.eval(f"document.querySelector('{testid('signed-in-as')}').textContent")
    check("says who is signed in", who == SUBJECT, who)
    token = await page.eval(TOKEN)
    sent = page.requests(since)
    api = [r for r in sent if r["url"].startswith(page.base + "/api/v1/")]
    rest = [r for r in sent if not r["url"].startswith(page.base + "/api/v1/")]
    check(
        "every /api/v1/ request carries the bearer",
        bool(api) and all(r["authorization"] == f"Bearer {token}" for r in api),
        json.dumps([(r["url"][:60], r["authorization"][:16]) for r in api if r["authorization"] != f"Bearer {token}"]),
    )
    check(
        "nothing else carries it (assets, /auth/config, the issuer)",
        all(r["authorization"] == "" for r in rest) and all(a == "" for _, _, _, a in issuer.log),
        json.dumps([r["url"] for r in rest if r["authorization"]]),
    )
    check("the bearer never rides in a URL", not any(token in r["url"] for r in sent))
    total = await page.eval(f"document.querySelector('{testid('total')}').textContent")
    check(f"ada sees only what she owns ({owned}, not svc-push's)", total == f"of {owned}", total)

    print("== Sieve, a 403 on tagging ==")
    await page.click(testid("label-field"))
    await page.type("keep")
    await page.enter()
    said = await page.wait(
        f"(document.querySelector('{testid('label-error')}') || {{}}).textContent", "the tag's refusal said"
    )
    await page.shot(shots, "4-tag-403")
    check("a 403 says this sign-in may not tag", said == "This sign-in does not permit tagging.", said)
    kept = await page.eval(f"[{present('label-keep')}, document.querySelector('{testid('label-field')}').value]")
    check("the tag UI stays consistent: no label, the draft kept", kept == [False, "keep"], json.dumps(kept))

    print("== Sieve, sign-out ==")
    await page.click(testid("signout"))
    await page.wait(f"!{TOKEN} && {present('signin-key')}", "signed out to the panel")
    check("sign-out forgets the token and asks again", True)


async def sieve_refresh(page: Page, check, issuer: Issuer) -> None:
    print("== Sieve, 401 then one silent refresh ==")
    await page.go("/", present("signin-key"), "the sign-in panel")
    expired = issuer.access_token(ttl=-60)
    refresh = issuer.refresh_token()
    await page.eval(
        f"sessionStorage.setItem('siftd_token', {json.dumps(expired)}); sessionStorage.setItem('siftd_refresh', {json.dumps(refresh)})"
    )
    before = issuer.count("refresh_token")
    since = page.mark()
    await page.go("/", f"{ROWS} > 0", "rows after the refresh")
    lists = [r for r in page.requests(since) if "/api/v1/conversations?" in r["url"] and "fields=id" not in r["url"]]
    renewed = await page.eval(TOKEN)
    check(
        "one refresh mended the 401",
        issuer.count("refresh_token") - before == 1,
        str(issuer.count("refresh_token") - before),
    )
    check(
        "asked again once, with the new token",
        [r["authorization"] for r in lists] == [f"Bearer {expired}", f"Bearer {renewed}"],
        json.dumps([r["authorization"][:20] for r in lists]),
    )

    print("== Sieve, 401 and a refused refresh ==")
    await page.eval(
        f"sessionStorage.setItem('siftd_token', {json.dumps(expired)}); sessionStorage.setItem('siftd_refresh', {json.dumps(issuer.refresh_token())})"
    )
    issuer.refuse_refresh = True
    before = issuer.count("refresh_token")
    since = page.mark()
    await page.go("/", present("signin-key"), "the sign-in panel after a refused refresh")
    await page.cdp.drain(2.0)
    lists = [r for r in page.requests(since) if "/api/v1/conversations?" in r["url"]]
    issuer.refuse_refresh = False
    check(
        "one refresh tried, then the sign-in panel",
        issuer.count("refresh_token") - before == 1,
        str(issuer.count("refresh_token") - before),
    )
    check("no retry loop", len(lists) == 1, str(len(lists)))


async def run(workdir: Path, chromium: str, ui: Path, shots: Path | None) -> int:
    import contextlib

    results: list = []
    check = smoke.result_checker(results)
    base = f"http://127.0.0.1:{SIFTD_PORT}"
    db = workdir / "fixture.db"
    own, owned = build_owned_fixture(db)
    issuer = Issuer(ISSUER_PORT, base)
    write_auth_config(workdir, issuer)
    siftd = Siftd(workdir, db)
    chrome = subprocess.Popen(
        [
            chromium,
            "--headless=new",
            f"--remote-debugging-port={CDP_PORT}",
            "--no-first-run",
            "--disable-extensions",
            "--use-mock-keychain",
            f"--user-data-dir={workdir / 'profile'}",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        async with httpx.AsyncClient() as client, contextlib.AsyncExitStack() as stack:
            for _ in range(40):
                try:
                    await client.get(f"http://127.0.0.1:{CDP_PORT}/json/version")
                    break
                except httpx.TransportError:
                    await asyncio.sleep(0.25)
            await siftd.start()
            await old_ui(await Page.open(client, stack, base), check)
            await siftd.start("--no-auth", "--ui", str(ui))
            await sieve_unauthenticated(await Page.open(client, stack, base), check)
            await siftd.start("--ui", str(ui))
            await sieve_signin(await Page.open(client, stack, base), check, issuer, own, owned, shots)
            await sieve_refresh(await Page.open(client, stack, base), check, issuer)
    except smoke.ReadinessTimeout as error:
        check("every state was reached", False, str(error))
    except RuntimeError as error:
        print(f"FATAL: {error}")
        return 2
    finally:
        chrome.terminate()
        chrome.wait(timeout=10)
        await siftd.stop()
        issuer.close()
    failed = [row for row in results if not row[1]]
    print(f"\n{'SIGNIN FAIL' if failed else 'SIGNIN PASS'}: {len(results) - len(failed)}/{len(results)}")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sign in through both web UIs against a fake issuer.")
    parser.add_argument("--ui", type=Path, default=ROOT / "ui" / "dist", help="a built Sieve (default: ui/dist)")
    parser.add_argument("--shots", type=Path, help="save a screenshot of each Sieve state here")
    args = parser.parse_args(argv)
    if not (args.ui / "shell.html").is_file():
        print(f"FATAL: {args.ui} is not a built Sieve; build it with ./dev ui")
        return 2
    chromium = smoke._find_chromium()
    if not chromium:
        print("FATAL: no chromium found — install it or set CHROMIUM_BIN")
        return 2
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="siftd-signin-") as tmp:
        return asyncio.run(run(Path(tmp), chromium, args.ui.resolve(), args.shots))


if __name__ == "__main__":
    sys.exit(main())
