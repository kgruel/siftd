# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Upgrading

- **A shared server is one pool: whoever may read, reads everything. Say who, before you start 0.18.** Up to 0.17 a caller who signed in saw only their own conversations, unless `read_all_scopes` let them see everyone's. That mode is gone. With a `[serve.auth]` in its config, `siftd serve` refuses to start until `read_scopes` is set: to a list of scopes, any of which lets a caller read every conversation on the server (`read_scopes = ["siftd:read"]`), or to `read_scopes = "everyone"`, which lets in whoever can sign in. Delete `read_all_scopes`; the scopes it listed are the ones to start from. Before you do, tell the people whose conversations are there: what they pushed for themselves can now be read by every reader. A group that needs privacy runs its own server. See [Who reads a shared server](README.md#who-reads-a-shared-server).
- **With sign-in on, a server shows the sessions running on its own machine only when the config says `serve.live = true`.** That shows every one of them as it runs, also in projects nobody pushed, to whoever may read. Standing on loopback, as behind a reverse proxy, no longer turns it on. Without sign-in nothing changes, and `serve.live = false` still turns it off everywhere.
- **A server with sign-in needs a name of its own that stays:** `name = "homelab"` under `[device]`, or `SIFTD_DEVICE`. What is tagged and erased on it is kept under that name, and the host name of a container changes with every new one. `siftd serve` does not start without it, and says what to write.
- **A server without sign-in answers only to names that it knows:** `localhost`, any address, the machine's own host name and the `--host` it was given. One that is reached by another name, through a proxy say, needs it in the config, `hosts = ["siftd.lan"]` under `[serve]`, and until then answers 403 and says so. A page of another site may link to it, but changes nothing on it and loads nothing of it.
- **Say what each server gets before you push to it.** `siftd db push NAME` sends nothing until `[sync.remotes.NAME]` has `push = "everything"`, or a list of projects by name, `push = ["siftd", "notes"]`; without it, it fails and says what to write. A timer that pushes fails the same way. The `filters` of 0.17 are not read: a server that still has them is refused until they are gone. `path` must be an `http(s)` address, since siftd no longer goes over SSH or to a file. Upgrade the server first: 0.17 does not speak this exchange, and a machine on 0.17 that pushes to 0.18 is told to upgrade and sends nothing.
- The global `--owner` is gone. `siftd query --owner NAME` and `siftd search --owner NAME` filter by it. Whose a conversation is comes from the account it is kept under (below); without accounts nobody is recorded, and the owners an old `siftd.db` names are not read.
- The next `siftd ingest` rebuilds the index in full, once: projects are named, runs are tagged and empty conversations are left out by the new rules below.
- An index written by an older version of siftd says so. Every command and API route that reads it, and a tag written to it, fails with `index was written by another version of siftd; run 'siftd ingest' to make it anew` (503 from `siftd serve`) and changes nothing, where it said `no such column`. `siftd ingest` or `siftd rebuild` makes it anew, and `GET /api/v1/health` still answers, with `migration_pending: true`.
- An index that a newer siftd made is left as it is. Where two versions share an archive, a server that has been running since before an upgrade say, the older one's `siftd ingest`, `siftd tag` and `siftd erase` fail with `the index was made with a newer siftd (0.18.1, and this is 0.18.0)` and say what to do, instead of making the index anew in the older form, in turns with the newer one. Only `siftd rebuild` does that, and says so. A server that meets such an index answers 503 with `restart siftd serve` and `"kind": "newer_index"`; its log says it once, and `GET /api/v1/health` has it as `restart`.
- `GET /api/v1/conversations?shape=columns` is version 5. `project` is a column of the conversations, as two in one folder may be in two projects, and `project_by` says by what each is known; `owner` and `remote` say of each folder of `workspace` whose it is and its git remote, and a path that two people have is there once for each. A web UI and a siftd of different versions say so and ask for a reload.
- **The vectors of the old release come along.** The first `siftd rebuild` or `siftd ingest` takes them from the old `embeddings.db` (read-only) for every text the new index holds, and embeds only the rest; what it prints says how many of each (`vectors_embedded`, `vectors_taken_over` in `--json`). It takes none when the file was made with another backend or model than `embed.*` names, or when a sample of its vectors embedded afresh comes out different, and says so. Once that has run with `embed.backend` set, `embeddings.db` is no longer needed. See [Upgrading from 0.17](README.md#upgrading-from-017).
- **Run `siftd db import` once, after the first `siftd ingest`.** Until then the conversations whose logs are gone are read from the old `siftd.db` at every rebuild, and cannot be erased, pushed or pulled. After it they are like any other, and `siftd.db` can be deleted or put away.

### Added

- `siftd skill` prints, in a page, how an agent finds, reads and tags with siftd. `siftd install skill` writes that page where agents look for skills: `~/.agents/skills/siftd`, which Codex, Pi, OpenCode, Copilot CLI, Gemini CLI and Antigravity read, and `~/.claude/skills/siftd` where Claude Code is; `--to DIR` writes it into another folder. It is one file, without hooks and slash commands. siftd replaces what a siftd wrote, that of 0.17 too, and leaves a file that somebody changed. The plugin of 0.17 (`siftd install plugin`) is gone: remove it, as its hooks call commands that are not there any more.
- `siftd upgrade` upgrades siftd by what installed it: uv, pipx, pip in an environment of its own, or Homebrew. It keeps `embed-local`, and brings the skill that siftd wrote up to date. `siftd upgrade --check` says which version is on PyPI and what would run. Where siftd is held at a version, runs from a checkout, or is in somebody's project, it says the command and does not run it. siftd never looks for updates by itself. `siftd --version` names the version of harnesslog too, which decides what of the logs is understood.
- `siftd install embed-local` adds what search by meaning needs to run on this machine without Ollama. It is the only extra there is: `siftd install` has no `serve`, `mcp` and `embed` any more, since the first two are in every install and the third was the old name of this one.
- `siftd ingest` and `siftd rebuild` say on stderr, before they make the whole index, that they will and why: there is none yet, another version of siftd or of harnesslog made it, prices or the settings of search by meaning have changed, the vault or the folder of accounts is another, `siftd.db` is not as it was, or too many logs changed to take them one by one. Where `siftd.db` is read for it, they say that it stays as it is, and after the first time what to do with it (`siftd db import`). Nothing of this is in `--json` or `--quiet` output, and an ordinary ingest says nothing new.
- `siftd project` says which project conversations are in, where siftd does not know or you know better. `siftd project NAME ID...` says it of conversations and `--current` of the one the command runs in; `--folder PATH` of every conversation that ran or will run in a folder or below it, and `--repo ADDRESS` of all in a repository, or in all of `github.com/acme`. `--forget` with the same takes it back. The nearest wins: the conversation, the folders over it, the address, and then what siftd finds by itself. Without more, `siftd project` lists the projects: how many conversations each has, by what they are known to be in it, its tags, and what is in it. `siftd show` says the project and why, and `siftd query`, `search` and `export` take `-p NAME`. An MCP client reads the list with the tool `project`, and cannot say anything of it.
- `GET /api/v1/projects` lists the projects as `siftd project` does, and three routes say what that says: `POST /api/v1/projects/conversations` (`{"conversations": [ID, ...], "project": NAME}`), `/places` (`{"folder": PATH, "project": NAME}`, or with `"repository": ADDRESS`), and `/tags` (`{"project": NAME, "tags": [TAG, ...], "action": "apply"}`, or `"remove"`). `"project": null` takes back what was said in the first two. On a server with sign-in whoever may tag says it, of their own conversations and nobody else's, also as an admin; what they say of a folder or an address is about their own that ran there. `may.project` in `GET /api/v1/me` says it (`any`, `own` or `none`). The answer comes when the index has it.
- `siftd tag --project NAME TAG` tags a project, and with it every conversation in it, also those that come later. One that you take the tag off by itself goes without it.
- siftd asks git where the repository of a conversation's folder is when it captures the log, for every harness whose logs say a folder but OpenCode, which keeps all folders in one file. So a conversation in a worktree is in its project also when the worktree stood somewhere else and is gone. The address of the remote is kept without the user name, password or token in it.
- Where nothing says which repository a conversation ran in, siftd guesses its project: that of the conversation that sent it, that of most files it worked on, or the name of its folder, but for a home folder, one for things that pass, and one that repositories are kept in. A folder that is called what a worktree would be (`code/.worktrees/siftd/old`) is a guess too, unless the log or git says that a repository was there. `project_by` says of each conversation whether its project was `said`, is that of a `place`, or of the `repository`, or is a guess (`sender`, `files`, `folder`, `elsewhere`), and `project_from` names the folder, the address or the conversation that decided it.
- siftd keeps the sessions of Pi Roam (Earendil's server where people and agents work together; not the Pi CLI): each agent and each fork is a conversation of its own, linked to the one it came from, and only what a person typed counts as theirs. Such a session is a database, and a copy of it at every ingest would add up to many times its size. siftd keeps it as lines instead, one for each row that is new or says something else, and reads it without a lock while it runs. `siftd erase` takes one conversation out and leaves the others of the session; a row that changes after that is kept as new. A database that cannot be read, or that a newer Pi Roam wrote, is named (`log-not-captured`) and stops no other capture; `siftd capture --path` on it says why. Pi Roam has no command that opens a session, so there is none to copy. It does not tell its agents' commands which conversation they are in, so `siftd tag --current` does not work there. A running session is shown as it grows, without whose turn it is.
- `siftd doctor` is a small command now. It says first which of your logs could not be read at all, why, and what may help (below). Then, as harnesses change their log format without telling anyone, which records in the others harnesslog did not recognize: of each harness which kind, how many, in how many logs, since when, and the address of the first; and how to get a newer harnesslog. Then which logs a part of is gone from the vault, which an ingest does not notice, and that a backup may have it. Then whether the index is missing or another version's, and what an ingest says once and is gone with its output: an account that is left out, a copy that may still hold erased text, a folder that is no account's. Last, the models it has no price for, with the conversations and tokens of each, how old the newest price is, and that your own prices go in `~/.config/siftd/pricing.toml`; that is no fault, and `ok` does not count it. It gives the name of a kind of record and never what a record says. It writes nothing, opens no connection and exits with 0 whatever it finds; `--json` has it all, with `ok`. `siftd ingest` and `siftd rebuild` add a line when there are such records (`not-recognized`) and count them (`not_recognized`).
- `siftd tag --current -t review` tags the conversation that the command runs in, and says which that is. It goes by the id that Claude Code, Codex, Pi, Antigravity and Copilot CLI give their agents' commands, so it needs no hook and no `siftd register`, and it works before the conversation is indexed: the tag is on it as soon as it is. `-a remove` takes a tag off the same way. An agent that another one sent out tags the conversation that sent it. OpenCode and Gemini CLI give their commands no id; there it fails and says so. Where one harness was started from another, the inner one's conversation is tagged. When siftd cannot tell which is the inner one (always on a Mac, and in Codex's sandbox), it tags nothing and names both.
- `siftd db push NAME` sends a siftd server what this machine captured, tagged and erased and the server does not have, and `siftd db pull NAME` brings back what the server holds of yours, from all your machines. What goes over is the end of each log and the pieces of text it names, so a push with nothing new takes a second and one that was cut off goes on where it stopped. An erasure goes everywhere: what you erase on one machine is erased on every server you push to and, at their next pull, on your other machines, and `siftd db pull` names each conversation that went by it. No erasure from elsewhere holds for what a machine has yet to capture.
- A server can be meant to hold some projects only. It gets their sessions with their tags and erasures, and hears nothing of any other: not a name, a tag or an erasure, and of a session that moved to another project only that it is no longer said to be in this one. A session whose project is a guess is held back: `siftd db push NAME --dry-run` says which these are and by what each is guessed, besides what would go, with the folders and git remotes that each project name stands for. Such a server cannot widen what it is sent, nor speak for your machine: `siftd db pull` leaves out what it says of projects, what it says in the name of a machine that has sessions of its own, what it adds to a session that is here from elsewhere, and that something was erased which it was not sent, and says how much that was. What does come from it is listed, comes after every other copy of the same session, says nothing about where your folders belong, and is pushed to nobody; `siftd show` names the server and the machine that it says the session is of (`came_from` in the JSON).
- Each server can have a sign-in of its own, `[sync.remotes.NAME.auth]` with `token`, `token_command`, or `issuer` and `client_id`; `siftd auth login NAME` signs in to it. A token goes only to the server it is for: `[auth]` serves one server that has none of its own, and with a second one siftd asks for a table.
- `siftd serve` updates its index by itself after a push, in a process of its own, and several pushes at once together.
- `siftd serve` on your own machine takes in its logs by itself, when it starts and every 5 minutes, so nobody has to run `siftd ingest` or keep a timer for it. `--ingest-every MINUTES`, or `serve.ingest_every`, says how often, and 0 turns it off. It is off unless you give it a number on a server with sign-in, for a backup, and when the command line names a store, such as `--vault`, or a config with `--config`. What fails is said once in the server's log, and again when it goes well. It does not push: keep a timer for `siftd db push`. The README has a systemd unit that runs it whenever you are logged in.
- siftd keeps a small log of what it did, `~/.local/state/siftd/siftd.log`, for whoever finds in the morning that something went wrong at night. Each run that changes something is a line, whoever started it (a person, a timer, an agent over MCP, or `siftd serve`): when, which siftd, how long, how it ended, and what it did in counts. So is each push that a server took in, with whose it was. Under it stand its warnings and every log that was left out, each once. Runs that find nothing new one after the other are counted on one line. It holds counts, addresses and kinds of errors, and never what a conversation, a tag, a search or a token says. It is readable by you alone and takes 3 MB at most. A log that cannot be written stops nothing. `siftd doctor` says from it when each kind of run last went, and how (`last_runs` in `--json`).
- `siftd ingest` and `siftd rebuild` say in `--json` how many logs they read (`logs_read`), a capture how many had something new (`new`), and the remainders `log-unread` and `log-not-captured` name every log (`ids`), where the line names five.
- `siftd serve` starts itself anew when siftd was upgraded in its place, some seconds after. Whoever is being answered still gets the whole answer, and a siftd that does not start with the same command line is not started: the log then says to restart it. It keeps its process, so systemd, launchd and a terminal see one server that goes on.
- A log that cannot be read is left out of the index by itself, and never without a word. Each `siftd ingest` and `siftd rebuild` names it with its address and what became of the reading (`log-unread`), and exits with 0; `siftd doctor` says what may help and how to erase it, and `GET /api/v1/health` how many a server is without (`logs_left_out`). That may be one that harnesslog makes no sense of, whose text is damaged or missing in the vault, that needs more memory than half the machine's, that takes too long, or that says again what so many others do that together they come to far more than is stored of them. What `siftd.db` or another copy has of its conversation is shown in its place, unless something was erased from it: that may still be said there. It is read again once it changes, with another siftd or harnesslog, and by `siftd rebuild`. A log that cannot even be captured is named the same way (`log-not-captured`), and keeps no other from it.
- `siftd erase` takes a conversation by its id, as `siftd show` does, and erases every copy of its log for good; `cap:` addresses work as before, and what one names is out of lists and searches at once too. `--agents` erases the agents it sent too, and it asks where there are any, because they were told what the conversation said. On a server whoever may push may erase their own conversations, and an admin anybody's: `[serve.auth] admin_scopes`, which nobody holds until it is set. `POST /api/v1/conversations/{id}/erase` does it `GET` on it says first what that would meet (the agents, who else keeps the conversation, what stands in the way), and `GET /api/v1/me` says who one is and what one may do. What siftd captures of a conversation after it was erased is kept. The record says who erased and why, and so does `siftd db pull` when it takes the conversation off a machine. A `siftd rebuild` that began before an erasure and ends after it does not bring the conversation back. What siftd cannot erase it leaves whole and says why: one that is only in the database of 0.17, before `siftd db import`, and one that its harness keeps in a file with others (Aider, OpenCode).
- `siftd db import` takes into the vault what only the old `siftd.db` has: the conversations whose logs are gone, whole and as 0.17 had them, the ids by which it knew the others and the git remote of their folder, and the tags with the times they were set. It compares each of those others with its log, message by message, and where `siftd.db` says more, all it has goes in beside the log; siftd still reads the log. On a server with accounts each goes to whoever's it is. Nothing in lists, searches and counts changes. From then on those conversations are erased, pushed, pulled and backed up like any other. A log that turns up later comes before what was imported. What you erase does not come back out of `siftd.db`, and what the conversation says after that is listed, as with any other. The command only reads that file. Cut off, it goes on after a `siftd ingest`, and it can be run again when 0.17 went on. It says at the end whether siftd still needs `siftd.db`, which it does while one message or tool call is there alone, also one in the words of another, and of how many conversations it still has something that was erased; `--dry-run` says what it would do. `siftd doctor` names it for as long as conversations are read from `siftd.db`.
- A server keeps what several people have on it apart, and indexes it as one pool. Each account has a folder under `~/.local/share/siftd/accounts` (`[accounts] path`, `--accounts`) with a `vault/` and an `annotations/` of its own; the folder is named after the account, with capitals and unusual characters spelled out (`Ada Lovelace` is `^ada%20^lovelace`), and one that is no account's is reported and not read. The index holds of each account exactly what an index over that account alone would. Two people's copies of one conversation are two conversations, with an ID each; the ID it has on somebody's own machine still finds theirs. An erasure, a tag, a parent and a project's name reach no further than the account they are in. `siftd ingest` takes in an account that is new without making the index anew, and lets go of one whose folder is gone. An account whose tags or erasures cannot be read, or whose folder siftd may not open, stops nobody else's: nothing of it is in the index until it is mended, and `siftd ingest` and `siftd rebuild` name it and say where the damage is (`account-unreadable`). On such a server a conversation of the old `siftd.db` is of whomever that file names. A machine without the folder is as it was, and nothing in siftd makes or fills one yet.
- `owner` says whose it is on `GET /api/v1/conversations/{id}` and on each row of `/api/v1/workspaces` too, where somebody is recorded. A folder is one account's: a path that two people have is two rows, each with its own project and git remote.
- On a server with accounts, a tag set through it is kept with whoever's conversation it is, in the server's own log there, and says who set it; what a person's own machines say in theirs is by that person.
- The atlas in the web UI has the days under it. Drag across them to light only the conversations of that span, and drag the span to slide it; `PLAY` moves it on by itself, or, with no span, fills the map from the first day. The span is the filter anybody can type (`on:2026-10-04..2026-10-19`).
- The web UI's list has a head: how it is ordered, with `BEST` and `NEWEST` where there is a choice, and its columns' names over the columns. A filter's plate sets a long name on two lines before it cuts it, so `claude-opus-5` and `claude-opus-5-5` read apart. The help is in groups, with the keys in sight as it opens; an empty pan offers each filter that lets something through, once removed, as a key; siftd's own tags are said in words (`searched siftd`); and a date before the last of its name has its whole year (`9 Nov 2025`).
- The web UI in `ui/` speaks one plain vocabulary: a filter, a project, a harness, a conversation, its turns, a batch, what a filter holds back, what is set aside. What you type (`in:`, `via:`, `by:`) and every address are as they were. `?` says it in one line: anything you can see, you can filter by.
- A word written slowly into the web UI's filter no longer says `Nothing got through` halfway: one that looks finished and is in nothing (`refre`) is the beginning of any word that goes on from it. The reader keeps the indentation of code, and the atlas's list of places has room for counts of four and five digits. What is typed is drawn as Return will leave it: with 1,200 conversations or fewer, a dot for each and not a horizon with the dearest over it.
- The web UI sets noise aside: conversations tagged `siftd:warmup`, `siftd:suggestion` or `siftd:unanswered` stay out of the list, the picture and every count of what is kept, and are always counted themselves (`4,227 SET ASIDE`, a key that shows them). A sift that would keep some says how many (`+3 SET ASIDE`). `is:aside` keeps those alone, and `tag:siftd:warmup` one kind of them.
- A conversation in the web UI is read at once: its head is a title, one line of facts and one row of keys, and the first words begin some 120 px higher. `RESUME` leads. A key with nothing to show is not drawn; the calls by kind stand behind `BY KIND`, and in a narrow window `MORE` has them with `FILES`, `RELATED`, `SWARM`, `REF` and `EXPORT .MD`. The turns at the start in which nobody said anything are one line that opens, and what was pasted into a prompt is headed `PASTED`, without its tag. What runs now stands in the list's columns, with its model.
- A line of the web UI keeps exactly what it counts. `=` after the colon asks for a name to the letter, capitals and all (`model:=claude-opus-5`, `in:=siftd`, `#=review`), and is what every share, column, suggestion and tag key writes; typed without it, a filter is part of a name as before, and every old address keeps what it kept. Counts are written with their commas from 1,000.
- `GET /api/v1/conversations?visible=remote` adds the folder's git remote as `git_remote`, where it has one; `/api/v1/live` gives it too.
- The web UI in `ui/` shows and counts a project by the name siftd gives it. `in:siftd` keeps its worktrees and the folders inside it, `in:my-branch` still finds the one, and `in:` finds a folder by its git remote too (`in:kgruel/siftd`). The full path stays in the reader's head and in the list of what a filter holds back. A page that is newer than the siftd that serves it, or older, says so.
- The web UI in `ui/` takes a project as the conversation's own: two that ran in one folder may be in two, and one may be in none. Those stand as `no project` in the list, in `WHERE` and in the assay, and `-has:project` keeps them (`has:project` the others). The reader says on hover by what a project is known, dots one under where siftd guesses, and shows the folder of a conversation that has none. Tags that come with the project stand last, after `from siftd`; taking one off takes it off that conversation alone.
- A project is called by its own name on every surface. The server decides it once for each conversation and sends it as `project` beside the `workspace` path: in lists, search results, conversation and event detail, `/api/v1/live` and the atlas; `/api/v1/workspaces` has the `projects` of each folder, with how many conversations each. A worktree is its project's (`.claude/worktrees`, `.worktrees/<repo>/<branch>` and a repository's own `.worktrees`, `.subtask/workspaces`), and a folder inside a repository whose remote's name is in its path is that repository's: 3,569 conversations shown as `-Users-kaygee-Code-siftd--7` are `siftd`. Clones, forks and mirrors with one name are one project. `GET /api/v1/stats` counts them (`counts.projects`) and names the ten largest (`top_projects`).
- `siftd:warmup`, `siftd:suggestion` and `siftd:unanswered` are put on by the index, as `siftd:derivative` is, and a conversation has one of them at most. The first two are a harness's own calls, answered or not: the prompt `Warmup`, or Claude Code's request for a guess at the next prompt, and nothing else, without a tool call. The third is any other prompt that no model answered and that led to no tool call; an API error or an expired login in the reply's place is no answer. Taken off by hand, they stay off.
- `siftd db backup FOLDER` copies the captured logs, the tags and the database of 0.17 and earlier into a folder while siftd keeps running. A second backup into the folder adds only what is new, and text erased since then leaves the backup too. It never shortens a log it holds, and it refuses a folder that is not a siftd backup. 0.17 wrote one SQLite file, so a job that expects a file has to change. `siftd rebuild` makes the index and the embeddings again, so they are not copied.
- On a server, `siftd db backup` also copies what everybody pushed to it, each account by itself, into `accounts/` in the backup, which `--accounts` reads in place. Nothing of a store with a damaged file is copied, be it an account's or the machine's own: the backup keeps what it had of it, everything else is still backed up, and the command names the file and exits with 1. The folder of a person who is gone from the server stays in the backup, and a folder that is no account's is named and not copied. An `accounts/` with nobody's logs in it yet is in the backup too, because by it the conversations of the old database have owners. A backup that was cut off can be read as it stands: the log of what was erased now goes in before the logs that need it.
- `siftd db backup` says what is not whole. If a piece of text is missing or damaged in the vault and the backup does not have it either, all the rest is copied, and the command names the logs that need it and exits with 1. A copy that was cut short in the backup is found by its size and made again; `--verify` reads every piece, also those of people who are gone, and mends what is damaged. A second backup into the same folder at the same time is refused, and one that was killed at any point, or ran out of disk, is finished by the next with nothing to clean up. A log that the vault has lost stays in the backup, and is named. If the whole vault, the tags or the accounts are gone, as when a disk is not mounted, the backup keeps them too, and the command exits with 1. `config.toml` and `pricing.toml` are not in a backup.
- `siftd rebuild` and `siftd ingest --skip-capture` on a backup in place no longer keep the next backup from going on with it: what they erase there, because it was erased in another copy of the log, is recorded as the backup's own doing. `siftd capture`, and `siftd ingest` without `--skip-capture`, refuse to capture into a backup.
- `siftd auth login`, `status` and `logout` are back and read the sign-in 0.17 stored. `auth status` renews the sign-in when it is time, and fails when it has ended; 0.17 said "will refresh on next use" and succeeded.
- `--quiet` makes a command that changes something print nothing when it succeeds. `siftd ingest --quiet` works as in 0.17.
- In the web UI's reader a command reads as it was typed, `/effort med`, and what the harness printed or added stands under it as the harness's, folded when it is long. The stored text and the export are as they were.
- `GET /api/v1/conversations/{id}?format=md` answers what `siftd export` writes of the conversation, as a file named by its day and title. The web UI's `EXPORT .MD` saves it, signed in or not; a session still running that is not in the archive has no such key.
- The web UI in `ui/` goes from a word to where it was said. Every row under a word or a meaning shows the passage it was kept for; the list reads `BEST` or `NEWEST` first, and the address keeps the choice. A conversation opened from there opens at that passage with the words marked, a tick beside each turn with a match, and `n` and `N` to step through them, tool calls and thinking included. `RESUME` and `REF` copy the commands that reopen the session and show it to an agent. A finished word is matched in its own forms only: `lease` no longer keeps every conversation that says `least`.
- The web UI's reader goes between a conversation and the agents it sent. Every sub-agent's head has `THE CONVERSATION THAT SENT IT`, archived or running, and an opened call that sent an agent out has `THE AGENT IT SENT`, where the log says which that is. A conversation opened from another stands over it, so the browser's Back returns there, at the place it was left; Escape goes to the pan as before.
- In a swarm the web UI says what each agent was sent to do, and its title after that where it has another: in the `SWARM` list, in the list and beside an open conversation. A row whose agent had failed calls is marked with how many, that list's head sums tokens, cost and agents with a failed call, and its rows can be put by time, cost or failures.
- A Markdown table in a reply is laid as a table in the web UI, with its cells' code and emphasis, where it was drawn as the lines it is written in. A wide one scrolls sideways by itself. A searched word is marked in it, and a row copied from it is one line with tabs.
- `FILES`, `RELATED` and `SWARM` in the web UI open at once, wherever the others stand, and `FILES` lists written and edited files before those only read.
- Under 900 px the web UI's reader has `FILES`, `RELATED` and `SWARM` in its head; the log itself stays with a wide window.
- The web UI's reader knows the turn on screen. When a scroll comes to rest, the line in the column of turns, the X-Ray's cursor, `j`, `k` and `REF` go by it, and the address keeps it (`&t=19`): a reload, a shared link or Back comes to that turn, with or without a word standing. Turns are numbered from 0 there, as in `siftd show`, an export and the API, so a turn has one number wherever you name it.
- In the web UI's reader a folded line opens itself and shuts again, and the keys above still open all of a kind. `r` copies `RESUME` and `c` copies `REF`.
- The web UI in `ui/` answers who touched a file. `file:corpus.ts` keeps the conversations that read, edited or wrote a file whose path ends in that (whole path segments, a trailing `/` for a folder, `*` for part of the last name), and `wrote:corpus.ts` those that changed it. Files are offered as you type, each row says what was done (`edited 3×, read 5×`), and a conversation opens at the first call that changed the file. A file named in the X-Ray's `FILES` list or in an open tool call is a key that keeps everyone who touched it. The list of what a file filter holds back says how many of the conversations it holds worked on files that were not recorded.
- `siftd query --wrote core/retry.py` lists the conversations in which an editing tool changed that file.
- The web UI in `ui/` shows the agent sessions running on the server's machine in rows over the list: whose turn it is, what each one is in, and its sub-agents. Pressing one opens it at its latest words, and the page stays with it as it grows; `is:live` keeps the ones that run now. Those rows are as tall as what it has when the list is drawn and holds until the list is drawn again; a sift that holds running sessions back says how many. A server that does not read its logs shows no such rows.
- The web UI says on every page that an agent session waits for you: one key in the bar, `1 YOUR TURN`, and the count in the tab's title, `(1) siftd`, also while the tab is hidden. The key, or `g`, opens the one that has waited least, then the next. Opening a session clears it until it waits again; the browser remembers which, the server nothing. A run that a program asked for (`claude -p`, `codex exec`) is `DONE`, not your turn.
- A turn that nobody typed (a background task's notice, a reminder the harness added) says so. `GET /api/v1/conversations/{id}` and `/api/v1/live/{id}` give such a turn `injected`, one line of what the harness wrote, and the web UI's reader lays every turn, so none is missing between two numbers.
- `GET /api/v1/live` lists the agent sessions running on the server's machine: every one whose log grew in the last 15 minutes (`minutes`, up to 60), sub-agents included with their `parent_id`, with its title, workspace, model, branch, turns, tokens, the last thing it said, the tool it is in with one line of its input, and a `state` that says no more than the log shows: `ended` (the turn is over and nothing is open), `asked` (it put a question to you), `working`, `quiet` (a call is open or a reply is owed and the log stopped growing) or `grew` (the harness does not record a turn's end). `headless` is true for a run that a program asked for (`claude -p`, `codex exec`), whose end waits for nobody. A look reads only what was added to a log since the last one, at most once a second however many pages ask. `GET /api/v1/live/{id}` answers a session as its log stands now, in the shape of `GET /api/v1/conversations/{id}`, before it is ingested. Without sign-in the server reads its machine's logs when it is bound to loopback or runs with `--no-auth`; with sign-in, only when `serve.live = true` says to. `serve.live = false` turns it off. Where it does not read them the answer is `{"live": false}`; where it does, whoever may read sees every session that runs there.
- `siftd serve` has a new web UI, the sieve, at `/` in place of the old one: each filter shows what it holds back, and what passes them all is in the list. It is in the wheel, in the sdist and so in the Homebrew formula, and needs neither an option nor an extra: `siftd serve` works in every install. `--ui DIR` (or `serve.ui_dir`, which `siftd config set serve.ui_dir DIR` sets) serves another build. git has only its sources: a siftd installed from a checkout has the page once `./dev ui` has built it there, and else serves its API and says at start and at `/` that it has no page. A container image has it the same way: run `./dev ui`, then `docker build .`.
- While a server makes its first index, or a new one after an update, the web UI says so and fills by itself when it is done; it said that siftd was not answering. The API's 503 says it too, as `kind`: `making_index`, or `index_not_made` where that failed and is tried again. Where a newer siftd made the index, the web UI says that too.
- The web UI's list reaches every conversation it keeps, by scroll and by key (PageUp, PageDown, Home and End as well as the arrows), with about 40 rows in the page whatever is kept; `N more` is gone. Closing a conversation returns the list to where it was. Three or more conversations launched one after another with the same words (same tool, same project, the same first 60 characters, each within 30 minutes of the one before) fold into one row, `×24`, as a conversation and its sub-agents do.
- A link in the web UI opens a conversation by any id siftd finds it by: the beginning of it, the one it had before 0.18, or the one it has on its owner's machine. The address then says siftd's own. It stayed on `opening`. A link that fits several conversations lists them, with whose each is, where the page said there was no such conversation.
- `who:ada` in the web UI keeps one person's conversations, on a server that several people push to: part of the name their sign-in gives, or all of it after `=`. It is suggested as you type, and `?` lists it where the archive is of more than one person. A batch is one person's: two people's like prompts no longer fold into one row.
- On a server that several people push to, every row of the web UI's list says whose conversation it is, and so does the conversation's head: two people may have the same session, and their rows read the same. It is the name their sign-in gives; an address goes without its domain, and a tip has it whole.
- The web UI erases a conversation, on a siftd that says who may (`GET /api/v1/me`): `ERASE` in its head asks first, and says what goes and what stays. The owner's machines follow at their next pull; the harness's own log and another person's copy stay, and it names whose. One that sent sub-agents is erased with them or alone. Who may not tag on a server has no keys for tags, where the page used to offer one that was refused.
- The web UI tells someone who is signed in and may not read just that, by name, and what to do. It said `siftd isn’t answering`.
- `GET /api/v1/conversations?visible=opening` adds each conversation's opening, cut to one line: its first prompt that says something of its own, among the first 16 texts (a warm-up, a slash command alone or an attached file's notice does not, unless a warm-up is all there is). The harness's wrapping (slash-command tags, system reminders, local command output, the workflow harness's relay preamble) is taken off before the cut, so the line starts with what the person asked. The default response is unchanged.
- `GET /api/v1/atlas` sets every conversation down on one survey sheet by meaning: each conversation's mean vector, centred on the archive's, laid out so that each is drawn to those nearest it and kept apart from all the others, and grouped into places by spherical k-means, with fixed seeds, so the same index gives the same sheet. The points travel columnar (`ids`, `x` and `y` on one scale within -1 and 1, `cluster`, and `nn`: each conversation's three nearest by meaning that are not its kin). Each place carries a name made with no model call (the workspace when it holds the place, then its most distinctive words; never a tool's name), its workspace and harness shares, where its name stands and three exemplars. `layout.neighbours_kept` states how much of each conversation's neighbourhood the sheet keeps. An update of the index makes the survey, and no request ever does. A missing, empty or unreadable index answers 200 with a `status` and a `hint`. `index` counts the conversations placed (`conversations_indexed`), those with no prompt or response text to embed, which `siftd embed` never places (`conversations_empty`), and all of them (`conversations_total`); what is left is what `siftd embed` would still place. It averages the vectors search already loads (the float32 sidecar's memory map when there is one), so it embeds no query, and it reads an index `siftd embed` has not yet upgraded to schema 3. It answers only when embeddings are enabled for the served database, by the same test search uses to go semantic: with `embed.backend` unset or `off` it answers `no_index` with the hint to configure `embed.backend` and run `siftd embed`, and a server on an alternate `--db`, which has no paired index, answers `no_index` with the hint to configure `db.path` and `embed.db_path`. `/related` answers `no_index` in both cases, and neither opens the configured index.
- The atlas keeps its ground when conversations are added: every surveyed conversation stays exactly where it was, and each new one is set down at the mean position of its nearest surveyed neighbours, in the place most of them belong to, without a new survey. `layout.placed_later` counts them. A new survey (a new `layout.survey`) is made only when the index's model or dimension changes, or when more than a quarter of the sheet was placed later or is gone. `siftd ingest` makes it once the index is up to date and free again: nobody waits for it (over a minute at 20,000 conversations), and the old sheet is served until then, or `status: "building"` where there is none. `--no-survey` leaves it to the next ingest, and so do `siftd erase`, `siftd db pull` and `siftd db import`. A server makes it in a process of its own beside its updates: neither what was pushed nor an erasure waits for it.
- The atlas has a dial, from one even land, over islands, to tight knots: a survey is made at four pulls, how hard a conversation is drawn to those nearest it. `GET /api/v1/atlas` says under `dial` which pull its `points` are `at` and which other `stops` there are, each with how much of a neighbourhood it keeps; with `?dial=1` a stop also has an `x` and a `y` for the same `points.ids` and a centre for the same `clusters`. All of it is one survey; `dial` is null while the one stored has no stops, and the next one brings them. In the web UI's atlas `DRAWN AS` turns it, says at each setting how much of a neighbourhood stays together, and opens on the islands; an area drawn on the map keeps who was inside it wherever the dial is turned. Its contours follow a large archive's ground more closely, so that what stands apart is drawn apart.
- `GET /api/v1/conversations` and `GET /api/v1/search` take `file=` and `wrote=`, which keep the conversations that touched, or changed, a file whose recorded path ends in that name; the list also takes `files_recorded=true|false`. `fields=id,touched` on the list, with either filter, says of each conversation how often it read, edited and wrote those files, how many there were, and which when there was one. `GET /api/v1/search?view=files` and `view=wrote` list the file names that hold `q`, each with its conversations. `GET /api/v1/conversations/{id}/files` takes the same two filters and then adds each file's `calls`; every file says how many `others` touched it. Recorded are the files that a harness's own tools name, and those of a patch that Codex, or another harness, gives to `apply_patch`, through the shell too: each file that it adds, changes, moves or deletes. What any other shell command does to a file is not.
- `GET /api/v1/search?view=conversations` adds, to each result, the `event_id` its excerpt is from and that event's `turn` (0-based, the index into the detail route's `turns`; null when it is not known).
- `GET /api/v1/search` looks inside conversations the caller names, with `ids` (comma-separated) and one of two new views, at a cost that follows those conversations and not the archive. `view=passages` gives each its best passage (`best_excerpt`, `event_id`, `turn`), and every one of them that holds all the words in one prompt or reply has one. `view=hits` takes one conversation and gives every place in it that holds them, in reading order, tool calls and thinking included (`event_id`, `turn_index`, `kind`, `ordinal`), and under `words` the words as they are written there. A tool call is searched to its first 200,000 characters.
- `GET /api/v1/conversations/{id}` adds `resume`: the shell command that reopens the session in its own harness from its own folder (Claude Code, Codex CLI, Antigravity CLI, Pi, OpenCode). It is left out for a sub-agent, for a conversation with no workspace, and for any other harness.
- `GET /api/v1/conversations/{id}?include_tool_content=true` and `/api/v1/live/{id}` say of a call that sent a sub-agent out which session that agent is, as the call's `agent_id`, where the log ties the two: by the id the harness gave back (Claude Code, Codex, Antigravity), else by a task only that call gave and only that agent has. A call whose agent is not known has no `agent_id`; one in a running session may name an agent the archive does not hold.
- `GET /api/v1/stats/economy` reports the archive's token and cost economy: tokens and cost by class, the cache hit rate, the cache dividend per model and in total with the priced share stated, cost coverage, reasoning and cache-write tier tokens, failed tool calls by tool, tool-call tag counts, and the daily, hourly and weekday distributions. `model` and `workspace_id` scope it. Like `/api/v1/stats`, the answer for each scope is kept in the server's memory until the database is next written, so a repeated call costs milliseconds.
- `GET /api/v1/conversations?shape=columns` answers the same rows as every `visible` value on, as one array a field: 1.2 MB gzipped for a 21,000-conversation archive where the rows are 3.9 MB. The answer carries a strong `ETag` made of the index file's state and the query, and `Cache-Control: private, no-cache`; an ask that sends it back (`If-None-Match`) is answered 304 without opening the index, and an unchanged answer is served from memory. `src/siftd/index/columns.py` describes the encoding, `ui/lib/columns.ts` reads it. It takes no `visible`, `omit` or `fields` (400).
- `GET /api/v1/conversations?visible=opening` adds `title`: the name a person gave the conversation, else the harness's own, else the task its parent gave it, else what its opening is called, else `""`; at most 160 characters, cut between words. An opening is called by its heading when it begins with one (by its `Title:` when that is a subtask's brief, by the next heading when the first is only `Context` or `Ground rules`), by the name inside it when it is a script's JSON, and else by its first words, without Markdown's marks or a wrapper such as `<pasted_content>`. A conversation in which only a skill or a warm-up ran is called by that. `GET /api/v1/conversations/{id}` and `/api/v1/live/{id}` carry the same `title`, and `siftd show` and `siftd export` head their Markdown with it, the workspace on a line of its own.
- The web UI in `ui/` takes in new conversations without a reload: it asks again when you come back to the page and every 20 seconds while it is in view, and the new ones fall in. While the list is scrolled or a row is selected nothing moves; a key under `ALL` says how many wait, and a press shows them.
- `GET /api/v1/conversations?fields=id` answers only the ids, `{"conversations": [{"id": "..."}]}`, in the order the full list has, for the same filters, `search`, `oldest` and `n`. None of the per-row reads run, so a client that only filters by id does not wait for them. `fields` takes `id`, or `id,touched` with a file filter; anything else is a 400. Without it the response is unchanged.
- `[serve.auth] read_scopes`: a list of scopes, any of which lets a caller read every conversation on every read route (lists, search, statistics, tags, workspaces, the atlas, related conversations, what is running, and every conversation), or `"everyone"`, for whoever can sign in. It has no default: a server with sign-in does not start without it. A signed-in caller without the permission gets a 403 that says so on every data route. `owner` on `/api/v1/conversations` and `/api/v1/search` is an ordinary filter, as `harness` is, and whose a conversation is stands on its row.
- `[serve.auth] annotate_scopes` (any-of): a caller holding one may tag without being allowed to push; a write scope still allows tagging too. Tagging needs the permission to read too, since nobody tags what they may not read; whoever has both tags any conversation, and the audit log names the caller. `POST /api/v1/sessions/{id}/tags`, which queues a tag for a live session that lands on whichever conversation the session turns out to be, still needs a write scope. Unset, tagging needs a write scope, as before, and a refusal reads as before (`Insufficient scope for write operation`); set without `write_scopes`, `siftd serve` refuses to start, since every caller could already tag.
- A `static_token` holds every scope the `[serve.auth]` lists name, so it reads, tags and pushes. Its `identity` is who it does so as.
- `[serve.auth] scope_claims` names the token claims a caller's scopes are read from (default `["scope"]`), for an issuer that hands out roles or groups: an introspection reply's `roles`, say, or a JWT's `groups`. The names of every listed claim are pooled into one set that `required_scopes`, `write_scopes`, `annotate_scopes` and `read_scopes` all match exactly as they match `scope`; only the listed claims are read, so `["roles"]` ignores `scope`. A string claim gives its space-separated words, a list its strings (each one whole name), and any other value nothing, never an error. A group or role named like a scope grants it. Unset, nothing changes; a `scope_claims` that is not a non-empty list of claim names, or that holds a blank, space-padded or unprintable name, stops `siftd serve` at startup. See [docs/concepts/serve.md](docs/concepts/serve.md#where-scopes-come-from-scope_claims).
- Under `siftd serve` with auth, a caller's pins, search log and open signals are kept under their own identity, never under the `owner` they filter by: a reader who filters to another owner does not write into that owner's search log or bind opens to that owner's searches, and their pins are their own rather than one shared set.
- siftd makes its index anew whenever it has to, and only in the place of an index. Where `--index`, or `index.path` in the config, names something else, the old `siftd.db` say, or a file of yours, every command that would write there fails, names the file and leaves it as it is, and `siftd doctor` says so. A damaged index is made anew as before; one that is too damaged to be known for one has to be moved away first.
- `--config FILE` stands for the whole config: where everything lies, the device's name, embedding, `[serve]`, `[sync]` and `[auth]`, also for what `siftd serve` starts. What the file does not say is as siftd has it by default, and not as `~/.config/siftd/config.toml` says; a flag goes before both. A config that cannot be read stops every command, where the paths in it were passed over, and so does a `--config` that is not there: only `siftd --config NEW config KEY --value V` makes one. Prices are a file of their own, `~/.config/siftd/pricing.toml`, whichever config is named.

### Changed

- `[adapters.NAME]` in the config holds for everything that looks for logs, as `locations` and `enabled` did in 0.17: `siftd ingest`, `capture`, `peek`, `show`, the sessions running now on the page of `siftd serve`, and `search` and `query` when they say what is not taken in yet. A name that is no harness (`codex` for `codex_cli`), another key, or a value of the wrong kind is an error now that names the key, where 0.17 passed over it; `siftd config` refuses to write one. `siftd doctor` says which harnesses are off and which folder is not there. `chatgpt_web`, `claude_web` and `gemini_web` are no error, but nothing reads them yet.
- `siftd mcp` has five tools made for agents, where 0.17 had three: `search`, `list_conversations`, `show`, `doctor` and `tag`. An agent finds what was asked and said with the turn that says it, lists what was done when or who changed a file (`changed`), reads some turns or the outline of a long conversation, asks whether a log is missing, and tags, also the conversation it is in. It cannot erase, take in, push, or see the settings; `--read-only` leaves out `tag`. No answer is longer than 40,000 characters, and each says what it leaves out and how to ask for that.
- `--no-atlas` no longer makes the whole index anew each time it is given or left out on an archive with search by meaning. The atlas is added where the index has none. A run with `--no-atlas` that finds something new or erased takes the old atlas out, and leaves the rest of the index in place.
- `siftd config` no longer prints secrets: a token, API key or client secret is shown as `(set)`, in the listing of all, of a section and of one table, also with `--json`, and `--value` does not say it back. `siftd config auth.token`, by the whole key, still gives it. A setting that only says where a secret is (`env:NAME`, `file:PATH`, `token_command`) is shown as it is.
- `siftd search` says of each hit when it was said, in which project and in which turn, and under a prompt what was replied to it, and ends with the command that reads the first one, `siftd show ID --at-turn 10`. It prints ten hits, where it printed 20, without their scores, which `--json` has. A turn that an agent spent on a search of siftd stands behind all others and says `searched siftd` (`searched_siftd` in `--json` and MCP): it used to come first, for it says again what was found. Where some have all of the words, it lists only those, and a line says that others have some; `-n 20` lists them too, and they say `not all of the words` (`all_words`).
- Where `siftd search` and `siftd query` find nothing, they say first how many logs on this machine siftd has not taken in as they are now (`not_taken_in`), and that `siftd ingest` does. `siftd show` with the ID of a session that is not in the index yet reads its log, as `siftd peek ID` does. `siftd peek` says how long ago the last message of each session was, and gives times by the clock of this machine.
- `siftd show` takes a few turns: `--at-turn 10`, `--around "some words"` and `--from-end`, each with the turns beside it or as many as `--turns -2:+2` says, and `--turns 4:9` alone. Turns are counted from 0 everywhere, in what `show` and `export` print too, so what is printed is what is typed; `--json` has the number of each (`turn`) and how many there are (`turn_count`), and so has `GET /api/v1/conversations/{id}`. The `show` of MCP takes the same.
- `siftd show ID` prints a long conversation as an outline, a line for each prompt and one for the reply to it, and leaves the middle out of a very long turn, saying how much; `--full` prints everything, and it says how much that is. It counts the tool calls of a turn, and `--tools` prints each with what the tool was given and gave back, where it said so and did not. `--around` finds the turn that best holds the words where none says them in that order, and of a text too long to print it prints the part that says them. What a tool gave back is printed as text, with a picture as `[picture]`, and not as the JSON around it. `--json` names the conversation that sent an agent out (`parent_id`).
- `siftd query` lists what each conversation is called, by the clock of this machine, and says when there are more than it lists. Its model and tokens are in `--json`.
- `--since` and `--before` of a command and of MCP mean the days of this machine, where a day began at midnight UTC, and let through each conversation in which anything was said or done in that time, where it had to have begun in it. `GET /api/v1/…` goes by UTC and the beginning as before.
- `siftd tag ID NAME…` tags a conversation, as in 0.17, and `siftd tag --current NAME…` this one; `siftd tag` alone lists the tags there are. It and `siftd query -t NAME` say how many conversations that were tagged in the last day are not in the index yet, as the one an agent is in.
- The help of a command leaves out the options that every command takes; `siftd --help` has them.
- `siftd … | head` ends quietly once `head` has enough, where it printed a traceback.
- `siftd:derivative` is on each conversation that read others through siftd, by any command (`show`, `export` and `peek` too) or MCP tool, and no longer on one that only loaded siftd's skill.
- One install has all of siftd: what `siftd serve` needs, with sign-in, and what `siftd mcp` needs come with it. Only embedding on one's own machine without Ollama stays apart (`siftd[embed-local]`). `siftd[serve]` and `siftd[mcp]` go on installing siftd and add nothing; they are gone in 1.0.0.
- `brew services start siftd` has `siftd serve` running from login on. The Homebrew formula installs what siftd needs as wheels, each at a version and hash that is written in it. It had left out what only some versions of Python need, and so could leave siftd unable to start.
- Commands that change or report something say it in a few plain words, where they printed their data key by key: `ingest`, `rebuild`, `capture`, `tag`, `erase`, `config` and `stats`, also with `--md`. `siftd db push` and `pull` say "conversations" where they said "sessions". A script that reads the printed text has to use `--json`, whose fields are as they were, with one difference: `capture.results` (of `capture` and `ingest`, the MCP tools too) now names only the logs with something new or still being written, not every log that was looked at. A script that counts that list counts fewer; `captured` is still the number looked at.
- An id that fits more than one conversation or event is answered with them: the 400 carries `kind: "ambiguous_prefix"`, `matched_ids` (the first five) and `total` beside `error`, on every route that takes an id.
- A reference, a harness's own session ID or an old ID that fits several conversations is an error that lists them, where the first of them was taken in silence: a fork that goes on under its parent's session ID, or two people's copies of one session. A conversation's full ID always opens that one.
- A filter put on or taken off in the web UI is a step in the browser's history: Back undoes it, where it left the site, and Forward brings it back. A press on a place's name on the atlas filters by it at once, as a press does everywhere else.
- The web UI's picture is quiet in its mass and loud at its peaks. The horizon, the mounds and what a filter holds back keep a share of their lab's colour, and all of it is in the crest line and in the 60 to 120 costliest conversations, in every arrangement but `PLATE`, which is as it was. Gold now means what the sift kept, or what waits for you: the names of the assay and the atlas, the dial's needle and what is pointed at on the assay are in ink.
- The web UI's atlas says how many of the kept are not on the map, and why (`10 of the kept are not on the map: nothing was said in them`), where it said `315 EMPTY` of the whole archive, gave a second total beside the bar's and repeated the filters. The contours run on, faded, under a place's name, and are lighter by day, so the kept come first. While the list loads it says so, and no nought.
- The web UI's assay says when the work was done before the calendar that shows it, no longer repeats the counts in the bar and above the page, and gives a harness or model with no known price `–` for its part of the cost, not `0%`.
- The web UI's assay leads with what the conversations cost at API prices, where it led with what caching saved, and answers five questions in order: what it cost, when, on what, what failed, what caching saved. It counts by cost until you choose otherwise. The flow drawing and a project's sheet are gone; press a project's name to see it alone.
- The web UI's field in `ui/` reads what is typed together as what it says: each filter is one filter and the words between filters are one, so `in:siftd migration` keeps what the two keep typed one at a time, in either order. It was read as one filter, whose value was `siftd migration`, and kept nothing. The stage shows every filter Return would stand. A value with a space in it now goes in quotes (`in:"my project"`); an address made before opens the same sift. A span of minutes (`on:2026-11-27T13:45..18:15`) stands as one, where Return used to turn it into words. An empty pan under a word says that words are looked for in what was asked and said, not in what tools printed, and offers the filter to remove to let something through.
- The web UI in `ui/` no longer goes blank: the page stands at its true sizes from the first frame, the last answer stays while a word is searched (the waiting filter says so on its own plate), and a later ask that fails leaves what is shown and says it failed. Conversations opened by a harness (`Warmup`, `/clear`) go by the task their parent gave them, else by their project.
- A conversation with nothing in it is not indexed: no words of a person's or a script's (empty, only commands such as `/clear` and `/exit`, or only what the harness wrote by itself), no reply and no tool call. `siftd ingest` and `siftd rebuild` say how many there are and why (`not_indexed`, `not_indexed_empty`, `not_indexed_commands`, `not_indexed_harness`, `not_indexed_erased`). Its log stays in the vault, and it comes in at the next ingest once its log says more. A person's tag keeps it in the index.
- `siftd query` leaves out what is set aside as noise, as the web UI does: a harness's warm-ups, its guesses at your next prompt, and prompts no model answered. It says how many (under `--json`, as `count` in `remainder`), `--set-aside` lists them too, and so does a tag filter that asks for them (`-t siftd:warmup`). A script that reads the whole list needs `--set-aside`.
- `siftd query`, `siftd search` and Markdown lists name the project where they printed the folder's path; `siftd show` and `siftd export` give both, and `--json` has `project` beside `workspace`. `-w` matches the path and the remote, as before.
- A conversation's title is worked out once, when it is indexed, and kept beside its opening; a list no longer works it out for every row. Titles and openings read as before.
- `siftd serve` refuses a tag write from a caller without the tagging scope with `Insufficient scope for tagging` when `annotate_scopes` is set (still 403); without it the refusal still says `Insufficient scope for write operation`. Every route that reads or writes conversations asks one function whether the caller may, which `tests/architecture/test_serve_routes.py` holds to an exact table of every served route and its class.
- Under `siftd serve`, renaming or deleting a tag reaches every conversation that has it, whoever they belong to; 0.17 refused it with `403 tag is in use by another owner`. Whoever may tag, tags anything.

### Removed

- `siftd ingest --import`, which took in the exports of ChatGPT, Claude and Gemini Apps, is not in this release; it is to come back in 0.19. What 0.17 imported stays: `siftd db import` takes it over from `siftd.db` like the rest. Keep your export files, and the folder `~/.local/share/siftd/mirror`, until then.
- The checks and fixes of `siftd doctor`: `doctor run`, `doctor list`, `doctor fix`, `--strict` and the rest. What they repaired is made anew by an ingest. A script that went by the exit code of `--strict` reads `ok` in `siftd doctor --json`.
- The mode of `siftd serve` in which a caller sees only their own conversations, and all that was kept for it: `[serve.auth] read_all_scopes`, a map and neighbours for each owner, and an owner on every other question the index answers. The global `--owner` and the MCP server's owner went with it.

### Fixed

- A store that is not there empties no index. When the disk with what siftd keeps was not mounted, or a path was wrong, `siftd ingest`, and `siftd serve` when it started, took it for an archive from which everything was gone, and said nothing. Now `ingest`, `capture`, `db pull` and `serve` fail before they change anything, name the folder or the old database that is missing, and write nothing in its place; `siftd doctor` says it too. `siftd rebuild` goes by what it finds, for what is gone for good. While a server cannot bring its index up to date it answers from the one it has, and `GET /api/v1/health` says `"update_failed": true`.
- A conversation whose log counts no tokens shows no cost, where it said `$0.00` if siftd had a price for the model: a Copilot CLI session that has not ended, say, or a VS Code chat without counts. One that says it used 0 tokens still cost nothing.
- A command that may not open one of siftd's files, as in a harness's sandbox, says which in one line, where it ended in a traceback.
- `siftd config device.name --value NAME` refuses a name without a letter from a to z or a digit, after which every command ended in a traceback, and `serve.port` one that is no port. Where such a value stands in `config.toml` already, or comes from `SIFTD_DEVICE` or `--device`, a command says so in one line, and `siftd config` mends it. A `config.toml` that siftd may not open, or that is not UTF-8, is named in one line too.
- A page of another site can no longer change or read anything on a siftd without sign-in. A browser lets every page it has open send requests to `localhost`, so any site could tag a conversation, and one that points its own name at the machine could read them all. Requests that change something are now taken only from siftd's own page and from programs. This is in 0.17 and earlier too; a server with sign-in was never open to it.
- Erasing a line of one session no longer reaches another whose UUID differs from it in the last group only, where both say the same at that line. Copies of one log are found as before.
- A conversation that began with a picture is no longer called `</image>`. Codex writes the tags round a picture as texts of their own, or with text between them; both tags now go, as the opening one did. An `</image>` among somebody's words, with no opening tag before it, stays.
- The web UI reads every moment with the clock its time zone had then. It used today's offset for the whole year, so in winter `on:`, `at:`, `dow:`, the clock axis, a drag on the picture and the assay's days and hours put every moment of the summer an hour early, and some on the day before.
- In the web UI, `/` is no letter while the filter box has the focus only because the page opened so. `g` opens a row that says `YOUR TURN` also when it has waited for hours. A swarm's agents stand in the order the list's head states. A meaning marks the words that carry it and not its `a` or `for`, and a folded swarm shows the figure of its nearest agent (`◆0.29`), which is why it stands where it does. The model a tool failed most with, or a project was mostly with, filters by both. A drag over an empty picture writes nothing, and a filter not asked for yet has no count.
- A running conversation opened in the web UI could ask for its text over and over: it is laid from past its end, and the marker at its top stepped back from there, six turns at a time.
- In the web UI, End and Home go to the end and the start of a conversation, and `FAILED` brings a failed call into sight; Back from an agent stands where you left, whatever keys you pressed there. While a word or a meaning is searched, the list says its rows are from before. A teammate's message and a skill's text are the harness's words, not yours. Project names under the picture are cut so that they differ, a failure bar past its scale is broken, and lists, their heads and running rows end on one line with or without scroll bars.
- A conversation in which only a script spoke (`claude -p`, an SDK) is called by the script's prompt, live and archived. It had no title, because Claude Code marks such a prompt as one nobody typed.
- A sign-in to a remote siftd is renewed from the middle of its life. Before, siftd waited for its last two minutes, when the renewal token had often run out with it (Authentik gives both 30 days), so a scheduled push failed every month until somebody signed in again.
- Erasing a line now erases it in every copy the vault holds: another device's capture of the same log, and an earlier or moved capture of the same file. Before, the text stayed searchable through the other copy. `siftd ingest` and `siftd rebuild` do the same for erasures and copies that came from another device. A line counts as a copy only if it says the same, which the checksums in the vault prove when the text is already gone. `ingest` names a copy it cannot be sure of.
- The web UI no longer counts a call without an answer as a failed one. It says `RUNNING` in a session that runs and `NO ANSWER` in one that has ended, and `FAILED` counts what the server's `error_count` counts.
- In the web UI, Return in the field with a conversation open gives the keys back to it, so `n` steps to the matches at once; the ribbon has no scroll bar at its end; and typing a second filter sounds no landing.
- `siftd peek` reads an Aider session's times with the offset that was in force when it was written, as capture does. A session from the other half of the year was an hour off.
- `siftd serve` no longer treats an unexpected error reading the authenticated caller as "auth is off"; only a server without auth middleware lets everybody in. A request that reaches a data route without a token is refused.
- With sign-in on, `siftd serve` no longer shows the sessions running on its own machine to every caller who signs in, nor lets them follow the transcripts: it does so only when `serve.live = true` says to, and then only to whoever may read.
- `siftd serve` refuses to start when a `[serve.auth]` scope list (`required_scopes`, `write_scopes`, `annotate_scopes`, `read_scopes`) is not a list of one-word scope names. A bare string such as `write_scopes = "siftd:write"` was read as the set of its characters, so a token holding `siftd:write` could not write.

## [0.17.1] - 2026-12-23

### Upgrading

- **A `siftd serve` without sign-in now refuses names it does not know.** It answers to `localhost`, to any IP address, to its machine's host name (as `hostname` prints it) and to the address given with `--host`. If you reach it by another name (`http://box.lan:8484`, a Tailscale or proxy name), list the name on the server's machine, without `http://` or a port, and start the server again:

  ```toml
  [serve]
  hosts = ["box.lan"]
  ```

  Only the server needs the upgrade, but a client is where you will notice. `siftd db push` from any version then ends with `Push failed: Push rejected by server (HTTP 403): this siftd serve has no sign-in, so it answers only to names it knows, and 'box.lan' is not one. ...`, followed by the line to write. `siftd db pull` says the same from this version on; 0.17.0 and older print only `HTTP 403`. Nothing is lost: once the name is listed, the same push sends what was refused. A server with `[serve.auth]` is not affected.
- **Behind a reverse proxy, without sign-in,** list the name the proxy is reached by, and have the proxy pass on the `Host` it was asked for (nginx: `proxy_set_header Host $http_host;`). Otherwise tagging and pinning in the web UI can be refused.

### Added

- `serve.hosts`: the names a server without sign-in is reached by. `siftd config append serve.hosts box.lan` adds one. `siftd serve` does not start if it is not a list of plain names.

### Security

- **A web page could change and read a `siftd serve` that has no sign-in.** Any page open in a browser on a machine that reaches the server, also one that listens only on `127.0.0.1`, could tag and pin conversations and push made-up ones into the archive, without seeing the answer. A site that pointed its own name at the server's address could read everything. Browsers that check requests to the local network stop part of this for sites on the internet, but let a plain form through, which is enough to tag and untag; they stop nothing for a page on another port of `localhost` or on the same network. A server without sign-in now refuses, with 403, a change that comes from a page of another site, and any request under a name that is not its own. Programs that are not browsers, and siftd's own pages, work as before. A server with `[serve.auth]` was not open to this, since a page has no token. See [docs/concepts/serve.md](docs/concepts/serve.md#without-sign-in-which-requests-are-answered).
- `siftd serve` sends `Referrer-Policy: same-origin` instead of `no-referrer`. Other sites still get no referrer; under the old value Firefox does not say, over plain HTTP, that a tag comes from the page of the web UI in `ui/`.

### Changed

- `siftd db pull` prints why the server refused, not only the status.

## [0.17.0] - 2026-12-22

### Upgrading

- **Semantic search now requires setting `embed.backend` explicitly.** Installing `fastembed` alone no longer activates embeddings implicitly; if you relied on auto-detection for local CPU embeddings, run `siftd config set embed.backend fastembed`. Local model cache moved from `/tmp/fastembed_cache` to `~/.cache/siftd/fastembed` (`FASTEMBED_CACHE_PATH` still overrides); run `siftd embed` or `siftd install embed-local` once to populate it if offline.

### Added

- `siftd mcp` exposes local search, conversation listing, and conversation or event detail over stdio. Install the optional SDK with `siftd install mcp`.
- `siftd install embed-local` installs the local CPU ONNX embedding runtime (`fastembed`) and pre-warms `BAAI/bge-small-en-v1.5` into `~/.cache/siftd/fastembed`; `embed.model_path` supports pre-staged offline weights.
- `siftd embed --clear` removes `embeddings.db` along with WAL/SHM and vector sidecar files (after verifying the embeddings schema and rejecting conversation databases or symlink aliases), and `siftd ingest --no-embed` skips post-ingest semantic indexing on a run.
- `siftd serve --ui DIR` (or `serve.ui_dir`, which `siftd config set serve.ui_dir DIR` sets) serves a prebuilt web UI at `/` in place of the built-in one. The UI in `ui/` is an experimental front end built around a sieve: each filter is a mesh that shows what it holds, and what passes them all lands in a list. Build it with `./dev ui`, or build the container image with `--build-arg UI_MODE=exact` (used by `.gitlab-ci.yml`) to bundle it at `/opt/siftd-ui`. Without `--ui`, `siftd serve` is unchanged.
- The web UI in `ui/` signs in to a server that offers browser sign-in (`[serve.auth]` with an `issuer` and a `browser_client_id`): when the server asks for a token it shows a sign-in panel, and signs in through the built-in UI's OIDC flow, now one script both load (`/static/oidc.js`), coming back to the address it left. It sends the token only on its own `/api/v1/` requests, refreshes once after a 401 before asking again, shows who is signed in with a `sign out` key, and says plainly when the sign-in may not tag. The built-in UI signs in as before.
- `GET /api/v1/conversations?visible=opening` adds each conversation's first prompt, cut to one line, as `opening`. The harness's wrapping (slash-command tags, system reminders, local command output, the workflow harness's relay preamble) is taken off before the cut, so the line starts with what the person asked. The default response is unchanged.
- `GET /api/v1/conversations?visible=harness` adds the name of the tool that produced each conversation (`claude_code`, `codex_cli`, ..., the names `/api/v1/stats` lists) as `harness`. Ask for both with `visible=opening,harness`. The default response is unchanged.
- `GET /api/v1/conversations?visible=lineage` adds where each conversation came from: `parent_id` (the conversation a sub-agent ran in), `links` (every parent edge, `subagent`, `fork`, `resume` or `branch`, with the parent's id or null when it is not stored), and a Claude Code sub-agent's `agent_type` and `agent_description`. `GET /api/v1/conversations/{id}?visible=lineage` adds the same. The default responses are unchanged.
- `GET /api/v1/conversations?visible=timing` adds `ended_at`, the git `branch` where the harness recorded one, and the tool calls: `tool_calls` and `tool_errors` per tool, `error_count`, and `tool_tags` (calls per tag, such as `shell:vcs`). The default response is unchanged.
- `GET /api/v1/conversations?visible=economy` adds each conversation's tokens by class (true input, cache reads, cache writes and their 5-minute/1-hour split where recorded, output, reasoning where recorded), its cost by class (`cost_uncached_input`, `cost_cache_read`, `cost_cache_write`, `cost_output`, which add up to `cost`), and its `cache_dividend`: what caching saved at the same prices. Dollars are null when nothing was priced. The fields sum across any set of rows. The default response is unchanged.
- `GET /api/v1/conversations/{id}?visible=metrics` adds `turn_metrics`: one row for every turn, whatever the anchor or window asked for, with when it started and ended and how long it took, its responses, tokens by class, `context_tokens` (the true input of the turn's last response, the size of what the model was sent), its cost and the running cost, its models, and its tool calls, failures and tool-call tags. A turn's cost is null when any of its responses is unpriced; a conversation billed by session says `cost_basis: "session"` and has no per-turn cost. A prompt nobody answered is a turn of its own, with `responses: 0` and no end, duration, context or cost. Times are sent in UTC with `Z` whatever form the log stored them in. Each narrative `tool_call` block also carries its calls' `tags`. The default response is unchanged.
- `GET /api/v1/atlas` sets every conversation down on one survey sheet by meaning: each conversation's mean vector, centred on the archive's, laid out by a nearest-neighbour force layout and grouped into places by spherical k-means, with fixed seeds, so the same index gives the same sheet. The points travel columnar (`ids`, `x`, `y` with the long axis along `x` and one scale, `cluster`, and `nn`: each conversation's three nearest by meaning that are not its kin). Each place carries a name made with no model call (the workspace when it holds the place, then its most distinctive words; never a tool's name), its workspace and harness shares, where its name stands and three exemplars. `layout.neighbours_kept` states how much of each conversation's neighbourhood the sheet keeps. The survey is cached in memory and in the cache directory; a large one is computed in the background and the route answers `building` meanwhile. A missing, empty or unreadable index answers 200 with a `status` and a `hint`. `index` counts the conversations placed (`conversations_indexed`), those with no prompt or response text to embed, which `siftd embed` never places (`conversations_empty`), and all of them (`conversations_total`); what is left is what `siftd embed` would still place. It averages the vectors search already loads (the float32 sidecar's memory map when there is one), so it embeds no query, and it reads an index `siftd embed` has not yet upgraded to schema 3. It answers only when embeddings are enabled for the served database, by the same test search uses to go semantic: with `embed.backend` unset or `off` it answers `no_index` with the hint to configure `embed.backend` and run `siftd embed`, and a server on an alternate `--db`, which has no paired index, answers `no_index` with the hint to configure `db.path` and `embed.db_path`. `/related` answers `no_index` in both cases, and neither opens the configured index.
- The atlas keeps its ground when conversations are added: every surveyed conversation stays exactly where it was, and each new one is set down at the mean position of its nearest surveyed neighbours, in the place most of them belong to, without a new survey. `layout.placed_later` counts them. A new survey (a new `layout.survey`) is made only when the index's model or dimension changes or when more than a quarter of the sheet was placed later; on a large archive the old sheet is served until the new one is ready.
- `GET /api/v1/conversations/{id}/related` lists a conversation's nearest conversations by meaning on the atlas's vectors, each with its score and its kin (`parent`, `child`, `fork`, `sibling`, or null). `kin=exclude` leaves kin out; `n` takes 1 to 50 (default 12). A neighbour that is a copy of the conversation or of a nearer neighbour is collapsed and counted in `dropped.duplicate`. 404 for an unknown id; 200 with a `status` and no neighbours when there are no vectors.
- `GET /api/v1/conversations/{id}/files` lists the files a conversation read, edited and wrote: for each, how many times by operation, the turns that touched it, and when it was first and last touched; then the other conversations that touched the same files (`shared`, at most 50, by files shared and then recency), and `coverage`, which says whether the conversation's files are known: `recorded` is false, with a note giving the counts, when it named no file in any call but ran shell commands or made file calls whose path is inside their input (Codex CLI's `apply_patch`), so an empty list there means "not known", not "none". The conversation's own files answer at once; on a large archive `shared` waits for an index built in the background, and `shared_status` says `building` meanwhile. 404 for an unknown id.
- `GET /api/v1/search?log=false` runs the search without writing it to the search log, for a draft that has not been committed. The default (`log=true`) is unchanged.
- `GET /api/v1/stats/economy` reports the archive's token and cost economy: tokens and cost by class, the cache hit rate, the cache dividend per model and in total with the priced share stated, cost coverage, reasoning and cache-write tier tokens, failed tool calls by tool, tool-call tag counts, and the daily, hourly and weekday distributions. `model` and `workspace_id` scope it. Like `/api/v1/stats`, each owner's answer for each scope is kept in the server's memory until the database is next written, so a repeated call costs milliseconds.
- `GET /api/v1/conversations?fields=id` answers only the ids, `{"conversations": [{"id": "..."}]}`, in the order the full list has, for the same filters, `search`, `oldest` and `n`. None of the per-row reads run, so a client that only filters by id does not wait for them. `fields` takes no other value (400). Without it the response is unchanged.
- `GET /api/v1/conversations?omit=token_coverage` leaves each row's `token_coverage` out and skips the read that counts it, a pass over every response. Without `omit` the rows are unchanged; no other value is accepted (400).
- `[serve.auth] read_all_scopes` (any-of): a caller holding one reads every owner's conversations on every read route (lists, search, export, statistics, tags, workspaces, the atlas, related conversations and every conversation read), and the `owner` parameter becomes an ordinary filter, as with `--no-auth`. Push and pull stay bound to the caller's own identity, and a push is still stamped with the pusher's. Unset, nobody reads past their own conversations. See [docs/concepts/serve.md](docs/concepts/serve.md#scopes-who-reads-tags-and-pushes-what).
- `[serve.auth] annotate_scopes` (any-of): a caller holding one may tag without being allowed to push; a write scope still allows tagging too. `POST /api/v1/tag` and the web UI's tag and pin forms reach the conversations the caller can read, an unreadable one answering 404 exactly as a missing one does, and the audit log names the caller. `POST /api/v1/sessions/{id}/tags`, which queues a tag for a live session that lands on whichever conversation the session turns out to be, still needs a write scope. Unset, tagging needs a write scope, as before, and a refusal reads as before (`Insufficient scope for write operation`); set without `write_scopes`, `siftd serve` refuses to start, since every caller could already tag.
- A `static_token` holds every scope the `[serve.auth]` lists name, so with `read_all_scopes` set it reads every owner's conversations. Without it the token is bound to its `identity`, as before.
- `[serve.auth] scope_claims` names the token claims a caller's scopes are read from (default `["scope"]`), for an issuer that hands out roles or groups: an introspection reply's `roles`, say, or a JWT's `groups`. The names of every listed claim are pooled into one set that `required_scopes`, `write_scopes`, `annotate_scopes` and `read_all_scopes` all match exactly as they match `scope`; only the listed claims are read, so `["roles"]` ignores `scope`. A string claim gives its space-separated words, a list its strings (each one whole name), and any other value nothing, never an error. A group or role named like a scope grants it. Unset, nothing changes; a `scope_claims` that is not a non-empty list of claim names, or that holds a blank, space-padded or unprintable name, stops `siftd serve` at startup. See [docs/concepts/serve.md](docs/concepts/serve.md#where-scopes-come-from-scope_claims).
- Under `siftd serve` with auth, a caller's pins, search log and open signals are kept under their own identity, never under the `owner` they filter by: a reader of all who filters to another owner no longer writes into that owner's search log or binds opens to that owner's searches, and their pins are their own rather than one shared set.

### Changed

- Semantic search is strictly opt-in via `embed.backend` (unset behaves as off; `embed.backend = "off"` also silences keyword-mode search hints). `siftd ingest`, `siftd search`, and `siftd doctor` never trigger implicit HuggingFace model downloads (`local_files_only=True`).
- `siftd search --mode fts` runs through the unified `search_view` pipeline, supporting `--view=conversations|thread`, `--full`, `-v`, `--select=first`, `--refs`, and `--format`.
- Rewrote `README.md` for 0.16.0, expanded `docs/reference/config.md`'s terminal output section, fixed stale search, storage, and tag documentation and `docs/index.md` navigation, moved internal contributor contracts from `docs/guides/` to `docs/dev/`, and added the `tests/architecture/test_docs_surface.py` documentation ratchet.
- Listing the whole archive reads each table once. A listing of 2,000 or more conversations counts tool-call tags and finds the rows with a preamble turn in one pass over their tables, and an opening finds the first prompt from events alone before it reads that prompt's text. The answers are unchanged; on a 21,000-conversation archive `GET /api/v1/conversations?visible=opening,harness,lineage,timing,economy` does a third of the CPU work.
- `siftd serve` gzips its responses (level 1) for a client that sends `Accept-Encoding: gzip`, and sets `Vary: Accept-Encoding`. The UI's opening request, 23 MB of JSON on a 21,000-conversation archive, is about 4 MB on the wire. A client that does not ask gets the same bytes as before.
- `siftd serve` refuses a tag write from a caller without the tagging scope with `Insufficient scope for tagging` when `annotate_scopes` is set (still 403); without it the refusal still says `Insufficient scope for write operation`. Every route that reads or writes conversations now resolves its owner through one function, which `tests/architecture/test_serve_route_access.py` holds to an exact table of every served route and its class, and follows each route's data calls to check they take that function's answer.
- Under `siftd serve` with auth, renaming or deleting a tag needs the caller to hold every use of it: a tag also on another owner's conversation, on a conversation nobody owns (ingested on the server), on a workspace, or queued for a live session answers `404 Tag not found`, as a missing tag does (it was `403 tag is in use by another owner`, and a tag on only unowned conversations could be renamed or deleted by anyone who could tag). Removing from your own conversation a tag you do not use answers `not_found`, as for a missing tag.
- A `[serve.auth]` scope claim is split on spaces only, as RFC 6749 spells it: a tab, newline or non-breaking space is part of a scope's name, not a separator.
- Raised the `painted` floor and lock from `0.4.0` to `0.15.0` so CI tests the version production runs, and gated the GitLab homelab image build/deploy pipeline on `v*` release tags (and manual web runs) instead of every `main` push.
- Pricing synced from models.dev: adds `claude-opus-5-6`, `claude-sonnet-5-6`, `gpt-6.3-astra`, `gpt-6.3-astra-healthcare`, `gpt-6.1-terra-healthcare`, `gpt-6-luna-healthcare` and `gemini-helium`. Gemini Flash and `gemini-2.5-pro` stay pinned at Google's introductory $0.75/$3.75 per Mtok, which runs through December 31, 2026; models.dev already lists the January price.

### Deprecated

Everything below works unchanged in 0.17 and is removed in 0.18.0, which moves siftd onto its own libraries. Each prints a notice on stderr when used, except where its line says otherwise.

- **The built-in web UI**, served at `/` when `siftd serve` runs without `--ui`, and `--format html`. The new web UI will ship in the package and take its place; the old one stays until it does.
- **Custom adapters** (`~/.config/siftd/adapters/` and `siftd.adapters` entry points), of both interface versions. Log formats move to the [harnesslog](https://github.com/kgruel/harnesslog) library. Version 1 was due to leave in 1.0.0.
- **Custom formatters** (`~/.config/siftd/formatters/` and `siftd.formatters` entry points). Format the output of `--json` instead.
- **`siftd report`** and saved `.sql` reports, **`siftd adapters`**, and **`siftd copy`**, which copies files for the features above.
- **`siftd backfill`** and **`siftd id`**. `siftd show ID` opens a conversation or an event by its id.
- **`siftd install skill`** and **`siftd install plugin`**, with `siftd register` and `siftd session-id`, which the plugin's hook runs. `siftd mcp` gives an agent search without them. `siftd install` keeps its other targets, and `siftd tag --current` stays.
- **Sync over SSH:** remotes registered as `host:path`, the `[sync.ssh]` settings, and `siftd db send`, `receive`, `process` and `sync-status`, which run at the far end and print their notice only in a terminal. Run `siftd serve` on that machine and register its URL instead.
- **Sync to a local path**, **`siftd db merge`** and **`siftd db slice`**. `siftd db backup PATH` copies the database, and a siftd server combines several machines' conversations. `siftd db push` and `siftd db pull` stay for `http(s)://` remotes.
- **Search tuning options:** `--recall`, `--threshold`, `--no-diversity`, `--lambda`, `--recency`, `--recency-half-life`, `--recency-max-boost` and `--select`. The same parameters of `GET /api/v1/search` and the MCP search tool go with them, and print no notice.

Also deprecated, for 1.0.0:

- `siftd[embed]` and `siftd install embed` are deprecated in favor of `siftd[embed-local]` and `siftd install embed-local` (removed in 1.0.0; API and Ollama embedding backends ship in base `siftd`).

### Fixed

- `FastEmbedBackend` now persists cached weights in `~/.cache/siftd/fastembed` instead of `/tmp/fastembed_cache`, honors `embed.model`, dispatches `query_embed()` and `passage_embed()` so asymmetric local models select their retrieval tasks, resolves model dimensions without eager ONNX loads during `doctor`/status checks, and silences `fastembed`'s `loguru` stderr output so live progress bars don't tear.
- Enforced `embed.api_key` on cloud embedding presets, exempted loopback URLs (`localhost`, `127.0.0.1`, `::1`) from remote egress notices, and re-disclosed egress on provider switches and `siftd embed --rebuild`.
- Enforced paired `embeddings.db` resolution across `ingest`, `search`, `embed`, `doctor`, and `build_index`/`clear_index` so alternate `--db` runs never read, prune, or clear the default embeddings index.
- `siftd serve`'s search (`GET /api/v1/search` and the htmx Find view) decides on the index paired with the database it serves, as `siftd search` does: a server on an alternate `--db` searches by keyword (the JSON route answers 400 to `mode=semantic` or `mode=hybrid`) instead of searching the configured database's index. The engine (`search_chunks`, `hybrid_search`) given no `embed_db` likewise reads only the paired index, and raises `EmbeddingsRequiredError` for a semantic or hybrid search of an alternate database.
- The conversation files view refreshes its shared-path index when file touches are removed alongside new events. File coverage also includes structured counts for shell commands and file calls with no recorded path, so the web UI can use those counts independently of the API’s explanatory note.
- A search result's file references now include Pi's file calls (which name the path `path`) and Antigravity's (`read_file`, `edit_file`, `write_file`, with `Path`), not only Claude Code's: about a third of the file touches on a real archive were missing.
- `GET /api/v1/conversations/{id}` no longer records an "opened" signal for a refetch of a window of the conversation (`anchor` set): the web reader asks for windows of a conversation it already has open, and each was being counted as another open of whatever search had last listed it.
- `GET /api/v1/conversations?search=` answers 400 with an error body, instead of 500, when the search is not a valid FTS5 expression (an unbalanced parenthesis or quote, a bare `AND`).
- `serve.rate_limit_per_minute`, `serve.allow_live_endpoints` and `serve.trusted_proxies`, which `siftd serve` already read, are declared in the config schema: `siftd config set` accepts them, a config that sets them no longer warns of an unknown key, and `docs/reference/config.md` lists them. `serve.trusted_proxies` is a comma-separated string; a TOML array was never read, and now draws a type warning instead.
- `siftd serve` no longer treats an unexpected error reading the authenticated caller as "auth is off", which left the owner filter at whatever the client asked for; only a server without auth middleware is unscoped. A request that reaches a data route without a token is refused rather than given the requested owner.
- **Security:** a token whose identity claim was `anonymous` (an IdP user named `anonymous`, under introspection's default `username` claim) was served as if auth were off: every owner's conversations on every read, pull and statistic. Such a token, and one with an empty identity, is now refused with 401; the owner filter also refuses an empty identity, and a `static_token` whose `identity` is empty or `anonymous` stops `siftd serve` at startup (an empty one read every owner's conversations and stamped pushes with the client's `X-Siftd-Identity` header).
- `siftd serve` shows the host's live sessions (the Sessions view's live zone, `/follow`, the "active sessions not yet ingested" caveat) only to a caller the owner filter leaves unfiltered (auth off, or a reader of all), and the caveat only where `allow_live_endpoints` allows them. A caller bound to their own conversations saw the host's live sessions and could follow their transcripts, and the caveat counted them even with live endpoints off.
- A conversation that continues another owner's no longer names that conversation's stored id in its detail and folio header; it names the source's own id, as for a parent that was never ingested.
- With auth, `GET /api/v1/health` (served without a token) leaves out the archive's conversation count and size, and `GET /api/v1/pull?dry_run=1` scales its size estimate by the caller's own conversations: with the file size it told how many conversations every owner has.
- Each `siftd serve` app keeps its own `write_scopes`. They lived in a module global that the most recently created app overwrote, so two apps in one process (tests, an embedding host) shared the last one's.
- `siftd serve` refuses to start when a `[serve.auth]` scope list (`required_scopes`, `write_scopes`, `annotate_scopes`, `read_all_scopes`) is not a list of one-word scope names. A bare string such as `write_scopes = "siftd:write"` was read as the set of its characters, so a token holding `siftd:write` could not write.
- A token whose `scope` claim is neither a string nor a list (from the JWT or the introspection answer) now carries no scopes instead of failing the request with a 500; a list keeps only its strings.
- Passed `no_color` explicitly when calling `painted.print_block` from `siftd`'s resolved color policy so `--color=always` keeps emitting ANSI color under `NO_COLOR=1` on `painted 0.15.0`.

## [0.16.0] - 2026-12-01

### Upgrading

No schema change; the embeddings index stays at v3. Mixed versions interoperate in
both directions: a newer client sends `requested_mode` on delegated search, which an
older server ignores, and a newer server falls back for older clients.

Scripts that parse terminal output should check:

- **Live progress, notices, and terminal caveats moved to stderr**; stdout carries
  only the answer, including the settled `doctor` report.
- **A closed pipe exits 141** (Ctrl+C exits 130). `set -o pipefail` treats `siftd … | head` as a failure.
- **Table headers are lowercase** with spaces (`tool calls`, not `TOOL_CALLS`).
  `--format markdown` and `--json` are unchanged.
- **The default theme is `auto`** (Day or Night by terminal background). Set
  `ui.theme = "obsidian"` for the previous colours.
- `on_progress` consumers: `ProgressEvent.message` is now the current phase and
  clears when an event omits it.

### Added

- Added global `--color auto|always|never` and `SIFTD_ASCII` / `ui.ascii` overrides. `--color always` takes precedence over `NO_COLOR`.
- Added Day and Night terminal palettes matching the web UI, with colors that identify a model's lab. `SIFTD_DEBUG_THEME=1` shows the auto-detection result and timing.
- Added live progress to database maintenance, backfill, embedding builds, and ingest rebuilds; ingest now also shows setup and auto-index phases.
- Push and pull show transfer phases; `doctor fix` shows the current phase of long-running fixes. Ingest, embed, push, pull, and doctor fix report elapsed time.
- `doctor --json` findings and the caveats in search/query/serve JSON gain a `hint`
  field for remediation prose with no single command to run (`null` otherwise).

### Changed

- Pricing synced from models.dev: `gpt-5.6`, `gpt-5.6-sol`, and `gpt-daybreak-blue-latest` reprice to $5/$30 per Mtok; `gemini-4-argon` and `gemini-4-carbon` to $4/$20; `gemini-2.5-pro` to $0.75/$3.75. Costs of existing history change accordingly.
- The default terminal theme is now `auto`: it follows the terminal background and falls back to Night. Set `ui.theme = "obsidian"` to restore the old look; `"siftd"` remains an alias.
- **Live progress, notices, and terminal search caveats now go to stderr.** Answers stay on stdout, including the settled **doctor report**. JSON and explicit Markdown keep caveats in-band.
- CLI table headers are now **lowercase**, with spaces instead of underscores; explicit Markdown and JSON are unchanged. Terminal truncation uses `…` (ASCII `...`).
- `db stats` now labels coding tools **Adapters** instead of **Harnesses**.
- `ProgressEvent.message` is now the group's *current* phase for `on_progress` consumers: an event without a message clears it instead of carrying the previous one over.
- Byte sizes use B/KiB/MiB/GiB/TiB. Older ages show days, doctor formats elapsed spans, and `db remote list` / `embed --status` show local timestamps.
- Root help lists commands by lane with descriptions and global options. Help epilogs wrap, and config operations use proper subcommands with standard usage errors.

### Fixed

- **Broken pipes exit 141** without a traceback, including help and version output. Ctrl+C exits 130; resumable pushes tell you to repeat the same command with its filters intact.
- Live progress keeps animating between events, fits narrow and short terminals, and restores the frame below intervening notices.
- Live frames use the target stream's encoding, respect `NO_COLOR` and `--color never`, and preserve the active theme on heartbeat repaints.
- Auto-theme detection ignores malformed replies and safely falls back on platforms without POSIX terminal support.
- `db remote list` / `add` identify HTTP(S) remotes correctly and document the URL form. Push/pull confirmations group digits in counts.
- `doctor --help` distinguishes applying supported fixes from previewing suggestions. Doctor emits JSON errors, pluralizes findings, and clears stale fixes after a clean report.
- Embedding fixes disclose first remote egress before sending content. Incremental builds prune orphaned chunks even if an interrupted build never recorded their completion.
- Search, embed status, and doctor agree on embeddings remedies: compatible older indexes upgrade in place, orphaned chunks prune incrementally, and config mismatches do not recommend a blind rebuild.
- Hybrid search falls back to keyword search with a specific recovery hint; explicit semantic search still errors and retains the remedy in its HTTP error text.
- Explicit FTS requests, including delegated ones, no longer get an embeddings-install nudge. Delegated search now sends the requested mode (`requested_mode`) alongside the resolved one.
- `config get` returns defaults for unset keys, including the XDG-resolved database path. Validation recognizes the sync cursor keys siftd writes.
- `peek`, `query`, and `adapters` shed optional columns on narrow terminals. `db stats` aligns workspace counts, shortens paths, and omits missing adapter log formats.
- `adapters` consistently shortens home paths, `peek` pluralizes exchanges correctly, and `--version` uses ASCII separators in ASCII mode.
- CLI logging follows the current stderr. Install, report, copy, and tag use consistent status and usage output.

## [0.15.1] - 2026-12-01

### Fixed

- Regenerated `docs/reference/api.md` and `docs/reference/cli.md` under canonical
  Python 3.12 so CI docs checks pass.
- Updated embeddings lifecycle tests to assert the v3 embeddings schema version
  introduced in 0.15.0 (`publish.yml` gated `v0.15.0` before PyPI release).

## [0.15.0] - 2026-12-01

### Upgrading

Schema version stays at 16; new derived tables, columns, indexes, triggers, and
files are created on demand:

- **Upgrade the server before clients.** A 0.15.0 server accepts 0.14.0 sync
  slices (and vice versa). Running an older 0.14.0 binary directly against a
  locally upgraded database is unsupported (`siftd ingest --rebuild-rollups`
  recovers if needed).
- **One-time cold maintenance on first push or ingest** (~78 s cold on a
  21k-conversation, 7.8 GB DB): populates the new statistics projections (~22 s),
  realigns FTS rowids (~31 s), and runs one `ANALYZE` (~21 s). Reads never
  trigger or pay for this; health checks and readers stay responsive throughout.
- **Statistics fall back to raw tables until maintenance completes** (a no-op
  `siftd ingest` completes the upgrade).
- **Embeddings upgrade in place on the next `siftd embed`** (v2 → v3, no model
  required; v1 still needs `--rebuild`). The float32 vector sidecar
  (`embeddings.vectors.f32` / `.rows`) roughly doubles index disk usage; set
  `SIFTD_VECTOR_SIDECAR=off` to keep SQLite-only streaming.

### Added

- `siftd doctor` checks `fts-tripwire` (independent FTS drift count) and
  `derived-rollups` (usage/tool rollup sync check), plus `siftd ingest
  --rebuild-rollups`.
- `./dev perf` benchmark harness (`bench/latency.py`, `perf-merge`, `perf-stats`).

### Changed

- **Listing & caveats:** Page-scoped pricing caveat cuts cold list latency on a
  21k-conversation DB from 13.1 s to 41 ms (warm 1.8 s → 31 ms). Caveats now
  reflect models on the current page rather than corpus-wide unpriced models.
- **Push & merge (`serve` and sync):** Scoped merge probes only rows in the
  incoming slice (Δ=1 cold push: 28 s → 89 ms; Δ=1 replace: 28 s → 59 ms;
  Δ=1,000: 30 s → ~1.3 s). `serve` runs merges off the event loop, serializes
  overlapping pushes safely even on client cancel, and skips FTS pruning for new
  conversations.
- **Statistics:** Tool fan-out (`tool_usage_by_conv`), event-kind counts
  (`conversation_stats.tool_call_count`), and scoped model lists now read the
  incrementally maintained derived tier (cold sweep 12 s → 0.27 s; warm 817 ms →
  31 ms; owner-scoped 10.2 s → 0.57 s cold / 216 ms warm).
- **Stats cache:** Replaced the on-disk JSON cache (`stats*.json`) and
  background refresh thread with a process-local, WAL-witnessed per-owner cache
  in `serve` (`get_cached_stats` / `invalidate_stats_cache`). `siftd ingest` no
  longer warms stats (one-conv warm ingest 295 ms → 32 ms), and standalone
  `siftd db stats` computes directly (~31 ms warm).
- **Keyword search & FTS:** Paged FTS recall (1.3 s → 0.15 s cold), indexed tag
  chips (82 ms → ~1 ms), live-session exclusion via scanner paths instead of
  log parsing (759 ms → 59 ms), trigger-backed FTS dirty flag instead of
  per-query anti-joins, and rowid-aligned self-checking FTS prune (fallback to
  ownership-checked scan on unproven alignment or mismatch; `db vacuum` drops
  alignment).
- **Search logging:** Now **off by default** — opt in with
  `siftd config set search.log true`. Existing history remains readable via
  `siftd search --history`; when enabled, logging uses a lightweight separate
  connection instead of a full write-open.
- **Semantic search & embeddings:** Append-only mmap float32 vector sidecar
  with tombstones (200k × 1536 load: 4.7 s / 5.0 GB RSS → ~0.4 s / ~0.1 GB),
  zero-copy active-session masking (246 ms → 40 ms), deterministic ranking,
  indexed `chunk_events` bridge (680 ms → 1.5 ms), partial covering identity
  index (15.7 s → 0.96 s at 460k), and WAL-aware cross-process cache witness.
- **Ingest, reads & startup:** Delta-maintained rollups (no-op ingest 2.2 s →
  0.1–0.5 s), per-run lookup memo, growth-gated `ANALYZE`, read-only `siftd show`
  and user SQL queries (8 MiB page cache), and lazy SSH/caveat imports
  (`siftd query` startup 288 ms → ~205 ms).

## [0.14.0] - 2026-11-28

### Added

- Added prices for `claude-fable-5-2`, `gemini-4-carbon`, `gemini-4-hydrogen`, `gemini-4-neon`, `chatgpt-image-latest`, `gpt-image-1.5`, `gpt-6-astra-healthcare`, `gpt-6.1-sol-healthcare`, `gpt-6.1-terra`, `gpt-6.2-astra`, `gpt-6.2-astra-healthcare`, `gpt-6.2-sol`, and `gpt-6.2-sol-healthcare`.

- `siftd ingest --import PATH` imports ChatGPT, Claude, and Gemini Apps exports from files or folders into a durable local mirror. `siftd adapters` reports mirror status and file counts.

- A weekly upstream check covers all seven core harnesses. Run `./dev upstream-format <adapter>` for the same comparison locally.

- `peek --follow` streams Antigravity CLI prompts, canonical tool calls, and cache-inclusive planner usage.

- Live `peek --json` exchanges expose `cache_inclusive_input_tokens` alongside native input. Claude follow events carry the corresponding delta.

- Conversation list and detail JSON include token reporting coverage by direction. Detail also carries whole-conversation input and output totals for windowed reads.

### Changed

- Pinned standard image-output prices for `gemini-2.5-flash-image`, `gemini-3-pro-image`, `gemini-3.1-flash-image`, and `gemini-3.1-flash-lite-image`. Cost estimates use one output rate per model, so text-only responses on these models are priced as image output. With no upstream cache rate, `gemini-2.5-flash-image` now uses its input rate of $0.30 per million cache-read tokens.

- Pi Coding Agent, GitHub Copilot CLI, OpenCode and VS Code Chat are core adapters. Weekly checks track changes in the upstream formats or published CLI releases.

- The stats cache, CLI and HTTP statistics now use one JSON encoder.
- Live session follow uses the same peek API as session detail.
- Doctor checks and embedding backends have independent contracts. Architecture tests reject cycles in both eager and function-local imports.
- CLI and REST search share result projections for chunks, conversations and threads.
- Push, pull and sent cursors use a shared configuration writer.
- Ingest and HTTP operations use the same owner-aware statistics cache refresh.
- Conversation and trace views use the same HTML tag controls.
- Session tag flags and the pending-tag resolver share their marker definitions.
- Database inspection, restore and receive previews, and vacuum run through the database API.

### Fixed

- Incremental push delivers edits to older conversations and resumes from confirmed revision IDs after a partial transfer. The first push after upgrading resends matching conversations once.

- Interrupted migration retries leave a standalone recovery snapshot. Database restore and its dry run check the backup and reject sources that still depend on SQLite sidecars.

- Health, sync status and the UI shell can inspect a database awaiting migration. Concurrent upgrades take one backup. Repeated failures retain the original and latest retry snapshots for each source schema version. HTTP data requests that time out on a busy database return 503 with `Retry-After`.

- Web imports preserve searchable transcripts across malformed updates, route mixed-provider ZIP entries to the correct adapter, and repair missing Gemini Web harness names.

- Copilot CLI discovers the current session directory, counts persisted per-call usage and maps built-in `grep` to `search.grep`.
- OpenCode reads native 2.x SQLite sessions, including split and inline tool calls. OpenCode input totals include both cache reads and writes. Output billing distinguishes separately reported reasoning tokens where the source establishes the convention.
- Copilot CLI stores whole-session model accounting separately from message observations. Conversation totals retain historical billed usage and ID-less calls without charging overlapping receipts twice. Workspace cost reports include billed sessions with no measured responses.
- Database upgrades refresh historical OpenCode input totals. Upgrade both database sync peers together; earlier siftd versions cannot write the upgraded schema.
- Run `siftd ingest --reparse -a copilot_cli -a opencode -a vscode` to recover newly decoded usage and tool facts for unchanged sources already ingested.
- VS Code Chat replays indexed array changes and property deletions, reads persisted turn usage and recognizes registered tool IDs in detail and filters. Model filters match both the selected model and a separately identified sole billed model.

- Canonical tool filters now include Pi’s built-in PowerShell, write, grep, find, and directory-listing calls.

- `siftd peek` recognizes Pi session files under `~/.pi/agent/sessions` even when another adapter accepts generic session paths.

- Live peek tool summaries retain the recorded call status. Antigravity follow shows a newly declared call as pending, and a later snapshot shows its recorded outcome.

- Antigravity CLI preserves partial planner token counts, including cache-only reads and measured zeroes. Reparse the source transcript to recover these distinctions in existing conversations.

- Claude follow retains tool calls and usage appended while the initial context is being displayed.

- Backfilling Claude cache usage refreshes the usage rollup and listing totals in the same transaction.

- Response event detail displays measured zero token counts and omits directions the provider did not report.

- The built-in `model-usage` report includes cache reads and writes in input and total Mtok.

- Vocabulary lookups use the active database transaction. Interleaved writers
  and failed ingests can no longer reuse another database's or a rolled-back
  row ID for a tag, harness, provider, model or tool alias. Workspace IDs are
  resolved again after a failed source.

- **Declared tool aliases take effect on a database that already holds the
  harness's calls.** Before an adapter declared `bash -> shell.execute`,
  ingesting its `bash` calls stored a self-alias (`bash -> bash`), and
  `tool_aliases` is unique per raw name and harness, so the declaration (0.13.1
  added Pi's, OpenCode's and Copilot CLI's) was silently dropped: new calls kept
  landing under `bash` and `--tool shell.execute` missed them. Over two weeks on a
  real server that was 176 of 358 shell sessions. Ingest now re-points a stale
  alias and moves that harness's stored calls; a new `tool-aliases` doctor check
  reports any left, and `siftd doctor fix --tool-aliases` repairs a database that
  doesn't ingest itself, such as a server.

## [0.13.1] - 2026-11-08

### Fixed

- **`siftd show` reports the same tokens as `siftd query`.** Since 0.9 every
  aggregate's input tokens are the true total, cache included, but the
  conversation detail still summed each response's raw `input_tokens`, which for
  Anthropic leaves the cache out. A cached Claude session's detail showed a
  fraction of its listing row: 161 of 458 conversations over two weeks on a real
  server, by up to 180x. The listing's live fallbacks (a conversation the
  rollup hasn't reached yet, a DB with no derived tier) summed raw input too, so
  a row's tokens jumped at the next rebuild. All of them now use the rollup's
  definition (`true_input_sql` over `response_usage_sql`, one place for every
  reader).

- **`siftd doctor` no longer reports a deadlock now and then.** Its checks
  run on a thread pool, and `embed-config` imported
  `siftd.embeddings.availability` directly while its neighbours imported the
  package, which imports that module: opposite lock orders. About 1% of runs
  under load (seen in CI on 3.12 and 3.14) failed three embedding checks with
  `deadlock detected by _ModuleLock(...)` and exited 1. Every check now enters
  through the package.

- **Listing conversations no longer costs a scan of the whole archive per
  row.** Each row's preamble check (a response with no parent prompt) was
  searched through the `parent_id` index, which holds every prompt under
  NULL, so `siftd query -n 1000` against a 20k-session server took ~21 s
  (~20 ms a row). Planner statistics chose that plan: they average rows per
  distinct `parent_id`, and NULL is one value. The check now reads one
  conversation's events (`idx_events_conversation_kind`), ~0.03 ms a row on
  an 800k-event copy.
- **A slow answer from an explicit `serve.url` is no longer taken for a
  missing server.** Once `/health` answers, a delegated request may take
  `serve.timeout` seconds (new, default 60) instead of 1, so a page of more
  than about fifty conversations from a remote server no longer answers from
  the local database instead. An auto-discovered loopback sidecar keeps the
  1-second bound.
- **Falling back from an explicit `serve.url` says so.** One line on stderr
  names the server, why it didn't answer, and that the local database is
  answering. The only trace was a `fresh-corpus` caveat, easy to read as a
  small archive.
- **Pi, OpenCode and Copilot CLI tool calls are stored under canonical
  names.** Their adapters declared no aliases, so `bash`, `read`, `edit`,
  `write`, `view` and `ask_user` sat beside every other harness's
  `shell.execute`, `file.read`, `file.edit`, `file.write` and `ui.ask`, and a
  per-tool count across harnesses split in two.
- **Claude Code's `BashOutput`, `ToolSearch`, `SendMessage`, `Workflow` and
  plan-mode tools, and Codex's `wait`, reach their canonical names.** Their
  aliases pointed at tools `CANONICAL_TOOLS` didn't seed, which
  `ensure_tool_aliases` skips without a word; those six are now seeded.
  Conversations already stored keep their raw names until
  `siftd ingest --reparse`. `tests/architecture/test_tool_aliases.py` keeps
  every alias seeded and every fixture tool name aliased or listed with why.

## [0.13.0] - 2026-10-23

### Added

- **`siftd ingest --reparse` applies adapter fixes to conversations already
  stored.** It re-parses every source, unchanged or not, and declines any
  replacement that would lose a tag you applied unless `--force` is given.
- **`siftd ingest` says when an adapter meets records it does not recognize.**
  A line per adapter appears only when records went unrecognized or could not
  be placed, and `--json` carries the counts. This is the first sign of a
  changed log format.
- **Adapter contract version 2.** An adapter declares `read` and `decoder` and
  siftd derives `parse()` and peek from them; the adapter template is a
  working decoder. Version 1 drop-in adapters load unchanged.
- **Tool calls record when their result arrived.** A `completed_at` attribute
  (UTC) sits beside the call's own time, which stays the time it was made.
- **`./dev probe` reports what each adapter drops.** A read-only comparison of
  every adapter's raw files with its parsed output, for development.
- **Prices come from models.dev.** `./dev pricing-sync` refreshes the shipped
  price list as a release step; Claude 5, gpt-5.6, gpt-6, Gemini 3.x and
  gemini-pro-latest are now priced, and a `pinned = true` entry keeps a hand-checked price.

### Removed

- **The `gemini_cli` adapter.** Gemini CLI became Antigravity; `antigravity_cli`
  reads it. Conversations already stored stay searchable.
- **`rebuild_fts=`, `siftd db merge --no-fts` and `serve.fts_rebuild`,** no-ops
  since 0.12.2 (#74). `siftd db receive --no-fts` stays accepted for sync clients.
- **The `debug_ids` trail of the removed `--debug-ids` flag** (#94). Serve ignores
  the `?debug_ids=` older clients still send.

### Fixed

- **Models reached through Copilot, pi or another multi-provider tool are
  priced.** A response is priced at its model maker's rate when the provider
  that served it has none (schema v14); local models stay unpriced.
- **OpenAI and Gemini cache writes no longer carry Anthropic's 1.25× surcharge.**
- **Claude Code sessions keep everything they hold.** A forked sub-agent's
  transcript, which was dropped whole, is stored; tool results written before
  their call are paired; a message streamed over several records is one
  response; `siftd peek` shows what ingest stores.
- **Prompts that share a timestamp keep their order.** Events now record their
  position (schema v13), so `--at-turn` and exchange-index tags find the right
  prompt; stored rows gain it when re-parsed.
- **A Claude Code reply that resumes after a Skill expansion or image stays in
  its own turn.** Its usage is still counted once.
- **VS Code tool calls appear where they happened** in `siftd show` and
  `siftd peek`, and peek no longer moves any adapter's calls after the text
  that followed them.
- **Grouped session lists show a sub-agent whose parent belongs to another
  user.**
- **Logs reached through a symlinked folder are read once.** With `~/.claude`
  linked to `~/.config/claude`, every Claude Code file was recorded twice,
  which also kept `--reparse` from updating those conversations.
- **Responses stored before a conversation's first prompt are shown.** A forked
  sub-agent's transcript rendered empty in `show`, export and the web folio; it
  now reads as a "Continued from" turn, and every surface counts turns the same
  way. Conversations without one number exactly as before. ([#93](https://github.com/kgruel/siftd/issues/93))
- **Claude Code token and cost totals count each message once.** A streamed
  message repeats its usage on every record, and every copy was summed (about
  2.3x the real figure); stored conversations correct on re-ingest. ([#97](https://github.com/kgruel/siftd/issues/97))
- **Codex sessions keep what they hold.** A forked child session has its own
  identity instead of colliding with its parent (11 shared ids), injected
  AGENTS.md and environment text is kept out of prompt search, each turn's
  model is the one it ran on, and embedded images no longer store raw base64.
- **Codex token and cost totals count every API call.** Each call's usage
  overwrote the last, so about 19% of tokens were kept; stored conversations
  correct on re-ingest. ([#98](https://github.com/kgruel/siftd/issues/98))
- **VS Code chat sessions keep their answers, tool calls and token usage.** The
  adapter read field names the real format never has, so every answer was
  dropped, every tool call was named `unknown`, and usage was never read.
- **Pi sessions are priced.** Each message's provider is stored instead of
  `multi` (16,375 of 22,372 responses on one machine now match a price), cache
  reads are counted the way pricing expects, and `siftd peek` shows pi's tool
  calls, which it showed none of.
- **Copilot CLI sub-agent turns name the call that spawned them,** tool calls
  keep the order the model requested them in, and a session with no messages
  is no longer stored as an empty conversation.
- **Aider sessions keep what they hold.** Text and tool output before a prompt
  are stored, token lines count as usage, a history file scanned under two
  spellings of its path is one conversation, and a session that grows is
  re-read.
- **OpenCode sessions stay current.** Writes still in SQLite's write-ahead log
  are seen, a session whose content changes is re-read even when its timestamp
  does not move, and one malformed row no longer aborts every session in the
  database. Peek does not preview OpenCode yet.
- **Antigravity tool results pair with the right calls.** Reminders and API
  errors no longer take a tool declaration (545 results had junk names), a
  turn's errors stay on that turn, and more sessions get a workspace.
- **Antigravity sessions now record their token usage**, which the adapter
  never read; cost stays empty until its models have pricing rows. ([#98](https://github.com/kgruel/siftd/issues/98))

## [0.12.4] - 2026-10-15

0.12.3 was tagged but never published: its package build failed. This release
is 0.12.3 plus the fix.

### Fixed

- **siftd builds and installs again from its source distribution.** Four plugin
  command files had a colon in their names, which uv 0.13.1 refuses to package
  and Windows cannot write; the commands keep their `/siftd:*` names.

## [0.12.3] - 2026-10-15

### Internal

- Ingest indexes each stored conversation through the same SQL definition of
  indexable text as merge and repair, replacing its per-block Python check; a
  ratchet requires every `event_content` writer to declare the function that
  writes its index. ([#75](https://github.com/kgruel/siftd/issues/75))

- `CHANGELOG.md`'s headings for 0.6.x and 0.10.0-0.12.2 are links again, and
  `[Unreleased]` compares from the latest release instead of v0.9.1;
  `tests/test_changelog.py` keeps the footer in step with the headings.

- A version bump that reaches a removal version in the compat ledger
  (`siftd.api.compat`) fails `./dev check` until the surface is gone, and every
  "removed in X.Y.Z" in the source must match a ledger entry
  (`tests/test_compat_ledger.py`).

- The GitLab mirror's `image:build` job (the homelab `siftd serve` image) is
  tagged `homelab`, pinning it to the Docker-executor runner. Untagged, it
  could be picked up by the instance's macOS shell runner, which ignores
  `image:`/`services:` and so has no dind.

- `./dev browser-smoke`'s fixture server now runs with its own `HOME` and XDG
  directories and an allowlisted environment. It inherited the developer's, so
  its live endpoints could read real agent session files; in 0.12.2's remote
  mode that reached the remote browser through the tunnel, contradicting the
  "fixture-only" description. Local mode kept it on the developer's machine.

- The `test-slow` CI job now runs on every CI event (pull requests, main
  pushes, and publish). It was gated on `github.event_name ==
  'workflow_call'`, which a called workflow never sees (it gets the caller's
  `push`), so the slow lane was skipped on every run, including every publish.
  `tests/test_ci_lanes.py` now requires pytest lane jobs to be unconditional
  and their `-m` expressions to match the `./dev test*` scripts.

- `./dev browser-smoke` waits on conditions instead of fixed sleeps: each
  navigation waits for its load event, each htmx action for the DOM it
  produced with htmx fully idle (no request in flight, nothing swapping or
  settling), each synchronous handler for its effect, all under explicit
  deadlines. The fixed settles (0.5-3.5s per step) were slow and a timing
  guess; a missed condition now fails naming it. Measured on a small sample
  (one baseline run per mode, a handful after): a full run took 7s locally
  instead of 78s, and 15-21s remotely instead of 86s.

- The architecture rule against raw SQL in CLI modules now runs. Its keyword
  regex required a literal backslash and its glob matched no CLI module, so it
  had never matched anything. The blob ref-count repair and `siftd id`'s turn
  lookup moved into storage; `db`'s inspection commands keep their PRAGMAs
  under a shrink-only allowlist. A positive control now guards the scanner.
  ([#62](https://github.com/kgruel/siftd/issues/62))

- One function, `schema_version(conn)`, now reads a database's schema version.
  The read was spelled inline 13 times across five packages; an architecture
  test keeps it single. Two `db` commands leave the raw-SQL allowlist.
  ([#67](https://github.com/kgruel/siftd/issues/67))

### Fixed

- **`siftd doctor` now tells you what to do about files that failed ingestion:**
  run `siftd ingest`, which retries them every time. Previously it reported only
  a count. Failed files that no longer exist on disk are counted separately and
  get no fix, since re-ingesting cannot clear them.
  ([#55](https://github.com/kgruel/siftd/issues/55))

- **Databases keep their query-planner statistics without `siftd db vacuum`.**
  Ingest, merge and receive finish with a bounded `ANALYZE` (about 1ms at 1M
  events); if it fails, a warning is logged and the ingest or push still
  succeeds. Fresh databases, including a receive-only server's, previously had
  no statistics, so some joins started from the unselective side.
  `siftd db vacuum` now runs a full `ANALYZE`.
  ([#80](https://github.com/kgruel/siftd/issues/80))

### Deprecated

These have had no effect since 0.12.2, which indexes merged content as part of
the merge. Each now warns, and is removed in **0.13.0**.
([#74](https://github.com/kgruel/siftd/issues/74))

- `siftd db merge --no-fts`.
- The `rebuild_fts` argument to `merge_database` and `receive_database`
  (a `DeprecationWarning` when passed).
- The `serve.fts_rebuild` config key: `siftd serve` warns at startup if it is
  set. Its `"scheduled"` value was never implemented.

`siftd db receive --no-fts` is unaffected and stays accepted, now hidden from
`--help`, with no removal scheduled. Sync clients send it, so warning or
rejecting it would break pushes from older versions. `db slice --no-fts` and
`db send --no-fts` still work as before.

`SearchChunk.to_render_dict(debug_ids=)` and serve's `?debug_ids=` are also
removed in 0.13.0, having missed their promised v0.10.0 removal.
([#94](https://github.com/kgruel/siftd/issues/94))

## [0.12.2] - 2026-09-29

### Internal

- Add an explicit, fixture-only Browserless mode to `./dev browser-smoke`.
  It uses native Playwright page CDP and a verified loopback-only SSH reverse
  forward, while the local mode keeps its isolated Chromium profile and now
  uses Chromium's mock Keychain.

- Count private Pi preflight refusals once per request, including empty source
  scopes; strengthen count, read-boundary, read-only, and secret-free fixtures.

- Add a private, fixture-only, read-only Pi identity exposure diagnostic; no
  identity policy, migration, live inspection, or public command is enabled.

- Isolate passive update checks per test so routine CLI calls cannot start PyPI
  daemons that overwrite another test's cache; dedicated notice/check tests
  explicitly opt in with fake IO and threads. ([#40](https://github.com/kgruel/siftd/issues/40))

- Preserve historical ingest, CLI-surface, and package-split drafts with a
  next-steps handoff; preservation does not ratify the proposed designs.

- **A new code path that destroys a conversation now has to say what happens to
  the tags and ownership attached to it.**
  ([#79](https://github.com/kgruel/siftd/issues/79))

### Fixed

- Clarify that `db merge`/`db receive --no-fts` is an accepted compatibility
  no-op, not a way to disable indexing; `db slice --no-fts` remains effective.

- **A push that replaces a conversation cleans up after itself by the schema's
  own rules.** Merge's delete closure was a hand-written second copy of what the
  tables already declare, and going stale once broke `siftd db pull`/`push`
  outright (#20); it is now the declared cascade. A merge that replaces every
  conversation it carries is ~15-20% slower; one that only adds is unchanged.
  A `--dry-run` merge now reports foreign-key violations instead of predicting
  success.
  ([#51](https://github.com/kgruel/siftd/issues/51))

- **Pushes carry conversation tags and matching source-keyed event tags.**
  Receiving a newer conversation previously discarded these tags; they are now
  carried with its ownership, as on re-ingest. Tags on blocks and events without
  a matching source key are still not preserved. Upgrading does not restore tags
  already lost.
  ([#77](https://github.com/kgruel/siftd/issues/77))

- **A conversation re-ingested after its transcript changed keeps its owner.**
  On a multi-tenant `siftd serve`, every replacement silently un-owned the
  conversation, and reads are owner-scoped — so it stopped being visible to the
  person who owned it. Existing un-owned conversations are not repaired by this
  change; re-push to restore ownership.
  ([#54](https://github.com/kgruel/siftd/issues/54))

- **`siftd search` now finds conversations that arrived by push or sync.**
  Merged content is indexed as part of the merge, so it no longer depends on
  whether the receiving side was configured to pay for a full index rebuild —
  which `siftd db push` to a local remote, and `siftd serve` at any
  `fts_rebuild` other than `on_push`, never were. A conversation *replaced* by
  a push had become unsearchable outright.
  ([#49](https://github.com/kgruel/siftd/issues/49))

- **Pushing no longer rebuilds the whole search index.** `--no-fts` on
  `siftd db receive`/`merge` and the `serve.fts_rebuild` setting are accepted
  and ignored — merged content is indexed either way. The trade: a push no
  longer *incidentally* repairs index drift it did not cause; use `siftd doctor
  fix` or `siftd ingest --rebuild-fts`, which is where repair already lived.
  ([#49](https://github.com/kgruel/siftd/issues/49))

- **`siftd show`, `siftd id`, and `GET /api/v1/events/{id}` no longer answer an
  event-ID prefix that names several events by silently picking one.** They now
  list the candidates and ask for a longer prefix, as conversation prefixes
  already did — ~1.8% of events in a million-event database share the 12-char
  prefix siftd prints. ([#33](https://github.com/kgruel/siftd/issues/33))

- **Looking a conversation, event, or content block up by ID prefix is ~100x
  faster on a large database** — the lookup now uses the primary-key index
  instead of scanning it. ([#33](https://github.com/kgruel/siftd/issues/33))

- **`siftd db pull`/`push` no longer skips conversations that started in the
  same second as its last sync.** Skipped rows are picked up on the next sync.
  ([#32](https://github.com/kgruel/siftd/issues/32))

- **Timestamps with no timezone are read as UTC everywhere rather than as
  local time**, correcting displayed times, `siftd peek` activity ordering, and
  the "N hours ago" labels in HTML output for conversations whose tool wrote
  its log that way. ([#32](https://github.com/kgruel/siftd/issues/32))

- **`siftd serve` now rejects an unparseable `since`/`before` with a 400**
  instead of silently applying a filter that matches nothing or too much; both
  accept the same vocabulary as the CLI (`7d`, `today`, ISO timestamps).
  ([#32](https://github.com/kgruel/siftd/issues/32))

- **`siftd ingest` now imports every session in an aider chat history, not just
  the first.** Files already stuck on this recover on the next ingest without
  having to change again. ([#36](https://github.com/kgruel/siftd/issues/36))

- **Gemini CLI chats that record no `lastUpdated` now pick up later edits**
  instead of freezing at whatever they held on first import.
  ([#36](https://github.com/kgruel/siftd/issues/36))

- **`siftd db pull`/`push` no longer fails permanently once the other side
  re-ingests a conversation you already have.** The replaced conversation also
  stops answering searches from its deleted text.
  ([#20](https://github.com/kgruel/siftd/issues/20))

- **`siftd query`, `search`, and `show` no longer read a snapshot older than
  the database** while `ingest` or `serve` holds un-checkpointed commits, and
  no longer report corruption in a healthy database when a writer checkpoints
  mid-read. ([#42](https://github.com/kgruel/siftd/issues/42))

  **The trade, stated plainly:** the 0.8.0 note below promising that "read-only
  commands no longer create surprise WAL/SHM sidecars" is retired for
  `query`/`search`/`show`, and for `doctor` below. Seeing committed data
  requires a plain `mode=ro` reader, which takes WAL read marks and so creates
  `-wal`/`-shm` it cannot remove on close. Any write to the database creates
  them anyway; the change is that a read alone now does too. Reads on genuinely
  read-only media are unaffected.

- **`siftd doctor` no longer reports on a snapshot older than the database.**
  Same cause as #42 above, found first here.
  ([#38](https://github.com/kgruel/siftd/issues/38))

- **Every default `db pull` after the first one works again.** `--since` and
  `--before` now accept ISO 8601 timestamps — which is what sync's own stored
  cursor is — anywhere the date vocabulary is accepted.
  ([#21](https://github.com/kgruel/siftd/issues/21))

- **`siftd db send`/`push`/`pull` explain a bad `--since` again**, instead of
  printing `invalid parse_date value`.

- **Aider conversations no longer disappear from delta sync**, which skipped
  them silently and permanently on any host west of UTC. Existing aider rows
  keep their local-time `started_at` until their history file changes and is
  re-ingested. ([#31](https://github.com/kgruel/siftd/issues/31))

- **`siftd doctor` no longer reports health it did not measure** — roughly one
  run in seven called an empty FTS index healthy — and runs ~18% faster on a
  4.8 GB database. ([#34](https://github.com/kgruel/siftd/issues/34))

- **`siftd db backup` can now read a database on read-only media**, where it
  previously failed outright — and refuses, rather than writing a
  complete-looking backup, when sidecar state beside the source holds
  transactions it could not include.
  ([#48](https://github.com/kgruel/siftd/issues/48))

### Internal

- An architecture ratchet enumerates every read-only open under `src/siftd/`
  and requires each to route through `connect_read_only`
  (`tests/architecture/test_readonly_opens.py`).
  ([#43](https://github.com/kgruel/siftd/issues/43),
  [#48](https://github.com/kgruel/siftd/issues/48))

- A read-only database open no longer clears the process-global vocabulary
  caches or opens a throwaway connection to check the schema version, so a read
  costs one connection and leaves other subsystems' caches warm.
  ([#47](https://github.com/kgruel/siftd/issues/47))

- The architecture ratchets share one definition of where the source tree is
  (`tests/architecture/support.py`), and a ratchet keeps it that way — the
  three-`.parent` walk had reached eight sites across seven modules.
  ([#45](https://github.com/kgruel/siftd/issues/45))

- `storage.embeddings.EmbeddingsConnection`, its `siftd_immutable` flag, and
  the `PRAGMA wal_checkpoint(TRUNCATE)` after a read-only auto-upgrade are gone
  — all three existed only because an open could be blind to the WAL.
  ([#42](https://github.com/kgruel/siftd/issues/42))

- CI installs uv via `astral-sh/setup-uv@v7`; `v4` declares `node20`, which
  GitHub force-runs on Node 24, surfacing as an intermittent `self-signed
  certificate` failure. ([#34](https://github.com/kgruel/siftd/issues/34))

## [0.12.1] - 2026-08-11

### Changed

- **Ingest stops full-scanning `ingested_files` on every replace.** A new
  `idx_ingested_files_conversation` index backs the "does another path point
  at this conversation?" question ingest now asks before replacing anything,
  and the `ON DELETE CASCADE` that fires on every conversation delete — both
  were table scans. Existing databases pick the index up on open; there is no
  migration to run.

### Removed

- **`cleanup_stale_sessions`**, which deleted stale session registrations
  *and* discarded their queued tags. It was never part of `siftd.api`'s
  documented surface, and it lost its last caller when
  `doctor fix --pending-tags` stopped treating deletion as a repair.
  `prune_stale_sessions` does the registration half without the data loss.

### Fixed

- **Pending session tags are applied again.** `siftd tag --session <id>`
  queues under the bare harness session id, but ingest drained the queue
  by the adapter-namespaced `external_id` (`claude_code::<uuid>`), so for
  Claude Code the queue never drained and every queued tag was silently
  lost. Ingest now falls back to the bare id (adapter-name prefix
  stripped, parent uuid for `::agent::` subagent transcripts), which also
  rescues queues stranded by earlier versions. The same mismatch left
  live sessions registered forever; ingest now unregisters the bare key
  too. Both key forms drain in one pass rather than only the first with
  rows: an agent tagging via `--current` queues under the prefixed id the
  session-start hook registered, while `siftd tag --session <uuid>` queues
  under the bare one, and a session routinely has both. (kgruel/siftd#28)
- **Ingest no longer discards a queued tag it could not apply.** The drain
  deleted every row for the session up front and only then resolved
  targets, so a `--last-tool-call` queued before any tool ran, or an
  `--exchange N` past the end of a still-growing transcript, was destroyed
  with nothing left for `doctor` to see. Rows are now consumed only once
  they have actually been applied; the rest stay queued for the next
  ingest or for `siftd doctor fix --pending-tags`. Ingest and recovery now
  share one target resolver, so they can no longer disagree.
- **Session tags stay with the session, not a subagent.** A subagent
  transcript shares its session's queue keys with the parent, so an ingest
  that reached the subagent first — routinely, when the parent is
  byte-stable while the Agent is still writing — took the tag and left
  `siftd query -l` pointing at a sidecar transcript. The drain now agrees
  with the recovery path (which already skipped subagent rows) and leaves
  those rows queued for the parent — and leaves the parent's session
  *registration* in place while it does. Unregistering every key form on a
  subagent's ingest told the recovery path the parent's queued rows were
  orphaned, so `doctor fix --pending-tags` would apply a `--last-*` marker
  against a parent transcript that was still being written. Ingest now
  unregisters exactly the keys it drained.
- **Conversation *and* element tags survive re-ingest, on every adapter.**
  When a transcript changes, ingest replaces the conversation row, and the
  polymorphic cleanup triggers took its `tag_assignments` with it — so
  tagging a live session lost the tag on the next ingest. Assignments are
  now snapshotted before the delete and re-pointed at the replacement rows
  (`applied_at` preserved) inside the same transaction: the conversation
  by its `external_id`, and prompt / response / tool-call / exchange tags
  by their event's `(kind, external_id)`, so a `--last-response` or a
  hand-applied element tag stays on the same turn instead of being
  destroyed by the next ingest. This now covers the session-dedup
  strategy (`gemini_cli`, `opencode`, `antigravity_cli`) as well as the
  file-dedup one, where the previous release note over-claimed. A
  replacement whose transcript no longer parses to a conversation has
  nothing to carry the tags to; it now says what was dropped instead of
  dropping it silently, and names every kind of loss it is holding — a
  conversation tagged only at block level skipped the warning entirely,
  because assignments that could never be re-pointed were not counted as
  "anything to report". Remaining limitations, deferred to 0.13.0:
  block-level tags (the trace-block surface) are not re-pointed, and
  `doctor fix --pending-tags` still resolves late-bound markers against
  whatever the transcript holds at that moment — now only a risk for a
  still-running session whose registration has lapsed, since a registered
  one is out of the fix's scope entirely. (kgruel/siftd#29)
- **`siftd doctor fix --pending-tags` repairs instead of deleting.** It ran
  `cleanup_stale_sessions`, so the remedy doctor advertised for stranded
  queued tags destroyed exactly the data that was recoverable. It now
  resolves each queued tag to the conversation its session became
  (matching the bare session id against the adapter-prefixed `external_id`,
  skipping subagent transcripts), applies it there — reusing the ingest
  drain's own resolution for `--last-*` and `--exchange` targets — and
  consumes the queue row. Rows that match no conversation are reported
  with their session key and **kept**; deleting them now takes the explicit
  `--discard-unresolved`. Recovery is scoped to sessions that are no longer
  registered, and "registered" now allows for either key form: the
  session-start hook registers `claude_code::<uuid>` while `tag --session`
  queues the bare uuid, so an exact-key scope called a *live* session's rows
  abandoned and resolved their `--last-*` markers against a half-written
  transcript, pinning the tag to a non-final turn. Stale session
  registrations are still pruned, but their queued tags are no longer
  pruned with them. This is the only
  recovery path for tags queued before the drain was fixed: a settled
  session never re-ingests. The `--json` output changes shape accordingly
  (`applied` / `unresolved` / `discarded` / `stale_sessions_pruned`,
  replacing `sessions_deleted` / `tags_deleted`), and the doctor check's
  wording no longer describes deletion as a fix. `unresolved` and
  `discarded` partition what was not applied — a row appears in exactly one,
  and `discarded` carries each deleted row's session key and reason rather
  than a bare count, so neither channel can present a deleted row as one
  that was kept.
- **`siftd doctor --strict` can reach green again.** Queued rows that the
  fix cannot apply are kept by design, but they were still counted as an
  actionable warning — so `--strict` (documented for CI) exited 1 forever
  and `doctor fix` kept advertising a fix that changed nothing. The check
  now reports three buckets, classified by the same resolvers the fix runs:
  rows whose session *and* target resolve stay a warning; rows waiting on a
  target the transcript does not hold yet (a `--last-*` marker with no such
  event, an `--exchange` past the end) become an `info` finding that says a
  later ingest may still land them; and rows whose session was never
  ingested become an `info` finding naming `--discard-unresolved`. That flag
  is scoped to the last bucket — a row still waiting on a target is one
  ingest away from landing, so discarding it would lose a live tag. The
  check also resolves the whole queue in a single pass over `conversations`
  instead of one full scan per queued session, which is what it takes to
  belong in doctor's fast lane on a real-sized database.
- **Concurrent ingests no longer poison a file forever.** Two overlapping
  `siftd ingest` runs (a cron entry plus a wrapper script on the same
  minute, or an event-driven ingest crossing a scheduled one) both parse the
  same changed transcript and both insert the same conversation; the loser
  hit `UNIQUE constraint failed: conversations.harness_id,
  conversations.external_id` and *discarded the winner's pointer*, leaving
  `ingested_files.conversation_id` NULL beside an orphaned conversation.
  That state is a fixed point — the NULL made the next re-ingest skip its
  delete, so it collided again — and a single process then reproduced the
  failure indefinitely: the transcript froze at whatever the first run
  captured, and search silently returned a stub. One reporter's host
  accumulated 415 such rows over eight days. Three changes: ingest's
  *database phase* now runs under a per-database advisory lock, so a second
  invocation reports briefly and exits 0 instead of racing (skipping is
  correct when an ingest is already writing). The lock is released before
  the post-ingest auto-index: embedding a stale set against a rate-limited
  remote backend can run for minutes after every write has landed, and
  holding the lock across that turned the window into silently skipped
  ingests — a cron tick or a scoped `--path` request getting `skipped` long
  after the conflicting writes finished. A duplicate-conversation collision
  now re-points the bookkeeping row at the conversation that already exists
  rather than clearing it, turning a lost race into a no-op. And the
  re-ingest path resolves the conversation by `(harness_id, external_id)`
  instead of trusting a NULL pointer, so rows already poisoned in the field heal
  themselves on the next ingest — including the ones whose transcript has
  since gone quiet, which is most of them: a row carrying an error is now
  re-examined whatever its stat says, because the failure write stamped the
  file's own hash and mtime and so hid it behind the unchanged-file skip
  forever. A row whose file is gone cannot be re-derived and keeps its
  marker; the conversation it produced stays indexed and searchable. The
  self-heal snapshots the orphan's tags and re-points them at the
  replacement, using the same machinery as a normal replacement — without
  that, the first ingest after upgrading would have destroyed the tags on
  every affected conversation at once. Thanks to the reporter whose
  cross-host analysis isolated this.
- **Ingest bookkeeping never asserts content it did not ingest.** Follow-up
  hardening on the above, from an adversarial review of the fix itself.
  The collision repair recorded the file's *current* hash and mtime while
  linking the conversation some *other* read had produced, so the next run's
  unchanged-file skip matched and the delta was never indexed — with the
  error cleared, the only signal was gone too. It now leaves the row's
  hash/stat at whatever was actually ingested, so the next run re-hashes and
  converges. Three related repairs: a failure after a successful ingest no
  longer NULLs the conversation pointer (the rollback has resurrected that
  conversation, so it is live, not stale — a transient `database is locked`
  used to orphan it permanently); the re-ingest path no longer deletes a
  conversation another path's bookkeeping row points at, which cascaded that
  row away and replaced a live transcript with a stale copy's content; and
  two paths carrying one session (a restored backup, an overlapping
  `--path`) settle on one conversation with a warning naming the duplicate,
  instead of taking turns replacing each other every run. That settlement
  now holds on the ordinary replace path too, which was the one delete site
  with no such guard: a content change on either copy deleted the shared
  conversation and cascaded the other copy's bookkeeping row and events
  away. A changed duplicate is linked, named, and left settled — its change
  is not ingested, because only the path holding the session's slot can
  write that conversation.
- **A locked-out ingest no longer looks like a successful one.** The lock is
  per-database, so `siftd ingest --path … --adapter …` blocked by a
  concurrent run did none of the work it was asked for — and said nothing,
  because output auto-quiets whenever stdout is not a TTY (every script and
  cron chain). A scoped run now reports the skip unless `--quiet` was passed
  explicitly. `siftd doctor fix` reported the same lock-out as an applied
  fix, printed "All fixes applied.", and cleared the finding from its cache;
  it now marks the step not applied and keeps the finding pending. When the
  advisory lock cannot be taken at all (an NFS mount that refuses `flock`),
  ingest still runs — refusing would be the worse failure — but now logs a
  warning instead of degrading silently.

## [0.12.0] - 2026-07-18

> The stewardship release. Adapters gain an explicit support contract —
> tiers, a per-adapter disable knob, staleness detection — plus a new
> family member (Antigravity CLI) and a round of parse-drift fixes for the
> ones that already ship. Errors stop being accidents: a two-branch
> exception taxonomy gives every failure a deliberate exit code, message
> shape, and HTTP status, enforced by an AST ratchet. And the web trace
> view learns per-block identity: tag any block where you read it, copy
> any block or tool payload verbatim.

### Added

- **Antigravity CLI adapter** — ingests `~/.gemini/antigravity-cli`
  sessions, with model identity resolved from the sidecar DB and
  background-task stitching.
- **Adapter support tiers + disable knob** — every adapter declares a
  support tier (surfaced by `siftd adapters`), and
  `adapters.<name>.enabled = false` turns an adapter off across ingest,
  peek, and doctor. A new `adapter-stale` doctor check flags adapters
  whose logs are present but no longer being picked up.
- **Trace-mode block surface (web)** — every content block in the trace
  view carries identity: a per-block tag affordance (block tags were
  already writable via CLI colon-paths; now they're visible and editable
  where you read), and verbatim copy for blocks and tool payloads via
  `/raw/{kind}/{id}` (`block`, `tool_input`, `tool_result`).
- **Exception reference** — generated `docs/reference/exceptions.md`
  documents the full error taxonomy and its exit-code/HTTP mapping.

### Changed

- **Errors carry a contract** — the `SiftdError` taxonomy splits failures
  into `UserInputError` (exit 2 / HTTP 400) and `DriftError` (exit 1 /
  HTTP 503). The CLI backstop renders clean one-line messages with
  optional hints instead of tracebacks — e.g. a stale embeddings index
  during `siftd search` now explains itself and suggests the fix — and
  serve maps the same taxonomy to status codes. Membership is enforced by
  an architecture ratchet test.

### Fixed

- **claude_code adapter drift** — `gitBranch`, `toolUseResult`, and usage
  parsing track the current log format.
- **codex_cli dual-path discovery** — sessions are found under both
  layout generations.
- **peek** — adapter alias drift refresh.
- **cli.md reference generator** — repaired via lane-registry
  introspection (the lanes help format had silently truncated it to zero
  sections); byte-reproducibility is now explicitly pinned to the
  canonical interpreter (Python 3.14 changed argparse usage layout).

### Internal

- Per-folder README documentation system with generated spans and a
  strict drift gate in `./dev check` and CI; `.claude` skills/commands
  tracked in-repo; hooks moved to tracked `.githooks`.
- Non-src simplification sweep: test-lane dedup, dead residue removed.
- Prefix-resolution primitive dissolved six copies of the
  resolve/ambiguity dance; `list_tags` count arms folded.

## [0.11.0] - 2026-07-08

> The search-coherence release. Element tagging lands as a first-class read
> path, and search stops being a matter of taste: embedding providers were
> benchmarked offline against a cached-artifact replica of the live engine,
> two redesigns (typed chunking, aggregate rollup) were **rejected on
> CI-backed empirical evidence**, and the one measured win shipped —
> dedup-on-RRF fusion, selected **per preset**: strong embedding presets
> (e.g. voyage) use RRF, weaker ones stay on narrow-then-rank. The search
> log begins accruing (local-only, opt-out), and the `query` command takes
> a deliberate clean break (see Breaking Changes).

### Breaking Changes (migration)

- **`siftd query` is a list command only — detail-view args and `query sql`
  removed** — `query` no longer accepts a positional conversation ID, the
  anchor/window flags (`--around`, `--turns`, `--from-start`, `--from-end`,
  `--at-turn`), `--summary`, or `--neighbors`; those belong to `siftd show
  <id>`, which already ran the identical detail handler. The deprecated
  `query sql <name>` alias is also removed. Both removed forms exit 2 with a
  redirect hint. Migrate: `query <id> ...` → `show <id> ...`;
  `query sql <name>` → `report <name>`.

### Added

- **Element tagging read-path** — tags can target conversation elements
  (prompts, responses, tool calls, blocks) via `TargetRef`, with filter-only
  retrieval (`siftd search --tag NAME` enumerates tagged elements without a
  query), `tag list --on KIND`, and web affordances for element tags.
- **Per-preset hybrid strategy (dedup-on-RRF)** — hybrid search fuses FTS and
  vector rankings with reciprocal-rank fusion plus conversation dedup on
  strong embedding presets, and keeps narrow-then-rank (recall 40, λ=0.7
  revalidated) elsewhere. Promotion was gated per preset by the offline
  bench: voyage cleared every promote gate; gemini failed the tool-query
  gate and ships narrow.
- **Search-log capture** — every executed search records its query, config
  fingerprint (backend/model/strategy/preset/recall/λ/mode), ranked result
  IDs, issuer (`cli`/`agent`/`web`), and a later "opened" signal (web-click
  precise; CLI heuristic, session- or 30-minute-window bound). **Local-only:
  never syncs, never leaves the machine.** On by default; opt out with
  `siftd config set search.log false`. Surface: `siftd search --history [N]`.
- **Bench harness (dev tool)** — the stage-1/2 offline search benchmark
  (`bench/stage1/`): cached-artifact replicas, ground-truth query classes,
  and a fidelity gate proving the replica reproduces the live engine's
  top-10 exactly. Standing policy: no search-behavior change ships without a
  bench re-gate (see `bench/README.md`).

### Rejected (measured, not shipped)

- **Typed chunking (stage 2)** — S1 ≤ S0 on both provider arms; hypothesis
  falsified, reverted.
- **Aggregate rollup** — conversation-dedup matched or beat aggregation
  everywhere it mattered; dedup shipped instead.

## [0.10.2] - 2026-06-26

### Fixed

- **`siftd install embed`/`serve` no longer drops the other extra** — on
  force-reinstall install methods (`uv tool`, `pipx`), `--force` rebuilds the
  environment from scratch, so installing one extra while the other was already
  present silently removed it. The reinstall command now preserves every
  already-installed extra (e.g. installing `serve` when `embed` is present runs
  `siftd[embed,serve] --force`).

## [0.10.1] - 2026-06-25

### Fixed

- **Bundled `siftd` skill updated for the 0.10.0 search surface** — the skill that
  ships with the package (installed into Claude Code / Pi / Codex / Gemini via
  `siftd install skill`) still documented the pre-0.10.0 CLI and would hand agents
  broken commands. It now uses `--view` for the result shape and `--mode` for the
  engine (`auto`/`fts`/`semantic`/`hybrid`), drops the removed `--embeddings-only`
  (use `--mode=semantic`), documents `search --around/--turns` directly (the removed
  `--context` is gone) plus the new `--tool`/`--tool-tag` filters, and replaces the
  removed `siftd tools` command with `siftd tag list --on tool_call`.

## [0.10.0] - 2026-06-25

> A UI-focused release in two halves — both reading surfaces rebuilt.
>
> **The web half** turns `siftd serve` into a real reading and analysis surface. The
> web UI is rebuilt as a single-rail "Swiss" shell — one canonical content area,
> URL-addressable state, light/dark tone — hosting first-class views: a conversation
> **folio** that toggles between a prose *reading* view and an event-sequence
> *trace*; a live **Sessions** view with sub-agent nesting; a Stats **reckoning**
> dashboard; **Tags** and **Workspaces** index views (both with per-owner pins); and
> a **Find** surface that runs the *actual* search engine over your facet filters,
> with the whole query carried in a shareable URL.
>
> **The terminal half** rebuilds the CLI's output on [painted](https://pypi.org/project/painted/):
> a bespoke "warm obsidian" theme (amber metric thread, cream body), a typographic
> transcript feed that renders markdown and drops the old border boxes, a search
> surface on a relevance rail, live progress bars, and a brand wordmark with a
> DC-match help redesign — plus a config-swappable `ui.theme`.
>
> The search layer behind both is overhauled: the engine (`--mode`) is now cleanly
> split from the result shape (`--view`), and the REST `/api/v1/search` route runs
> the full post-processing recipe and returns a render-ready `SearchView`. Several
> search flag/output/wire changes are **agent/script-facing** — see Breaking Changes
> first.

### Breaking Changes (migration)

- **`siftd search`: `--mode` now selects the engine; result shape moves to `--view`** —
  `--mode` is `auto`|`fts`|`semantic`|`hybrid` (default `auto` = hybrid when
  embeddings are installed, else fts). The render shape (formerly `--mode
  chunks|thread|conversations`) is now a separate `--view chunks|thread|conversations`
  flag. The old `--fts`, `--semantic`, `--embeddings-only`, and `--debug-ids` flags
  are **removed outright with no aliases**, and the legacy `--mode thread`/`--mode
  conversations` values now error with a hint to use `--view`. Migrate:
  `search --fts` → `search --mode fts`; `search --mode thread` → `search --view thread`.
- **Search output reports the resolved engine in `mode`; render shape moves to `view`** —
  search JSON/output now carries a first-class `mode` field naming the engine that
  *actually ran* (`fts`/`semantic`/`hybrid`) plus a separate `view` field for the
  render shape, uniformly across terminal, JSON, markdown, and serve. Previously
  `mode` named the render shape — that meaning is now in `view`. Scripts reading the
  search `mode` field must update (shape readers move to `view`).
- **`/api/v1/search` runs the full recipe and returns a `SearchView` envelope** —
  the REST search route now runs the same post-processing the CLI does
  (engine chunks → threshold/select/trim/enrich/sort/view-shape/full/around) and
  returns a render-ready `SearchView` (chunks/thread/conversations views plus
  `tier1`/`tier2`/`n_skipped`/`empty_reason`) instead of flat chunks. The deprecated
  `embeddings_only` query param is **removed** in favor of `mode`
  (`auto`|`fts`|`semantic`|`hybrid`); new recipe params
  `view`/`sort`/`select`/`threshold`/`full`/`around`/`turns` and the additive
  `tool`/`tool_tag` filters (see Added) now travel on the wire. Defaults reproduce
  the prior flat-chunks payload, but the wire contract is expanded/changed.

> **UI route churn (not a machine contract).** The single-surface rewrite deletes
> or repoints several htmx-driven HTML routes — the dead `/search` HTML route, the
> standalone `/stats` and `/peek` pages (absorbed into `/dashboard` and the Sessions
> view), the `/query?id=` detail branch, and the `/follow?poll=` fragment mode. A
> direct hit to `/peek` or `/stats` now 404s. **None of this touches `/api/v1`** —
> no documented JSON API contract changes here.

### Added

#### Swiss single-surface web UI

- **Single-rail Swiss shell** — the served UI is one left-rail shell over a single
  canonical content area (`#main`), replacing the old two-pane list/detail layout. A
  CSS-variable skin supports a light/dark tone toggle; every view mounts into the one
  swap target over a shared fragment. Deep links remap (`?id=` → Transcript, `?q=` →
  Search, `?follow=` → Sessions), and conversation rows across the Find list and
  search results open the detail view in place.
- **URL-as-state navigation** — the active view and its state are encoded in a
  canonical `/?view=<v>&<state>` address, so back/forward, refresh, shareable links,
  and deep links are all refresh-safe. Direct GETs to internal fragment routes
  (folio, dashboard, find, workspace, …) redirect to their canonical shell URL, and
  every rail item, model-brush, and workspace-sort pushes a deep-linkable URL.

#### The folio (conversation detail)

- **Transcript folio** — the conversation detail view is a new editorial "folio": a
  turn rail (scroll-spy "you are here"), a prose body (assistant *and* user turns
  render as markdown, section headings read as editorial landmarks), and a tool
  ledger. A ledger foot shows tokens, tool count, and cost — an em dash when usage is
  unpriced, never a fabricated `$0` — and hosts the curation affordances: interactive
  tag pills with an add input, plus Markdown/JSON export chips. The whole folio
  reflows responsively (container-query driven) into a footer band on narrow surfaces.
- **Folio reading/trace toggle** — the folio defaults to a *reading* view (prose,
  tool I/O folded into the ledger) and toggles into a *trace* view that inlines tool
  I/O in event sequence — each tool call a distinct collapsed card (info-blue call
  rail into the result, explicit ▸/▾ caret), thinking shown the same way. Expanding a
  tool result reveals the full output (no longer a 120-char preview), and trace mode
  drops the reading line-length cap so code and tool output use the full width while
  prose stays readable.

#### Sessions (live + sub-agent nesting)

- **Live Sessions view** — opens with a live zone of in-flight session cards
  (workspace, branch, model, adapter, exchange count, age) above a day-grouped
  timeline of ingested conversations; each day head shows session count, tokens,
  cost, and a 24-hour activity histogram. Clicking a card or row opens the folio;
  clicking a live card mounts the `/follow` tail. The standalone `/peek` page is gone
  — its scan is absorbed here. On a public bind with live endpoints disabled, the
  live zone and `/follow` are not served and the `?follow=` deep link degrades to the
  Sessions view.
- **Sub-agent nesting** — sub-agent conversations nest under their parent session as
  collapsed, indented rows behind a rotating-chevron disclosure, with a per-parent
  agent-count chip; expanding a caret reveals children without opening the parent.
  Day totals fold each parent's sub-agents back in so token and cost numbers stay
  complete. The Sessions list pages by top-level session (50 roots, each carrying its
  full sub-agent set); a sub-agent whose parent is off-page still renders, flagged as
  a sub row. Child rows label by agent type (plugin namespace stripped) and spawn
  time, read from the Claude Code `agent-<id>.meta.json` sidecar at ingest and
  persisted as a conversation attribute (reusing the polymorphic `attributes` table —
  no new schema).
- **Live follow renders as the folio** — the live-session follow view is the same
  folio rendered from a live source: rail, ledger, and token foot advance together as
  the session updates, the body stays pinned to the tail unless the reader scrolls
  up, and curation (tags/export) is suppressed pre-ingest since it needs the DB.

#### Stats reckoning dashboard

- **Swiss Stats "reckoning" dashboard (`/dashboard`)** — a live, owner-scoped usage
  dashboard. It opens with a standing block (period; three holdings —
  conversations, tokens, cost — plus the in/out token ratio), an activity trend with
  hour-of-day and day-of-week rhythm charts, an input-economy strip
  (uncached / cache-read / cache-write split with a cache-hit headline, shown only
  when the corpus reports cache tokens), two ranked accounts (model mix and workspace
  mix with token-sized bars and honest per-row cost), and a colophon (coverage,
  counts, active-days and longest-streak, last ingest). A Tokens|Cost measure toggle
  redraws every chart with no round-trip. Replaces the old two-pane `/stats` fragment.
- **Model brushing of the activity charts** — click a row in the dashboard's
  Model-mix account and the activity trend, hour/weekday rhythm, and input-economy
  strip re-scope to that model (charts relabel to "Activity · <model>", with a "show
  all" reset); the model account itself stays the global ranking and acts as the
  picker. Honoured via `/dashboard?model=<name>` only when the value names a real
  model in the corpus — unknown values fall back to the unscoped view rather than an
  empty scoped chart. The brush is a transient lens and does not push a deep-linkable
  URL.

#### Tags & Workspaces views

- **Tags view (`/view/tags`)** — a pinned zone plus a "Most used" headline over a
  namespace tree (flat tag names split on `:`). Each tag is ranked by its dominant
  per-grain count shown with its true unit (e.g. `312 conv` vs `198 calls`, never a
  grain-mix total). Clicking a tag drills into Find pre-filtered by that tag (a
  `?tag=` deep link that prefills and selects the tag in the filter strip), so a
  click lands on a refinable search surface rather than a dead table. Auto-applied
  tags (`shell:*` categories + `siftd:derivative`) are demoted from the headline so
  hand-curated tags surface, but remain in the namespace tree below.
- **Workspaces view (`/view/workspaces`)** — a two-tier nav with a Pinned zone and a
  Recent strip of cards over a sortable, client-filterable master list. Each row
  drills into a per-workspace detail dashboard (stat grid + usage rows + session
  drill) keyed on `?ws=`, showing the rollup's tokens and honest cost. Sort via
  `?sort=` ∈ {sessions, recent, tokens, cost}, with the magnitude bar following the
  active measure (dropped for recency). Viewing locally, a count-only caveat surfaces
  duplicate workspaces and points at `siftd migrate --merge-workspaces`.
- **Workspace detail gains cadence and subject tags** — the workspace-detail view
  (HTML and the matching REST/wire payload) now carries a Cadence strip (a per-day
  activity sparkline scoped to the workspace, peak day marked) and a "What it's
  about" set of tag chips counting the workspace's conversation-level tags, each
  drilling into Find scoped to that tag.
- **Per-owner pins for tags and workspaces** — pin/unpin tags (`POST /tag/pin`, new
  `tag_pins(owner, tag_id, pinned_at)` table) and workspaces (`POST /workspace/pin`,
  new `workspace_pins` table); pinned items lift into the head of their view. Both
  tables are created lazily on the next write-open (no `SCHEMA_VERSION` bump → no
  forced backup of an existing DB) and reads guard on the table's presence. Pins are
  owner-scoped and audited (`tag.pin`/`tag.unpin`); pinning requires the owner to
  actually participate (use the tag / be in the workspace), and a workspace pin
  cascades when the workspace is merged or removed.

#### Find — the search engine over facets, with state in the URL

- **Unified Find view (`/find`)** — the Swiss shell's Search slot is a working Find
  view composing a content-search box with workspace/model/tag/date facet filters
  over the conversation list. A meaningful content query routes through the real
  search engine (hybrid when the server has embeddings, graceful fts fallback
  otherwise) and renders ranked excerpt hits; an empty query keeps the facet-filtered
  recency list. The control strip gains a result-shape toggle
  (Excerpts/Thread/Conversations) and an embeddings-gated engine toggle
  (Auto/Hybrid/Semantic/Keyword), with the running engine named honestly in the
  header. An embed-path failure degrades to keyword search rather than 500-ing the
  pane, and raw FTS5 punctuation in the box is sanitized so it can't trigger a query
  error.
- **Find opens as a search surface** — Find now opens on a search prompt rather than
  a recency table. Typing runs the engine; a facet-only state (tag/workspace/model/
  date, no term) still browses the filtered list so the Tags and Workspaces
  drill-downs keep landing on conversations. The control strip is a two-state
  builder↔bar — a full builder when nothing is engaged, collapsing to a compact
  refinement bar with active facets shown as chips once a search or browse is showing
  — all CSS-only, so the search box keeps focus while typing.
- **Search state retained across navigation** — the full query (term, shape, engine,
  workspace, model, tag, owner, and date facets) rides the shell URL, so clicking a
  hit into the folio and pressing Back restores the prior results, and a refresh or
  shared link reproduces the whole query and rebuilds every facet control.
  Re-clicking the Search rail item resumes the last query rather than resetting;
  clearing the box drops the memory for a fresh start.
- **In-place context unfold in search results** — a chunks hit unfolds a window of
  surrounding exchanges inline in the results list, so you can judge relevance
  without leaving the page. The unfold widens through stepped rings (±2 → ±5 → ±10
  turns) before deferring to the full folio, and multiple hits unfold independently.
  The new `GET /find/context` route runs the same owner-scoped, anchored, windowed
  read the CLI's `--at-turn`/`--around` drive; the current ring rides the control
  URLs (no JS, CSP-clean), and a bad anchor or corrupt DB degrades to the collapsed
  trigger rather than a 500.
- **Search-hit unfold is a reading preview** — expanding a hit in place shows a
  reading preview (prose and thinking via the folio's reading emitter, each turn
  char-capped to a scannable excerpt) instead of inlining full tool I/O; the complete
  trace is one event-precise "open in folio" jump away.
- **Event-precise "open in folio" jump from search** — a search hit's folio jump
  opens *trace* mode anchored at the matched event, so you land on the match instead
  of the folio top. The matched event's ULID rides `mode=trace&event=<id>` through
  the folio URL (chunks hit, thread-view tier-2 hit, and the unfold's last ring all
  jump event-precisely), the page scrolls to and highlights the landed event, and a
  hard reload re-lands. The entry-point rule: search opens trace, the list opens
  reading; a reading-mode URL ignores any stale `event=`.
- **Tool and tool-tag filters in search** — filter search by tool use. The CLI gains
  `-t/--tool NAME` (canonical tool name, e.g. `shell.execute`) and `--tool-tag NAME`
  (tool-call tag, e.g. `shell:vcs`) on `siftd search`; `/api/v1/search` accepts
  matching `tool`/`tool_tag` query params; and Find adds a usage-ordered tool
  dropdown that round-trips through the canonical URL. Matching is conversation-level
  (any tool call in the conversation matches), consistent with `query --tool`.
- **Sort, threshold, and full-text controls in Find** — Find surfaces three existing
  search controls: a score/time sort toggle (time clamps to score for
  thread/conversation shapes where it doesn't apply), a minimum-score threshold input
  (with a distinct "No matches above the score threshold" empty state), and a
  full-text checkbox that shows untruncated excerpts. All three ride the canonical
  URL, with only non-default values appearing.
- **Stats and Workspaces resume last selection** — re-clicking the Stats or
  Workspaces rail item resumes the last model-brush or sort (like re-clicking Search
  resumes the last query) instead of resetting to the bare view, while keeping
  back/forward history intact.

#### Output & wire

- **`cost` field on conversation detail JSON** — `query <id>` JSON now carries a
  `cost` field (from the rollup's canonical conversation stats at depth ≥ 3), and it
  round-trips through the delegated wire form. `null` means "no priced usage" and is
  preserved distinctly from a real `0.0` — additive (new key).

#### Terminal UI — the painted refresh

- **"Warm obsidian" terminal theme** — the CLI's output is rebuilt on
  [painted](https://pypi.org/project/painted/) with a bespoke warm-dark theme: a
  single **amber metric thread** that gilds every count and figure, a cream body
  foreground (`palette.text`) for readable prose, and weight rather than colour as
  the structural accent. Section headings, report surfaces, and entity listings all
  draw from one shared vocabulary of atoms, so styling is consistent command to
  command instead of hand-rolled per surface.
- **Typographic transcript feed** — conversation bodies render as a typographic feed
  rather than boxed panels: the thinking/tool border boxes are gone, replaced by
  blank-line block breaks and a thinking label that pops, and **assistant and user
  turns render as markdown**. A **grain gutter** runs a per-line rail down the left
  encoding each line's kind (prose, code, thinking, tool I/O), and tool I/O wraps to
  the content width so it aligns under the rail.
- **Search surface on a relevance rail** — terminal `siftd search` is rebuilt on
  painted spans with a relevance rank rail; the top hits are expanded to show their
  full, word-wrapped, untruncated snippet while the tail collapses to one line each,
  so the strongest matches are readable at a glance and the rest stay scannable.
- **Live progress across long operations** — `siftd ingest` shows live progress bars,
  `sync push`/`pull` show live transfer progress, and `doctor --fix` runs on the same
  shared live region. All ride one generic `ProgressEvent`/`ProgressConsumer`
  contract so every long operation reports progress the same way.
- **Brand wordmark + DC-match help redesign** — `siftd --version` and the root
  `--help` now carry a brand wordmark, and the whole help tree is rebuilt on one
  unified grammar (root/branch/leaf) with a terse root, regrouped flags, and coloured
  examples — rendered at the terminal's true colour depth.
- **Config-swappable terminal theme** — `ui.theme` (`siftd` | `nord`) selects the
  terminal colour theme; defaults to `siftd`. Terminal only — it does not affect the
  web UI. Validated by `siftd doctor`.

### Changed

- **`siftd search --sort=time` now orders newest-first** — leads with the most recent
  matching hit instead of the oldest, matching the intuitive reading of a time sort
  and the browse list's default recency order; flows through CLI, REST, and the Find
  UI. A script depending on the old oldest-first ordering will see different ordering
  (flags/params unchanged).
- **`GroupUsage.cost` is now `float | None`** — model-mix and workspace-mix rows with
  no priced usage sum to `None` rather than a fabricated `$0`, carrying the same
  NULL-means-unpriced invariant `ConversationDetail.cost` already uses. The dashboard
  renders an em dash for unpriced rows, and coverage percentages floor instead of
  rounding up (e.g. `99.8%`, never a false `100%`). This is a Python API type change
  only — it does not appear on any JSON/REST wire.
- **`TagInfo` gains `pinned` and `auto`** — the `TagInfo` dataclass (and thus the
  `list_tags` JSON via `dataclasses.asdict`) gains two booleans: `pinned` (pinned for
  the effective owner) and `auto` (name is in the closed auto-applied vocabulary —
  `shell:*` categories plus `siftd:derivative`). Additive, defaults `False`.
- **Dashboard reads through the stats cache** — repeat dashboard loads no longer
  recompute the full-table stats sweep (~10s cold). The materialized stats cache
  gains an owner dimension (so a tenant never reads cross-tenant totals) and an
  opt-in DB-mtime freshness check (so a push-ingest or tag write invalidates it).
  Repeat loads drop from ~10s to ~0.02s.
- **`painted` dependency bumped to 0.4.0** — the terminal-UI refresh rides
  [painted](https://pypi.org/project/painted/) 0.4.0 (from 0.1.7), adopted from PyPI,
  for the theming, table width-budgeting, and live-progress substrate above.

### Fixed

- **`siftd serve` no longer freezes the event loop under slow reads** — every serve
  read handler (JSON API and HTML UI) ran as an async coroutine doing synchronous
  SQLite/filesystem work, so a single slow read stalled the whole server and
  serialized concurrent requests. Read handlers now run in the threadpool
  (`sync_to_thread`); write handlers that read the request body stay async.
- **`/meta` model dropdown is fast** — the `/meta` endpoint called `get_stats()` —
  full-table counts, token coverage, top tools — just to populate a model filter
  dropdown (~17s cold on a large DB). It now uses a cheap `DISTINCT` projection (new
  `api.stats.list_models()`), dropping cold `/meta` from 17.3s to 0.5s.
- **Tool results stored under the `content` key now surface** — tool results saved as
  `{"content": …}` (Claude Code and others) are now rendered. Previously shell/file-
  read tools showed an empty result and the generic path truncated to a 200-char JSON
  fallback regardless of the chars budget; file reads now surface their content,
  non-string results render as clean JSON, and the last-resort fallback respects the
  chars limit (full in the trace, capped in compact views). Shared with the CLI
  presenters, so terminal `--tools` gains the same result visibility.
- **Unpriced workspace cost shows an em dash, not a fabricated `$0.00`** — a workspace
  with no priced usage renders its cost headline as `—` instead of a
  self-contradicting `$0.00`. Cost is `None` end to end (the model-mix SQL no longer
  COALESCEs cost to 0), so the headline can never disagree with the per-model rows
  beneath it.
- **Cache-bust served static assets** — siftd's own static assets (`siftd.css`,
  `enhance.js`, `auth.js`) are versioned with a `?v=<mtime>` query so the browser
  refetches when their bytes change — a CSS/JS edit lands on the next page load
  instead of a stale cache surviving. Vendored, version-pinned assets are left alone.
- **Stale per-owner stats cache under concurrent writes** — served-dashboard stats no
  longer certify pre-write totals when a push lands mid-recompute. The cache
  freshness stamp is captured *before* the multi-second stats sweep rather than at
  write time, so a concurrent write leaves the stamp stale and the next read
  recomputes instead of returning out-of-date per-owner figures.
- **Cross-tenant tag-pin existence oracle** — pinning a tag now requires that the
  owner actually uses it. Previously a tenant could pin another tenant's tag and
  surface its name; the pin branch is now gated on owner participation (mirroring
  workspace pins), while unpin stays unconditional and the unscoped see-everything
  view keeps its existence-only guard.
- **Unescaped id in the export not-found fragment** — the served `/export` not-found
  fragment now HTML-escapes the reflected id, closing the lone escaping holdout among
  the error fragments.
- **Help renders at the terminal's true colour depth** — help previously rendered
  through a buffer that reported no TTY, downsampling the warm palette to 16-colour
  (and emitting malformed bare escapes that showed as terminal-default grey). Help
  now defers to the terminal's real colour depth (`COLORTERM`/`TERM`), so it renders
  in truecolour like every other surface.
- **Non-ASCII content degrades instead of crashing** — content with non-ASCII bytes
  on a strict-ASCII output stream now degrades gracefully rather than raising
  `UnicodeEncodeError` mid-render.
- **`NO_COLOR` honoured across all CLI output** — the `NO_COLOR` environment variable
  is now respected at every `print_block` site, not just the table paths.
- **`doctor --fix` survives a zero-column terminal** — the progress region floors its
  width so a 0-column pty no longer crashes the fix run.

### Internal

- **Search post-processing recipe homed in `api.search.process_search_view`** — the
  recipe was lifted out of the two CLI handlers into one place operating on
  `SearchChunk` end-to-end with a single render-boundary conversion; both CLI paths
  collapse onto it and the cli-private wrappers are deleted. No user-visible behavior
  change on its own — the parity it enables surfaces through the serve and wire
  changes above. This is the substrate the unified Find view and the
  recipe-on-the-wire REST route consume.
- **Golden adapter fixtures collapse to non-default fields** — adapter test golden
  fixtures now encode only the fields a case exercises, omitting any field equal to
  its dataclass default, so adding a new optional domain field no longer ripples a
  mechanical edit across all 11 fixtures.

## [0.9.1] - 2026-06-11

> Security-hardening release for `siftd serve`: findings F2–F9 from a serve-layer
> security audit, plus a three-tier CSP regression suite (static fitness function,
> HTML↔CSP cross-check, real-browser smoke via `./dev browser-smoke`) guarding the
> new policy.

### Added

- **Push response reports the server-stamped ownership count** — `siftd sync push` now shows how many conversations the server attributed to your authenticated identity ("Pushed 2 conversations (1.0 KB, 2 owned)"). Absent when the server doesn't report it (older server, local/SSH transport) rather than fabricating 0.

### Security

- **Security headers + CSP on all serve responses; CDN assets vendored** — htmx and Prism are now served from `/static/vendor/` instead of unpkg.com (no external script origin; closes the supply-chain vector). Every response carries a `Content-Security-Policy` (notably `connect-src 'self'`, which prevents a bearer token in `sessionStorage` from being exfiltrated off-origin even after a hypothetical injection) plus `X-Content-Type-Options`, `X-Frame-Options: DENY`, and `Referrer-Policy`. When an OIDC issuer is configured, `connect-src` widens to that origin so the browser PKCE login flow (which fetches discovery + token endpoints) keeps working. HSTS remains the reverse proxy's job. (finding F3)
- **Per-client rate limiting on serve** — default 600 requests/minute, keyed by the real client IP (trusted-proxy `X-Forwarded-For` aware, so it's effective behind Caddy), exempting `/static` and the health check. Configurable via `serve.rate_limit_per_minute` (0 disables). (finding F4)
- **Audit log for tag mutations** — apply/remove/rename/delete and live-session tag queueing now write an `audit_log` row (actor, action, target, source IP, timestamp), mirroring `push_log`, so destructive changes on the shared DB are attributable. (finding F6)
- **`/peek` and `/follow` are gated off on public binds** — these endpoints read the server host's session files and bypass owner scoping. They are no longer registered when bound to a non-loopback address unless `serve.allow_live_endpoints` is explicitly enabled. (finding F7)
- **Error responses no longer leak internal filesystem paths** — not-found errors on the dispatch, event-detail, and session-queue routes return generic messages; the detail (including absolute DB paths) is logged server-side only. (finding F8a)
- **`push_log` records the real client IP** — `X-Forwarded-For` is honored only from a configured `serve.trusted_proxies` allowlist (otherwise the connection peer is used), so provenance behind a reverse proxy is accurate and a client cannot spoof its recorded IP. (finding F8b)
- **`siftd serve` creates the team DB at startup** — a server-owned empty schema DB is created when missing, so the first push *merges* into it rather than adopting an uploaded SQLite file wholesale. (finding F9)
- **`siftd serve` fails closed on a public bind without auth** — binding a non-loopback address with authentication disabled is now refused (exit 2) unless the new `--unsafe-public-no-auth` flag is passed. Previously such a server started silently, exposing the entire corpus for read **and** write. The production container (`--host 0.0.0.0`) now requires a mounted `[serve.auth]` config (or the explicit override). (finding F2)

## [0.9.0] - 2026-06-09

> Two headlines. **The numbers are real now**: cache tokens are counted and billed
> (schema v9→v11 — usage rollup substrate, cache-inclusive token facts, pricing as a
> version-controlled reference), correcting reported tokens and cost by an order of
> magnitude. And **a new operating mode**: networked `siftd serve` with transparent
> thin-client delegation, plus the auth subsystem (device-code + browser PKCE login,
> JWKS validation) and a read-surface overhaul. Several output-format and flag
> changes are **agent/script-facing**; see Breaking Changes first.

### Breaking Changes (migration)

- **Reported token and cost numbers change — by a lot** — Anthropic cache tokens
  (previously stranded in schemaless attributes) are now part of the usage fact and
  are billed: `input_tokens` on aggregates means the **true total** (incl. cache
  read/creation), and cost is computed from four components with cache rates derived
  from input rates (Anthropic ×0.1 read / ×1.25 creation; override-only in pricing).
  On a real corpus this moved totals from 433M → 46.8B tokens. Scripts comparing
  against pre-0.9 numbers must re-baseline.
- **Schema v8 → v11 (three migrations, run automatically on first open)** — v9 usage
  rollup, v10 cache-inclusive usage facts, v11 pricing-as-reference. Each migration
  takes the existing single-transaction + pre-migration-backup path; a v8-or-older
  siftd refuses to open a v9+ database. Large DBs: expect a one-time backup copy.
- **Client send-token namespace moved to `[auth]`** — `serve.auth.delegation_token`
  is **removed**; the static bearer the CLI *sends* now lives in `[auth].token`
  (`env:`/`file:`/literal). `serve.auth.static_token` remains *server* validation
  config only. Shared-secret deploy: set `[auth].token` (client) and
  `serve.auth.static_token` (server) to the same value.
- **List `turns` column shows prompt count** — the combined `Xp/Yr` (e.g. `15p/34r`)
  is replaced by a single integer = prompt count (with `-v`, a separate `responses`
  column gives the response count). Applies to terminal/markdown/HTML. Scripts
  parsing `Xp/Yr` must update. `--json` fields unchanged.
- **Turn headers use role labels** — `[prompt]`/`[response]` → `[user]`/`[assistant]`
  in all human-facing output; search chunk badges go role-first
  (`prompt → USER`, etc.). Machine-readable `kind`/`chunk_type` in `--json` unchanged.
- **Conversation ID display widened 8 → 12 chars** — zero collisions at 12 across an
  11,771-conversation DB (623 colliding prefixes at 8). Display-only; update grep
  patterns. (Supersedes an earlier in-cycle move to 8.)
- **Ambiguous prefix now exits 2, lists matches** — `siftd query`/`tag`/`id` no
  longer silently first-match an ambiguous prefix (was non-deterministic). Use a
  12-char or full ID.
- **`siftd search` flags refactored into orthogonal axes** — `--first`/`--by-time`/
  `--thread`/`--conversations` **removed** → `--select={all,first}` +
  `--sort={score,time}` + `--mode={chunks,thread,conversations}`.
- **`siftd search --context N` removed** — migrate to `--around "phrase" --turns -2:+2`.
- **`siftd query <id> --exchanges N` requires an anchor flag** — implicit tail
  behavior removed; use `--from-end --exchanges N`.
- **`siftd search --turns` without `--around` exits 2** (was 1) — consistent with
  other argparse-layer rejections.
- **`Fidelity` is required on `list_conversations`/`get_conversation`/`export_*`** —
  CLI/serve pass the cross-stage `Fidelity` contract into the fetch layer; the
  `include_thinking`/`include_tool_content` booleans are gone from those signatures.
  HTTP wire on `/api/v1/conversations/{id}` is unchanged (still accepts the booleans,
  translated internally).
- **`siftd tools` command + `/api/v1/tools*` routes removed** — express via the events
  substrate: `siftd tag list --on tool_call --prefix shell:` (add `--by-workspace`
  for the breakdown). `[tools]` config keys are now ignored; lost: percentage display.

### Added

- **Usage rollup substrate (`usage_by_conv_model`) — schema v8 → v9** — a new
  ingest-time fact table at grain `(conversation_id, model_id, provider_id)` that
  backs per-model/-provider/-workspace/-harness/global token+cost aggregates with a
  single cost definition. `conversation_stats` is now *re-derived from* this rollup
  (cost summed to conversation grain, rounded once); values are unchanged — verified
  byte-identical across the full corpus (0 cost/token/count diffs over 12,760
  conversations). The v9 migration backfills the table and re-derives stats inside
  the existing single-transaction + automatic pre-migration-backup path. Foundation
  for the rest of this release's cost-coherence work (S2/S3 read re-point, the
  `stats --by model` fan-out fix, v10 cache truth, v11 pricing reference — below).
- **Cache-inclusive usage facts — schema v9 → v10** — cache read/creation tokens move
  from schemaless attributes into the usage rollup as first-class columns; cost
  becomes a four-component sum (input, output, cache-read, cache-creation). Verified
  to the cent against a live corpus. Surfaced and closed the second gap: previously
  ~43% of input tokens were silently unpriced.
- **Pricing as a sourced reference — schema v10 → v11** — the pricing table is now a
  projection of a version-controlled reference (`siftd/data/pricing.toml` + user
  override at `~/.config/siftd/pricing.toml`), UPSERTed on every open: never
  born-frozen, never contaminated by sync (`_map_pricing` deleted). Rows carry
  provenance (`source` citation + `as_of` date). `siftd backfill --pricing`
  reprojects the reference and rebuilds the cost rollup after editing the TOML;
  a new doctor check audits provenance.
- **Browser PKCE login — the browser is a client** — `siftd serve` gains an
  auth-code+PKCE flow (`auth.js` SPA) so the web UI authenticates against the same
  OIDC issuer as the CLI; serve still only ever *validates* a bearer.
- **`GET /api/v1/workspaces/{id}` + workspace-detail Operation** — workspace detail
  through the dispatch pipeline (ULID-first identity), with fidelity-gated tag
  activity enrichment and a general `?visible=` field-selection mechanism.
- **`siftd auth login` — client-side OAuth device-code acquisition (RFC 8628)** —
  interactive token acquisition so remote-human clients stop hand-pasting bearers.
  Runs the device-authorization flow against `[auth].issuer` (browser URL + code),
  stores access+refresh `0600` under `~/.local/state/siftd/credentials/` keyed by
  issuer, and presents it automatically on delegated reads. Refreshes **proactively**
  near expiry and **reactively** on `401` (gated on a stored credential existing).
  Adds `siftd auth status`/`logout` and the `[auth]` namespace (`issuer`, `client_id`,
  `scope`, optional endpoint overrides) — distinct from `serve.auth.*`. serve still
  only ever *validates* a bearer.
- **`siftd serve` thin-client delegation** — `query`, `query <id>` (JSON + non-JSON),
  `search`, `tag`, `stats`, `workspaces`, `export` delegate transparently to a
  configured remote `serve.url`; local execute remains the fallback.
- **Production container image + homelab build pipeline** — multi-stage non-root root
  `Dockerfile` (~315 MB) with `/api/v1/health` + `ca-certificates`; GitLab CI builds
  and pushes `registry.gruel.network/gruel/siftd:{latest,<sha>}` (gruel.network mirror).
- **Windowed HTTP push for large-history seeds** — `siftd db push` splits DBs over the
  server's advertised `max_body_size` into resumable time-ordered date-window POSTs,
  with 413-triggered recursive bisection. Steady-state incremental pushes are unaffected.
- **`serve.request_max_body_size` knob** (default `500MB`, SI suffixes) — fixes
  Litestar's 10 MB cap rejecting realistic `siftd db push` payloads; matches the
  reference Caddyfile `max_size`.
- **`/api/v1/export?format=md|json`** — format-aware path returning a rendered
  `ExportArtifact`; legacy (no `format`) returns `{"conversations": […]}` unchanged.
- **`/api/v1/conversations/{id}` anchor + window query params** (`anchor`,
  `anchor_value`, `window_start`, `window_end`) — mirrors the CLI axes so delegated
  `siftd query <id> --json --at-turn N` anchors.
- **Anchor + window navigation axes on `siftd query <id>` and `siftd search`** —
  anchors (`--from-start`/`--from-end`/`--at-turn N`/`--around PHRASE`) compose with
  windows (`--exchanges N`/`--turns A:B`, spaced or `=` form). `--around` uses the FTS5
  index; multi-match and no-match emit disambiguation/locate hints.
- **`turn_index` + `event_id` in all search results** (FTS5/semantic/hybrid) — human
  output appends `→ siftd query <id> --at-turn N`; `--json` includes both.
- **Caveats substrate** — `Finding.channel` (`text`/`json`/`both`), `Finding.field`,
  `Literal` `severity` (`info`/`warning`/`error`/`hint`), per-collection caps, and
  `--no-hints` on `doctor` + `query`. Producers added: `ingest-status`, `fts-stale`,
  `embeddings-stale`, `workspace-identity`, `active-sessions`, `pending-tags`,
  `fresh-corpus`, `adapter-health` warnings, `search-mode-degraded`,
  `search-tagging-tip`, `query-empty-tip`.
- **`siftd id <ULID>`** — classifies a ULID as conversation or event with a one-line
  summary + view hint (`--json`; exits 0/1/2).
- **`siftd tag apply`/`remove` subcommands** + **`siftd tag list --by-workspace`** —
  explicit verb forms for agents/scripts; per-workspace event-tag counts.
- **`siftd db restore`/`receive --dry-run`** — preview destructive ops (paths, schema
  direction-of-change, per-table row counts) without writing.
- **`siftd query --stats` corpus-aware** — view count/tokens against corpus totals.
- **`siftd peek --follow --timeout SECONDS`**, **`--latest` alias for `--last`**
  (`tag`/`export`).
- **`docs/guides/delegation-contract.md`** — names the local/wire-forms pattern and the
  8-rule contract every delegated path follows; pinned by `tests/test_op_route_parity.py`.

### Changed

- **Usage read-sites re-pointed to the rollup (S2/S3)** — per-model/-workspace/
  -harness aggregates, slice/merge derived-tier rebuilds, and token coverage all
  read from `usage_by_conv_model` instead of recomputing from events; the 21%
  mispricing harness-source cost fallback is retired (slices carry fallback pricing
  forward instead). — the four scattered op↔wire workarounds
  (`_LOCAL_FN_EXCLUDE`, `_WIRE_EXCLUDE`, `_SERVE_PARAM_MAP`, `_expand_for_wire`) are
  replaced by a per-op `OpSpec` registry plus `Operation.to_local()`/`to_wire()`/
  `to_wire_body()`; `to_wire()` raises `MissingOpSpec` for unregistered paths instead
  of silently sending every key. Internal; no CLI/wire-visible change.
- **Caveat output capped per collection** — max 1 hint, max 3 infos (excess → one
  "+N more" notice); warnings/errors uncapped.
- **`siftd ingest` quiet when stdout isn't a TTY** — only the totals line prints when
  piped (one-time stderr hint; `-v`/`-q` honored).
- **`siftd db --help` epilog grouped** into Inspection / Maintenance / Sync / Sync remotes.

### Fixed

- **`stats --by model` cost fan-out (up to 290×)** — per-model cost was recomputed
  through a join that fanned out across providers/rows, inflating a real corpus's
  per-model totals to ~$913k against a ~$3.1k whole-corpus figure. Aggregates now
  read the rollup at its native grain; one cost definition everywhere.
- **Model identity at canonical grain across the stats surface** — the model ledger
  groups/displays by canonical `name` (raw spellings like `claude-haiku-4.5` /
  `claude-haiku-4-5` no longer split rows), model counts count canonical names
  (`fetch_table_count`), and the model-filter dropdown lists canonical names.
- **`fmt_tokens` rolls over through M/B** — 44.4B tokens rendered as `44443867k`;
  the formatter only had one rung. Now climbs k → M → B. — a non-empty table naming no
  recognized mode now fails loudly at boot (with a stale-`delegation_token` hint)
  instead of fail-closing `401` opaquely on every request.
- **OIDC: PyJWKSet → PEM key extraction** — `_validate_oidc` passed the whole
  `PyJWKSet` to `jwt.decode` (accepts one key) → `TypeError` → HTTP 500 on every
  OIDC-protected request. Now extracts the matching `PyJWK` by `kid`. (OIDC had never
  worked end-to-end; caught by the docker-compose smoke harness.)
- **OIDC: JWKS refetched on unknown `kid`** — a signing-key rotation previously rejected
  every fresh token for up to the 3600s TTL (failing closed). Now force-refetches once
  (rate-limited to 60s) before rejecting, mirroring PyJWT's `PyJWKClient`.
- **OIDC: `iss` mismatch logged at WARNING** — a client/server issuer misconfig
  surfaced only as a bare `401` + refresh loop; now logged loudly (both values non-secret).
- **Reactive refresh no longer re-sends a stale "winner" token** — `_locked_refresh`
  returned a differing stored token without a freshness check; now falls through to a
  real refresh unless that token is fresh.
- **`siftd search --fts` delegates when configured** — two silent short-circuits
  skipped delegation for the FTS path; `/api/v1/search` now accepts `mode`
  (`semantic|hybrid|fts`). (P7)
- **FTS5 index rebuilt after first-push** — `receive_database` `_create_from_source`
  returned without rebuilding `content_fts` even when `rebuild_fts=True`, so post-seed
  FTS queries were empty. Now rebuilds before returning.
- **Delegated reads reach the homelab** — when `serve.url` is explicitly set, the
  local-vs-server DB-path SHA256 check is skipped (it was structurally incompatible with
  the documented topology; every delegated call silently fell back to local). Loopback
  still enforces the check.
- **Delegated responses tolerate schema drift** — deserializers return `None` (→ local
  fallback) on mismatch rather than raising.
- **Caveats threaded across the delegation wire** — the typed deserializers extracted only
  result rows and dropped the envelope's `caveats` key, so every delegated read (`query`
  list + both `search` paths) emitted `caveats: []` — a thin client silently claimed a
  healthy index. The server's caveats (stale embeddings, degraded mode, truncation) are now
  preserved and reconstructed client-side (defensive: unknown keys dropped for newer-server
  tolerance).
- **Push errors return structured 4xx, not opaque 500** — the HTTP push route let
  `receive_database` exceptions fall through to a generic 500, and the client wrapped any
  non-413 as `"Push failed: HTTP 500"`, hiding the cause (a version-mismatched member failed
  every push unactionably). The route now maps a non-SQLite body → `400 invalid_source`,
  preflight failure → `422 preflight_failed`, schema-version mismatch → `409 schema_mismatch`,
  locked DB → `503 database_locked` (mirroring the SSH receive envelope); the client surfaces
  the `error_type` with an actionable message.
- **Orphan `content_blobs` GC'd on merge** — blobs were copied wholesale but their referencing
  `event_tool_call` rows were filtered to landed events, so a blob whose referrers were skipped
  (dedup'd duplicate, non-landing event) lingered at `ref_count=0` forever — one leaked blob per
  unreferenced source blob on every overlapping re-push (unbounded growth). The merge now deletes
  the src-introduced blobs the ref_count recompute proves unreferenced.
- **Server 4xx surfaced on delegated reads** — a 4xx now raises `ServeRequest4xx` and
  prints a named-server error + exit 1 (was swallowed → misleading local fallback).
  Unreachable/5xx still fall back. (P6)
- **Anchor errors on delegated `query <id>` return 400, not 500** — `AnchorOutOfRange`/
  `AnchorNotFound`/`AnchorPhraseInvalid` now caught explicitly.
- **Wire params no longer leak** — `wire_query` expands `Fidelity`, drops `None`, strips
  local-only keys (`db_path`/`embed_db`/`around`).
- **Silent prefix-collision resolvers converged** — three resolvers
  (`fetch_conversation_by_id_or_prefix`, `resolve_entity_id`, `get_conversation_metadata`)
  unified into `resolve_entity_id`, raising typed `AmbiguousPrefix` (exit 2 / HTTP 400);
  serve UI ambiguous paths no longer 500.
- **`--turns -2:+2` (spaced) parses** like the `=` form; **`embeddings-available` doctor
  finding is `warning`**; **`siftd query -s` hints toward `siftd search`**; **search
  caveats now render** across terminal/markdown/HTML/JSON.
- **CI green recovery** — three lanes red 9 days: `ingest-stale`+`ingest-errors` both
  fire on stale+error DBs; py312 snapshots regenerated; `TestSortAxisValidation` catches
  `SystemExit(2)`.

### Security

- **Workspace-detail cross-tenant read IDOR closed** — `GET /api/v1/workspaces/{id}`
  returned detail for workspaces the requester didn't own, and a path-substring
  filter could bleed sibling-workspace rows into scoped aggregates; both now
  owner-scoped end-to-end (with an IDOR regression test).
- **`/stats` usage breakdowns owner-scoped** — per-model/-workspace breakdowns on a
  multi-tenant serve previously aggregated the whole corpus regardless of requester.
- **Write-path multi-tenant IDOR closed — the merge is now owner-partitioned** — the
  merge threaded the pushing identity in only to *stamp* new conversations, never to
  *gate* writes/replaces. On a multi-tenant `serve` deployment one authenticated client
  could (a) push a slice whose child rows (events, content, tool calls, attributes, tags)
  reference another tenant's conversation/event IDs and have them grafted in, and (b) — the
  most reachable variant, needing no knowledge of the victim's server IDs — push a
  conversation sharing another tenant's natural key `(harness_id, external_id)` with a newer
  ULID, **deleting that tenant's conversation and all its children** and re-stamping the
  victim as owner of the attacker's content. `merge_database`/`receive_database` now take the
  pushing `user_id`; every cross-DB INSERT/DELETE and the stale-conversation replacement are
  confined to conversations the pusher owns or that are unowned. Single-tenant / SSH merges
  (no `user_id`) are unchanged.
- **Staged (deferred) merges carry the pusher identity** — `sync_inbox` gains `user_id`/
  `push_id`; `stage_payload` persists them and `process_inbox` replays them into the
  owner-partitioned merge, so a staged push is owner-scoped exactly like the synchronous
  path (closing the seam before the inbox is wired to multi-tenant HTTP push).
- **Caveat producers suppressed on owner-scoped requests** — producers query the whole DB
  (corpus counts, ingest/index health, pending-tag totals) with no owner predicate; on a
  multi-tenant request they would report whole-server aggregates to a scoped tenant. They are
  now skipped whenever an owner scope is active (single-tenant/local keeps them).
- **OIDC: `iss` required and validated** — `_validate_oidc` previously checked `aud` +
  signature but not `iss`; now `iss`/`aud`/`exp` are all required and `iss` is compared
  to the configured issuer.
- **OIDC: `identity_claim` must be present and non-empty** — was falling back to a
  synthetic `"unknown"` `sub`, collapsing distinct subjects under one owner.
- **OIDC: discovered `jwks_uri` must share the issuer origin** (scheme+host+port) — a
  compromised discovery endpoint can no longer redirect to an attacker-controlled JWKS.
- **Delegation: a rejected `env`/static token is never swapped for a device-code
  credential** — tokens are source-tagged; reactive refresh is gated to the
  `device-code` source, preventing silent mis-attribution of server-side writes.
- **Introspection cache bounded + `sha256(token)`-keyed** — no plaintext-token keys,
  1024-entry cap (expired-first eviction); was a soft memory-DoS.

### Removed

- **`siftd search --context N`** (no alias — `--around` anchors differently; would
  silently shift meaning). Migrate to `--around "phrase" --turns -2:+2`.
- **`siftd tools` command + `siftd.api.tools` + `/api/v1/tools*` + `?tools=` UI knob** —
  superseded by the events substrate (`siftd tag list --on tool_call`).
- **FTS5-fallback inline prints + empty-result inline tips** — now routed through the
  caveats channel (`search-mode-degraded`, `query-empty-tip`; suppressible via
  `--no-hints`, excluded from `--json`).
- **`ambiguous-id` caveat producer** — superseded by the `AmbiguousPrefix` exception
  (prevents silent first-match at the source rather than patching post-render).

### Docs

- **Authentik→siftd auth-migration runbook re-grounded to current code**
  (`docs/ops/authentik-auth-migration-runbook.md`) — verified claim-by-claim against
  current `serve/auth.py` + Authentik 2025.x: removed the false trailing-slash `iss`
  "code-level blocker" (handled by the normalized compare at `serve/auth.py:275`), added
  a Phase-0 deployed-build gate, clarified the `iss`-lenient/`aud`-strict asymmetry,
  corrected drifted `auth.py:NNN` → `serve/auth.py:NNN` refs, and fixed the
  Encryption-Key field-move attribution (2025.10.1, not 2025.12).

## [0.8.1] - 2026-05-07

### Added

- **Event IDs in JSON (default-on)** — `Turn` gains `prompt_id` / `response_ids[]` / `tool_call_ids[]`; `NarrativeBlock` gains `event_id`; `ToolCallDetail` gains `tool_call_id`. Search chunks emit `chunk_id` / `source_ids` by default. Enables agents to round-trip event IDs through query → tag / detail surfaces without secondary lookups.
- **Late-bound `--last-*` pending tags** — `siftd tag --session <id> --last-{prompt,response,exchange,tool-call}` queues tag intent against a live session; resolution to the most-recent matching event happens on next `siftd ingest`. Schema-additive `last_marker` column on `pending_tags` (in-place rebuild on first open). New `POST /api/v1/sessions/{id}/tags` HTTP route.
- **Event detail surface** — `EventDetail` dataclass + `get_event(id, *, include_neighbors=False)` API. `siftd query <event_id>` smart-routes via prefix-match across event kinds. `GET /api/v1/events/{id}` HTTP route.
- **Tag-prefix conventions table** — `[tag_prefixes]` config section with built-in defaults (`decision:`, `research:`, `useful:`, `rationale:`, `genesis:`). `siftd config tag-prefixes [--json]` dumps the resolved table. Groundwork for future skill/hook consumers; no runtime consumer in this release.

### Changed

- **CI matrix expanded to Python 3.12, 3.13, and 3.14.** Previously only 3.12 was tested; argparse formatting differences in later versions had silently slipped past CI. Help-snapshot tests now run on every matrix version via per-version snapshot directories at `tests/snapshots/__snapshots__/py{ver}/`. Snapshot policy: `docs/guides/snapshot-policy.md`.

### Deprecated

- **`--debug-ids` flag and `debug_ids` kwarg** — Now a hidden no-op (chunk_id and source_ids ship by default in JSON). Accepted on `siftd search`, `to_render_dict()`, `render_search()`, and the serve render context through v0.9.x; removed in v0.10.0.

### Removed

- **`siftd tool-search` command and its denormalized projection table.** The `tool_search` table and `tool_search_fts` virtual table are dropped in schema migration v8 (validated against a 2.7 GB production DB: 200k+ tool_search rows reclaimed in <10 s, ~11% DB size recoverable via `siftd db vacuum`). Capability lost: bare-text FTS over a 280-char tool-call result snippet. Tool-call queries now go through the events substrate via `siftd query --tool` and structured tag filters. The `/api/v1/tool-search` HTTP route, the serve HTML `/tools` page, and the `tools.limit` config key are also removed.
- **`siftd tags` command.** Deprecated command removed. Use `siftd tag list`, `siftd tag rename`, or `siftd tag delete` instead.

### Fixed

- **Polymorphic tag filter** — `siftd query -l <tag>`, `--all-tags`, and `--no-tag` now match tags applied at any conversation-bearing target_kind (`conversation`, `prompt`, `response`, `tool_call`, `exchange`). Previously, after the polymorphic storage refactor (v0.8.0), only conversation-scoped tags were visible to these filters; tags applied at event granularity were silently invisible. New `--on KIND` flag opts into legacy single-kind filtering.
- **Test suite stability under restricted environments** — 5 git tests now pass under sandboxes without git user config (subprocess passes `-c user.email/-c user.name`); 5 chmod-based readonly tests skip cleanly under root via `@pytest.mark.skipif(os.getuid() == 0)`.
- **Stale `siftd tags` references** purged from `README.md`, `docs/concepts/tags.md`, and `plugin/skills/siftd/reference/tags.md`. Stale docstring on `build_tags_parser` and stray blank-line residue in `cli/__init__.py` and `output/json_fmt.py` after the tool_search and tags-shim removals.

## [0.8.0] - 2026-05-06

> **Upgrade note.** This release ships a one-way schema migration (v3 → v7).
> Run any siftd command after upgrading to trigger it; a pre-migration backup
> is written next to your database as `<name>.bak.YYYYMMDD.db` automatically.
> On a 3 GB database the migration takes ~40 seconds and emits per-phase
> progress to stderr. Read-only commands (`query`, `doctor`, `peek`, `search`)
> auto-upgrade transparently if the file is writable, or raise a clear
> `SchemaUpgradeRequiredError` if not.

### Added

- **Polymorphic storage refactor (schema v3 → v7)** — Four parallel storage forks (events: `prompts`/`responses`/`tool_calls`; content: `prompt_content`/`response_content`; four `*_attributes` tables; four `*_tags` tables) dissolved into a unified polymorphic schema: `events` + sparse `event_response`/`event_tool_call`/`event_content` extensions + polymorphic `attributes` (target_kind, target_id) + `tag_assignments` (target_kind, target_id). Aggregations (exchange, turn) are query-time `parent_id` walks, never tables.
  - **Migration runs once on first open after upgrade.** Pre-migration backup via SQLite online backup API. Versions v4 (events schema), v5 (FTS5 simplification), v6 (legacy table drops + blob preservation), v7 (pending_tags exchange_index alignment).
  - **Granular tagging via colon-paths** — `siftd tag <conv>:<kind>:<n>` targets a specific prompt, response, tool_call, or exchange (1-indexed, deterministic ordering by `timestamp, id`). `<kind>` ∈ `{prompt, response, tool_call, exchange}`.
  - **Thinking blocks now FTS-searchable** — Live-write + migration + rebuild use uniform `$.text IS NOT NULL` filter; thinking content surfaces in `siftd query -s` results.
  - **`list_tags` returns `prompt_count` + `response_count` + `exchange_count`** alongside aggregate `usage_count`. Per-target-kind breakdown for tag inspection.
  - **Polymorphic cleanup triggers** — Cascade-orphan triggers on `events`, `workspaces`, `conversations` automatically clean orphaned `attributes` and `tag_assignments` rows. Replaces explicit cleanup calls.
  - **`siftd slice` opens source read-only** — Refuses with clear error if source `user_version < SCHEMA_VERSION` (no auto-upgrade, no backup file leakage).

- **Migrations as a first-class subsystem.** A `MIGRATIONS[v]` registry replaces the previous ad-hoc per-version code; each migration owns one transactional phase of work. Supporting tooling:
  - **`siftd db schema-version`** — Triage command. Reports current vs target version, lists applied / pending migrations, returns non-zero on schema-newer-than-binary (telling the user to upgrade siftd, not the DB).
  - **`siftd doctor` deep checks** — `db-fk-integrity`, `db-trigger-presence`, `db-blob-refcount-drift` audits. Run via `siftd doctor --deep`.
  - **Deep preflight gate on `db merge` / `db receive`** — Source databases are integrity-checked before merge so corruption isn't propagated; `PreflightError` carries the failing finding messages and source path so inbox failures stay traceable.
  - **Schema fixtures + parametrized upgrade tests** — `tests/fixtures/schemas/v{0..7}.sql` snapshot the schema at each version; tests walk every adjacent upgrade pair so migrations can't silently drift from the schema they target.
  - **Adapter golden fixtures** — Tiny canonical input/output pairs for each ingest adapter (`tests/fixtures/adapters/`) catch parser regressions when upstream CLIs change their log formats.

- **Auto-upgrade for read-only commands on stale-schema DBs** — `open_database(read_only=True)` peeks `user_version` and runs the migration in a transient write-mode open if the file is writable. If not writable, raises `SchemaUpgradeRequiredError` (re-exported via `siftd.api`) with a clear message instead of crashing later with `OperationalError("no such table: events")`. `auto_upgrade=False` opt-out for diagnostic callers (`db schema-version`, `db info`, `slice` source pre-check) that need to inspect the on-disk version without mutating it.

- **Schema v3: `content_blobs.ref_count` integrity** — Column now carries `NOT NULL DEFAULT 1 CHECK (ref_count >= 0)`. `release_content()` clamps via `MAX(ref_count - 1, 0)` and the delete trigger uses `<= 0` consistently. Migration garbage-collects any legacy `ref_count <= 0` rows (nulling dangling `tool_calls.result_hash` references first) before recreating the table with the new constraint; also patches the old delete trigger in-place for existing databases. Schema version bumped to 3.
- **Hash-collision detection (fail-closed)** — `store_content()` and `migrate_existing_results()` now verify existing blob content before reusing a hash. If two distinct content values produce the same SHA256 digest, a `BlobCollisionError` is raised instead of silently corrupting the stored blob.
- **`verify_migration` integrity report** — Two new keys: `ref_count_mismatches` (blobs where stored `ref_count` diverges from actual `tool_calls` reference count) and `negative_ref_counts` (pre-migration legacy corruption diagnostic; reports 0 on fully migrated databases).

### Changed

- **`siftd doctor fix` no longer auto-merges duplicate workspaces** — The duplicate-workspace finding is now informational-only. To merge, run `siftd migrate --merge-workspaces` manually.
- **Search-chunk JSON output omits `chunk_id` and `source_ids` by default** — These are storage-internal identifiers that were leaking through search results. Use `--debug-ids` (CLI) or `?debug_ids=1` (serve) to restore them. Conversation summaries/details are unchanged — `conversation_id` remains visible as the public addressable handle.
- **CLI logs to stderr at INFO** — `cli/__init__.py` `main()` configures the `siftd.*` logger with a `%(message)s` stderr handler so auto-upgrade and migration-progress events surface to users. Idempotent so test re-entry doesn't pile up duplicate handlers.

### Fixed

- **Migration v6 ref_count heal was O(M·N) and pinned a CPU for 44+ minutes** on a real 2.9 GB database before being killed. The naive correlated-subquery form scanned `event_tool_call` once per `content_blobs` row against an unindexed FK column. Rewritten as a single set-based `UPDATE` driven by a `WITH counts AS (… GROUP BY result_hash)` CTE, with a partial index on `event_tool_call(result_hash)` added in M6 (and to fresh schemas). Migration v3 → v7 against the same database now completes in ~40 seconds. Contract regression test asserts `EXPLAIN QUERY PLAN` of the heal query consults the index.
- **Schema migrations no longer run silently** — Each `MIGRATIONS[v]` phase emits an INFO log line with the row counts driving the work (e.g. `Migration v4: copying 34494 prompts, 454733 responses, 287176 tool_calls into events`). Plus two lines from the `open_database` runner: `Migrating schema vX → vY` and `Creating pre-migration backup: <name>`. Catches the previous failure mode where users assumed silent migrations were stuck and Ctrl-C'd them.
- **Doctor and similar read-only commands no longer create surprise WAL/SHM sidecars** under the new auto-upgrade path — the `_peek_user_version` helper opens the DB with `mode=ro&immutable=1`, mirroring the main RO connection, and the auto-upgrader runs `PRAGMA wal_checkpoint(TRUNCATE)` before closing so the upgraded `user_version` lands in the main DB file.
- **Doctor `CheckContext` lazy-init race under thread pool** — Concurrent doctor checks could double-initialize the per-context connection. Lock added.
- **Embeddings indexer connection lifetimes** — `try/finally` wrapping ensures connections are always closed on indexing failures.
- **Timestamp writes are UTC-aware** — Storage writers use `datetime.now(UTC).isoformat()` consistently; previously some paths emitted naive timestamps that compared incorrectly against ISO-Z reads.
- **Blob triggers dropped before `content_blobs` recreate in v3 migration** — Without dropping first, SQLite refused to recreate the table while triggers referenced it.

### Removed

- **Aider `analytics.jsonl` no longer discovered for ingest** — The file was yielded by discovery but produced zero conversations (parse was a no-op). Removed to eliminate a misleading no-op: the file appears in discovery output but nothing is ingested. Analytics ingestion is deferred until Aider publishes a stable schema for the file.

## [0.7.0] - 2026-04-24

### Changed

- **Search pipeline unified** — All search post-processing (metadata enrichment, file refs, context windows, conversation aggregation, thread tiering) moved from CLI to composable API primitives. CLI no longer contains direct SQL. `SearchChunk` and `ConversationSearchSummary` dataclasses in `domain/search_types.py` replace ad-hoc dicts as canonical result types. `--fts` path unified through same Operation IR as hybrid/semantic
- **Search API surface formalized** — Canonical search types and primitives (`SearchChunk`, `ConversationSearchSummary`, `search_chunks`, enrichment helpers, filtering, sorting, aggregation, and thread tiering) are exported through `siftd.api` and `siftd` while preserving lazy imports for optional embedding dependencies
- **Tag mutation extracted to API** — Three focused API functions (`apply_tags`, `rename_tag_safe`, `delete_tag_safe`) replace duplicated orchestration in CLI and serve. API owns connection lifecycle and transaction boundaries. Cross-owner protection SQL moved from serve route to `storage.tags.tag_used_by_other_owners` helper
- **Serve serializers made lossless** — Tags, tool search, and stats serializers now include all API dataclass fields. `dataclasses.asdict()` used as baseline in serialization layer. CLI rehydrate-with-defaults pattern replaced by strict API deserializers (`tag_info_from_dict`, `tool_search_payload_from_dict`, `dict_to_stats`)
- **`ScoreBreakdown` relocated to `domain/search_types`** — Breaks `search ↔ storage.embeddings` cycle and `output → search → storage` transitive coupling
- **`api → serialization` cycle broken** — `_stats_to_dict` inlined in `api.stats`, `serialization.stats.serialize_stats` delegates to it (correct one-way direction)
- **Ingest/backfill extracted to API** — `api.ingest.run_ingest` and `api.backfill.run_backfill` wrap ingestion pipeline with `db_path` lifecycle ownership. CLI no longer imports `siftd.ingestion` or `siftd.backfill` directly
- **Serve health and push logging moved behind API** — Health endpoint and push-log writer now go through `api.serve_status`. Health response shaped by `serialization.serialize_health_status` like every other route
- **Embedding availability moved behind API** — CLI status/search paths now use `siftd.api.embeddings_available` and API-exported index compatibility exceptions instead of importing optional embedding internals directly
- **Package root re-exports through API** — `siftd.apply_tag`, `siftd.list_tags`, `siftd.get_or_create_tag` now resolve via `siftd.api.tags` instead of `siftd.storage.tags`, plus new `apply_tags`, `rename_tag_safe`, `delete_tag_safe`. External `import siftd` consumers get connection-lifecycle-managed entry points
- **Config `↔` paths cycle broken** — `paths.db_path()` reads config.toml via stdlib `tomllib` instead of importing `siftd.config`
- **Sync config extracted** — 450 lines of sync-specific accessors (remotes, timeouts, SSH options, cursor mutations) moved to `config_sync.py`. `config.py` re-exports for backward compatibility

### Added

- **Anti-drift serializer tests** — Compare serializer output keys against `dataclasses.fields()` for `TagInfo`, `ToolSearchResult`, `DatabaseStats`, `SearchChunk`, `ConversationSearchSummary`. Prevents silent field omission when dataclasses change
- **Local/delegated JSON parity test** — Tool search `--json` output is schema-identical whether executed locally or via serve delegation
- **Tag mutation API tests** — Apply/remove/rename/delete with ownership protection, entity resolution, and edge cases
- **Tag mutation serialization** — `serialization/tags.py` with typed payload dataclasses and anti-drift tests
- **Ingest/backfill API tests and serializer drift tests** — Coverage for `IngestRunResult`, `BackfillRunResult` types
- **Dependency direction arch tests** — `api/` must not import `serialization/`, `storage/` must not import `api/`, `domain/` must be pure. Known `api↔serialization` cycle tracked as strict xfail (now resolved)
- **Boundary xfail cleanup** — Serve direct-storage and CLI direct-embeddings architecture tests now run as normal passing tests
- **Package-root storage-boundary arch test** — `siftd/__init__.py` is now scanned for direct `siftd.storage.*` imports, with `# arch: allow-storage` waiver
- **`asdict` matcher tightened** — `_find_dataclasses_asdict_calls` now catches both `dataclasses.asdict(x)` and bare `asdict(x)` (after `from dataclasses import asdict`); regression test pins both forms

### Fixed

- **VSCode empty-window sessions** — VSCode/Cursor/Windsurf chat discovery now includes `globalStorage/emptyWindowChatSessions`, so no-workspace chats are ingested instead of ignored
- **Codex tool-call preservation** — Codex CLI logs with tool calls before the first user prompt now get a synthetic prompt so those tool calls are attached to the conversation instead of dropped
- **Malformed JSONL tolerance** — Shared JSONL adapter loading skips malformed or non-object lines, which makes live/truncated logs from JSONL-backed adapters non-fatal during ingest
- **Optional embeddings imports** — Search and embedding helpers avoid importing optional embedding modules from broad package re-exports where possible, improving graceful behavior without the `[embed]` extra

## [0.6.4] - 2026-03-28

### Fixed

- **Sync: silent fallback to blocking merge** — When preflight capability negotiation failed (remote too old, SSH hiccup, missing `sync-status` command), push silently fell back to a blocking `receive_database()` merge over SSH. With large payloads this hangs until the 600s command timeout. Push now requires staged receive for SSH remotes and surfaces a clear error on version mismatch
- **Sync: zero-copy staging, race-safe inbox, HTTP staged mismatch** — `stage_payload` avoids unnecessary copy; inbox `processing` claim is atomic; HTTP push correctly routes through staged path when negotiated
- **Sync: cursor advancement and inbox recovery** — `last_sent` cursor tracks filter signature so filter changes invalidate stale cursors; stale `processing` rows are reclaimed after timeout; `last_sent` preferred over `last_push` for incremental slicing
- **Blob ref_count triggers and transaction atomicity** — `content_blobs` ref_count maintained by triggers; merge and ingest wrap related writes in explicit transactions
- **Storage lifecycle** — WAL-aware backup, sidecar cleanup on restore, migration column preservation, merge schema validation, workspace path-fallback
- **Ingest contract** — Explicit parse failures, race-safe multi-conversation rejection, session-dedup hash check, scoped adapter overrides
- **Tag lifecycle** — Cache invalidation on rename/delete, pending tag propagation, duplicate collapse
- **Search pipelines** — Retry, recency re-sort, candidate cap, and score writeback ported to API path; score propagation fix and render crash fix
- **SQL correctness** — Query-layer hardening across owner-scoped paths, boundary sanitization
- **Doctor** — False positive and negative fixes in health check modules

### Changed

- **Owner scoping unified** — SQL helpers for owner-scoped queries; htmx search, stats, tools, tags, and conversation routes all consistently scope by owner
- **Serve auth hardened** — Loopback bypass removed, owner scoping enforced on all write paths, delegation tokens, OIDC error redaction, fail-closed writes
- **Config permissions** — Config file permissions validated, cache TTL bounded

### Added

- **Architecture test** — CLI and serve must not import `siftd.search` directly (enforces API boundary)

## [0.6.3] - 2026-03-25

### Added

- **Sync protocol v2 — staged receive and capability negotiation**
  - `siftd db receive --stage` writes payload to inbox for deferred merge (fast ACK)
  - `siftd db process` merges all staged inbox payloads
  - `siftd db sync-status` reports receiver capabilities and inbox state as JSON
  - Pre-flight capability negotiation: push auto-detects staged support on the remote and adapts; falls back to blocking receive for old receivers
  - `SYNC_CAPABILITIES` replaces version-based negotiation — new features are capability strings, not version bumps
- **Split sync timeouts** — separate `connect_timeout_s` (TCP/SSH handshake) from `command_timeout_s` (total operation) at sync global, per-transport, and per-remote config levels
- **Per-remote sync filters** — `[sync.remotes.*.filters]` for workspace, tag, no_tag, owner scoping; CLI flags override config
- **Sync strategy config** — `strategy = "incremental" | "full"` at global and per-remote level; `--strategy` CLI flag on push/pull
- **`db send` filter flags** — `--tag`, `--no-tag`, `--owner` flags for filtered slice export over SSH
- **`GET /api/v1/sync/status`** — serve endpoint for HTTP capability negotiation
- **`no_tag` on pull endpoint** — `/api/v1/pull` now accepts `no_tag` query parameter
- **`sync_inbox` table** — tracks staged payload lifecycle (staged → processing → done/error)

### Fixed

- **Push timeout doom loop** — failed pushes now record `last_sent` before remote processing, so subsequent pushes are incremental even if merge times out
- **HTTP timeout not configurable** — `httpx.Client(timeout=300)` replaced with configurable `httpx.Timeout` using split connect/command values
- **`_build_ssh_options` return type** — annotation corrected from `dict` to `tuple[str, dict]`

## [0.6.2] - 2026-03-24

### Fixed

- **Homebrew install still broken** — `cryptography` can't reliably build from source even with `rust` + `openssl@3`. Formula now installs `cryptography`/`cffi`/`pycparser` via pip binary wheels before building remaining resources from source

## [0.6.1] - 2026-03-24

### Fixed

- **Homebrew install broken** — `cryptography` (transitive dep via asyncssh) failed to build from source. Formula now includes `rust` and `openssl@3` as build dependencies
- **Write routes crash without auth** — `require_write()` crashed when no auth middleware installed (Litestar `Request.user` raises instead of returning None)
- **`dev check` hid serve test failures** — Test scope widened from `not embeddings and not serve` to `not slow`

## [0.6.0] - 2026-03-24

### Added

- **htmx web UI** — Browse, search, and analyze conversations in the browser at `/`:
  - Conversation list with workspace/model/tag/date filters
  - Full detail view with collapsible turns, tool cards, and sticky header
  - Markdown rendering (mistune) and syntax highlighting (Prism.js)
  - Live search — semantic + FTS5 hybrid when embeddings available, FTS5 fallback
  - Search modes — chunks/conversations toggle with `aggregate_by_conversation()` API
  - Follow mode — live session tailing via `/follow` with 2s polling
  - Stats dashboard — summary cards, by-model token breakdown, by-workspace cost, top tools
  - Deep links — bookmarkable `?id=`, `?q=`, `?follow=` URLs via `hx-push-url`
  - Resizable panes — draggable divider between list and detail (JS, 15%-85% clamp)
  - Inline tagging — add/remove tags from conversation detail view
  - Export as document artifact from detail view
  - "The Instrument" design system with dedicated CSS (`siftd.css`)
  - Architecture tests enforcing route boundary separation
- **Authentication** — Three auth modes for `siftd serve`:
  - Static password (`serve.auth.static_token`) for local dev/testing
  - OIDC JWT validation against configurable issuer JWKS
  - RFC 7662 token introspection for OAuth2 deployments
  - Scope-based authorization: `required_scopes` gates all access (all-of), `write_scopes` gates tag/push operations (any-of)
  - Browser login form via htmx — 401 triggers token input, stored in sessionStorage
  - Loopback API bypass — CLI delegation on same machine works transparently with auth enabled
  - `env:VAR_NAME` syntax for secrets in config
- **Multi-tenancy** — Conversation ownership for shared databases:
  - `conversation_owners` table with push-time identity stamping
  - Owner-scoped queries across list, search, tool-search, and export
  - `--owner` CLI filter
  - `owner` promoted to first-class attribute on `ConversationSummary`
- **Operation IR** — `dispatch()` pattern for normalize→execute→render:
  - All commands migrated (Tier 1: stats/workspaces/tools/tags, Tier 2: detail/export/tool-search, Tier 3: tag writes, search)
  - Unified parameter names across CLI/HTTP/API — dissolves `_SERVE_PARAM_MAP`
  - HTML output format as fourth peer to terminal/markdown/JSON
- **Unified exception handling** — `safecall` module with codebase-wide migration
- **Serve as general daemon** — Stats cache, read-path delegation for query/workspaces/tools/tags/tool-search/export/detail, tag write delegation via `POST /api/v1/tag`
- **Serialization layer** — Extracted JSON output unification across CLI and API
- **Tool presenters** — Format-neutral extraction layer with 7 tool-specific extractors (file.read, file.edit, file.write, shell.execute, search.grep, file.glob, ui.todo) plus generic fallback. Consumed by both painted bridge and HTML formatter
- **Narrative emitter protocol** — `PaintedEmitter` and `HtmlEmitter` share `walk_narrative()` as single source of truth for fidelity gating
- **Configuration reference docs** — Auto-generated from config schema via `./dev docs`. All config keys documented with types, defaults, and descriptions
- **`get_config_table()`** — New API for reading TOML sections as dicts (e.g., `serve.auth`)

### Changed

- **URL restructure** — UI serves from `/` (was `/ui`), JSON API at `/api/v1/` (was `/v1/`). Health endpoint at `/api/v1/health`
- **Adapter SDK: record normalizer pattern** — Adapters that implement `normalize_record()` get `peek_scan`, `peek_exchanges`, and `peek_tail` for free via `make_peek_hooks()`. Replaces per-adapter custom peek implementations with a single SDK code path
- **Peek coverage: 3/8 → 7/8 adapters** — Pi Agent, Copilot CLI, and VSCode gain peek support. Claude Code, Codex CLI, and Gemini CLI migrated from custom peek to normalizer-derived
- **Adapter boilerplate reduction** — All adapters now use `build_harness()`, `flush_pending_calls()`, and `discover_files()` from the SDK. Net ~580 lines removed from adapters
- **Subagent detection promoted to SDK** — `SUBAGENT_PATH_MARKER` and `extra["agent_id"]` in `NormalizedRecord` enable any adapter to support session hierarchy, not just Claude Code
- **painted bridge simplified** — 7 `_render_*_lines` functions and duplicated JSON parsing replaced by single `_presentation_to_lines` consuming `ToolPresentation`. Net ~350 lines removed
- **Search findability** — Porter stemmer and tool descriptions in FTS5 index (+21% FTS5 recall). Tool summary embeddings (+44% semantic recall@10). AND→OR priority FTS5 query logic. Hybrid search trusts FTS5 ranking when it finds sufficient candidates
- **`siftd query` is ~50× faster** — Covering index on `response_attributes`, two-phase query, `WhereBuilder` JOIN tracking, `EXISTS` subquery for model filter, materialized `conversation_stats` table. Default query from ~3.5s to ~70ms
- **Storage test coverage** — 18.4% → 100% via 27 autoresearch runs. All 10 storage modules at 100% coverage
- **Adapter test coverage** — Per-adapter test files split from monolith. Claude Code 99.3%, Codex CLI 99.5%, VSCode 100%, OpenCode 99.4%, cross-format normalizer validation (50 tests)
- **CLI refactored to package** — `cli/` is now a proper package with focused submodules per command
- **Dead config removed** — `search.formatter` and `search.serve_delegate` config keys removed (superseded by Operation IR and `serve.delegate`)
- **Structured error responses** — `_dispatch()` catches exceptions and returns JSON errors instead of raw tracebacks
- **`~110 lines removed`** — Dead `_delegate_search_via_serve` code path removed

### Fixed

- **Cost coverage** — Pricing JOIN routed through harness source as fallback. NULL-safe cost expression (missing pricing → NULL, not 0.0). Bundled pricing seed for 10 models. Estimated 50% → 75% cost coverage
- **Editable install detection** — `siftd upgrade` now detects editable `uv tool` installs
- **HTML route escaping** — XSS-relevant escaping bugs fixed in html_routes
- **Connection leak** — Fixed in html_routes detail endpoint
- **`embed_installed()` / `_serve_installed()`** — Use `importlib.util.find_spec` instead of try/import to avoid side effects
- **`rename_tag` signature** — `conn` moved to keyword-only, consistent with other tag functions
- **Serve auth config loading** — `get_config()` returns None for dicts; fixed to use `get_config_table()`

## [0.5.5] - 2026-03-20

### Changed

- **Ingest is ~3× faster** — Full fresh ingest dropped from ~115s to ~38s (67% reduction) across ~6,400 files. Optimizations:
  - Cache workspace identity lookups to avoid repeated `git remote` subprocess calls
  - SQLite WAL mode with tuned pragmas (`synchronous=OFF` during bulk ingest, 64MB cache, 256MB mmap, deferred foreign keys)
  - In-process vocabulary caches for harness/provider/model/tool/tag lookups
  - Batched `os.urandom()` and unrolled encoding for ULID generation
  - `hashlib.file_digest()` for file hashing (Python 3.11+)
  - `INSERT OR IGNORE` for tag application instead of SELECT+INSERT
  - Early `len()` check in binary content filter to skip regex on short strings

## [0.5.4] - 2026-03-20

### Added

- **Multi-harness skill install** — `siftd install skill` now supports `--harness` to install the siftd skill/instructions for different agents: Claude Code (default), Pi Agent, Codex CLI, Gemini CLI, Copilot CLI, Aider. Claude Code and Pi get the structured skill (SKILL.md + reference/); other harnesses get a rendered plain-markdown instructions file.
- **`siftd install skill`** — Lightweight alternative to the full plugin. Installs just the /siftd decision tree and reference docs without hooks or commands.
- **`/siftd:query` and `/siftd:peek` commands** — New slash commands for browsing conversations and viewing live sessions.
- **Stop hook** — Auto-runs `siftd ingest -a claude_code` on session exit (~0.7s) to apply pending tags queued during the session.
- **Per-session hint dedup** — PostToolUse hints fire once per subcommand per session via marker files, reset on SessionStart.
- **Bare `siftd install`** — Shows available components and supported harnesses instead of an argparse error.

### Fixed

- **Live tagging bug** — `session-start.sh` now registers sessions unconditionally (not gated on `reason` field detection, which was fragile across Claude Code versions). Added DB fallback in `--current` session detection with stderr feedback when falling back to `--last 1`.
- **Subagent pending tags** — Tags queued against a parent session ID now apply to subagent conversations. When a subagent conversation is ingested, `_apply_pending_tags` falls back to the parent session ID (strips `::agent::` suffix) if no tags match the subagent's own external_id.
- **Single-scope harness defaulting** — Harnesses with exactly one supported scope (copilot_cli, aider) auto-default to it instead of failing when `--scope user` is the implicit default.
- **Symlink cleanup on plugin install** — Plugin install now removes symlinked standalone skills (was skipping them, causing duplicate /siftd entries).
- **`conversation_stats` commit convention** — `ensure_conversation_stats_table` and `rebuild_conversation_stats` now follow the project `commit=False` convention.

### Changed

- **Slimmed SKILL.md** — Reduced from 305 to 70 lines. SKILL.md is now a decision tree; exhaustive flag lists live in `reference/*.md`.
- **Tightened hook sensitivity** — Removed 16 generic patterns from UserPromptSubmit (false-positive-prone phrases like "what did we", "last time"). Kept only explicit "siftd" mentions and "past/earlier/previous session/conversation".
- **Commands stripped of static hints** — No more "Next steps" boilerplate in command output; PostToolUse hook provides contextual, deduplicated hints.
- **Plugin version** — Bumped to 1.1.0.

## [0.5.3] - 2026-03-20

### Fixed

- **`siftd query` is ~50× faster** — `siftd query` dropped from ~3.5s to ~70ms. Several compounding issues fixed:
  - Added covering index on `response_attributes(key, response_id, value)`, eliminating a full 479K-row table scan on every query
  - Rewrote `list_conversations` as a two-phase query: Phase 1 identifies conversation IDs cheaply; Phase 2 computes stats only for matched rows
  - `WhereBuilder` now tracks which JOINs each filter actually needs — the default query (no `--model`) no longer scans 363K response rows
  - `--model` filter rewritten from a JOIN to an `EXISTS` subquery that stops at first match
  - Added `conversation_stats` materialized table, rebuilt at the end of each `siftd ingest`. Query reads precomputed counts, tokens, model, and cost from a single row per conversation instead of aggregating the responses table on the fly. `siftd query --limit 0 --since 30d` (1600+ conversations) dropped from ~3s to ~46ms.

## [0.5.2] - 2026-03-19

### Fixed

- **`siftd upgrade` on Homebrew** — Runs `brew update` before `brew upgrade` so the tap formula is current. Suppresses stale "update available" notice after successful upgrade.

## [0.5.1] - 2026-03-19

### Changed

- **Export rewrite** — `siftd export` now renders full conversation exchanges as markdown by default (both user and assistant sides). Previous default showed only user prompts.
- **Narrative-aware rendering** — Export walks the full NarrativeBlock structure from the DB instead of collapsing to flat text. Thinking blocks show as `*[thinking]*` placeholders, tool calls as consolidated summaries like `*[file.read ×6, shell.execute ×2]*`
- **New export flags** — `--thinking` expands thinking blocks, `--tools` expands tool inputs/results, `--full` enables both, `--brief` truncates long text, `--json` for structured output. Timestamps included per turn.
- **Breaking:** Removed `--format`, `--prompts-only` flags. Old `prompts` and `exchanges` formats replaced by single markdown format.

### Fixed

- **Homebrew formula missing transitive deps** — Formula generator now walks the full dependency tree (BFS), fixing `wcwidth` missing from painted

## [0.5.0] - 2026-03-19

### Added

- **`siftd upgrade`** — Check for and install updates. Detects install method (uv tool, pipx, Homebrew, pip) and runs the right upgrade command. `--check` flag for check-only mode
- **Passive update check** — After any command, a background thread checks PyPI once every 24 hours. If a newer version exists, a one-line notice prints to stderr on the next invocation. Disable with `siftd config set update.check false` or `SIFTD_NO_UPDATE_CHECK=1`
- **`siftd tool-search`** — Search tool usage across conversations
- **`siftd tag --current`** — Auto-detect the active session and queue tags, falling back to `--last` when no session is registered
- **`siftd serve`** — HTTP team sync server (`siftd[serve]` optional extra):
  - 5 endpoints: `POST /v1/push`, `GET /v1/pull`, `GET /v1/query`, `GET /v1/search`, `GET /v1/health`
  - Auth middleware: OIDC JWT validation and RFC 7662 token introspection
  - Client-side token acquisition: `token_command` > `env:VAR` > `file:path` resolution
  - Push attribution: `push_log` table records identity/IP/timestamp, conversations tagged `pushed_by:<identity>`
  - FTS rebuild strategies: `on_push` (default), `scheduled`, `off`
  - Built on Litestar; HTTP transport auto-detected from remote URL prefix
- **`db pull`** — Pull conversations from a remote database (inverse of `db push`):
  - SSH and HTTP transport (auto-detected from remote URL)
  - Local-path transport slices remote DB directly
  - `--since`, `--all`, `--dry-run`, `-w` filters mirror push
  - `last_pull` delta tracking — repeated pulls transfer only new conversations
- **`db send`** — Slice database to stdout as binary SQLite (inverse of `db receive`)
- **Porter stemmer for FTS5** — Improves keyword recall for morphological variants
- **Scoped FTS5 passthrough** — Field-scoped queries (e.g. `tool:read`) pass through to FTS5 directly
- **Tool summary embeddings** — Tool call patterns embedded alongside text for semantic search over tool usage
- **In-memory embedding cache** — Cached embeddings, backend resolution, and active-session exclusion sets with TTL-based invalidation
- **CLI→serve delegation** — Search commands delegate to serve endpoint when configured
- **`acquire_token()`** — Public API function for token acquisition from auth config

### Changed

- **Output rendering migrated to painted** — Peek and query detail views render through painted's block/line primitives with the three-axis Fidelity model (visibility × depth × density), replacing the single-axis zoom system
- **`--brief` / `-b` and `--full` / `-F` flags** — Aliases for compact and full-depth rendering on peek and query detail
- **Tool-specific presenters** — file.read, file.edit, file.write, shell.execute, search.grep, file.glob, and ui.todo render structured hints instead of raw input dumps
- **Unified `tag` command** — `siftd tags` merged into `siftd tag` with subcommands (`list`, `rename`, `delete`). `siftd tags` still works as deprecated bridge
- **FTS5 tokenizer upgrade** — Content keyword search now uses the Porter stemmer; opening an existing DB in write mode will rebuild the FTS index once to apply stemming
- **Embeddings index tool summaries** — `siftd search --index` now adds a per-conversation `tool_summary` chunk and will backfill missing summaries for already-indexed conversations that have tool calls
- **Search defaults to embeddings-only** — Skips FTS5 recall pass for lower latency; hybrid mode still available
- **Connection tracking** — Read-only connections reopened on cache reload to escape stale snapshots

### Fixed

- **Search caching correctness** — Fixed -inf score leak, stale cache detection, active-session exclusion underfill, and cache TTL regression
- **Tool-only conversations skipped** — Conversations with only tool calls (no text) were silently dropped during ingestion
- **`event_to_json` missing narrative** — `--follow --json --thinking` no longer silently drops thinking content
- **Trailing whitespace in block rendering** — painted 0.1.4 strips trailing space cells, fixing terminal line-wrap on wide blocks

### Removed

- **Deprecated top-level commands** — `siftd status`, `siftd workspaces`, `siftd path` removed (deprecated since v0.4.4)
- **Zoom module** — Replaced by painted's Fidelity model

## [0.4.7] - 2026-02-18

### Added

- **4 new adapters** — Expanding tool coverage beyond the original 4:
  - **VSCode Chat** — `~/.config/Code/User/History/chat/` (JSON and JSONL formats)
  - **Pi Coding Agent** — `~/.pi/agent/sessions/` (JSONL with thinking blocks, tool calls, usage/cost)
  - **OpenCode** — `~/.local/share/opencode/opencode.db` (SQLite adapter using `open_external_db()`)
  - **Copilot CLI** — `~/.local/state/.copilot/session-state/` (JSONL with subagent tracking)
- **Configuration surface** — Expanded `siftd config` with schema validation:
  - `db.path` — Override default database location
  - `query.limit`, `query.format`, `query.workspace` — Query defaults
  - `tools.limit` — Default tool listing limit
  - `adapter.locations.<name>` — Override adapter search paths
  - `config set --append` / `--remove` for list-valued keys
  - Known-keys registry with schema validation on `config set`
- **Friendlier ingest output** — Progress reporting with per-adapter counts, timing, and `--json` flag for structured output
- **`session-tools` bundled query** — Per-tool-call character counts for a session (`:session` named parameter)
- **`open_external_db()`** — SDK helper for adapters that read external SQLite databases (read-only URI mode)

### Changed

- Unified display formatting with shared output helpers across CLI modules
- Adapter exclusion markers prevent cross-adapter file mismatches (Pi Agent, Copilot CLI paths excluded from Claude Code adapter)

### Fixed

- SQL validation in architecture tests now handles `:var` named parameters (was only normalizing `$var`)
- Prysk acceptance tests use `python3` instead of bare `python` (macOS compatibility)
- Homebrew tap name and upgrade instructions corrected

## [0.4.6] - 2026-02-12

### Added

- **`siftd install plugin`** — Install the bundled Claude Code plugin to user or project scope:
  - Bundles plugin into wheel via hatch force-include
  - `--scope user` (default) installs to `~/.claude/plugins/siftd/`
  - `--scope project` installs to `.claude/plugins/siftd/`
  - Symlink-safe cleanup replaces dev-mode symlinks with real directories
  - `--dry-run` shows source/target without writing
- **`db merge`** — Import an external database (slice) into the main database:
  - Vocabulary ID remapping — same harness/model/workspace with different ULIDs across machines are matched by natural key
  - Workspace matching by `git_remote` (priority) with `path` fallback
  - Replace-by-default — re-ingested conversations (newer ULID, same external_id) replace stale target versions with full cascade
  - `--no-replace` flag to keep existing versions (first-version-wins)
  - `--dry-run` previews merge counts without modifying the target
  - Schema version guard rejects cross-version merges
  - Content blob dedup via SHA256, ref_count recomputation, FK integrity validation
- **`db push`** — Push conversations to a shared remote database
- **Tags temporal filtering** — `siftd tags` accepts `--since`/`--until` for time-scoped tag views
- **Installation guide** — New `docs/guides/install.md` covering siftd and plugin setup

### Changed

- Plugin consolidated to single skill with slash commands
- Concept docs rewritten; example outputs updated to match actual CLI formats
- CLI help text reorganized by functional group

## [0.4.5] - 2026-02-10

### Added

- **`peek --follow` mode** — Real-time session tailing for monitoring live agents:
  - Streams turns as they arrive with text and tool call summaries
  - Tool hints: file paths, commands, search patterns extracted from tool inputs
  - `--json` output produces NDJSON for piping to jq
  - `--exchanges N` controls initial context window (default 3)
  - Auto-selects most recent active session when no ID given
  - Respects `--workspace` and `--branch` filters for session auto-selection
- **Tool hint extraction** — `extract_tool_hint()` summarizes tool_use inputs (file paths truncated to last 2 components, commands, patterns, queries)
- **`TOOL_HINT_KEYS`** — Adapter-specific mapping for hint extraction from Claude Code tool schemas
- **`db slice` filter args for tags drill-down** — `siftd tags` now accepts filter pipeline args

### Fixed

- **Tool accumulation in peek exchanges** — Multi-turn assistant exchanges now show all tools used across turns, not just the last turn's tools
- **Placeholder-only response text** — Assistant turns containing only `[tool: X]` placeholders no longer latch as the exchange response text
- **Assistant-first exchanges** — Sessions starting with an assistant turn (no preceding user record) now create a proper exchange instead of being silently dropped
- **Follow loop robustness** — Inode-aware file reopening for log rotation, truncation recovery seeks to start of file, proper file handle cleanup in finally block
- **`db slice` column order** — ALTER TABLE column ordering bug in slice export

### Changed

- Homebrew formula generation uses PyPI JSON API directly (replaces `homebrew-pypi-poet` dependency)

## [0.4.4] - 2026-02-10

### Added

- **`siftd db` namespace** — Container-level database operations:
  - `db info` — file metadata, page size, journal mode, schema version, FTS5 status
  - `db stats` — database statistics (absorbs `siftd status`)
  - `db workspaces` — list workspaces (absorbs `siftd workspaces`)
  - `db path` — show XDG paths (absorbs `siftd path`)
  - `db vacuum` — compact database and optimize indexes, reports size savings
  - `db backup <file>` — consistent online backup via `sqlite3.Connection.backup()`
  - `db restore <file>` — restore from backup with SQLite magic-byte validation
  - `db slice <file>` — export filtered conversation subset into standalone SQLite database
- **`db slice` filter pipeline** — Full filter vocabulary available: `-w`, `-m`, `--since`, `--before`, `-l`, `--exclude-tag`, `--tool`, `--tool-tag`, `-s`
- **Shared filter args** — `cli_filters.py` with `FilterArgs` dataclass, `add_filter_args()`, `extract_filter_args()` replacing 3 copy-pasted filter blocks
- **Codex CLI token extraction** — Token usage parsing from Codex CLI sessions
- **Token coverage metrics** — Track token extraction completeness across adapters
- **Cache-aware cost calculation** — Cost queries account for cache read tokens
- **CLI display ergonomics** — Status enrichment, query cost display, peek adapter info

### Changed

- `siftd status`, `siftd workspaces`, `siftd path` are deprecated with stderr warnings; use `siftd db stats`, `siftd db workspaces`, `siftd db path`
- Shared filter pipeline reduces CLI argument duplication across query, search, export, slice
- Architecture tests hardened: CLI SQL hygiene checks, `TYPE_CHECKING` import handling, peek types moved to domain

### Fixed

- Cache JOIN duplication in cost queries producing inflated token counts
- Turn narrative: ID-based tool matching, `tool_result` rendering, Gemini thinking block handling
- Token filter relaxed to avoid dropping valid zero-token responses
- `workflow_dispatch` added to publish workflow for manual re-trigger

## [0.4.3] - 2026-02-09

### Added

- **Narrative detail view** — `siftd query <id>` renders response content as interleaved narrative blocks (text, tool calls, thinking) instead of flat prompt/response pairs:
  - `--thinking` flag to include model reasoning blocks
  - `--tools [FILTER]` to show tool inputs/results (optional filter: tool name prefix or `errors`)
  - `--tool-chars N` to control tool content truncation
- API wrappers: `list_workspaces`, `resolve_entity_id`, `get_recent_conversation_ids`
- `resolve_db` helper — centralizes database path resolution across CLI modules
- Declarative dependency manifest for architecture enforcement with violation ratchet

### Changed

- **`Turn` is now the primary conversation detail structure** — `ConversationDetail.turns` is the source of truth; `.exchanges` is a backward-compatible derived property (one per prompt, not per response). Consumers using `.exchanges` continue to work unchanged.
- Detail view summary line says `Turns:` instead of `Exchanges:`
- CLI fully decomposed — `cli.py` is now a 59-line dispatcher; logic extracted to `cli_common`, `cli_meta`, `cli_sessions`, `cli_tags`, `cli_query`, `cli_data`, `cli_peek`, `cli_export`
- `tag --last` defaults to 1 when count omitted
- Lazy imports in `cli_data.py` for adapters, backfill, and ingestion modules

### Fixed

- `search --json` no longer errors on empty result sets
- Connection leak in `_search_fts_only` (try/finally)
- `open_database` import consistency in `api/search.py`

## [0.4.0] - 2026-02-05

### Added

- **Unified `search` command** — Replaces `siftd ask` with auto-selection:
  - Semantic search when embeddings available, FTS5 fallback when not
  - `--semantic` flag to force semantic mode (errors if embeddings missing)
  - `--by-time` flag for chronological ordering
- **Live session tagging** — Tag active sessions before they're ingested:
  - `/siftd:tag` Claude Code skill for tagging from within sessions
  - `active_sessions` and `pending_tags` tables for deferred tag application
  - Tags applied automatically at next ingest
  - `siftd doctor fix --pending-tags` to clean up orphaned/stale pending tags
- **Binary content filtering** — Binary blobs filtered during ingest; metadata placeholder preserves type/size info
- **Workspace identity** — Git remote URL as primary identifier, resolved path fallback for non-git dirs
- **Git worktree resolution** — Worktrees resolve to main repo workspace; branch tracked separately
- **Peek improvements**:
  - Subagent detection and grouping
  - Worktree branch identity: `[branch]` suffix in display, `--branch` filter
  - `--last-response` / `--last-prompt` flags for quick extraction
- **Unified output formatting** — `--brief` / `--summary` modes for `query`; `--exchanges N` for `peek`
- **Skill interface versioning** — `skill-interface-version: 1` in skill frontmatter for stability promises
- **Index compatibility validation** — Embedding index now tracks schema version, backend, model, and dimension:
  - Actionable error messages when backend/model mismatch detected
  - `EmbeddingsCompatCheck` doctor check for configuration drift
  - Incremental indexing blocked when it would mix incompatible embeddings
- **Score explainability** — `--json` output includes `breakdown` with component scores:
  - `embedding_sim`, `recency_boost`, `pre_mmr_score`, `mmr_penalty`, `mmr_rank`, `final_score`
  - `fts5_matched` and `fts5_mode` for hybrid search transparency
- **Deterministic search results** — Chunk ID (ULID) used as tie-breaker throughout scoring pipeline
- **3 new doctor checks**:
  - `fts-stale` — Detects FTS5 index out of sync with content tables
  - `fts-integrity` — Checks FTS5 table integrity for corruption
  - `config-valid` — Validates config file syntax and formatter names
- CLI help argument groups for organized `--help` output
- Helpful hints when `query` returns empty results
- MMR safety cap to prevent unbounded memory on large result sets
- `siftd ingest --rebuild-fts` — Rebuild FTS index from existing data without re-ingesting

### Changed

- **Breaking:** `siftd ask` renamed to `siftd search`
- **Breaking:** Removed deprecated `query -s/--search` flag — use `siftd search --fts` instead
- **Breaking:** Removed deprecated `query --count` flag — use `-n/--limit` instead
- **Breaking:** Removed deprecated `peek --last` flag — use `-n/--limit` instead
- `siftd peek` defaults to 10 sessions (was unbounded 2-hour window); use `-n/--limit` to control
- `siftd status` query performance optimized
- `--exclude-tag` renamed to `--no-tag` in export command (consistency with other filters)
- Narrowed `siftd.api` public exports — internal search primitives moved to `siftd.api.search`
- Removed phantom dependencies: `httpx`, `tqdm`, `pyyaml`, `loguru`
- Architectural tests moved to `tests/architecture/` for clearer separation

### Fixed

- Schema version tracking via `PRAGMA user_version` — prevents older siftd from opening newer databases
- `siftd query --since invalid` now shows clear error instead of silently returning empty results
- `siftd` with no args now shows help instead of terse argparse error
- Empty-filter query tip now suggests broadening filters instead of re-running ingest
- Connection leak safety: all `search.py` database connections wrapped in try/finally

- **P0**: Session ID mismatch in live tagging — hooks now use namespaced `claude_code::sessionId`
- **P1**: Active session staleness detection — added `last_seen_at` timestamp
- Peek session lookup: O(n) scan → O(1) path-based filtering
- Workspace resolution for git worktrees (worktrees assigned to correct workspace)
- Peek session resolution prefers parent session over subagents
- `siftd peek` Ctrl+C now exits cleanly (exit code 130) instead of stacktrace
- `--by-time` warns when it has no effect (no temporal data)
- Test isolation issues with XDG_CONFIG_HOME in ask tests

## [0.3.0] - 2026-01-30

### Added

- `--since`/`--before` accept relative dates: `7d`, `1w`, `yesterday`, `today`
- `--recency` flag for temporal weighting in semantic search (with `--recency-half-life`, `--recency-max-boost`)
- Automatic batching for large IN() lists (avoids SQLite 999-variable limit)
- Help examples in `siftd ingest` and `siftd backfill` epilogs

### Changed

- Vector search uses numpy batch operations (14-21x faster); numpy now a core dependency
- `exclude_conversation_ids` filter pushed to SQL for incremental indexing
- Unknown `--format` values error with available options (was silent fallback)

### Removed

- `--role` flag from `siftd ask` (exchange chunks always matched; not worth fixing)

## [0.2.0] - 2026-01-30

### Added

- **Hard rules enforcement tests** — Automated CI checks for architectural invariants:
  - `sqlite3.connect()` outside storage/ (AST-based)
  - stderr hygiene (tips/warnings must use stderr)
  - Built-in query SQL validation
  - Built-in adapter compliance
  - Formatter registration validity
  - JSON output purity
- **Privacy warnings** — `--full` and `--refs` flags now print warning to stderr about sensitive content

### Changed

- `--thread --json` now warns and ignores `--thread` (JSON formatter doesn't support thread grouping)
- FTS5 error handling improved — "no such table" gives "run ingest first" hint, other errors suggest `siftd doctor`
- Date examples in docs/help now use ISO format (`2024-01-01`) instead of unsupported relative dates

### Removed

- `--latest` flag from `siftd query` — was a no-op (newest-first is the default)

### Fixed

- `--thread` mode no longer trims widened candidate pool to `--limit`
- `--first` now respects `--threshold` (was hardcoded to 0.65)
- `--first` now sorts by prompt timestamp, not conversation start time
- `--json --refs` combination now errors instead of producing invalid JSON
- All search paths use `open_database(read_only=True)` — no WAL/SHM files on read-only media
- `first_mention()` docstring: `source_ids` is required, not optional
- `fts5_recall_conversations()` docstring: mode is "and/or/none", not "prefix/exact/none"
- Multiple stderr hygiene fixes in CLI (tips/warnings now correctly go to stderr)

## [0.1.1] - 2026-01-29

### Added

- `siftd install embed` — Convenience command to auto-detect installation method and install embedding dependencies
- `:var` parameterized syntax for query files — safe quoting via sqlite3, alongside existing `$var` text substitution
- `ADAPTER_INTERFACE_VERSION = 1` — Required attribute for all adapters, enables future interface migrations
- `ON DELETE CASCADE` on schema foreign keys — Child records now cascade on parent delete

### Changed

- Adapter `discover()` function now requires `locations` keyword argument (fallback removed)
- Error messages for missing `[embed]` extra now reference `siftd install embed` and suggest FTS5 alternative

### Removed

- `Conversation.default_model` field — Was defined but never populated or used

### Fixed

- Type checker (`ty`) configuration for optional dependencies — No longer blocks commits
- `bench/corpus_analysis.py` type annotation bug

## [0.1.0] - 2026-01-28

Initial public release.

### Added

#### Core Features
- **Ingestion** — Aggregate conversation logs from multiple CLI coding tools
- **FTS5 Search** — Full-text search across all conversations via `siftd query -s`
- **Semantic Search** — Vector similarity search via `siftd ask` (requires `[embed]` extra)
- **Tagging** — Apply tags to conversations, workspaces, and tool calls for organization

#### Adapters
- Claude Code (Anthropic) — `~/.claude/projects`
- Aider — `~/.aider`
- Gemini CLI (Google) — `~/.gemini/tmp`
- Codex CLI (OpenAI) — `~/.codex/sessions`
- Drop-in adapter support via `~/.config/siftd/adapters/`
- Entry-point adapter registration for pip-installable adapters

#### CLI Commands
- `siftd ingest` — Ingest logs from all discovered sources
- `siftd status` — Show database statistics
- `siftd query` — List/filter conversations with flexible filters
- `siftd ask` — Semantic search over conversations (optional `[embed]` extra)
- `siftd tag` — Apply or remove tags on entities
- `siftd tags` — List, rename, or delete tags
- `siftd tools` — Summarize tool usage by category
- `siftd export` — Export conversations for PR review workflows
- `siftd doctor` — Run health checks and maintenance
- `siftd peek` — Inspect live sessions from disk (bypasses SQLite)
- `siftd path` — Show XDG paths
- `siftd config` — View or modify configuration
- `siftd adapters` — List discovered adapters
- `siftd copy` — Copy built-in resources for customization
- `siftd backfill` — Backfill derived data from existing records

#### Query System
- User-defined SQL queries via `~/.config/siftd/queries/*.sql`
- `$var` syntax for text substitution
- Built-in queries: `cost.sql`, `shell-analysis.sql`

#### Python API
- `siftd.api.list_conversations()` — Query conversations with filters
- `siftd.api.get_conversation()` — Get full conversation detail
- `siftd.api.export_conversations()` — Export for external tools
- `siftd.api.hybrid_search()` — Combined FTS5 + semantic search

#### Storage
- SQLite with FTS5 for full-text search
- ULID primary keys throughout
- Normalized schema with proper foreign key constraints
- Extensible `*_attributes` tables for variable metadata

#### Developer Experience
- XDG Base Directory compliance for paths
- `--db PATH` override for all commands
- JSON output mode for scripting (`--json`)

---

[Unreleased]: https://github.com/kgruel/siftd/compare/v0.16.0...HEAD
[0.16.0]: https://github.com/kgruel/siftd/compare/v0.15.1...v0.16.0
[0.15.1]: https://github.com/kgruel/siftd/compare/v0.15.0...v0.15.1
[0.15.0]: https://github.com/kgruel/siftd/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/kgruel/siftd/compare/v0.13.1...v0.14.0
[0.13.1]: https://github.com/kgruel/siftd/compare/v0.13.0...v0.13.1
[0.13.0]: https://github.com/kgruel/siftd/compare/v0.12.4...v0.13.0
[0.12.4]: https://github.com/kgruel/siftd/compare/v0.12.3...v0.12.4
[0.12.3]: https://github.com/kgruel/siftd/compare/v0.12.2...v0.12.3
[0.12.2]: https://github.com/kgruel/siftd/compare/v0.12.1...v0.12.2
[0.12.1]: https://github.com/kgruel/siftd/compare/v0.12.0...v0.12.1
[0.12.0]: https://github.com/kgruel/siftd/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/kgruel/siftd/compare/v0.10.2...v0.11.0
[0.10.2]: https://github.com/kgruel/siftd/compare/v0.10.1...v0.10.2
[0.10.1]: https://github.com/kgruel/siftd/compare/v0.10.0...v0.10.1
[0.10.0]: https://github.com/kgruel/siftd/compare/v0.9.1...v0.10.0
[0.9.1]: https://github.com/kgruel/siftd/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/kgruel/siftd/compare/v0.8.1...v0.9.0
[0.8.1]: https://github.com/kgruel/siftd/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/kgruel/siftd/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/kgruel/siftd/compare/v0.6.4...v0.7.0
[0.6.4]: https://github.com/kgruel/siftd/compare/v0.6.3...v0.6.4
[0.6.3]: https://github.com/kgruel/siftd/compare/v0.6.2...v0.6.3
[0.6.2]: https://github.com/kgruel/siftd/compare/v0.6.1...v0.6.2
[0.6.1]: https://github.com/kgruel/siftd/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/kgruel/siftd/compare/v0.5.5...v0.6.0
[0.5.5]: https://github.com/kgruel/siftd/compare/v0.5.4...v0.5.5
[0.5.4]: https://github.com/kgruel/siftd/compare/v0.5.3...v0.5.4
[0.5.3]: https://github.com/kgruel/siftd/compare/v0.5.2...v0.5.3
[0.5.2]: https://github.com/kgruel/siftd/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/kgruel/siftd/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/kgruel/siftd/compare/v0.4.7...v0.5.0
[0.4.7]: https://github.com/kgruel/siftd/compare/v0.4.6...v0.4.7
[0.4.6]: https://github.com/kgruel/siftd/compare/v0.4.5...v0.4.6
[0.4.5]: https://github.com/kgruel/siftd/compare/v0.4.4...v0.4.5
[0.4.4]: https://github.com/kgruel/siftd/compare/v0.4.3...v0.4.4
[0.4.3]: https://github.com/kgruel/siftd/compare/v0.4.2...v0.4.3
[0.4.0]: https://github.com/kgruel/siftd/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/kgruel/siftd/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/kgruel/siftd/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/kgruel/siftd/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/kgruel/siftd/releases/tag/v0.1.0
