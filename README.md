# siftd

Personal LLM usage analytics built on durable raw capture (`rawcask`), pure decoding (`harnesslog`), a disposable SQLite + FTS5/CAS vector index (`ftsvec`), 2-D semantic atlas (`platmap`), and a shared CLI/HTTP/MCP surface (`faceplate` + `painted`).

## Surface

- `siftd capture` / `siftd erase` — capture harness logs into `rawcask` (with sidecars & host facts) and mark-and-sweep erase lines or sources.
- `siftd ingest` / `siftd rebuild` — fold durable captures, per-device `annotations/*.jsonl`, and optional read-only legacy v16 `siftd.db` into the disposable `index.db` and swap it atomically. Conversations with nothing in them are counted, not indexed; `siftd:warmup` and `siftd:suggestion` mark a harness's own calls, `siftd:unanswered` the prompts no model answered. `vectors_taken_over` and `vectors_embedded` in what they print say how many texts got their vector from the old release and how many were embedded.
- `siftd query` / `siftd show` / `siftd search` / `siftd stats` / `siftd export` — inspect, search, analyze, and export sessions.
- `siftd tag` / `siftd annotate` — append conflict-free per-device session annotations (`annotations/<device>.jsonl`).
- `siftd peek` — inspect and live-tail active harness sessions via `harnesslog.Follower`.
- `siftd serve` — JSON API + Sieve web UI (`--ui ui/dist`) + OIDC/static-token auth.
- `siftd mcp` — stdio MCP server over the shared `faceplate` catalog.
- `siftd auth login` / `status` / `logout` — sign in to a remote siftd (OAuth device flow); the sign-in renews itself from the middle of its life.
- `siftd db backup FOLDER` — copy the vault, the annotations, on a server everybody's `accounts/`, and the old `siftd.db` into a folder while siftd runs; run it again to add what is new. `siftd db backup --help` says how to restore.
- `siftd config` — read and update `~/.config/siftd/config.toml`.

## Upgrading from 0.17

Run `siftd rebuild` (the first `siftd ingest` does the same). It reads the old `siftd.db`, and with `embed.backend` set it takes over the vectors in the old `embeddings.db` instead of embedding the archive again:

- It looks where the old release kept the file: `embed.db_path` when set, else beside `siftd.db` or in `~/.local/share/siftd`.
- It takes only the vectors of texts the new index holds. The rest of the file (erased conversations, tool summaries) stays behind.
- It takes none unless the file names the backend and model siftd is set to, and up to 64 of its vectors, embedded afresh, come out the same. A damaged vector is left out and its text embedded.
- When the file gives none, or not all it holds, a line marked `old-vectors` says why, and the remaining texts are embedded.

Both old files are opened read-only and never changed. `siftd.db` stays an input of every rebuild. Once a rebuild has run through with `embed.backend` set, `embeddings.db` is no longer needed. `--no-include-legacy` reads neither.

## Who reads a shared server

A siftd server is one pool: everyone who may read it reads, searches and reviews every conversation in it. Whose a conversation is stands on its row, and `owner` filters by it like any other filter. A group that needs to keep its conversations to itself runs its own server.

What each person has there is kept apart, in a folder of their account's under `~/.local/share/siftd/accounts` (`[accounts] path`): a `vault/` and an `annotations/`, as a machine of one's own has. The index is made of all of them, each read as if it were alone. So two people's copies of one conversation are two conversations, and nothing one of them captures, tags or erases on their own machine changes the other's. An account whose files cannot be read whole is left out whole, and `siftd ingest` says which and what is damaged (`account-unreadable`); it is back at the first ingest after that is mended. A conversation of the old `siftd.db` is whose that file says it is; one that names nobody, like the server's own, has no owner. Without an `accounts` folder there are no accounts: a personal machine has none, and siftd does not make one.

What a caller may do comes from the scopes of their sign-in, under `[serve.auth]` in `config.toml`:

```toml
[serve.auth]
issuer = "https://id.example.com/application/o/siftd/"
read_scopes = ["siftd:read"]        # any of these reads everything; or "everyone": whoever can sign in
annotate_scopes = ["siftd:tag"]     # any of these tags, for a caller who may also read
write_scopes = ["siftd:push"]       # any of these pushes, and may tag what they may read
```

With a `[serve.auth]`, `siftd serve` does not start until `read_scopes` says who reads: 0.17 showed a caller only their own conversations, and nobody's should be shown to others unannounced. `read_all_scopes`, the 0.17 key, is gone.

The sessions running on the server's own machine are a pool of their own. A server with sign-in shows them only when `[serve]` says `live = true`, and then all of them, as they run, to whoever may read.

## Development

```bash
./dev setup          # Setup venv + deps
./dev check          # Lint (ty + ruff) + archpin arch + pytest + Spock specs
./dev check --all    # Include serve, embeddings, and slow lanes
./dev ui             # Build the Sieve web UI in ui/
```

MIT licensed.
