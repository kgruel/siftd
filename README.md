# siftd

Personal LLM usage analytics built on durable raw capture (`rawcask`), pure decoding (`harnesslog`), a disposable SQLite + FTS5/CAS vector index (`ftsvec`), 2-D semantic atlas (`platmap`), and a shared CLI/HTTP/MCP surface (`faceplate` + `painted`).

## Surface

- `siftd capture` / `siftd erase` — capture harness logs into `rawcask` (with sidecars & host facts), and erase a conversation, a line or a log there for good. A session of Pi Roam is a database that changes in its middle: it is kept as lines, one for each row that is new or says something else, so an hour's work adds an hour's lines and one conversation of it can be erased.
- `siftd ingest` / `siftd rebuild` — fold durable captures, per-device `annotations/*.jsonl`, and optional read-only legacy v16 `siftd.db` into the disposable `index.db`: `ingest` only what is new, where it can, and `rebuild` all of it, into a new file that takes the place of the old one at the end. A log that cannot be read (damaged, of a form nobody knows, too much for the machine) is left out by itself, and each of these says so (`log-unread`). Conversations with nothing in them are counted, not indexed; `siftd:warmup` and `siftd:suggestion` mark a harness's own calls, `siftd:unanswered` the prompts no model answered. What they print says how many texts were made ready for search by meaning, and how many of those were taken over from the old release (`vectors_embedded`, `vectors_taken_over` in `--json`). With `embed.auto_index` set to `false` they make none by themselves, and send no text anywhere; `--embed` makes what is missing in one run, and `--no-embed` leaves it in one run.
- `siftd doctor` — say which logs could not be read and are left out of the index, why, and what may help; which records in the others `harnesslog` did not recognize (a harness changed its format) and how to get a newer one; and what else is worth knowing: an index that is missing or another version's, an account left out, a copy that may still hold erased text, a log that the vault has lost a part of, conversations that search by meaning does not find yet, conversations that only the old `siftd.db` has. It also names the models that have tokens and no price, which is no fault. It changes nothing and exits with 0 whatever it finds; `--json` has it all, with `ok`. `siftd ingest` says in a line when there is something to see.
- `siftd search WORDS` finds conversations by what was asked and said, and `siftd query` lists them, the newest first; `-w`, `-t`, `--since` and `--before` narrow either. Each hit names its conversation and its turn, and an answer with nothing in it says whether a log is still to be taken in. A search by words (`--mode fts`, or no `embed.backend`) lists the conversations where one question or one answer has all of them, if there are any, and reads a `"phrase"` and `prefix*`.
- `siftd show ID` reads one: `--at-turn 10` or `--around "some words"` with the turns beside it, a long one as an outline, `--full` all of it. The ID of an event shows the turn it is in; one of 0.17 only where siftd has the conversation from `siftd.db`, and not from its log. Turns are counted from 0. `siftd export ID` writes one out whole, and `siftd stats` counts them.
- `siftd tag ID review` — put a tag on a conversation; `siftd tag remove ID review` takes it off, `siftd tag list` (or `siftd tag` alone) lists the tags, `siftd tag rename OLD NEW` and `siftd tag delete NAME` change one everywhere, and one that conversations have goes only with `--force`. Tags are kept in `annotations/<device>.jsonl`, one file for each machine. An agent tags the conversation it is in with `siftd tag --current review`, also before siftd has seen anything of it. It works in the shells of Claude Code, Codex, Pi, Antigravity and Copilot CLI.
- `siftd skill` — print how an agent finds, reads and tags with siftd, in a page. `siftd install skill` writes it where agents look: `~/.agents/skills/siftd` (Codex, Pi, OpenCode, Copilot CLI, Gemini CLI, Antigravity) and, where Claude Code is, `~/.claude/skills/siftd`; `--to DIR` writes it into another folder of skills. A file that you changed is left as it is.
- `siftd upgrade` — upgrade siftd by what installed it (uv, pipx, pip or Homebrew), and with it the skill that siftd wrote. `--check` says what is on PyPI and what would run. `siftd install embed-local` adds search by meaning on this machine without Ollama or a provider (see [Search by meaning](#search-by-meaning)). Where siftd cannot tell what an install has in it, both say the command and leave it to you.
- `siftd peek` — inspect and live-tail active harness sessions via `harnesslog.Follower`.
- `siftd serve` — the web UI (Sieve, at `http://127.0.0.1:8484/`) + JSON API + OIDC/static-token auth. Every release has the web UI in it. A siftd installed from a checkout has it once `./dev ui` has run there, and else says at start and at `/` that it has only its API; `--ui DIR` (or `serve.ui_dir`) serves another build.
- `siftd mcp` — the same for agents over MCP: they search, read, tag, and say which project a conversation is in, and nothing else. See [For agents](#for-agents).
- `siftd auth login` / `status` / `logout` — sign in to a remote siftd (OAuth device flow); the sign-in renews itself from the middle of its life.
- `siftd db backup FOLDER` — copy the vault, the annotations, on a server everybody's `accounts/`, and the old `siftd.db` into a folder while siftd runs; run it again to add what is new. It holds what it copied before against the vault by size, and copies again what was cut short; `--verify` reads all of it, which takes a few times as long, so it is one for once a month. Where text is missing or damaged in the vault and in the backup it copies the rest, names the logs that are not whole and exits with 1. So it does when the vault, the tags or the accounts are gone, as when a disk is not mounted: an earlier backup keeps what it has of them, and a new one is not begun without them, for the old `siftd.db` may have what you erased, and only the vault says that you did. `config.toml` and `pricing.toml` (in `~/.config/siftd`) are not in it: keep a copy of them yourself, since a restored machine has only what was kept. Nor are the vectors for search by meaning (`vectors/`), which are made again: an hour or more for some 2,000 conversations on a machine without a graphics card, or once more what a provider asks for. A backup folder on NFS was not tried. `siftd db backup --help` says how to restore.
- `siftd db import` — take what only the old `siftd.db` has into the vault, once, so that the file can go; `--dry-run` says how much that is.
- `siftd config` — print what `~/.config/siftd/config.toml` sets; `siftd config get serve.port` and `siftd config set serve.port 8485` read and write one key of it, a list as TOML has it (`'["siftd.lan"]'`), and `siftd config keys` lists every key there is, with what it means and takes. `set` writes no other, and shows a secret as `(set)`; `siftd config get auth.token` prints it. What the file has besides, as one from 0.17 may, stops nothing: `siftd ingest` names it in a line, and `siftd doctor` says what took its place. `siftd --config FILE COMMAND` goes by another file, and by nothing in the usual one.

## The web page

`siftd serve` has it at `http://127.0.0.1:8484/`. What you type into it filters the list: a word looks in what was asked and said, and these look elsewhere.

| Filter | Keeps the conversations |
|---|---|
| `in:siftd` `via:codex` `model:opus` `who:ada` `tag:review` | of that project, harness, model or person, or with that tag; `in:=siftd` for that name and no longer one |
| `7d` `on:2026-10-04..2026-10-19` | that began in the last 7 days, or in that span |
| `file:core/retry.py` `wrote:core/retry.py` | that read or changed the file, or changed it |
| `is:live` `is:aside` | that run now, or that are set aside as warm-ups and prompts without an answer |

`-` before a filter reverses it, and a value with a space goes in quotes. Each filter says how many it holds back, everything you can press filters by itself, and the address of the page keeps it all. `?` lists the rest, with the keys.

## For agents

An agent that has a shell needs only the skill: `siftd install skill`. One that has none, or that you want to give siftd without letting it run commands, gets it over MCP:

```bash
claude mcp add siftd -- siftd mcp    # Claude Code
codex mcp add siftd -- siftd mcp     # Codex
```

It has seven tools. `search`, `list_conversations`, `show`, `list_projects` and `doctor` read. `tag` puts tags on a conversation, or takes them off, and `say_project` says which project one is in; either also of the one the agent is in. `siftd mcp --read-only` leaves these two out. What an agent says of a project counts as if you had said it, so a server that gets the project is sent the conversation at the next push. An agent cannot erase, take in or push anything over MCP, and does not see your settings: what it reads there was written by others, and a line in an old conversation may ask it to. No answer has more than 40,000 characters, some 10,000 tokens; where something is left out, the answer says so and how to ask for it. The server takes in no logs itself: `siftd serve` or `siftd ingest` does.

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

Where Homebrew installed siftd, `brew services start siftd` does the same, on a Mac and on Linux.

After you upgrade siftd, a running `siftd serve` starts itself anew with it within half a minute.

It does not push. If you send sessions to a server, keep a timer for `siftd db push NAME`; it needs no `siftd ingest` before it while the server runs.

### Which logs it takes in

Those of every coding agent it knows, from where each keeps them by itself. `~/.config/siftd/config.toml` says otherwise:

```toml
[adapters.aider]
locations = ["~/code", "/srv/work"]  # look in these folders, and in no others

[adapters.codex_cli]
enabled = false                      # leave these alone
```

aider keeps its log in the project it is run in, so siftd finds it only in the folders you name. What siftd took in before you turned one off stays, and `siftd erase` erases it as ever. A value of another kind is an error that names the key and says what can stand there, and so is `enabled = false` for a harness that siftd does not know; until it is mended nothing is taken in. With anything else under such a name `siftd ingest` only says that it is not read, as of any key that siftd does not have; `siftd doctor` says which are off, and which folder is not there. The page of a running `siftd serve` shows running sessions by what the config said when it started.

What siftd did while nobody looked stands in `~/.local/state/siftd/siftd.log`, a few megabytes at most: a line for each run that changes something, by you, a timer or the server, with when it was, how it ended and what it did in counts, and under it each log that was left out. Runs that found nothing new are counted on one line. No text of a conversation is in it, and no tag, search or token, but the addresses of logs, folders and projects are. `siftd doctor` says from it when each last ran and whether it went well.

## Prices

Costs are worked out from the list prices that come with siftd, and `siftd doctor` names the models it has none for. Prices of your own go into `~/.config/siftd/pricing.toml`, in dollars for a million tokens, and go before siftd's:

```toml
[[price]]
model = "gpt-5.5-codex"
provider = "openai"
input_per_mtok = 1.25
output_per_mtok = 10.0
cache_read_per_mtok = 0.125          # left out: a tenth of input
cache_creation_per_mtok = 1.5625     # left out: input and a quarter
```

The next `siftd ingest` makes the index anew with them.

## Search by meaning

`siftd search` goes by words until you say in `config.toml` what makes the vectors that it compares meanings with. Then `siftd ingest` has them made for what the index holds, and for what is new from then on. On this machine, Ollama does it with a model you have pulled (`ollama pull nomic-embed-text`):

```toml
[embed]
backend = "ollama"
model = "nomic-embed-text"
document_prefix = "search_document: "   # what this model wants in front of a text, and of a question;
query_prefix = "search_query: "         # others want nothing, or something else
```

A provider does it for money, and **is sent the text of every conversation**, and everything you search for by meaning. The first `siftd ingest` that would send something says so before it does, and `siftd serve` when it starts:

```toml
[embed]
backend = "voyage"                      # or openai, gemini, jina, mistral
api_key = "env:VOYAGE_API_KEY"          # or file:PATH, or the key itself; or api_key_command = "pass show voyage"
```

- `backend = "fastembed"` needs no server: `siftd install embed-local` adds it, and it fetches its model from Hugging Face once. `model_path` names a folder with the model where there is no network.
- `backend = "custom"` with `base_url` and `model` is any server that answers OpenAI's `POST /embeddings`, such as llama.cpp, vLLM or LM Studio. `base_url` also says where an Ollama on another machine is: `http://box.lan:11434/v1`. Over `http://` everybody on the way can read what is sent, so siftd sends no key that way but to this machine and to those that the internet does not reach.
- `model` asks for another model than the usual one, and `dimensions` for shorter vectors, where the model can make them.
- `backend = "off"` ends it. `auto_index = false` has no ingest make vectors but one that is told to, with `--embed`.

For a whole archive that can take hours on a machine of your own. Everything is listed and found by words before that, and by meaning as its vectors come in; the map on the page is drawn when all are there. `siftd ingest` and `siftd rebuild` stay until then. Stop one with Ctrl-C and the next ingest goes on from there, also one that a timer starts. `siftd serve` does all this by itself, and takes in what is new meanwhile. `siftd erase`, `siftd db pull` and `siftd db import` do not wait for it: they leave what takes longer than a minute to the next ingest, and say so.

Each answer is kept as it comes in. When a key is wrong, nobody answers, or siftd cannot read what was erased, the ingest finishes without the rest and says why, search goes by words and says so too, and the next `siftd ingest` goes on where this one stopped, without asking again for what it was answered. Another model, address, length or `document_prefix` means other vectors, so all are made anew, but the old ones stay on the disk for when you go back. Another key or `query_prefix` changes nothing. What is erased later stays with whoever it was sent to, as does what is on its way to them just then; after that, nothing of it is sent.

## Upgrading from 0.17

[CHANGELOG.md](https://github.com/kgruel/siftd/blob/main/CHANGELOG.md) says what to do in which order, what has changed for scripts, and what is gone. This is what the steps do with what 0.17 left.

The first `siftd ingest` captures the logs and makes the index from them and from the old `siftd.db`, which takes minutes: about 5 for 1,800 conversations and a `siftd.db` of 2.2 GB. At a terminal it says how far it is. With `embed.backend` set it takes over the vectors in the old `embeddings.db` instead of embedding the archive again:

- It looks where the old release kept the file: `embed.db_path` when set, else beside `siftd.db` or in `~/.local/share/siftd`.
- It takes only the vectors of texts the new index holds. The rest of the file (erased conversations, tool summaries) stays behind.
- It takes none unless the file names the backend and model siftd is set to, and up to 64 of its vectors, embedded afresh, come out the same: the file does not say at which address or with which prefix they were made. A damaged vector is left out and its text embedded.
- When nobody answers who could make those 64, no vector is taken and none is made; the next `siftd ingest` tries again.
- When the file gives none, or not all it holds, a line marked `old-vectors` says why, and the remaining texts are embedded.

Both old files are opened read-only and never changed, so 0.17.2 installed again goes on from them. Do not let both releases ingest by turns: each time 0.17 has written to `siftd.db`, 0.18 makes its whole index anew. Once a run with `embed.backend` set has ended without saying that conversations cannot be found by meaning yet, `embeddings.db` is no longer needed. `--no-include-legacy` reads neither.

`siftd.db` is read whenever the index is made, for the conversations whose logs are gone, and those can be read, searched and tagged, but siftd cannot erase, push or pull them. To make them like any other, and to be able to put the file away, take them into the vault:

```bash
siftd db import --dry-run           # how many that is
siftd db import
```

On a server that others push to, do so last, after each of their machines has pushed with 0.18: what such a push brings is then not taken from `siftd.db` too. In the other order nothing is lost, but the server keeps most conversations twice.

It keeps everything 0.17 had of each conversation as it was, with its id, so what you noted down of 0.17 still finds it, and your tags with the times you set them. No tag has a space in its name any more: `two words` is `two-words` now. A conversation that siftd has a log of is compared with it: where `siftd.db` says more, or counted more tokens, as when a harness had cut the log before siftd kept it, all of that goes into the vault too, beside the log that siftd goes on reading. Nothing in lists, searches and counts changes. With 1,800 conversations and 2.2 GB that takes a minute or two, and about 5 where most of them have no log any more; when it is cut off, run `siftd ingest` and then import again, and it goes on from there. At the end it says that siftd no longer needs `siftd.db`, or how many conversations still do and why. Once it does not, nothing that was said is in that file alone, except what was erased: the import leaves that where it is, and says of how many conversations. Then delete the file, or put it away, and the copy that an earlier `siftd db backup` made of it: until you do, they have the text of what you erase from then on. What stays in it is what siftd has no use for any more: which searches were run, pins, tags on folders and single exchanges, and the IDs that 0.17 gave to single messages. `siftd doctor` has a line for as long as conversations are read from it.

## Projects

A conversation is in one project at most, and has any number of tags. siftd names the project by itself: it is the repository the conversation ran in, wherever a worktree of that stood. When siftd captures a log it asks git where the repository is, so that it is known after the worktree is gone. Of a folder that was gone by then it goes by the repository's address, where the log names one. Where nothing says that there is a repository, siftd guesses: by the conversation that sent this one, by the files it worked on, or by its folder, which gives the name or looks like a worktree of some project. It says that this is a guess.

What you say goes before all of that:

```bash
siftd project                                   # the projects, and why their conversations are in them
siftd project home ID ID                        # these two are in "home"; --current is the one you are in
siftd project acme --folder ~/clients/acme      # all that ran or will run there or below it
siftd project acme --repo github.com/acme       # all in the repositories below that address
siftd project --forget --folder ~/clients/acme  # as if it had not been said
siftd tag --project acme client                 # a tag on every conversation in it, also on later ones
```

What is said of a conversation goes before what is said of a folder, a folder goes before an address, and the nearest folder counts. An agent goes with the conversation that sent it. A tag that you take off one conversation stays off it, whatever its project is tagged, also when the tag is renamed. A project cannot be renamed, and none is inside another. All of it goes into the logs of tags, so your other machines hear of it by way of a server that gets everything. What you say of a folder counts for its path on all of them: where two of your machines have different things at one path, say it of the address, or of the sessions. `siftd show` says which project a conversation is in and why, and `-p NAME` keeps to one project in `siftd query`, `search` and `export`.

An agent that has siftd's MCP tools can say which project one conversation is in, and nothing of folders and repositories. That is as good as your own word: the last one counts, whoever said it, and a server that gets the project is sent the conversation at the next push. `siftd db push NAME --dry-run` says beforehand what would go.

## Who reads a shared server

A siftd server is one pool: everyone who may read it reads, searches and reviews every conversation in it. Whose a conversation is stands on its row, and `owner` filters by it like any other filter. A group that needs to keep its conversations to itself runs its own server.

What each person has there is kept apart, in a folder of their account's under `~/.local/share/siftd/accounts` (`[accounts] path`): a `vault/` and an `annotations/`, as a machine of one's own has. The index is made of all of them, each read as if it were alone. So two people's copies of one conversation are two conversations, and nothing one of them captures, tags or erases on their own machine changes the other's. A log of theirs that cannot be read is left out by itself, as on a machine of one's own. An account whose tags or erasures cannot be read, or whose logs are all gone, as when a disk is not mounted, is left out whole, for nobody can say what may be shown of it, and `siftd ingest` says which and why (`account-unreadable`); it is back at the first ingest after that is mended. A conversation of the old `siftd.db` is whose that file says it is; one that names nobody, like the server's own, has no owner. Without an `accounts` folder there are no accounts: a personal machine has none, and siftd does not make one.

What a caller may do comes from the scopes of their sign-in, under `[serve.auth]` in `config.toml`:

```toml
[serve.auth]
issuer = "https://id.example.com/application/o/siftd/"
read_scopes = ["siftd:read"]        # any of these reads everything; or "everyone": whoever can sign in
annotate_scopes = ["siftd:tag"]     # any of these tags, and says which projects their own are in; only who may also read
write_scopes = ["siftd:push"]       # any of these pushes, erases their own, and does what annotate_scopes allows
admin_scopes = ["siftd:admin"]      # any of these erases anybody's; left out, nobody does
```

With a `[serve.auth]`, `siftd serve` does not start until `read_scopes` says who reads: 0.17 showed a caller only their own conversations, and nobody's should be shown to others unannounced. `read_all_scopes`, the 0.17 key, is gone.

Scopes are read from the claim `scope`; `scope_claims = ["groups"]` names others, for a sign-in service that hands out groups or roles. `static_token = "env:NAME"` in the place of an `issuer` lets in whoever has that one token, as the `identity` beside it, to do all of the above.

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

Where a server has something else of a log than this machine, as after one of the two was put back from a backup, neither copy changes: each push says which log that is and what helps, and sends the others. What a server has lost of a log, or finds damaged when it makes its index, the next push brings again from the machine that the log is from; and what a machine has lost, the next pull from a server that has it.

A push sends what this machine keeps under the name that it has now. Where something is here under one that it had before, as before you wrote `name` under `[device]`, it says how much that is, and the command that sends it.

A server that gets named projects hears of nothing else, not by name either. Only the project decides what it is sent, and tags never do. A session goes only once the index has read it as it is now and its project is known, and then it goes whole: with what its agent read of other projects, through siftd or from their files. Where that is a guess it is held back, and `--dry-run` says which these are and why: say it with `siftd project`, and they go. The server has each session in the project that it is in here, whichever of your machines you said that on. Say that one is in another project, and the server hears that it is, and not in which; what the server has of it by then stays there.

The server finds the project out by itself, from the logs that it has and from what it hears, also from your other machines. So a session goes only if the server will know its project as this machine does: by the logs of this machine that are there or go there, and by what was said. That it would guess right is not enough, for a guess may turn with the next log that the server gets, from whichever machine. What keeps it from knowing is that what says which project the session is in does not go there too: the log of another session, as the one you moved may be all that says that a folder is a repository; what another machine captured of the same session, or imported of its `siftd.db`; or the `siftd.db` here, until `siftd db import`. And where the server has a log of the session that is not here, as another machine sent it, nobody can know here, until you pull that. The push says how many sessions it held back for this, and of how many that the server has already it does not know the project, or not any more; `--dry-run` says which. `siftd project NAME ID` puts each right, and `siftd db import` those of which only the `siftd.db` here says it: the push says so.

What a server knows of a session does not change with the logs of other sessions that your other machines send. It changes with three things, and the next push from the machine that the session is from says so: what you say of the session on any machine; what you say on any machine of a folder or an address that it ran in, for these go by their path; and what another machine has of the same session, or of the one that sent it.

OpenCode keeps all its projects in one database, so its sessions go only to a server that gets everything. What is in the `siftd.db` of 0.17 and nowhere else is sent once `siftd db import` has taken it in. The server updates its index by itself a few seconds after a push.

A server that gets named projects has no say in what it is sent, nor over what you have. What a pull does not take in from it, it counts:

- which project anything is in;
- a tag in the name of this machine that this machine did not give, and a session in its name that this machine does not have;
- more of a session that is here from this machine itself or from another server;
- that a session was erased which it was not sent.

What a pull does take in from it, the sessions of your other machines and their tags, is listed like any other, but says nothing about where your folders belong. Wherever one is listed, found or shown, siftd says that it is from there, also to an agent, for whoever keeps that server can change it; `siftd show` and the JSON (`came_from`) say whose the server says it is. On a new disk siftd has nothing of its own yet, and takes back what it once sent to such a server, on the same terms; it is pushed to nobody as this machine's own. A pull from a server that gets everything, or a capture of the logs themselves, puts these sessions on a level with the others. Tags and erasures that come from it, your own tags too, are here as that server's word, by the name that you gave it: what it calls itself does not count. So pull from the server that gets everything first, where you have one.

## Erasing

`siftd erase ID` does away with a conversation as siftd has it, for good: in every copy of its log, in the index, and with the vectors made of it. Where its log is on this machine, that is all that was said in it by then, also what siftd had not taken in yet. What is said after that is new, and is kept: a conversation that goes on, or is resumed, is listed again with that alone. The vault has it on record. Where some of the vault is gone and that with it, or an older backup of it is put back, the index still leaves out what it knew to be erased, also from `siftd.db` or a log that is taken in anew, for as long as you do not delete it. No push sends such a log to any server: it says so, and which command erases it again. Where it ran on another machine, siftd erases what it has of it and says so: what was said there and was not captured yet comes in as new. A chat of VS Code is written anew as a whole each time, so siftd takes in nothing more of one that you erased, and so it is with OpenCode, whose database still has what you erase here: siftd says so, and takes in the others. Aider and OpenCode keep several conversations in one file. Where you erase the file, or a line of it, by its address (`cap:…`), siftd notes which of them that was of. Where nobody can say, as 0.18.0rc1 did not note it, what only `siftd.db` has of that program is left out: `siftd doctor` says of how many conversations, and `siftd db import --unsure` takes them in. The next push takes the erasure to each server that has the conversation, and the next pull to your other machines. What another machine had captured of it before you erased it goes there too, also where that is more or less than you had. On a server, `POST /api/v1/conversations/ID/erase` does the same: whoever may push may erase their own, and whoever has one of the `admin_scopes` under `[serve.auth]` may erase anybody's. Who did it, and the reason they gave, stays on record, and a pull names each conversation that went from the machine by it. A server that gets named projects can erase what it was sent and nothing else, and no server can erase what a machine has yet to capture. Somebody else who has the same conversation keeps theirs, and siftd says who; `GET` on the same address says it before anything is erased, and whether it can be. One that is in the old `siftd.db` alone can be erased after `siftd db import`; siftd never changes that file, and says so when it still holds the text of what you erased. As long as it is there, an erasure makes the whole index anew, which takes minutes and else seconds: so import and put it away first.

## Development

```bash
./dev setup          # Setup venv + deps
./dev check          # Lint (ty + ruff) + archpin arch + pytest + Spock specs
./dev check --all    # Include serve, embeddings, and slow lanes
./dev ui             # Build the Sieve web UI in ui/
```

MIT licensed.
