# Configuration Reference

_Auto-generated from `src/siftd/config.py`._

Config file: `~/.config/siftd/config.toml`

All keys can be managed via `siftd config set <key> <value>`.

## [db]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `path` | string | `~/.local/share/siftd/siftd.db` | Override default database path |

## [query]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `limit` | int | `20` | Default conversation list limit |
| `chars` | int | `200` | Max characters per turn in list view |
| `tool_chars` | int | `120` | Max characters for tool content in detail view |

## [ui]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `theme` | string | `auto` | Terminal colour theme (values: auto, night, day, obsidian, nord); auto follows the terminal's background, falling back to night; terminal only — does not affect the web UI |
| `ascii` | bool | — | Force ASCII glyphs instead of Unicode, overriding TTY/locale detection (same effect as SIFTD_ASCII=1; unset auto-detects) |

## [embed]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `backend` | string | — | Embedding backend: voyage\|openai\|gemini\|jina\|mistral\|ollama\|fastembed\|custom\|off |
| `api_key` | string | — | Remote-backend API key (supports env:/file:/literal via the credentials grammar) |
| `model` | string | — | Embedding model name (overrides the preset default) |
| `model_path` | string | — | Local directory with pre-downloaded ONNX model files for fastembed (airgapped/offline use) |
| `dimensions` | int | — | Output dimensions (provider matryoshka truncation; overrides preset default) |
| `base_url` | string | — | OpenAI-compatible embeddings base URL (custom/self-hosted override) |
| `auto_index` | bool | `true` | Incrementally embed new conversations at the end of ingest (steady-state only; the first-run backlog goes through an explicit 'siftd embed') |
| `db_path` | string | — | Override the embeddings database path (mirrors db.path) |
| `query_prefix` | string | — | Prefix prepended to queries for prefix-style models (ollama/custom) |
| `document_prefix` | string | — | Prefix prepended to documents for prefix-style models (ollama/custom) |

## [ingestion]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `filter_binary` | bool | `true` | Skip binary content blobs during ingest |

## [search]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `log` | bool | `true` | Capture executed searches (query, fingerprint, result IDs) for recent-searches UX and behavioral ground truth. Local-only, owner-scoped; queries can contain sensitive strings |

## [serve]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `delegate` | bool | `true` | CLI delegates read ops to running serve instance |
| `url` | string | — | Explicit serve URL for delegation (skips auto-discovery) |
| `timeout` | int | `60` | Seconds a delegated request to an explicit serve.url may take, once /health has answered |
| `db` | string | — | Database path for serve (overrides db.path) |
| `host` | string | `127.0.0.1` | Bind address |
| `hosts` | list[string] | — | Names a server without sign-in is reached by, such as ["siftd.lan"], without http:// or a port. It always answers to localhost, to any IP address, to its machine's host name and to serve.host, and to any other name with 403. Not used with [serve.auth]. |
| `port` | int | `8484` | Listen port |
| `ui_dir` | string | — | Prebuilt web UI directory to serve at / in place of the built-in one (--ui overrides it; experimental) |
| `request_max_body_size` | int or size string | `500MB` | Maximum request body size (e.g. '500MB', '1GB', bytes as int). Uses SI prefixes (1 MB = 1 000 000 bytes) matching Caddy. Must be changed in lockstep with Caddyfile request_body max_size. |
| `rate_limit_per_minute` | int | `600` | Requests one client may make per minute, keyed by its real IP (X-Forwarded-For only from serve.trusted_proxies); 0 disables the limit. /static and /api/v1/health are exempt. |
| `allow_live_endpoints` | bool | — | Show the server host's live sessions (/follow and the Sessions view's live zone), which no owner scoping covers. Unset: on for a loopback bind, off for any other. |
| `trusted_proxies` | string | — | Comma-separated proxy IPs whose X-Forwarded-For names the client (for the rate limit and the push and audit logs). A TOML array is not read. Unset trusts no proxy. |

## [serve.auth]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `static_token` | string | — | Static bearer token the SERVER validates against (supports env:VAR syntax) |
| `identity` | string | `local` | User identity for static_token mode |
| `issuer` | string | — | OIDC issuer URL for JWT validation |
| `audience` | string | `siftd` | OIDC audience claim |
| `identity_claim` | string | `sub` | Token claim to use as user identity |
| `jwks_url` | string | — | JWKS URL (auto-discovered from issuer if omitted) |
| `introspection_url` | string | — | RFC 7662 token introspection endpoint |
| `client_id` | string | — | Client ID for introspection auth |
| `client_secret` | string | — | Client secret for introspection (supports env:VAR syntax) |
| `scope_claims` | list[string] | `["scope"]` | Token claims whose names are the caller's scopes, pooled, for every scope list: a string gives its space-separated words, a list its strings, anything else nothing. Read from the JWT or the introspection reply; a group or role named like a scope grants it. |
| `required_scopes` | list[string] | — | Scopes the token must have for any access (all-of) |
| `write_scopes` | list[string] | — | Additional scopes required for write operations (any-of) |
| `annotate_scopes` | list[string] | — | Scopes that allow tagging the conversations the caller can read, without push (any-of; a write scope also allows it). Needs write_scopes. Unset: tagging needs a write scope. |
| `read_all_scopes` | list[string] | — | Scopes that read every owner's conversations, not only the caller's own (any-of). Push and pull stay the caller's own. Unset: everyone reads only their own. |
| `browser_client_id` | string | — | PUBLIC OAuth client ID the browser UI uses for auth-code+PKCE login (usually the same value as auth.client_id). Empty disables browser SSO. |
| `browser_scopes` | list[string] | — | Scopes the browser requests at login as a TOML array; offline_access yields a refresh token. Defaults to ['openid','profile','email','offline_access']. |

## [auth]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `token` | string | — | Static bearer the CLI SENDS to serve (supports env:/file:/literal). For a shared-secret setup, match serve.auth.static_token. |
| `issuer` | string | — | OIDC issuer URL the CLI acquires tokens from (`siftd auth login`) |
| `client_id` | string | — | PUBLIC device-code client ID (NOT serve.auth.client_id, the confidential introspection client) |
| `scope` | string | `openid offline_access` | Space-delimited scopes requested at login (e.g. 'openid offline_access') |
| `device_authorization_endpoint` | string | — | Device authorization endpoint (auto-discovered from issuer if omitted) |
| `token_endpoint` | string | — | Token endpoint (auto-discovered from issuer if omitted) |

## [adapters.*]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `locations` | list[string] | — | Override discovery paths for a specific adapter |
| `enabled` | bool | `true` | Enable/disable an adapter (ingest, peek, doctor) |

## [sync]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `connect_timeout_s` | int | `30` | TCP/SSH handshake timeout in seconds |
| `command_timeout_s` | int | `600` | Total operation timeout (transfer + remote processing) |
| `strategy` | string | `incremental` | Default sync strategy: incremental or full |

## [sync.ssh]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `options` | list[string] | — | Extra SSH options passed to asyncssh connect |
| `connect_timeout_s` | int | `30` | SSH connection timeout in seconds |
| `command_timeout_s` | int | `600` | SSH command timeout in seconds |

## [sync.http]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `connect_timeout_s` | int | `30` | HTTP connection timeout in seconds |
| `command_timeout_s` | int | `600` | HTTP request timeout in seconds |

## [sync.remotes.*]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `host` | string | — | SSH host for a named remote |
| `path` | string | — | Remote database path |
| `last_push` | string | — | Timestamp of last confirmed push (managed by siftd) |
| `last_pull` | string | — | Timestamp of last pull (managed by siftd) |
| `last_sent` | string | — | Timestamp of last staged delivery (managed by siftd) |
| `last_push_filters` | string | — | Filter signature that produced last_push (managed by siftd) |
| `last_pull_filters` | string | — | Filter signature that produced last_pull (managed by siftd) |
| `last_sent_filters` | string | — | Filter signature that produced last_sent (managed by siftd) |
| `connect_timeout_s` | int | — | Per-remote connection timeout override |
| `command_timeout_s` | int | — | Per-remote command timeout override |
| `strategy` | string | — | Per-remote sync strategy override |

## [sync.remotes.*.ssh]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `options` | list[string] | — | Per-remote SSH options (overrides sync.ssh.options) |
| `connect_timeout_s` | int | — | Per-remote SSH connection timeout |
| `command_timeout_s` | int | — | Per-remote SSH command timeout |

## [sync.remotes.*.http]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `connect_timeout_s` | int | — | Per-remote HTTP connection timeout |
| `command_timeout_s` | int | — | Per-remote HTTP request timeout |

## [sync.remotes.*.filters]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `workspace` | string | — | Default workspace filter for this remote |
| `tag` | list[string] | — | Only sync conversations with these tags |
| `no_tag` | list[string] | — | Exclude conversations with these tags |
| `owner` | string | — | Default owner filter for this remote |

## [update]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `check` | bool | `true` | Check PyPI for updates after commands (24h interval) |

## [tag_prefixes]

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `*` | string | — | User-defined tag-prefix conventions (e.g. research = "research:") |

## Examples

```bash
# Set static auth token
siftd config set serve.auth.static_token mytoken123
siftd config set serve.auth.identity kaygee

# Configure OIDC
siftd config set serve.auth.issuer https://your-idp.example.com

# Name a server without sign-in is reached by
siftd config append serve.hosts siftd.lan

# Override adapter discovery paths
siftd config append adapters.claude_code.locations ~/.claude/projects

# Disable update checks
siftd config set update.check false
```

## Terminal output

Settings that shape how siftd renders to a terminal — colour, theme, glyphs,
and width — in one place:

| Setting | Kind | Effect |
|---------|------|--------|
| `ui.theme` | config | Colour palette (`auto`, `night`, `day`, `obsidian`, `nord`); `auto` follows the terminal's background. See the [ui] table above. |
| `ui.ascii` | config | Force ASCII glyphs instead of Unicode; see the [ui] table above. |
| `--color auto\|always\|never` | CLI flag | Force colour on/off regardless of TTY/`NO_COLOR` (`auto` is the default: colour on a TTY, off when piped). |
| `NO_COLOR` | env | Disables colour even on a TTY when set to any non-empty value (https://no-color.org). Overridden by an explicit `--color`. |
| `SIFTD_ASCII` | env | Force ASCII glyphs instead of Unicode (`1`/`true` to force on, `0`/`false` to force off); overrides `ui.ascii`. |
| `SIFTD_DEBUG_THEME` | env | With `ui.theme = "auto"`, print the detected background (`light`/`dark`/`undetermined`) and how long the query took to stderr. |
| `COLORFGBG` | env | Read by `ui.theme = "auto"` (set by some terminals): a background index of 7 or 15 means a light background, and skips the terminal query entirely. |
| `COLUMNS` / `LINES` | env | Pin the terminal width/height siftd renders to (tables, help, live progress), overriding the detected size. |

Without an explicit override, siftd degrades to ASCII glyphs automatically
when stdout isn't a TTY (piped output) or can't encode the Unicode glyph set
(e.g. a non-UTF-8 locale) — `SIFTD_ASCII=1` / `ui.ascii = true` forces that
degradation even on a capable terminal (a font missing the glyphs despite a
UTF-8 locale), and `SIFTD_ASCII=0` forces Unicode even where detection would
otherwise degrade.

### Streams and exit codes

Answers (including the settled `doctor` report) write to stdout. Live
progress, notices, and terminal caveats write to stderr so piped stdout stays
clean. Explicit `--json` and `--format markdown` output keeps caveats in-band.
A broken pipe exits `141` without a traceback, and `Ctrl+C` exits `130`.

### Themes and narrow terminals

The `night` and `day` palettes colour models by lab and match the web UI.
`auto` (the default) queries the terminal background (or reads `COLORFGBG`)
and falls back to `night`. Set `ui.theme = "obsidian"` (`siftd` is an alias)
for the pre-0.16.0 palette. `query`, `peek`, and `adapters` shed optional
columns when the terminal is narrow.
