# siftd

Personal LLM usage analytics built on durable raw capture (`rawcask`), pure decoding (`harnesslog`), a disposable SQLite + FTS5/CAS vector index (`ftsvec`), 2-D semantic atlas (`platmap`), and a shared CLI/HTTP/MCP surface (`faceplate` + `painted`).

## Surface

- `siftd capture` / `siftd erase` — capture harness logs into `rawcask` (with sidecars & host facts) and mark-and-sweep erase lines or sources. A session of Pi Roam is a database that changes in its middle: it is kept as lines, one for each row that is new or says something else, so an hour's work adds an hour's lines and one conversation of it can be erased.
- `siftd ingest` / `siftd rebuild` — fold durable captures, per-device `annotations/*.jsonl`, and optional read-only legacy v16 `siftd.db` into the disposable `index.db` and swap it atomically. A log that cannot be read (damaged, of a form nobody knows, too much for the machine) is left out by itself, and each of these says so (`log-unread`). Conversations with nothing in them are counted, not indexed; `siftd:warmup` and `siftd:suggestion` mark a harness's own calls, `siftd:unanswered` the prompts no model answered. What they print says how many texts were made ready for search by meaning, and how many of those were taken over from the old release (`vectors_embedded`, `vectors_taken_over` in `--json`).
- `siftd doctor` — say which logs could not be read and are left out of the index, why, and what may help; which records in the others `harnesslog` did not recognize (a harness changed its format) and how to get a newer one; and what else is worth knowing: an index that is missing or another version's, an account left out, a copy that may still hold erased text, conversations that only the old `siftd.db` has. It changes nothing and exits with 0 whatever it finds; `--json` has it all, with `ok`. `siftd ingest` says in a line when there is something to see.
- `siftd query` / `siftd show` / `siftd search` / `siftd stats` / `siftd export` — inspect, search, analyze, and export sessions.
- `siftd tag` / `siftd annotate` — append conflict-free per-device session annotations (`annotations/<device>.jsonl`). An agent tags the conversation it is in with `siftd tag --current -t review`, also before siftd has seen anything of it. It works in the shells of Claude Code, Codex, Pi, Antigravity and Copilot CLI.
- `siftd peek` — inspect and live-tail active harness sessions via `harnesslog.Follower`.
- `siftd serve` — the web UI (Sieve, at `http://127.0.0.1:8484/`) + JSON API + OIDC/static-token auth. Every release has the web UI in it. A siftd installed from a checkout has it once `./dev ui` has run there, and else says at start and at `/` that it has only its API; `--ui DIR` (or `serve.ui_dir`) serves another build.
- `siftd mcp` — stdio MCP server over the shared `faceplate` catalog.
- `siftd auth login` / `status` / `logout` — sign in to a remote siftd (OAuth device flow); the sign-in renews itself from the middle of its life.
- `siftd db backup FOLDER` — copy the vault, the annotations, on a server everybody's `accounts/`, and the old `siftd.db` into a folder while siftd runs; run it again to add what is new. `siftd db backup --help` says how to restore.
- `siftd db import` — take what only the old `siftd.db` has into the vault, once, so that the file can go; `--dry-run` says how much that is.
- `siftd config` — read and update `~/.config/siftd/config.toml`.

## Keeping it up to date

On your own machine `siftd serve` does it: when it starts, and again every 5 minutes, it takes in what your coding agents have logged, as `siftd ingest` does. Processes of their own do the work, so the page answers meanwhile; where there are many logs, the first run takes minutes. `--ingest-every MINUTES`, or `ingest_every` under `[serve]`, says how often, and 0 turns it off. It does not matter if you, or a timer, run `siftd ingest` at the same time.

It takes in nothing by itself where the archive is not simply yours: on a server that people sign in to, for a backup, and when the command line names a store (`--vault`, `--index` and the like). There it does when you give it a number.

To have it run whenever you are logged in, on Linux, write this into `~/.config/systemd/user/siftd.service` (`command -v siftd` says where your siftd is):

```ini
[Unit]
Description=siftd: the web page, and this machine's logs every 5 minutes

[Service]
ExecStart=%h/.local/bin/siftd serve
Restart=on-failure

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now siftd
journalctl --user -u siftd          # what goes wrong is said here, once
```

It does not push. If you send sessions to a server, keep a timer for `siftd db push NAME`; it needs no `siftd ingest` before it while the server runs.

## Upgrading from 0.17

Run `siftd rebuild` (the first `siftd ingest` does the same). It reads the old `siftd.db`, and with `embed.backend` set it takes over the vectors in the old `embeddings.db` instead of embedding the archive again:

- It looks where the old release kept the file: `embed.db_path` when set, else beside `siftd.db` or in `~/.local/share/siftd`.
- It takes only the vectors of texts the new index holds. The rest of the file (erased conversations, tool summaries) stays behind.
- It takes none unless the file names the backend and model siftd is set to, and up to 64 of its vectors, embedded afresh, come out the same. A damaged vector is left out and its text embedded.
- When the file gives none, or not all it holds, a line marked `old-vectors` says why, and the remaining texts are embedded.

Both old files are opened read-only and never changed. Once a rebuild has run through with `embed.backend` set, `embeddings.db` is no longer needed. `--no-include-legacy` reads neither.

`siftd.db` is read by every rebuild, for the conversations whose logs are gone, and those can be read and searched and no more: siftd cannot erase, push or pull them. To make them like any other, and to be able to put the file away, take them into the vault:

```bash
siftd ingest                        # the index says which conversations nothing but siftd.db has
siftd db import --dry-run           # how many that is
siftd db import
```

It keeps everything 0.17 had of each conversation as it was, with its id, so what you noted down of 0.17 still finds it, and your tags with the times you set them. A conversation that siftd has a log of is compared with it: where `siftd.db` says more, as when a harness had cut the log before siftd kept it, all of that goes into the vault too, beside the log that siftd goes on reading. Nothing in lists, searches and counts changes. A gigabyte takes a few minutes; it can be cut off at any point and run again. At the end it says that siftd no longer needs `siftd.db`, or how many conversations still do and why. Once it does not, nothing that was said is in that file alone, except what was erased: the import leaves that where it is, and says of how many conversations. Then delete the file, or put it away, and the copy that an earlier `siftd db backup` made of it: until you do, they have the text of what you erase from then on. What stays in it is what siftd has no use for any more: which searches were run, pins, and tags on folders and single exchanges. `siftd doctor` has a line for as long as conversations are read from it.

## Projects

A conversation is in one project at most, and has any number of tags. siftd names the project by itself: it is the repository the conversation ran in, wherever a worktree of that stood. When siftd captures a log it asks git where the repository is, so that it is known after the worktree is gone. Where nothing says that there is a repository, siftd guesses, by the conversation that sent this one, by the files it worked on, or by the name of its folder, as where that is called what a worktree would be. It says that this is a guess.

What you say goes before all of that:

```bash
siftd project                                   # the projects, by what their conversations are known to be in them
siftd project home ID ID                        # these two are in "home"; --current is the one you are in
siftd project acme --folder ~/clients/acme      # all that ran or will run there or below it
siftd project acme --repo github.com/acme       # all in the repositories below that address
siftd project --forget --folder ~/clients/acme  # as if it had not been said
siftd tag --project acme -t client              # a tag on every conversation in it, also on later ones
```

What is said of a conversation goes before what is said of a folder, a folder goes before an address, and the nearest folder counts. An agent goes with the conversation that sent it. A tag that you take off one conversation stays off it, whatever its project is tagged. A project cannot be renamed, and none is inside another. All of it goes into the logs of tags, so your other machines hear of it by way of a server that gets everything. `siftd show` says which project a conversation is in and why, and `-p NAME` keeps to one project in `siftd query`, `search` and `export`.

An agent that has siftd's MCP tools can say which project one conversation is in, and nothing else of projects. That holds wherever a project is shown, and siftd says that an agent said it. Whatever you say of the conversation, its folder or its address goes before it, and when you take your word back, the agent's goes too. No server for some projects is sent anything on it, as a text that the agent read may have talked it into that: `siftd db push NAME --dry-run` names these conversations by their titles, and those you say it of yourself go. An agent that may run commands in your shell can run `siftd project` as you do, and siftd takes that for your word: it cannot tell who typed.

## Who reads a shared server

A siftd server is one pool: everyone who may read it reads, searches and reviews every conversation in it. Whose a conversation is stands on its row, and `owner` filters by it like any other filter. A group that needs to keep its conversations to itself runs its own server.

What each person has there is kept apart, in a folder of their account's under `~/.local/share/siftd/accounts` (`[accounts] path`): a `vault/` and an `annotations/`, as a machine of one's own has. The index is made of all of them, each read as if it were alone. So two people's copies of one conversation are two conversations, and nothing one of them captures, tags or erases on their own machine changes the other's. A log of theirs that cannot be read is left out by itself, as on a machine of one's own. An account whose tags or erasures cannot be read is left out whole, for nobody can say what may be shown of it, and `siftd ingest` says which and what is damaged (`account-unreadable`); it is back at the first ingest after that is mended. A conversation of the old `siftd.db` is whose that file says it is; one that names nobody, like the server's own, has no owner. Without an `accounts` folder there are no accounts: a personal machine has none, and siftd does not make one.

What a caller may do comes from the scopes of their sign-in, under `[serve.auth]` in `config.toml`:

```toml
[serve.auth]
issuer = "https://id.example.com/application/o/siftd/"
read_scopes = ["siftd:read"]        # any of these reads everything; or "everyone": whoever can sign in
annotate_scopes = ["siftd:tag"]     # any of these tags, and says the projects of their own, for who may also read
write_scopes = ["siftd:push"]       # any of these pushes, erases their own, and does what annotate_scopes allows
admin_scopes = ["siftd:admin"]      # any of these erases anybody's; left out, nobody does
```

With a `[serve.auth]`, `siftd serve` does not start until `read_scopes` says who reads: 0.17 showed a caller only their own conversations, and nobody's should be shown to others unannounced. `read_all_scopes`, the 0.17 key, is gone.

A conversation belongs to whoever one claim of the sign-in names: `sub`, unless `identity_claim` names another (`username` when a token is checked by introspection). Choose one that people can read, that never changes, and that nobody can change for themselves: whoever gets another's name gets their account. Choose it before the first push, because the name is part of the ids of everything that is pushed.

It also needs a name that stays, `name = "homelab"` under `[device]`: what is tagged and erased on a server is kept under its name, and the host name of a container changes.

The sessions running on the server's own machine are a pool of their own. A server with sign-in shows them only when `[serve]` says `live = true`, and then all of them, as they run, to whoever may read.

A server without sign-in is for one person's machine. It answers to `localhost`, to addresses, and to the machine's own host name, and it lets no page of another site change anything or load anything into itself, because a browser lets every site send requests there. A link to it opens. Name what else it is reached by:

```toml
[serve]
hosts = ["siftd.lan"]
```

## Sending sessions to a server

In the `config.toml` of each machine, say where a server is and what it gets. Without `push` nothing is sent.

```toml
[sync.remotes.homelab]
path = "https://siftd.example.com"
push = "everything"

[sync.remotes.homelab.auth]         # or token = "env:NAME" or "file:PATH", or a token_command
issuer = "https://id.example.com/application/o/siftd/"
client_id = "siftd"

[sync.remotes.work]
path = "https://siftd.work.example"
push = ["siftd", "notes"]           # projects, by name
```

```bash
siftd auth login homelab
siftd db push work --dry-run        # what would go, with the folders and git remotes each name stands for
siftd db push homelab               # captures, tags and erasures that the server lacks
siftd db pull homelab               # what the server holds of yours, from all your machines
```

A server that gets named projects hears of nothing else, not by name either. Only the project decides what it is sent, and tags never do. A session goes whole or not at all, and only once the index has read it as it is now and its project is known. Where that is a guess, or an agent says so, it is held back, and `--dry-run` says which these are and why: say it with `siftd project`, and they go. Say that a session is in another project, and the server hears that it is not in that one any more, and no name; what the server has of it by then stays there. OpenCode keeps all its projects in one database, so its sessions go only to a server that gets everything. What is in the `siftd.db` of 0.17 and nowhere else is sent once `siftd db import` has taken it in. The server updates its index by itself a few seconds after a push.

A server that gets named projects has no say in what it is sent, nor over what you have. What a pull does not take in from it, it counts:

- which project anything is in;
- a tag in the name of this machine that this machine did not give, and a session in its name that this machine does not have;
- more of a session that is here from this machine itself or from another server;
- that a session was erased which it was not sent.

What a pull does take in from it, the sessions of your other machines and their tags, is listed like any other, but says nothing about where your folders belong. `siftd show` says of each that it came from there and whose the server says it is, for whoever keeps that server can change it. On a new disk siftd has nothing of its own yet, and takes back what it once sent to such a server, on the same terms; it is pushed to nobody as this machine's own. A pull from a server that gets everything, or a capture of the logs themselves, puts these sessions on a level with the others. Your tags come back as that server's word. So pull from the server that gets everything first, where you have one.

## Erasing

`siftd erase ID` does away with a conversation as siftd has it, in every copy of its log, for good. What siftd captures of it after that is new, and is kept: a conversation that goes on, or is resumed, is listed again with that alone. So run `siftd ingest` before you erase one that is still running. The next push takes the erasure to each server that has the conversation, and the next pull to your other machines. On a server, `POST /api/v1/conversations/ID/erase` does the same: whoever may push may erase their own, and whoever has one of the `admin_scopes` under `[serve.auth]` may erase anybody's. Who did it, and the reason they gave, stays on record, and a pull names each conversation that went from the machine by it. A server that gets named projects can erase what it was sent and nothing else, and no server can erase what a machine has yet to capture. Somebody else who has the same conversation keeps theirs, and siftd says who; `GET` on the same address says it before anything is erased, and whether it can be. One that is in the old `siftd.db` alone can be erased after `siftd db import`; siftd never changes that file, and says so when it still holds the text of what you erased.

## Development

```bash
./dev setup          # Setup venv + deps
./dev check          # Lint (ty + ruff) + archpin arch + pytest + Spock specs
./dev check --all    # Include serve, embeddings, and slow lanes
./dev ui             # Build the Sieve web UI in ui/
```

MIT licensed.
