/* siftd browser sign-in, shared by both web UIs.
 *
 * The browser is a client like the CLI: it ACQUIRES a bearer token and SENDS it;
 * the server only ever VALIDATES. When the server advertises browser SSO at
 * GET /auth/config (issuer mode + serve.auth.browser_client_id set), this runs
 * the OIDC auth-code + PKCE flow entirely client-side: it discovers the IdP's
 * authorize/token endpoints from issuer/.well-known/openid-configuration, sends
 * the person there, exchanges the code on the way back, and keeps the tokens in
 * sessionStorage. The server never sees the exchange.
 *
 * It draws nothing. Each UI builds its own sign-in on `window.siftdAuth`: the
 * htmx UI in /static/auth.js, and the Sieve (ui/, loaded from its app.json
 * head), whose data module cannot reach sessionStorage or location itself.
 *
 * A callback (`?code=…&state=…`) is taken as this script loads: the state is
 * checked and the address cleaned at once, before either UI reads it, and the
 * exchange runs on; `callback()` is its promise, null on any other load.
 *
 * No eval / no inline handlers, so this stays valid under a script-src 'self'
 * 'unsafe-inline' CSP without 'unsafe-eval'.
 */
(function () {
  'use strict';

  var TOKEN_KEY = 'siftd_token';
  var REFRESH_KEY = 'siftd_refresh';
  var PKCE_KEY = 'siftd_pkce';            // {verifier, state, client_id[, return_to]} across the redirect
  var DISCO_KEY = 'siftd_oidc_disco';     // cached {authorization_endpoint, token_endpoint}

  // --- token storage ---------------------------------------------------------
  function getToken() { return sessionStorage.getItem(TOKEN_KEY); }
  function setToken(t) { sessionStorage.setItem(TOKEN_KEY, t); }
  function clearTokens() {
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(REFRESH_KEY);
  }
  function storeTokenResponse(tok) {
    if (tok && tok.access_token) setToken(tok.access_token);
    if (tok && tok.refresh_token) sessionStorage.setItem(REFRESH_KEY, tok.refresh_token);
  }

  // --- PKCE / base64url helpers ----------------------------------------------
  function b64url(buf) {
    var s = btoa(String.fromCharCode.apply(null, new Uint8Array(buf)));
    return s.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }
  function randomString(nBytes) {
    var a = new Uint8Array(nBytes);
    crypto.getRandomValues(a);
    return b64url(a.buffer);
  }
  async function challengeFor(verifier) {
    var digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier));
    return b64url(digest);
  }

  // --- server-advertised OIDC config + IdP discovery -------------------------
  var _authCfg = null;
  async function authConfig() {
    if (_authCfg) return _authCfg;
    try {
      var r = await fetch('/auth/config', { headers: { Accept: 'application/json' } });
      _authCfg = await r.json();
    } catch (e) {
      _authCfg = { enabled: false };
    }
    return _authCfg;
  }
  async function discover(issuer) {
    var cached = sessionStorage.getItem(DISCO_KEY);
    if (cached) {
      try { return JSON.parse(cached); } catch (e) { /* refetch */ }
    }
    var r = await fetch(issuer.replace(/\/$/, '') + '/.well-known/openid-configuration');
    var d = await r.json();
    var endpoints = {
      authorization_endpoint: d.authorization_endpoint,
      token_endpoint: d.token_endpoint,
    };
    sessionStorage.setItem(DISCO_KEY, JSON.stringify(endpoints));
    return endpoints;
  }
  // Exact origin + path Authentik must have registered as a Redirect URI (this
  // also grants CORS for the token POST below).
  function redirectUri() { return window.location.origin + '/'; }

  async function tokenEndpoint() {
    var cfg = await authConfig();
    if (!cfg.enabled) throw new Error('browser SSO disabled');
    return (await discover(cfg.issuer)).token_endpoint;
  }
  async function postToken(params) {
    var r = await fetch(await tokenEndpoint(), {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: params.toString(),
    });
    if (!r.ok) throw new Error('token endpoint returned ' + r.status);
    return await r.json();
  }

  // A path on this origin, or null: what a callback may return to.
  function ownPath(p) {
    return typeof p === 'string' && p.charAt(0) === '/' && p.charAt(1) !== '/' && p.charAt(1) !== '\\' ? p : null;
  }

  // --- flow: kick off login --------------------------------------------------
  // Rejects when it cannot start (IdP unreachable, discovery CORS-blocked, an
  // insecure context with no crypto.subtle). Each UI must SURFACE that — a
  // silent throw leaves its button dead and the misconfig invisible.
  // `here`: come back to this page's address after the callback, not to '/'.
  async function signIn(here) {
    var cfg = await authConfig();
    if (!cfg.enabled) return;
    var disco = await discover(cfg.issuer);
    if (!disco.authorization_endpoint || !disco.token_endpoint) {
      throw new Error('IdP discovery is missing authorize/token endpoints');
    }
    var verifier = randomString(48);
    var state = randomString(16);
    var pkce = { verifier: verifier, state: state, client_id: cfg.client_id };
    if (here) pkce.return_to = window.location.pathname + window.location.search + window.location.hash;
    sessionStorage.setItem(PKCE_KEY, JSON.stringify(pkce));
    var p = new URLSearchParams({
      response_type: 'code',
      client_id: cfg.client_id,
      redirect_uri: redirectUri(),
      scope: cfg.scope,
      state: state,
      code_challenge: await challengeFor(verifier),
      code_challenge_method: 'S256',
    });
    window.location.assign(disco.authorization_endpoint + '?' + p.toString());
  }

  // --- flow: the redirect back from the IdP, taken as the script loads ------
  function takeCallback() {
    var params = new URLSearchParams(window.location.search);
    var code = params.get('code');
    if (!code) return null;
    var pkce = {};
    try { pkce = JSON.parse(sessionStorage.getItem(PKCE_KEY) || '{}'); } catch (e) { /* */ }
    var cleanUrl = window.location.origin + window.location.pathname;
    // CSRF guard: state must round-trip.
    if (!pkce.state || params.get('state') !== pkce.state) {
      window.history.replaceState({}, '', cleanUrl);
      return Promise.resolve(false);
    }
    sessionStorage.removeItem(PKCE_KEY);
    window.history.replaceState({}, '', ownPath(pkce.return_to) || cleanUrl);
    return postToken(new URLSearchParams({
      grant_type: 'authorization_code',
      code: code,
      redirect_uri: redirectUri(),
      client_id: pkce.client_id,
      code_verifier: pkce.verifier,
    })).then(storeTokenResponse, function () {
      /* leave unauthenticated: each UI offers sign-in again */
    }).then(function () { return !!getToken(); });
  }
  var pending = takeCallback();

  // --- flow: silent refresh, one at a time -----------------------------------
  // Concurrent 401s share one refresh: a rotated refresh token is spent once.
  async function tryRefresh() {
    var refresh = sessionStorage.getItem(REFRESH_KEY);
    if (!refresh) return false;
    var cfg = await authConfig();
    if (!cfg.enabled) return false;
    try {
      storeTokenResponse(await postToken(new URLSearchParams({
        grant_type: 'refresh_token',
        refresh_token: refresh,
        client_id: cfg.client_id,
      })));
      return !!getToken();
    } catch (e) {
      return false;
    }
  }
  var refreshing = null;
  function refresh() {
    if (!refreshing) {
      refreshing = tryRefresh().finally(function () { refreshing = null; });
    }
    return refreshing;
  }

  // --- who holds the token ---------------------------------------------------
  // A name from the access token's claims when it is a JWT, for display only:
  // it is never trusted, since the server validates the token on every request.
  // '' when there is no token or it says no name.
  function who() {
    var t = getToken();
    var part = t ? t.split('.')[1] : '';
    if (!part) return '';
    try {
      var b64 = part.replace(/-/g, '+').replace(/_/g, '/');
      var bytes = Uint8Array.from(atob(b64 + '==='.slice((b64.length + 3) % 4)), function (c) { return c.charCodeAt(0); });
      var claims = JSON.parse(new TextDecoder().decode(bytes));
      var name = claims.preferred_username || claims.email || claims.sub;
      return typeof name === 'string' ? name : '';
    } catch (e) {
      return '';
    }
  }

  // Forget the tokens and the cached endpoints, and load the page again.
  function signOut() {
    clearTokens();
    sessionStorage.removeItem(DISCO_KEY);
    window.location.reload();
  }

  window.siftdAuth = Object.freeze({
    token: getToken,
    setToken: setToken,
    who: who,
    config: authConfig,
    signIn: signIn,
    callback: function () { return pending; },
    refresh: refresh,
    signOut: signOut,
  });
})();
