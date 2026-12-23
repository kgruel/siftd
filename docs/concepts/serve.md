# Serve

`siftd serve` runs an HTTP server over a shared SQLite database. It wraps the same slice/receive/search primitives as SSH sync, but exposes them over HTTP with authentication and attribution.

## Why serve

SSH sync works for personal multi-machine use. For teams, it falls short:

- Everyone needs shell access to the host
- No identity — you can't tell who pushed what
- No remote query — you have to pull the whole DB to search it

`siftd serve` adds HTTP transport with bearer token auth, push attribution, and remote search/query endpoints.

## Setting up the server

Install with the `[serve]` extra:

```bash
pip install siftd[serve]
```

Start with defaults:

```bash
siftd serve
```

```
siftd serve — listening on 0.0.0.0:8484
  db: /home/deploy/.local/share/siftd/siftd.db
  auth: disabled (--no-auth)
```

Override via CLI flags or config:

```bash
siftd serve --db /data/team.db --port 9000 --no-auth
```

```toml
# ~/.config/siftd/config.toml
[serve]
db = "/data/siftd/team.db"
host = "0.0.0.0"
port = 8484
```

Pushed content is indexed as part of the merge, so it is searchable as soon as the push lands. The former `serve.fts_rebuild` key was removed in 0.13.0; a config that still sets it gets an unknown-key warning.

## Authentication

Two modes, both provider-agnostic. The server validates tokens — it doesn't issue them.

### OIDC (JWT validation)

Validates JWTs locally using the issuer's JWKS (cached, no per-request network call):

```toml
[serve.auth]
issuer = "https://auth.example.com"
audience = "siftd"
identity_claim = "sub"
```

### Token introspection (RFC 7662)

Calls an OAuth introspection endpoint per-request (with 60s TTL cache). For providers that issue opaque tokens:

```toml
[serve.auth]
introspection_url = "https://auth.example.com/oauth/introspect"
client_id = "siftd-server"
client_secret = "env:SIFTD_AUTH_SECRET"
identity_claim = "username"
```

### Development mode

`--no-auth` disables token validation entirely. The health endpoint always bypasses auth.

### Without sign-in: which requests are answered

A server with no `[serve.auth]`, or with `--no-auth`, answers anybody who can reach it. On `127.0.0.1` that is every program on the machine, and it would also be every web page open in a browser there: a page of any site can send requests to `localhost`. Such a server therefore refuses two kinds of request with 403.

**A name it does not know.** Whoever owns a name can point it at your machine, and the browser then treats your siftd as part of their site, which may read all of it. So the server answers only when it was asked by one of these:

- `localhost`, or a name ending in `.localhost`
- any IP address
- the host name of the machine it runs on, exactly as `hostname` prints it
- the address given with `--host` (or `serve.host`)
- a name listed in `serve.hosts`

If you reach the server by any other name, list it, without `http://` or a port, on the machine the server runs on, and start the server again:

```toml
[serve]
hosts = ["siftd.lan", "box.tailnet.example"]
```

`siftd config append serve.hosts siftd.lan` adds one from the command line. `siftd db push`, `siftd db pull` and commands sent to `serve.url` get the same 403 when they ask by an unknown name; the push prints what to write.

**A change asked for by a page of another site.** Tagging, pinning and pushing are done only for siftd's own pages and for programs that are not browsers. The browser says which site a request comes from (`Sec-Fetch-Site`, or `Origin`), and a page cannot change what it says. A page on another port of `localhost` counts as another site.

Behind a reverse proxy, list the name people use in `serve.hosts`, and have the proxy pass on the `Host` it was asked for. Caddy and Traefik do; nginx needs `proxy_set_header Host $http_host;`. A proxy that puts its own address there also hides from siftd which name was asked for, so neither rule can do its work.

This is no substitute for sign-in: a program on the network can say anything, and is answered. With `[serve.auth]` neither rule applies and `serve.hosts` is not used, because a page of another site has no token.

### Scopes: who reads, tags and pushes what

A conversation belongs to whoever pushed it: the push stamps it with the pusher's identity (the token's `identity_claim`). Conversations ingested on the server itself belong to nobody. By default every caller reads, searches, exports and tags only their own conversations, and pushes and pulls only their own.

Four lists in `[serve.auth]` widen that. Each is matched against the token's scopes (its `scope` claim, or the claims `scope_claims` lists: [below](#where-scopes-come-from-scope_claims)) by exact name (no prefixes or patterns), and each left unset keeps the behaviour from before it existed:

```toml
[serve.auth]
issuer = "https://auth.example.com"
required_scopes = ["siftd"]                # all of these, for any request
write_scopes = ["siftd:write"]             # any of these: push, and tag
annotate_scopes = ["siftd:annotate"]       # any of these: tag, but not push
read_all_scopes = ["siftd:read-all"]       # any of these: read everyone's conversations
```

| Caller holds | Reads | Tags | Pushes | Pulls |
|--------------|-------|------|--------|-------|
| none of the lists | own | no | no | own |
| a write scope | own | own | yes, stamped as theirs | own |
| an annotate scope | own | own | no | own |
| a read-all scope | everyone's | no | no | own |
| read-all and annotate (or write) | everyone's | everyone's | only with write | own |

- **Write** works as it always has: unset `write_scopes` lets every authenticated caller push and tag. Queueing a tag for a live session (`POST /api/v1/sessions/{id}/tags`) always needs write: the tag names a session, not a conversation the caller can read, and lands on whichever conversation that session turns out to be.
- **Annotate** lets a caller tag without letting them push. It only means something next to `write_scopes`, so setting it without them is refused at startup. Unset, tagging needs a write scope, as before, and a refusal says so in the same words ("Insufficient scope for write operation").
- **Read-all** lifts the owner filter on reads and tagging: every list, search, export, statistic, atlas and conversation read covers the whole archive, and the `owner` parameter becomes an ordinary filter, as it is with `--no-auth`. Push and pull never widen: a push is stamped with the pusher's own identity, and a pull returns only the caller's own conversations. Unset, nobody reads past their own.

What is personal stays the caller's own whatever they read: pins, the search log and the open signals that tie a conversation back to the search that found it are kept under the caller's identity, never under the `owner` they filtered by.

A caller who may tag but cannot read a conversation gets the same 404 as for a conversation that does not exist. A caller without the tagging scope gets 403 before anything is looked up. The audit log records who tagged, never whose conversation it was.

Tag names are shared by every owner. A caller bound to their own conversations may rename or delete a tag only when every use of it is on a conversation they own: one also carried by another owner's conversation, by a conversation nobody owns, by a workspace, or queued for a live session answers "Tag not found", exactly as a tag that does not exist, and so does removing from your own conversation a tag you do not use. One thing still tells a caller that a name exists somewhere: renaming a tag of their own to it is refused as a duplicate. Only names kept per owner would close that.

The live sessions of the machine the server runs on (the Sessions view's live zone, `/follow`, and the "active sessions not yet ingested" caveat) belong to nobody, like a conversation ingested on the server. They are shown only where `allow_live_endpoints` allows them, and only to a caller the owner filter leaves unfiltered: with auth off, or holding a read-all scope.

A token whose identity is empty or `anonymous` (the identity siftd gives a request with no token) is refused with 401: it would own nothing and be told apart from no one. Earlier releases answered a token claiming `anonymous` as if auth were off.

A `static_token` is one shared secret for one identity, the operator's, so it holds every scope the lists name: with `read_all_scopes` set it reads everyone's conversations; without it, it reads only what was pushed under its `identity`, as before. Its `identity` must name someone: an empty one, or `anonymous`, is refused at startup. It carries no claims, so `scope_claims` does not change what it holds.

Without a token, `/api/v1/health` reports whether the server and its database are up and current, but on a server with auth it leaves out the archive's conversation count and size, which describe every owner's conversations.

#### Where scopes come from: `scope_claims`

By default a caller's scopes are the token's `scope` claim. An issuer that hands out roles or groups instead can be read as well: `scope_claims` lists the claims whose names are the caller's scopes. Their names are pooled into one set, and every list above, `required_scopes` included, matches against that set exactly as it matches `scope` alone. The list is exactly what is read: `scope_claims = ["roles"]` ignores the `scope` claim. It is read from the JWT with `issuer`, and from the introspection reply (cached or fresh) with `introspection_url`.

Each listed claim is a top-level claim, named as spelled: a nested one, such as Keycloak's `realm_access.roles`, is not reached. A string gives its space-separated words, as `scope` does. A list gives its strings, each one whole name: a group called `Archive Readers` is that one name, which no list can hold (scope names have no spaces), never `Archive` and `Readers`. A number, an object, `null` or a list inside the list gives nothing, and the request is answered as it would be without that claim. A `scope_claims` that is not a non-empty list of claim names stops `siftd serve` at startup, and so does a name that is blank, padded with spaces, or holds a tab, newline or other unprintable character: no issuer sends such a claim, so it can only be a typo.

An OAuth service whose introspection reply carries the caller's roles, such as

```json
{"active": true, "username": "jdoe", "scope": "openid", "roles": ["engineer", "siftd-auditor"]}
```

lets the `siftd-auditor` role read everyone's conversations with:

```toml
[serve.auth]
introspection_url = "https://oauth.internal.example/introspect"
client_id = "siftd-server"
client_secret = "env:SIFTD_AUTH_SECRET"
identity_claim = "username"
scope_claims = ["roles"]
read_all_scopes = ["siftd-auditor"]
```

An issuer whose JWT names the user's groups in a `groups` claim (Authentik's default `profile` mapping adds one) can let a group read everyone's conversations beside the scope:

```toml
[serve.auth]
issuer = "https://auth.example.com/application/o/siftd/"
scope_claims = ["scope", "groups"]
write_scopes = ["siftd:write"]
read_all_scopes = ["siftd:read-all", "siftd-admins"]   # the scope, or membership of the group
```

Names from every listed claim share one namespace. A group or role named like a scope grants that scope: with `groups` listed, a group called `siftd:write` lets its members push, exactly as the `siftd:write` scope does. Whoever can create groups or assign roles at the issuer can therefore grant siftd's permissions, as whoever can grant scopes there already could. List only claims the issuer controls, and give the lists names no ordinary group or role carries. Leave the identity claim (`identity_claim`, usually `sub`) out: listed, it makes each caller's own name one of their scopes, split on spaces like any string, so with `read_all_scopes = ["siftd-auditor"]` a user named `siftd-auditor` would read everyone's conversations.

## Client setup

Add an HTTP remote — same command as SSH, just use a URL:

```bash
siftd db remote add team https://siftd.example.com
```

Configure token acquisition:

```toml
# ~/.config/siftd/config.toml
[sync.remotes.team.auth]
token_command = "gh auth token"       # run a command, read stdout
# or
token = "env:SIFTD_TOKEN"            # environment variable
# or
token = "file:~/.config/siftd/team.token"  # file path
```

`token_command` is most flexible — delegates to whatever CLI your auth provider ships.

## Push and pull

Same commands as SSH sync. HTTP transport is auto-detected from the URL:

```bash
siftd db push team       # POST slice to /v1/push
siftd db pull team       # GET slice from /v1/pull
```

All the same filters work:

```bash
siftd db push team --since 7d -w myproject
siftd db pull team --all --dry-run
```

## API endpoints

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/api/v1/health` | GET | Health check (no auth) |
| `/api/v1/push` | POST | Receive a slice into the team DB |
| `/api/v1/pull` | GET | Export a filtered slice |
| `/api/v1/conversations` | GET | List conversations |
| `/api/v1/conversations/{id}` | GET | Conversation detail |
| `/api/v1/search` | GET | Semantic + FTS search |
| `/api/v1/stats` | GET | Aggregate statistics |
| `/api/v1/workspaces` | GET | List workspaces |
| `/api/v1/tags` | GET | List tags |
| `/api/v1/events/{event_id}` | GET | Event detail |
| `/api/v1/export` | GET | Export conversations |

A readable database awaiting an upgrade returns HTTP 200 from `/api/v1/health` with `status: "ok"`, `migration_pending: true`, and the stored conversation count. The sync status endpoint and the UI shell also inspect the existing database without starting an upgrade. A data request that times out waiting on a busy database returns HTTP 503 with a `Retry-After` header in seconds.

Pull, conversations, and search accept filter params: `workspace`, `since`, `before`, `model`, `tag`, `n`.

Delegation is server-authoritative for embeddings: a client delegating `siftd search` to a served instance gets semantic/hybrid results only if *the server* has a usable `[embed]` backend configured (local extra or remote preset) and an index paired with the database it serves (a server on an alternate `--db` has none, and searches by keyword) — the client's own config and API key are never sent. If the server has no backend, or its remote backend is unreachable, the search degrades to FTS5 and the response's `mode` field reports what actually ran, the same truthful-degrade contract as local search (see [Search](search.md#when-embeddings-arent-reachable)).

## Attribution

Every push records an entry in the `push_log` table: who pushed, when, how many conversations, from what IP. The user identity comes from the auth token (or the `X-Siftd-Identity` header in `--no-auth` mode).

```bash
# Query the push log directly
sqlite3 /data/team.db "SELECT user_identity, pushed_at, conversations FROM push_log ORDER BY pushed_at DESC LIMIT 5"
```

## Deployment

### Docker

```dockerfile
FROM python:3.12-slim
RUN pip install siftd[serve]
EXPOSE 8484
CMD ["siftd", "serve"]
```

### systemd

```ini
[Unit]
Description=siftd team server

[Service]
ExecStart=/usr/local/bin/siftd serve
Environment=SIFTD_AUTH_SECRET=<secret>
Restart=always

[Install]
WantedBy=multi-user.target
```

### TLS

Run behind a reverse proxy (Caddy, nginx, Traefik) for TLS termination. The server speaks plain HTTP. A server without sign-in needs the proxy's name in `serve.hosts` ([above](#without-sign-in-which-requests-are-answered)).

## HTTP vs. SSH

Both transports coexist. Use whichever fits:

| | SSH | HTTP |
|---|---|---|
| Use case | Personal homelab sync | Team shared DB |
| Auth | SSH keys | Bearer tokens (OIDC/introspection) |
| Remote query | No (pull the DB first) | Yes (`/v1/query`, `/v1/search`) |
| Attribution | None | Push log + identity |
| Setup | `siftd` on both machines | `siftd[serve]` on server only |

A single config can have both SSH and HTTP remotes:

```toml
[sync.remotes.alcove]
host = "deploy@192.168.1.44"
path = "/data/siftd/kyle.db"

[sync.remotes.team]
path = "https://siftd.example.com"

[sync.remotes.team.auth]
token_command = "gh auth token"
```
