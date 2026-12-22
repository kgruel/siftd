# siftd

Personal LLM usage analytics built on durable raw capture (`rawcask`), pure decoding (`harnesslog`), a disposable SQLite + FTS5/CAS vector index (`ftsvec`), 2-D semantic atlas (`platmap`), and a shared CLI/HTTP/MCP surface (`faceplate` + `painted`).

## Surface

- `siftd capture` / `siftd erase` — capture harness logs into `rawcask` (with sidecars & host facts) and mark-and-sweep erase lines or sources.
- `siftd ingest` / `siftd rebuild` — fold durable captures, per-device `annotations/*.jsonl`, and optional read-only legacy v16 `siftd.db` into the disposable `index.db` and swap it atomically.
- `siftd query` / `siftd show` / `siftd search` / `siftd stats` / `siftd export` — inspect, search, analyze, and export sessions.
- `siftd tag` / `siftd annotate` — append conflict-free per-device session annotations (`annotations/<device>.jsonl`).
- `siftd peek` — inspect and live-tail active harness sessions via `harnesslog.Follower`.
- `siftd serve` — JSON API + Sieve web UI (`--ui ui/dist`) + OIDC/static-token auth.
- `siftd mcp` — stdio MCP server over the shared `faceplate` catalog.
- `siftd auth login` / `status` / `logout` — sign in to a remote siftd (OAuth device flow); the sign-in renews itself from the middle of its life.
- `siftd db backup FOLDER` — copy the vault, the annotations and the old `siftd.db` into a folder while siftd runs; run it again to add what is new.
- `siftd config` — read and update `~/.config/siftd/config.toml`.

## Development

```bash
./dev setup          # Setup venv + deps
./dev check          # Lint (ty + ruff) + archpin arch + pytest + Spock specs
./dev check --all    # Include serve, embeddings, and slow lanes
./dev ui             # Build the Sieve web UI in ui/
```

MIT licensed.
