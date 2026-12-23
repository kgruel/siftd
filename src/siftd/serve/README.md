# siftd.serve

This package is the HTTP server, available only under the optional `[serve]`
extra. [`app.py`](app.py) is the Litestar application factory;
[`routes.py`](routes.py) and [`html_routes.py`](html_routes.py) are the JSON and
htmx handlers. Like the CLI, routes reach the database only through the
[`api/`](../api/) layer — importing `siftd.storage` directly is rejected by
`test_serve_no_direct_storage_import`
([`tests/architecture/test_hard_rules.py`](../../../tests/architecture/test_hard_rules.py))
— and JSON responses use [`serialization/`](../serialization/). HTML routes
use [`output/`](../output/) to render fragments.

[`ui_static.py`](ui_static.py) is a third, opt-in surface: `siftd serve --ui DIR`
serves a prebuilt web UI (the Exact app in [`ui/`](../../../ui/)) at `/` in place
of the htmx shell. It only hosts files; the UI reads data through the same JSON
routes as any other client. Serving it also adds `'wasm-unsafe-eval'` to the
CSP's `script-src`, because that UI renders Markdown with a WebAssembly module.

Authentication is split across two namespaces, and the distinction matters when
you touch either side: [`auth.py`](auth.py) here is the *validate* side —
middleware that checks incoming tokens (static token, OIDC/JWKS, or RFC 7662
introspection) per the `serve.auth` config, installed only when auth is
configured. The *send* side (acquiring and attaching a token as a client) lives
in `api/auth.py` under the `[auth]` config namespace. A browser is a client too:
its send side is [`static/oidc.js`](static/oidc.js), the one OIDC auth-code +
PKCE flow both web UIs load (the htmx shell before its `static/auth.js`, the
Sieve from its `app.json` head). Keep it the only one: no second flow in either
UI (`test_one_flow_for_both_uis`).

Without auth, [`origin.py`](origin.py) stands where the auth middleware would,
in front of every route: a browser lets a page of any site send requests here,
and only a token would tell those from the person's own. It refuses a request
that found the server by a name that is not its own (`serve.hosts` adds names)
and a change asked for by another site's page. A route that changes something
must therefore not be a `GET`: the rule lets every read in, because the browser
itself keeps the answer from the page that asked. (What a read leaves in the
search log, with `search.log` on, is the one thing such a page can still cause.)
`test_serve_origin.py` checks every route the app serves.

Authorization also lives in [`auth.py`](auth.py), behind one door. Every route
that reads or writes conversations gets its owner filter from
`owner_filter(request, Access.X, requested)`, where `X` is the route's class:
`READ`, `ANNOTATE` (tagging, which also checks the tagging scope) or `SYNC`
(push and pull, always the caller's own). An authenticated caller is bound to
their own `sub`, except that a `read_all_scopes` holder gets the requested owner
on `READ` and `ANNOTATE`, as with auth off. A caller's scopes are one set, every
name the claims in `scope_claims` carry (`scope` alone by default), and every
scope list matches that set (`ScopePolicy.scopes_in`): a role or group reaches a
permission only by being named in a list, never by a path of its own. The
door's answer is what every data call takes as `owner`, and only after the door
has answered; the server host's live sessions, which belong to nobody, are read
only when that answer is `None`. Whose personal state a request touches (pins, the search log, open
signals) is `viewer(request)`, the caller's own identity, and audit records name
the caller with `actor_identity`: neither is ever the owner filter. Nothing
else in this package reads the caller
(`test_only_the_auth_module_reads_the_caller`). A new route has to be entered
in the class table in
[`tests/architecture/test_serve_route_access.py`](../../../tests/architecture/test_serve_route_access.py),
which derives each route's class from its code and follows its data calls,
through serve's own helpers and the `Operation`s it builds, to check each one
takes the door's answer and `viewer`; a data call no owner filter applies to
is stated there, with why. Separately,
[`delegation.py`](delegation.py) is what lets a plain CLI invocation transparently
forward to a running server; it depends on no `[serve]` extras and uses the
stdlib-only [`client.py`](client.py) for transport. See
[docs/concepts/serve.md](../../../docs/concepts/serve.md) for the operator view
and the [delegation contract](../../../docs/dev/delegation-contract.md) for
the wire shape.

<!-- gen:begin modules -->
<sub>generated from module docstrings — run <code>./dev docs</code></sub>

| Module | Summary |
|--------|---------|
| [app.py](app.py) | Litestar application factory for siftd serve. |
| [auth.py](auth.py) | Authentication and authorization for siftd serve. |
| [client.py](client.py) | Stdlib-only HTTP client for talking to a running siftd-serve. |
| [delegation.py](delegation.py) | Serve delegation policy — transparently delegate CLI commands to siftd-serve. |
| [html_routes.py](html_routes.py) | HTML route handlers for htmx-driven web UI. |
| [origin.py](origin.py) | Which requests a server without sign-in answers. |
| [routes.py](routes.py) | Route handlers for siftd serve. |
| [ui_static.py](ui_static.py) | Static host for a prebuilt web UI (``siftd serve --ui DIR``). |
<!-- gen:end -->
