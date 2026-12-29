# ui: the sieve

siftd keeps the conversations you have had with coding agents. This is a web page for finding
your way in them: what is running now, where something was said or done, and the way back to it.
It is built with [Exact](https://github.com/expo/exact) and served by `siftd serve` at `/`,
beside the API: every release has it inside, and `--ui DIR` (or `serve.ui_dir` in the config)
serves another build.

```sh
./dev ui                         # build it into the package (about 80 s)
siftd serve                      # serve it at / beside the API
./dev ui --test                  # unit tests, then browser journeys
```

git has only the sources, never a build. "How it gets into a release" has the rest.

| To | Read |
|---|---|
| know what the page is | "The idea", "What you can write", "Keys" |
| find the code | "How it is put together" |
| change something | "Rules that are easy to break", and "Identity" for how it looks |
| know what Exact does and refuses | "Exact" |
| release it, or move to another Exact | "How it gets into a release" |
| test or time a change | "Testing and measuring", `tools/README.md` |
| change what moves | `MOTION.md` |
| know what is missing | "Not here yet" |

## The idea

**Anything you can see, you can filter by.** Press a project, a lab, a day, a file, a tag, and only
the conversations it matches are left; or write it (`in:siftd 7d sqlite`). Each filter holds back
what does not match, and what passes them all is **in the pan**. The filters that stand, in
order, are the **sift**. That is the whole of it, on every page.

On a wide window the filters and the pan are one full-width **stage** under the bar, about 240 px
tall, with every part on one floor line. Under it lie what runs now and the list.

```
 bar     siftd  PAN ASSAY ATLAS   [ SIFT  a word, in:project, 7d …  ]   1 YOUR TURN     2912
 stage   ALL       │ IN siftd  ║ VIA codex ║ next   ┆ in the pan: how many, what they cost,
         20,440    │ −12,953   ║ −348      ║ filter ┆ what they are made of, and the picture
         4,227     │  what it  ║           ║        ┆
         SET ASIDE │ holds back║           ║        ┆
 now     RUNNING NOW · 1 YOUR TURN, 2 WORKING     (only when siftd reads this machine's logs)
 list    newest first            project  model  turns  tokens  cost  started
         the conversations, at the full width: the real interface
```

- **`ALL`** is the count of everything, and the key that removes every filter. Under it is the
  count of what is set aside (below).
- **A filter** shows how many it holds back (`−14,331`) and a small picture of them: 35 or fewer
  as dots, more as a mound that grows with the count, stacked by lab, with 8 to 12 of the
  costliest on its crest, and what the priced part would cost at API prices (`–` when none is
  priced). Press its plate for the list of what it holds back, and why. One key keeps those
  instead, one removes the filter. Point at it, or focus the key that removes it, and arcs show
  where those conversations would go, with the true count at each place.
- **What you are writing** is a filter already: it fills the dashed place after the last one, so
  the picture and the list follow each letter, before you press Return. Several written at once
  show each its own place.
- **The pan's head** says how many are kept, how many of them are by sub-agents, their tokens and
  cost. Under it is what they are made of, by harness (`via`) and by lab (`by`): every part that
  fits is a filter to press, and `+N` stands for the rest.
- **The picture** draws every kept conversation, none left out, as a dot. Its size is its tokens
  and its colour its lab; a diamond is a sub-agent, a hollow one is unpriced, a notch in the rim
  is a failure. `WHEN` puts them on a true clock; past 1,200 kept it is a horizon stacked by lab,
  with the 60 to 120 costliest floating over it. `PLATE` puts the start across and the cost up.
  `WHERE`, `VIA` and `BY` stand them in a column a project, a harness, a lab; a name longer than its
  column is cut so that no two read the same (`…docs`, `cutApart`, `lib/table.ts`), and `+new` is what
  is held back and would stand in columns of its own. Point at it for a
  magnifier and a card; drag across it to write a span of days or minutes (`on:A..B`); press a
  dot to open it.
- **The list** is the interface; the picture explains it. Its head says how it is ordered and names
  the columns; the keys that arrange the picture stand over the picture. Its rows grow as the count falls. A
  conversation and the sub-agents it sent out fold into one row (a **swarm**, `◆22`; where the filters keep none of
  the agents the row still says how many it sent, with nothing to unfold). So does a
  **batch** (`×24`), conversations a program launched one after another: same person, same
  harness, same project, same first 60 characters, three or more, each begun within 30 minutes of the one
  before, none with a parent or sub-agents. Whether they are one batch is settled over the whole
  archive; what folds is the kept of it, three or more (`×3/34`). A swarm's kept sub-agents stand in
  the order the list's head states, as the rows do; a batch's in the order they were launched.

**Whose it is.** Where the archive is of more than one person, on a server that several push to, every
row says whose it is: in a column of its own among many, first among the facts in a taller row, and in the
head of the conversation. Two people may have the same session, and their rows would read the same. The
name is what their sign-in gives siftd: an address goes without its domain, one that no person would write
(a hash, a number) by its first six, two that would read the same whole, and a tip has it as siftd does. On
a machine of one's own there is no such column.

**Set aside.** siftd tags three kinds of noise as it reads the logs: a harness's own warm-ups
(`siftd:warmup`), its guesses at the next prompt (`siftd:suggestion`) and a prompt no model
answered (`siftd:unanswered`). They stay out of the list, the picture and the assay, and are
always counted: `4,227 SET ASIDE` under `ALL`, a key that shows them. A sift that would keep some
of them says how many more in the list's head (`+3 SET ASIDE`). It is one filter nobody has to write, `-is:aside`,
over those tags: it stands before the others, and stands down when the sift asks for such ones
(`is:aside`, or a `tag:` one of theirs answers to). A fourth kind is one line in `ASIDE_KINDS`
(`lib/filter.ts`), and a test fails when siftd writes a tag that is not there.
So `ALL` is always what is kept, held back and set aside, and there is no setting. A few cases:

- A swarm counts a sub-agent that is set aside (`◆2/3`). A parent that is set aside still heads
  its kept sub-agents, dim, and says `set aside`.
- One that is running is never set aside: it has no reply yet, and may have one.
- Opened by its address, one that is set aside opens as any other, and its head says so.
- Suggestions and `N NEW` leave them out. On the atlas they are grey, and a place's name says how
  many of it are kept (`22/985`).
- An address made before this opens the same sift, less what is set aside, and says how many.

**What runs now.** While an agent runs on the machine siftd serves from, `RUNNING NOW` has a row
for it: whose turn it is, what it is in, its sub-agents as diamonds. `YOUR TURN` comes first,
then `WORKING`, `ACTIVE`, `QUIET`, `DONE`. A state says what the log shows and no more: `QUIET
6M` is a call that has not come back, not a verdict; `ACTIVE 2M AGO` is all that is known of a
harness that does not record the end of a turn; `DONE` is one a program asked for (`claude -p`,
`codex exec`) or a sub-agent, which waits for nobody. A sift narrows the rows, and their head
says how many it holds back (`1 WORKING, 2 HELD BACK`). Press a row and the conversation opens at
its last words and stays with them while its end is in sight; from anywhere else it counts (`3
NEW BELOW`). The dot of one that is running wears a moss ring.

**What waits for you** is said on every page: one key in the bar, `1 YOUR TURN`, and the count
in the tab's title, `(1) siftd`. The key, or `g`, opens the one that has waited least, then the
next. One that already waited when the page was opened counts for its first 15 minutes; one that
comes to wait after that counts until you open it or it goes on, also once it has left the rows.
With none to count there is no key in the bar, and `g` still opens the `YOUR TURN` row that has
waited least, whatever its age.
What you opened is kept in the browser and nowhere else.

**A conversation** (`/c/<id>`) opens at the full width. The stage folds to a ribbon of the
filters, and the list becomes a rail beside it. What was asked and said is always shown; thinking
and tool calls are folded to one line until they are asked for (`THOUGHT`, `TOOLS`, one family of
tool under `BY KIND`, `FAILED`). A key with nothing to show is not there. The turns at the start in
which nobody said anything (a harness's note, a bare `/clear`) are one line that opens, and what was
pasted into a prompt is headed `PASTED`. Press a line and that one alone opens; press it again and it shuts. Beside it
stand its **turns**, one band each from the first to the last, as thick as the turn is long.
Press a band to go there. In the head, `RESUME`, the one dark key, copies the command that reopens it in its own
harness, `REF` the one an agent reads it with (past the first turn, the one that shows the turn
you are at, with the ones beside it), and `EXPORT .MD` saves it as the file `siftd export` writes. A sub-agent's head has
`THE CONVERSATION THAT SENT IT` too, and an opened call that sent an agent out has `THE AGENT IT
SENT`, where the log says which that is. The browser's Back goes to the conversation another was
opened from, at the place it was left; Escape goes back to the pan. Tags go on (`+ TAG`) and come
off here; siftd's own are said in words (`SEARCHED SIFTD`).
`ERASE`, the last key of the head, is there for who may: anybody where nobody signs in, else the
conversation's owner and an admin. It asks first, and says what goes and what stays: siftd's copy
goes, and the owner's machines follow at their next pull; the harness's own log stays, and so does
another person's copy, whose name it says. What cannot be erased is said there too, before anybody
is asked to be sure. One that sent sub-agents is erased with them or alone, as you say. Who may not
tag has no keys for tags either.
`PROJECT`, before it, says which project the conversation is in and by what that is known. Name one, and
this conversation goes there with the agents it sent, or so does all that ran where it did, now and later:
in its repository, wherever that is checked out, or, without a remote, in its folder or below it. How many
those are, and how many of them are in other projects now, is said before you press. A name that no project
has makes one. A guess stands in the box already, so one press makes it known. What was said is taken back
there too, and siftd goes by what it finds itself again. Who signs in says it of their own conversations
only, an admin too.
`X-RAY` (wide only) puts a log beside the turns, with the context, cost, time and calls of each,
and opens three lists: `FILES`, `RELATED`, `SWARM`. A narrow window has no log: `MORE` in the
conversation's head has the three lists' keys, the kinds of call, `REF` and `EXPORT .MD`.

**From a word to where it was said.** Under a word or a meaning every row shows the passage it
was kept for. The list is the newest first for a word and the best first for a meaning; `BEST`
and `NEWEST`, in the list's head, change it. Of a meaning's words those that say something are marked,
not its `a` or `for`. A conversation opened from there opens at that passage, with the words
marked, a tick beside every turn that has a match, and `MATCH 3 OF 7` in the head (`n` and `N`
step through them, tool calls and thinking included).

**Who touched a file.** Under a file every row says what was done to it (`edited 3×, read 5× ·
lib/corpus.ts`), and a conversation opens at the first call that changed it, else the first that
read it, with that call open. A file on the page is a filter too: `+n OTHERS` in `FILES`, and
`WHO TOUCHED IT` in an open call. siftd knows the files that file tools named and no others, so
the list of what a file filter holds back says how many of those worked on files that are not
recorded.

**The assay** (`/assay`) answers five questions about what is in the pan: what it cost, when, on
what, what failed, and what caching saved. `COUNT BY` cost, tokens or conversations changes the
whole page; where nothing has a known price it counts tokens, and says so. Every line, day, hour
and weekday is a filter. `SHARE` opens the same as one card (`/assay/card`), and `tools/card.mjs`
saves that as a PNG.

**The atlas** (`/atlas`, wide only) is a map: every conversation set down by meaning, with the
places named, the density as contours, and the list of places beside it. It needs siftd's
embeddings. A sift lights the kept on it. A place, or an area drawn round some ground, is a
filter: a press on a place's name puts it on, as a press does everywhere; an area is written into
the box first, to be drawn again or added. The **dial** beside it, `DRAWN AS`, draws the same
conversations and places from one even land (`DUST`) over `CONTINENTS` and `ISLANDS`, where it opens,
to tight `KNOTS`, and says at each how many of a conversation's ten nearest by meaning are near it on the
map: no flat map keeps them all, and none of the four is the true one. Under the map lie the **days**: a bar a week of what the
other filters keep. Drag across them and only the conversations of that span are lit; drag the span
to slide it, or an end of it to make it longer. It is written into the box as `on:A..B`, so it works on
every page once it is added; one that stands is moved where it stands. A press where nothing is drawn
keeps that month. `PLAY` moves a span on to the last day; with none, the map fills from the first.

**A window narrower than 900 px** gets the same sift as a page: the filters are a strip of chips,
the picture a short strip of dots, the list the page, and a conversation takes the screen.

## Words

The rule: **metaphor in the picture, plain words in the labels.** The page may look like a sieve, a
map or a drawing sheet. A metaphor may name a place or a gesture, never a fact. The test of a
label: could a person paste it into a message to a colleague without explaining it?

| The word | Is |
|---|---|
| filter | one test. It keeps what matches and **holds back** the rest; `held back` means that and nothing else |
| sift | the filters that stand, in order. To sift is to use them |
| the pan, kept | where what passes every filter is, and that it did |
| set aside | noise siftd tagged, out of the pan until it is asked for |
| project | what a conversation is about, as siftd names it: what somebody said of it or of its folder, else the repository it ran in, a worktree's too, else a guess. It is the conversation's own: two that ran in one folder may be in two, and one may be in none, `no project` |
| harness | the program it ran in: Claude Code, Codex CLI (`via` in a filter) |
| lab | who made the model (`by` in a filter) |
| conversation | one log, whoever began it. It is **running** while its harness is at it |
| sub-agent, swarm | a conversation another one sent out; those together |
| batch | conversations a program launched alike |
| turn | one prompt and all that answers it |
| tag | a word a person or siftd put on a conversation |
| at API prices | its tokens at list price. Never a bill: most of this ran on a plan |
| the assay, the atlas, place, area | the page of figures, the map, a named part of the map, a part you draw |
| `YOUR TURN` `WORKING` `ACTIVE` `QUIET` `DONE` | what a running conversation is doing, as its log shows it |
| `RESUME` `REF` | the command that reopens it; the one an agent reads it with |

Gone, each by what is said instead: mesh (filter), floor, workspace (project), service (harness),
grain, bead (conversation), hopper, bay, slot, tray (what it does: `ALL`, `HELD BACK BY`), a run
(batch), lane (running now), drill core, bore (turns, conversation), claim (area), survey,
gazetteer (map, places), papers (nothing: `FILES`, `RELATED`, `SWARM`), certificate, specimen,
colophon, hallmark, plate and section numbers (nothing), dividend, caching kept (saved by
caching), paid (at API prices), basis, weigh (count by), stratum (column), thread, sidetrack
(sub-agents), lift (remove), turn over (keep what it holds back), label (tag).
`tests/vocabulary.test.ts` holds the page to it: it reads every string of the contracts and of
the TypeScript behind them. The approved list is Kyle's, of December 22, 2026.

What a person types did not change (`in:`, `via:`, `by:`, `atlas:`, and `ws:` and `workspace:`
still read), nor did an address (`?m=`): `tests/links.test.ts` holds that. **The code says `Filter`
too, and keeps the picture's names for the rest**: in it, and in backticks here, what a filter
holds back is its `bay`, the list of that the `tray`, the place for the next one the `slot`, the
`ALL` key the `hopper`, a dot a `grain` or a `bead`, the rows of what runs now the `lane`, the
column of turns the `core`, the three lists the `papers`, and an area a `claim`.

## What you can write

| You write | It keeps conversations that |
|---|---|
| `sqlite migration` | say every word, in any of its forms, in one prompt or reply (not in what a tool printed). A word you have not finished (`migr`) and one with a star (`sqlite*`) match what begins with them; quote a phrase to match it exactly |
| `~migration plan` | are near that meaning. All that follows the `~` is the meaning, so it is written last; a filter after it is part of it too, and the plate says so. It is asked for once, when you press Return, and keeps the server's order |
| `in:siftd` `ws:siftd` | are in that project, as siftd names it; a folder or a worktree in it answers to its own name too (`in:my-branch`), and to its git remote's (`in:kgruel/siftd`). So does the folder of one in no project |
| `in:=siftd` `model:=claude-opus-5` `#=review` | have exactly that name, capitals and all, and no other. It goes for every name here (`in:`, `who:`, `via:`, `by:`, `model:`, `tag:`, `tool:`, `failed:`, `shell:`, `branch:`, `agent:`), and is what a press writes. A name with a space takes quotes: `model:="Gemini 4 Neon"` |
| `who:ada` | are that person's, on a server that several people push to: part of the name their sign-in gives. Where nobody is recorded, as on a machine of your own, it keeps none |
| `via:codex` `by:anthropic` `model:fable` | ran in that harness, used that lab's model, used that model |
| `tag:review` `#review` | have that tag |
| `tool:edit` | called a tool whose name contains that |
| `failed:edit` `failed:*` | had a tool of that name fail, or any tool fail |
| `shell:vcs` | ran shell commands of that kind (`git` reads as `vcs`; `*` is any) |
| `file:corpus.ts` `file:lib/corpus.ts` `file:ui/lib/` | read, edited or wrote a file whose path ends so, in whole segments and on any machine; a trailing `/` is a folder and all under it, and `*` stands for part of the last name (`file:*.sql`). A draft that names no recorded file yet holds nothing back |
| `wrote:corpus.ts` | edited or wrote it, not only read it |
| `branch:main` | were on a branch whose name contains that |
| `agent:explore` | are sub-agents of that type |
| `has:error` `has:agents` `has:project` | had a failed tool call, sent out sub-agents, or are in a project; `-has:project` keeps those in none |
| `is:subagent` `is:root` | are a sub-agent, or are not one |
| `is:live` | are running now, on the machine siftd serves from (`RUNNING NOW` shows the ones not in the archive yet) |
| `is:aside` | are set aside: a harness's warm-up or its guess at the next prompt, or a prompt no model answered. `tag:siftd:warmup`, `tag:siftd:suggestion` and `tag:siftd:unanswered` are the three apart |
| `7d` `24h` `2w` | started within that long |
| `on:2026-11-20` `on:2026-W47` `on:2026-11` `on:2026-Q4` `on:2026` | started on that day, week, month, quarter or year. A day, a week and a month need no `on:`; `2026` alone is a word |
| `on:2026-11-10..2026-11-17` `on:2026-11-27T13:45..18:15` | started in that span of days, or of minutes (both ends inclusive) |
| `at:22` `at:21-02` | started in that hour of the day, or those hours (a range may wrap midnight) |
| `dow:mon` `dow:weekend` | started on that day of the week |
| `$>5` `$<1` `tokens:>1m` `turns:>10` | cost more or less than that at API prices, or used that many tokens or turns |
| `atlas:c7@5f1c9a` `atlas:412.4,455.3,…@5f1c9a` | lie in that place on the atlas, or inside that area (written by the map, not typed); drawn on another map it keeps nothing and says `map redrawn`. An area drawn with the dial turned ends in its pull, `@5f1c9a~8`, and keeps who was inside it there |
| `-in:bench` | do not match: a leading `-` keeps what the filter would hold back |

**A line keeps exactly what it counts.** Whatever on the page names one thing and says how many
(a share of the strip, a column, a suggestion, a tag's key, a line of the assay) writes the
filter that asks for that name and no other: `exactly(kind, name)`, `lib/filter.ts`, is the one
place it is written. It does so always, not only where the short form would keep more today: that
depends on what the archive holds, so the same line would write two filters in two weeks, would
not show as on, and an address would come to keep what it did not. The plate says the name alone;
its tip says "The project siftd, and no other". Those in no project have no name to ask for:
what stands for them writes `-has:project` (`inProject`), and its plate says `in no project`. A suggested folder inside a project is a segment
of a path, `in:my-branch/`. What a person types is part of a name, as it always was.

Writing the opposite of a filter that already stands turns that one into it. What looks like a
filter but does not parse (`on:banana`) is read as words, and its plate says so.

**Typed together.** Words with no `name:` filter between them are one filter. What is typed
together keeps what the same filters keep typed one at a time, and they can be written in any
order. `tests/filter.test.ts` reads this table.

| You write | It adds | Because |
|---|---|---|
| `in:siftd migration` | `in:siftd` `migration` | a filter takes one word |
| `migration in:siftd` | `migration` `in:siftd` | and may come after the words |
| `sqlite in:siftd lease expiry 7d` | `sqlite` `in:siftd` `lease expiry` `7d` | words on two sides of a filter are two filters: each may be said in a message of its own |
| `in:bench 2026` | `in:bench` `2026` | a year alone is a word |
| `$>5 $<6` | `$>5` `$<6` | |
| `sqlite -in:bench` | `sqlite` `-in:bench` | a `-` reverses the filter it touches |
| `in:siftd -lease expiry` | `in:siftd` `-lease expiry` | before words it reverses all of them |
| `rm -rf target` | `rm -rf target` | after a word a `-` is part of the words |
| `in:"my project" sqlite` | `in:"my project"` `sqlite` | a value with a space in it goes in quotes |
| `in:“my project”` | `in:"my project"` | in a phone's quotes too |
| `in:my project` | `in:my` `project` | |
| `"fix in:siftd" 7d` | `"fix in:siftd"` `7d` | in quotes nothing is a filter |
| `in:siftd ~lease expiry 7d` | `in:siftd` `~lease expiry 7d` | `~` takes all that follows it |
| `file:lib/corpus.ts 2w` | `file:lib/corpus.ts` `2w` | |
| `on:2026-11-10 .. 2026-11-17 sqlite` | `on:2026-11-10..2026-11-17` `sqlite` | a span or an hour may be written with spaces |
| `in: siftd sqlite` | `in:siftd` `sqlite` | so may one that comes first |
| `sqlite in:` | `sqlite` `in:` | a filter begun at the end stands apart, so it can be finished, and suggested for |
| `sqlite on:banana lease` | `sqlite on:banana lease` | one that never became a filter is words |
| `fix(ui): the list` | `fix(ui): the list` | a colon after any other word is only a colon |
| `standup at 12:30` | `standup at 12:30` | |
| `C:\Users\ada\code` | `C:\Users\ada\code` | |
| `https://example.com/a:b` | `https://example.com/a:b` | |
| `see file:///tmp/a.log` | `see file:///tmp/a.log` | an address |
| `use tool::run` | `use tool::run` | code |
| `fix #123 in ~/code` | `fix #123 in ~/code` | after a word, `#` and `~` need a letter to be a filter |

Only what is typed is read so. A token in an address is one filter, whatever is in it, so an
address made before this opens the sift it always did.

The sift lives in the address on every route (`/?m=in:siftd|sqlite`, `/c/<id>?m=…`,
`/assay?m=…`), and so does the list's order (`&o=best`), so it survives a reload, can be sent,
and is still there behind a conversation. So does the turn you are at, once you have gone from
where the conversation opened (`/c/<id>?m=…&t=19`).

A filter put on, taken off or reversed is a step in the browser's history, on every page: Back undoes
it and stays, Forward brings it back. In a conversation it stays open where you are reading. What is
being written, the list's order and the turn you are at are no steps.

## Keys

| Where | Key | Does |
|---|---|---|
| Anywhere | `/` | goes to the filter box. Where the page gave the box the focus by itself, and nothing is written, it is no letter either |
| | `g` | opens the conversation that waits for you; again, the next. In the filter box it is a letter |
| | `?` | shows what you can write, and the keys |
| | Escape | lets go of one thing at a time: the help, a picked suggestion, what is written, a list of what a filter holds back, the selected row; on the assay and the atlas, then goes to the pan. It removes no filter |
| The filter box | Return | adds what is written, or takes the picked suggestion; with a conversation open, gives the keys back to it |
| | Tab | picks through the suggestions, which are for the last filter written |
| | Escape, with a conversation open | clears what is written, then gives the keys back |
| | Backspace, when empty | removes the last filter |
| The list | Up, Down | walk it, from the filter box too |
| | PageUp, PageDown, Home, End | by a screenful, or to its ends (Home and End with the filter box empty) |
| | Return | opens the selected conversation |
| | Right, Left | unfold and fold a swarm or a batch; Left on a row inside one goes to the row it folds under |
| A conversation | `j`, `k` | the next turn, the one before |
| | Up, Down | the neighbouring kept conversation |
| | End, Home | the end of the conversation, its start |
| | `n`, `N` | the next match, the one before |
| | `r`, `c` | copy `RESUME`, copy `REF` |
| | `x` | the X-Ray; with it on, `[` and `]` step to the event before and the next |
| | Escape | takes back the question whether to erase it or which project it is in, closes the open call, then goes back |
| The atlas | `+`, `-`, `0` | zoom in, zoom out, the whole map |
| | the arrows | pan |
| | `j`, `k`, Return | step through the kept in view, the costliest first; open the one you are on |
| | Shift and drag, or `AREA` and drag | filters by the area drawn |
| | `[`, `]` | turn the dial to the stop before, the next |
| Its dial | the arrows, PageUp and PageDown, Home and End | turn it a little; from stop to stop; to an end |
| Its list of places | the arrows, Return, Space | walk it; go to the place; filter by it |
| Its days | the arrows, PageUp and PageDown, Home and End | slide the span by a day, by 30, to the first or the last (with none, the last 30 days) |
| | Return, Escape | adds it as a filter; stops `PLAY`, then clears the span |

## How it is put together

A **contract** (`*.contract`) is a view: markup, styles, state and actions, in Exact's language.
It can compute little and never fetches. What it shows comes from **sources**: functions in
`lib/*.ts`, wired up in `app.ts`, that take the view's arguments and answer a declared shape
(`shapes.contract`). A source answers at once or with a promise. The TypeScript side is called
the **data module**; it has no page, no clock and no layout.

| File | Holds |
|---|---|
| `app.contract` | The table: the bar, the `hopper`, the `bays` and their screens, the `slot`, the pan, the field's canvases and the hover card, the `tray`, the list, the help, the keyboard, and the routes. |
| `parts.contract` | What the views share: the type roles, the boxed keys, the pixel glyphs, a plate's rivets, the mark, the loupe's card, and a conversation as one row at each size, with the swarm's gutter. |
| `reader.contract` | A conversation: its slab and head, its `core`, its layer keys, a tool call opened, its tags, and the Reader's own keys (`LayerKey`, `StepKey`, `LineKey`). |
| `erase.contract` | Erasing a conversation: the question under its head (`EraseAsk`), and what is said once it is done (`EraseDone`). |
| `project.contract` | Saying which project a conversation is in: the question under its head (`ProjectAsk`). |
| `live.contract` | What runs now: the `lane` and its lengths, the bar's key to what waits for you (`WaitKey`, and the room it is always given, `waitRoom`), and the reader's foot (`LiveFoot`). |
| `assay.contract` | The assay's five sections, and the card's page. |
| `atlas.contract` | The atlas: the sheet in its neatline, and its margin. |
| `xray.contract` | The X-Ray: the log beside the `core`, and its `papers`. |
| `marks.contract` | The harness and lab marks as SVG paths. Generated by `tools/gen-marks.ts` from `lib/marks.ts` and `assets/marks/` (sources and licences in `assets/marks/SOURCES.md`). |
| `shapes.contract` | The seam: every shape a source answers with. |
| `app.tamber` | The palette, Day and Night ("Identity"). |
| `app.ts` | Wiring only: the sources, the grants, and the surfaces handed to `lib/field`, `lib/atlas` and `lib/plates`. |
| `lib/corpus.ts` | Holds every conversation and answers each sift from memory. The list is asked for as columns (`/api/v1/conversations?shape=columns&n=0`), and again when the page is come back to and every 20 s in view: siftd answers 304 while nothing was written. An answer is an *edition*: one is shown, whole; a newer one waits until the view takes it (`pourNews`, `takeEdition`). Whom each conversation sent out itself is worked out once an edition (`agentsSent`): `has:agents`, both cards and what goes with a conversation into a project all go by that, and a fork is none. |
| `lib/http.ts` | How siftd is asked, whatever for: every request goes through `send`, the one place a bearer is put on and a 401 is mended; a refusal is a `Refusal` (its `reason` is `signin` for a 401). |
| `lib/columns.ts` | What a conversation is here (`Conversation`), read from a row (`toConversation`) or from the columns (`decodeColumns`); what it is called (`calledOf`); what its project is called where it may have none (`projectSaid`); and how many projects some are of (`projectsAmong`). The encoder is the server's, `src/siftd/index/columns.py`; `tools/columns.ts` runs that file for the stand-ins and the tests, so there is one. |
| `lib/people.ts` | What a person is called: `owner` is what their sign-in gives, which may be an address or a long string that says nothing. One place, so a better name has one place to come in. |
| `lib/folders.ts` | What a folder goes by besides its project's name, for `in:` to find it: its own name, those between it and the project, its git remote (`folderOf`); and what one is called among other facts (`folderSaid`). Remotes come with the list, one for a folder and whose it is, to find it by and for nothing else: a folder may have been the checkout of two repositories, so which one a conversation ran in only its own answer says (`ran_in`). A project is not a folder's either: two conversations of one path may be in two. |
| `lib/auth.ts` | Sign-in as the data module sees it: the bearer for a same-origin `/api/v1/` path and nothing else (`bearerFor`), one refresh after a 401 (`mend`), and the `signin`, `enter` and `leave` sources. The flow is siftd's `/static/oidc.js`, loaded by `app.json`'s head; this reads only its page global, `siftdAuth`. |
| `lib/erase.ts` | Who asks (`/api/v1/me`, once a page) and what they may do to a conversation (`may`); what erasing it would meet (`erasure`); and erasing it (`erase`): what went, or why nothing did. |
| `lib/project.ts` | Which project a conversation is in, and what may be said of that: of it, or of the place it ran in (`projectAt`); how many ran there and would go, which siftd works out by the rule that moves them (`projectGoes`, a `dry_run`); and saying it of what the page shows, or taking it back (`sayProject`). One without a name is not always in none: a siftd that gets some projects only is told that somebody put it in another, and not in which (`placeSaid`, `lib/transcript.ts`). The list does not say that, so its row stands with those in no project. |
| `lib/filter.ts` | The grammar of "What you can write": one token as a filter (`parseFilter`), what is typed as the tokens it says (`splitDraft`), an address as the tokens it has (`splitStack`), the two together (`tokensOf`), the filter that asks for one name (`exactly`), and what is set aside (`ASIDE`, `ASIDE_TAGS`, `asksAside`). |
| `lib/table.ts` | The geometry: the only place a length is decided, so the columns and the dots land on the same numbers. Also where every dot rests: the mounds (`placeMounds`, `pour`), the dense horizon and its jewels (`horizonOf`), the `bays` (`pileBays`). |
| `lib/sift.ts` | The `sift` source: filters, shares and the strip's `+N`, the `tray`, suggestions, a `bay`'s readout and remove note (`readoutOf`); and `passages`, why the rows near the screen are here. |
| `lib/list.ts` | The list: which conversations fold under which row (a swarm, a batch), how far down each row stands, and the rows round a scroll (`listRows`), which is all the view mounts. |
| `lib/search.ts` | Everything the UI asks siftd to find: a word filter as a query (`ftsQuery`), which conversations hold it (`matching`; a word that looked finished, is in nothing and goes on, as `refre` does to `refresh`, is asked for as its beginning), which are near a meaning (`nearTo`), a row's passage (`passagesOf`, for the rows near the screen, 40 at a time), and where the words are in one conversation (`soughtIn`; `passageIn` answers sooner, with the row's passage alone). |
| `lib/questions.ts` | What the page asks siftd under one list: each question once, its answer kept until another list is shown. |
| `lib/touched.ts` | Who touched a file: what a `file:` or `wrote:` filter asks (`touching`: one answer has the ids and what each did), the names offered for a draft (`askNames`), where in one conversation the calls are (`callsOn`), and the filter a path on the page stands (`fileToken`). |
| `lib/board.ts` | What runs now, as siftd says it: one answer (`/api/v1/live`) and one poll, which everything about running sessions goes by, `is:live` and what is set aside among it. |
| `lib/live.ts` | What the page makes of the board. `lane` is all of it, whatever the sift: the ids for the rings, the open conversation's state, and what waits for you (`waitsAfter`, `counted`). `drawLane` is called by the sift as it draws a list and says how many lines the `lane` has for it. `running` is that `lane`: the lines at their places (`placesOf`). `getLively` is how the reader asks for a conversation: from its log while it runs, else from the archive. |
| `lib/prose.ts` | A text cut at its Markdown tables, into words and rows of cells. |
| `lib/reader.ts`, `lib/transcript.ts` | The Reader's sources: `cover` (its head from the listing, at once), `transcript` (its turns, from where the sift opens it), `fits` (which conversations an id fits, when it is not one's alone), `sought` (answers when every match is known), `callDetail`, `copied`, `saved` and `tag`; and a conversation as events, layers, folds, matches and beds. |
| `lib/opening.ts` | A prompt, a harness's wrapping taken off: the person's words, a command as it was typed (`/effort med`), and apart from them what the harness said (`spokenIn`); and a search's passage as one line (`cleanOpening`). |
| `lib/field/` | The field: `sim.ts` (the springs), `draw.ts` (the surfaces: still, fly, the loupe's own, the narrow strip), `store.ts` (what a sift writes for the draw, by sequence number), `grid.ts` (hit-testing), `lens.ts` (the loupe and the nearest-dot rule), `strata.ts` (the dense horizon, a `bay`'s sediment, the plate's drift), `ghosts.ts` (where a `bay`'s dots would land), `clock.ts` (the time axis, the brush), `palette.ts` (the field's colours), `card.ts` (the loupe's card, here and on the atlas: what it says, `factsOf`, and its size), `sources.ts` (what the draw cannot say to the view), `index.ts`. |
| `lib/assay.ts`, `lib/economy.ts`, `lib/days.ts`, `lib/dial.ts` | The `assay` source, and its numbers with no clock and no drawing: the cost and the token ledger, the calendar, the dial. |
| `lib/plates/` | The assay's canvases: `one.ts` the ledger, `time.ts` the calendar and dial, `card.ts` the card, and what they share (`frame.ts`, `ink.ts`, `glyphs.ts`, `ease.ts`, `palette.ts`, `store.ts`, `index.ts`). |
| `lib/atlas/` | The atlas: `data.ts` (`/api/v1/atlas` loaded once, in sheet units, 0 to 1000 a side), `view.ts` (sheet units, the fit, the zoom, the glide), `relief.ts` (the density, the contours, each place's peak), `names.ts` (where each name stands and which print), `sheet.ts` (what the sheet keeps of a map), `draw.ts` and `draw-sizes.ts` (the two canvases), `lens.ts` (the loupe's pick), `claim.ts`, `place.ts` (a place's card), `filter.ts` (the atlas filter), `dial.ts` (the settings of the dial, and what lies between two), `time.ts` (the days under the map: a span, what a hand or a key makes of it, where `PLAY` is), `source-time.ts` and `draw-time.ts` (what the view and the canvases have of it), `sources.ts`, `index.ts`. |
| `lib/xray.ts`, `lib/files.ts`, `lib/related.ts`, `lib/lineage.ts` | The X-Ray's log, from the `turn_metrics` of the Reader's own base fetch, and the `papers`: `/files`, `/related`, and the swarm (from the corpus's `parent` and `kin`). |
| `lib/zone.ts` | The viewer's clock: what it read at a moment (`toLocal`), and the moment it read so (`toMoment`). |
| `lib/format.ts`, `lib/marks.ts`, `lib/type.ts` | Numbers and dates; which mark and name a harness or lab goes by; the four type roles' font stacks for the canvases, and their advances, so the data module can lay out text it cannot measure. |
| `modules/web/` | The page module, for what only the page can do. `index.js` marks the words found in the transcript with CSS highlights (no node changes, so Markdown, code, tables and links stay as laid), brings the match, or the place a conversation was left at, to the window, writes the clipboard and says whether it could, saves a file, and says which turn a scroll came to rest at. `words.js` finds the words in a text. `list.js` tells a screen reader each mounted row's place in the whole list, and keeps the row under the hand still when rows above it grow. |
| `assets/` | `fonts/` (the four roles' cuts, each with its SIL OFL 1.1 licence), `brand/` (the mark and the favicon), `marks/`, `sounds/` (generated by `tools/gen-sounds.ts`; its `README.md` lists them). |
| `server.ts`, `server-wave2.ts`, `server-live.ts` | A small stand-in for `siftd serve`, for the journeys only ("Testing and measuring"). |
| `tests/`, `*.test.contract` | Unit tests; browser journeys: `app` (the table, the reader, the assay, the atlas), `pour` (how the corpus comes, and comes again), `live` (what runs now), `kin` (a session and the agents it sent), `erase` (erasing one, and who may), `project` (saying which project one is in, and who may). `tests/writes.test.ts` plays what the page writes against lists that come late, a line of steps each; a line that fails can be played alone (`TRACE='…'`). The field's unit tests are `tests/field-*.test.ts`, on one kit of fixtures (`field-kit.ts`, and `field-canvas.ts`, a canvas that remembers what is on it). |
| `tools/` | A 20,000-conversation stand-in, a check of the wire, a frame sampler, a screenshot tool, and the generators; see `tools/README.md`. |
| `MOTION.md` | The timing sheet: what moves, how long, on which curve, and what deliberately does not. |

**A file of `lib/` leans on those below it, and on none that leans on it** (`tests/imports.test.ts`): the requests, then the
grammar, what runs and what was searched, then the corpus, then what is drawn of it. So a rule has one place under all that go by it, and
a file is whole when another first reads it. Where a new import closes a ring, what both need belongs in a file under the two.

**What it asks of siftd.** Everything goes to the page's own origin.

| Route | For |
|---|---|
| `GET /api/v1/conversations?shape=columns&n=0` | the list |
| `GET /api/v1/conversations` with `fields=id`, `search=`, `file=`, `wrote=`, `files_recorded=`, and `fields=id,touched` | which conversations a word or a file keeps, and what each did to the file |
| `GET /api/v1/search` with `mode=auto`, or `mode=fts` | a meaning; a word's best first |
| the same with `ids=` and `view=passages` or `view=hits` | the rows' passages; one conversation's matches |
| the same with `view=files` or `view=wrote` | the names offered after `file:` and `wrote:` |
| `GET /api/v1/conversations/{id}`, with `visible=metrics`, a window of turns, or `format=md` | a conversation, its turns' measures, its calls (and in `agent_id` the agent one sent out), its file |
| `GET /api/v1/conversations/{id}/related` and `/files` | the X-Ray's `papers` (`file=` and `wrote=` on `/files`: the calls on one file) |
| `GET /api/v1/events/{id}` | one tool call, whole |
| `GET /api/v1/live`, `GET /api/v1/live/{id}` | the `lane`, and a running session read from its log |
| `GET /api/v1/atlas` | the atlas; with `?dial=1`, where its dial's other stops put everything |
| `GET /api/v1/workspaces` | the folders' git remotes, for `in:` |
| `POST /api/v1/tag` | a tag put on or taken off |
| `GET /api/v1/me` | who asks, and whether they may tag, erase and say a project |
| `GET /api/v1/conversations/{id}/erase` | what erasing it would meet: its sub-agents, who else keeps it, what stands in the way |
| `POST` to the same | a conversation erased, with its sub-agents or without |
| `POST /api/v1/projects/conversations`, `POST /api/v1/projects/places` | a conversation, or all that ran in a folder or a repository, put in a project, or that taken back |
| `GET /auth/config`, `/static/oidc.js` | sign-in |

A server without embeddings still answers the rest: the atlas then says there is no map yet, and
a meaning goes by its words and says so. The live routes answer only where siftd may read its
machine's logs: on loopback, under `--no-auth`, or with `serve.live = true`, the only way with sign-in
on, and then everyone who may read sees all that runs there; elsewhere there is no `lane`.

## Rules that are easy to break

Each of these was learned by breaking it. The numbers were taken on 20,000 or 21,000
conversations.

### The page

- **Nothing goes blank.** The page is its frame from the first commit, every part at its true
  size (`counted`, the last total this browser saw, sizes the `hopper`; `laneRoom`, the `lane`'s
  lines in the last list, its room), and `sift` answers at once, always. While a filter waits for
  the server the last whole answer stands and that filter's plate says `SEARCHING`; when the server
  has answered, `answered` changes and `sift` is asked again. The rows that stand meanwhile are
  not the answer, and past a quarter of a second they say so: the list's head reads
  `searching: these are the rows from before`, and the rows and the pan's count go to 0.45
  (`stale`, `app.contract`), from the first letter that waits to the answer. An `await` in `sift`, or a gate on
  a resource around the page, breaks this. A later ask that fails says so under the `hopper`'s key
  and changes nothing. An answer that is not columns this page reads is a failure too (`Unread`,
  `lib/columns.ts`): the page says whether siftd or the page is the older, and does not ask
  again by itself. Who may not read (a 403) is told that, with the name they are signed in by, and not
  that siftd is silent (`refusedHead`, `refusedWhy`, `app.contract`).
- **Every request goes through `send` (`lib/http.ts`)**, on the page's own origin. It puts the
  sign-in's token on and asks once more after a 401. A link carries no token, so whatever siftd
  has to give is asked for as `saved` asks for the export, and the page module hands it to the
  browser. `SIFTD_API` is unset in a real build; the journeys set it to their stand-in, which is
  why `./dev ui` unsets it before building.
- **A link may name a conversation by another id than siftd does**: the beginning of it, one from before 0.18, or the
  one it has on its owner's machine. siftd answers with its own, `transcript` says which it was asked by (`asked`), and
  the address takes siftd's (`named`, `app.contract`); everything else goes by that, and so does what the reader keeps of it, or an
  erasure would leave it there by its other name (`forgetBase`, `lib/reader.ts`). An id that fits several is refused
  with which they are, and the page lists them (`fits`, `lib/reader.ts`).
- **A list that was asked for before siftd took what this page wrote does not undo it.** One waits, or is on its way, for
  as long as three minutes. `lib/corpus.ts` counts the writes, whichever they are (`writes`): a read remembers the count of
  when it was asked, and one that was overtaken is thrown away and asked for once more, never twice, so writes that go on do
  not keep the page asking. A tag is changed in the rows the page has, that one tag and nothing else (`putTag`), and asks for no list; an
  erasure takes the rows out (`dropConversations`); a project needs the list anew (`renewCorpus`), shown as soon as it
  comes. A later list is believed as soon as it is taken, whatever it says: nothing is laid over it. While a hand is on the list
  none is taken, so what somebody else did meanwhile is not there yet. `tests/writes.test.ts` plays them against each other.
- **What was read of a conversation is read again once a list that came later has other tags on it, or has it in another
  project** (`outdated`, `lib/reader.ts`). Do not lay the row's tags over what was read, nor the other way: somebody else may
  have put one on since, and which of them come with the project only siftd's answer says.
- **What was asked under one list says nothing of the next** (`lib/questions.ts`): its answer comes late, and may neither stand
  in the place of the new one nor, when it fails, take that away. Keep such an answer in `questions`, not in a map of your own.
- **What is erased is gone from the page too.** Exact keeps a source's last value when it is no longer asked for, so an
  erased conversation's transcript is still there: `gone` empties every place that draws from it (`arriving`,
  `reader.contract`), its bands' tooltips among them. The list loses it at once. Where siftd says that its index has not
  followed, the page says that, and hides nothing siftd would still answer with. Do not keep a list of erased ids:
  what siftd reads of a conversation after its erasure is kept, and lists it again under the same id.
- **What is said of a project moves more than the one it is said of**: the agents it sent, or all that ran in a place, and their
  tags with them. So the page works out none of it: after siftd has answered it reads the list again, shows it at once, whoever's
  hand is on it (`renewCorpus`, `lib/corpus.ts`), and forgets what it has read of any conversation (`renew`, `lib/reader.ts`).
- **One conversation has one name.** The server gives it (`conversation_title`,
  `src/siftd/index/_rules.py`): the name a person gave it, else the harness's, else the task its parent gave
  it, else what its opening is called: its heading when it opens with one, else its first words,
  without Markdown's marks or a wrapper round them. Everything that names one goes through
  `calledOf`, which falls back to its agent's type, then its project; `tests/called.test.ts` has
  every surface that does. Beside the session that sent it an agent goes by its task, which is
  its title too unless the harness gave it another: `WAITS FOR` and the keys at the reader's foot
  say the task alone (`agentName`, `lib/live.ts`); a row under its session, in the list and in the
  `SWARM` `paper`, says the task, then such a title (`sentAs`, `lib/columns.ts`), and its type only
  where both leave room.
- **One project has one name, and siftd gives it** (`project` beside every `workspace`,
  `Conversation.name` here, '' for none). The page names no folder by its path. The full path is in the
  reader's head, on hover, and in a `tray`.
- **`no project` is said where the page has a place for one** (`projectSaid`): a column, a row, a
  line of the assay. A grain's card leaves it out, as it does an unknown harness, and the reader's head
  has the folder instead. It is not a project: no count of them has it in.
- **How a project is known is the reader's to say**, on hover: said, a rule for a folder or an
  address, the repository, or a guess (`knownBy`, `lib/transcript.ts`). A guess is dotted under, which moves
  nothing: the head stands before siftd has said which it is. Everywhere else a guess reads as any other.
- **A tag that comes with the project says so** (`from siftd`), after the conversation's own. Taking
  it off takes it off this conversation, and its key says that.
- **A count is written one way**, grouped by thousands from the first of them: `grouped` in
  `parts.contract` (and `plural`, which uses it) in the view, `group` in `lib/format.ts` for a
  width the data module counts.
- **An unknown cost is `–`** in a column or a sum, and `unpriced` in a line of facts, where nothing
  names it; never a blank and never a nought.
- **Siftd's own tags are said in words** (`tagSaid`, `lib/filter.ts`), after the title in the quiet
  type: `searched siftd`. A person's tags keep their box. The tag and what a filter writes stay
  as they are.
- **A date has no year while it is the last of its name** (`shortWhen`, `lib/format.ts`): `29 Nov`
  is the last there was, `9 Nov 2025` one before it.
- **There is no "the offset".** A moment is read in the offset its zone had then, so what is passed
  about is the zone (`time.timeZone`), and `lib/zone.ts` is the one place that turns a moment into a
  day or an hour, or back. `time.utcOffset` is today's: with it every summer time was an hour off and
  `on:2026-07-20` kept 47 where 32 began that day. An hour a clock reads twice is one unit to a drag.
- **Return stands what is typed, not what is sifted.** The sift follows the draft 110 ms behind,
  so `commit` takes the tokens of `typed`, a source that answers at the letter. What is drafted
  and what stands are then the same tokens (`tokensOf`, `lib/filter.ts`): only the last, at
  `typing`, is treated as unfinished.
- **A meaning is asked for once.** A `~` draft does not search: every ask embeds the text and
  searches the vectors. Return commits it. Until then, and for a word of a letter or two, what it would
  hold is not known (`unasked`, `lib/corpus.ts`): its plate has no count, not a nought, and nothing set
  aside is offered for it.
- **A meaning's figure is not a distance.** siftd ranks by how near a passage is, less how like it is to
  those it ranked above, and answers that one figure (`max_score`); the column's tip says so. A folded
  swarm stands where the nearest of its sub-agents does, so its row has that one's figure, with a `◆`.
- **What a press takes the focus from must not move what is pressed.** The tag field closes a moment after it is left
  (`tagShuts`, `app.contract`): closed at once it drew the keys after it from under the pointer, and `ERASE` was not pressed.
- **Every control leaves the focus somewhere.** An action that removes the thing it was pressed
  on says where the focus goes next: into a `tray` and back to its `bay`, to a conversation's text
  when it opens and to the field when it closes.
- **The dots are decoration to a screen reader**: hidden, and out of the Tab order. The list,
  a `tray` and an open conversation are named regions, a `role=status` line says the row the
  arrows are on, and a turn is a heading.

### The list

- **Rows never move under a hand.** A newer corpus is taken at once only when the list is at its
  top, no row is selected or pointed at, the field is not being brushed and no conversation is
  open (`hand`, `app.contract`); otherwise the `hopper` says how many wait and a press takes them.
  In the field a body belongs to a conversation, not to a place in the corpus (`reseat`,
  `lib/field/sim.ts`): the news falls from the `hopper` and nothing else stirs.
- **The list never animates.** Rows and counts are redrawn in the frame the answer lands. Dots
  explain; they may trail, they may not block.
- **The list asks for its rows by number.** `sift` answers how many there are and a sequence
  number (`listSeq`); the view asks `listRows` for those round the scroll, a step (`ROW.step`)
  at a time, so a scroll is a commit a few times a screen and not every frame. About 40 rows are
  mounted. The selected row stays mounted wherever the list is scrolled, because it may hold the
  focus.
- **Exact's virtualized list is not used here.** It re-reads all 21,000 keys whenever anything
  one row reads changes (the pointer, the selection), and a pointer move cost more with it (17.0
  ms) than with 120 rows mounted (13.4); and it puts its own `listitem` round each row, so the
  row's `aria-level` is lost.
- **A row's height is counted, not measured.** `ROW` and `narrowRow` in `lib/table.ts` say how
  tall a row stands; `lib/list.ts` adds them up to place every row it does not mount. Change a
  row's padding, type or line height in `RowLine` and change it there, in the same commit. A
  narrow window's rows wrap, so theirs is close, not exact; the browser's own scroll anchoring
  takes up the difference.
- **A passage makes its row a line taller when it lands, and the row under the hand does not
  move.** What grew above the row pointed at, else the selected one, else the first in sight,
  goes up instead (`modules/web/list.js`). With no hand on the list and the list at its top, the
  first row stays and the ones below it move down.
- **A row's styles are literals, or turn on its level alone.** Exact writes a computed style
  inline on every row as it mounts, unless every computed row of that node turns on one value,
  which it lowers to a class per value. Removing a filter mounts every row near the screen at once: a
  colour that followed `selected` on eleven facts, and a title weight that followed the row,
  were about 1,500 inline properties and 14 ms when 120 rows were mounted. A conditional class
  (`class=(c ? A : B)`) is lowered to the same inline rows. A tone that follows the selection is
  set once, on the row's link, and its facts take it as `color="currentColor"`.
- **A scroll bar lies in the page's margin.** A browser may give it 15 px of the box it scrolls or
  none. So the list's box and the running rows' run to the window's edge, and what is in them is
  as wide as the window makes it (`pageW`, `listW`): the columns end on the pixel the count and
  the picture end on, whatever the bar takes. Do not pad such a box on its right, and do not
  reserve the bar's room (`scrollbar-gutter`): that takes 15 px where nothing scrolls too.
- **A row says that it is under the pointer, not its link** (`hot`), so its fold is the same colour.
- **The list's head lies in the box the rows scroll in** (`ListHead`, stuck to its top). Each name has the box its column has in `RowLine`, under the
  same condition on `room`: change one, change both (`tests/chrome.test.ts` compares them). Its
  height is `LIST_HEAD` and `listHead()`. With names over them the rows leave out the word
  `turns`; the assay's rows have no head and keep it.
- **Rows are dense among more than 12 kept**, taller among five to twelve, slabs among fewer
  (`level`, `lib/sift.ts`). At 12 or fewer a swarm opens by itself (`OPEN_BELOW`); a batch never
  does, since its rows say the same thing.

### The field

- **A nameplate is one line or two** (`plateLines`, `lib/sift.ts`): a name goes to the second at a
  separator before it is cut, and the `bay` under it starts `PLATE_LINE` lower. The stage is as tall
  either way.
- **`lib/table.ts` decides every length.** A padding changed in a contract and not there puts
  the dots beside their columns.
- **Dots are drawn only in the stage.** The list sits below it, so no dot crosses a row.
- **At rest the field draws nothing**: no draws and no frame callbacks. `tools/sample.mjs
  --canvas` checks it.
- **No timer may change the App's state just to end a flourish.** A state change in the middle
  of the dots' flight splits the field's step into stalls (and the journeys' `clock +N` jump
  past `MAX_DT` with it), so they land late. The strike's cooling is CSS alone for that reason,
  and news of what runs waits for the next poll while dots fly.
- **Squares are `fillRect`.** Never build one long path of closed subpaths (a batched `rect()`
  is lowered to them): Chrome's `closePath` is linear in the path's length, and 20,000 squares
  took 3 seconds. Circles cost seven times a square; the dots are the exception because they
  are few.
- **A canvas needs `width`, `height` and `min-height=0`.** `position="absolute" inset=0` alone
  leaves it 300 by 150, and without `min-height=0` Exact's `min-height: min-content` and a
  canvas's 2:1 ratio made the stage's 1440 by 720 instead of 238. A resize is a new generation:
  a cleared bitmap and a fresh context.
- **The hover card stays mounted, in its wrapper, and `fieldLens` answers at once.** A node
  mounted among the table's own children makes Exact's sibling `:has()` rules restyle the whole
  table (about 11 ms); an async card source made each pointer move two commits. The dot cursor
  is set on the pan's ground and the `bays`, never on the table: `cursor` is inherited, so
  changing it there restyled everything.
- **The loupe's card is counted, not measured.** `CARD` in `lib/field/card.ts` sets its padding,
  border, line heights and widths, and the view sets exactly those: the leader on the loupe's
  canvas aims at the corner that count gives. Change one, change both.
- **The loupe's column index is linear.** Removing a filter with the pointer at rest over the field asks
  the card of the new answer in the same commit that redraws the list, so `columnsOf`
  (`lib/field/lens.ts`) counts the columns with a stable counting sort, not a sort per column.
- **A record reaches `draw` as a positional array.** Pass numbers, strings and bools, or a
  sequence number that names what the data module holds.
- **The draw cannot reach the view and cannot play a sound.** What the view needs of the field
  (the card, the brush's span) comes from a source over the same module state
  (`lib/field/sources.ts`). Sounds are played from actions.
- **Resting dots are drawn `source-over`.** `lighter` burnt the peaks white in light mode;
  added light is kept for the heaviest few in dark mode. No stone carries a glint: the lit ore
  is the fill itself.
- **The clock is of what the standing filters keep**, from its first dot to its last, not of
  the window a filter asks for. The filter the hand is on does not move it; those written before it
  in the same draft do, as if they stood.

### What runs now

- **A state says what the log shows, never more.** Do not make `QUIET` say stuck.
- **The `lane`'s room changes with the list or not at all.** It has a line for each session it has
  when the list is drawn, three at most (two when narrow). One that starts later takes a blank
  line, or is counted in the head and shown by `N MORE`; one that leaves leaves its line blank.
  The sift answers how many lines there are (`laneLines`) under a number for that drawing of the
  list (`laneSeq`), so both land in one commit; the same sift asked again (a letter, the
  window's width, a poll under `is:live`) is the same drawing and settles nothing. A person's
  key settles it at once (`settleLane`), and while the list is out of sight it follows what
  runs. Do not derive the room from `running`: the list would move under a hand.
- **The board must not read the sift.** `sift` reads `lane.marks` for `is:live`, so a `lane`
  that took anything of `sieve` would be a resource that reads itself, which Exact refuses only
  when that filter stands. What needs both is `running`'s.
- **A poll that is told the same must draw nothing.** The board is asked every two seconds on
  every page (`lanePoll`; every 15 while the page is hidden, for the title's count,
  `laneGlance`; never once a server has said it does not read its logs). `lib/live.ts` then
  answers the same object, and Exact commits nothing. So an answer holds no clock: the server
  counts whole minutes.
- **A running row's project, model, turns, tokens and cost stand in the list's columns**, under the
  same room (`LaneRow`, `live.contract`), because the names over the list are read as theirs. Change
  a width in `RowLine` and change it there; `tests/live.test.ts` holds the two together.
- **`RESUME` is not offered while a session is on the board**, waiting or not: a log does not
  say that its process has ended, and two on one session would write over each other.
- **What the archive does not hold cannot be saved.** `EXPORT .MD` stands only for a
  conversation the list has (`openHeld`).

### A conversation

- **Only an error is a failure** (`isFailure`, `lib/transcript.ts`): what siftd counts in
  `error_count`, so the layer key, the `core`'s notch, the X-Ray and the field's notch are one count.
  A call nothing has come back from is not one. It is `RUNNING` in the last turn of a session
  whose turn is not over, and `NO ANSWER` anywhere else (`openWord`, `reader.contract`).
- **The turn you are at is the one on the screen**, and the `core`'s line, the X-Ray's
  cursor, `j`, `k`, `REF` and the address go by it. No frame of a scroll pays for that. The page
  module hears a scroll end, waits 120 ms (a wheel ends one a notch), and again while turns are being laid, asks the browser which turn
  is at the reading line, and says it only when it is another (`look`, `modules/web/index.js`);
  then the turn and the address change in one commit. Asked at every `scrollend`, through an
  action, it cost 20 ms a notch in a conversation of 257 turns.
- **A jump and that rule do not argue.** A turn gone to stands 18 px under the top and the
  reading line 66 px under it, so no turn is lower than 50 px, or `k` to a short one would
  land on the one after it. Where the text ends a turn can stand no higher than it does: in
  sight, it is still the one. While the module holds a match, or the address's turn, in its place
  as the text is set, a scroll is its own and says nothing. A turn not yet fetched, or with too
  little laid under it, is gone to again when there is more (`xrayPending`).
- **A turn has one number.** It is siftd's own, which begins at 0: in the column of turns, the X-Ray, the
  files and the sidetracks, in the address (`t=`), in what `REF` copies, and in what `siftd show`, an
  export and the API say. Somebody who reads "turn 10" here and tells an agent so is understood.
- **`t=` is where a conversation is opened, not where it is.** Until you go anywhere it stands
  there (`byAddress`), laid round that turn and at none of the matches; what an action writes after
  that (`turnSet`) is what counts, and the address follows it, by `replace`, in the entry the
  conversation has. No `t` is written while it stands where the sift opened it, or at a running
  one's foot. An action that sets `turnSet` first keeps what `byAddress` had laid (`leavePlace`).
- **An action reads the state it began with.** Writes land when it ends, so `leavePlace` and what
  follows it both see `byAddress`, and the last write of a name is the one that stays.
- **A key that goes past what is laid says where to, and the page module goes** (`goal`, `goTo`):
  `End` to the last turn's last line, `Home` to the first word, `FAILED` to the first failed call from
  the turn you are at on (else the first of all), and not at all when one is on the screen. It is held there
  while the text is set, as a match is. A key pressed in a box that scrolls by itself (a call's
  output, the side list) is that box's.
- **What passes is one list, `show`**: layers, families of tool, and single folded lines, each by
  the key of its first thing (`t3-5`: turn 3, the fifth thing in it). So `WORDS ONLY` shuts them
  all, and a line opened does not follow you to the next conversation (`isLine`, `app.contract`).
  A thing's key counts every call before it (`Item.at`, `lib/transcript.ts`), because a turn comes
  first with a run of calls as one block and again, once something in it is open, with each apart:
  a key that changed between the two would open another line and lose the focus.
- **A match is a place on the page.** siftd finds words in a prompt as the log has it; one in
  nothing but a harness's tag is on no page and is dropped (`inSight`, `lib/transcript.ts`).
- **A folded turn has its place.** The turns nobody said anything in at the start (`quietIn`,
  `lib/transcript.ts`) are one line, and an empty box for each (`turn-0`, `turn-1`) stands in it: the
  App and the page module ask where a turn is by that name. To go to one by `k`, by `j`, by the
  column or by its address opens the line, and it stays open, so going on moves nothing.
- **`reader-flow`'s first line is as far down as `reader-scroll`'s padding.** `paper` reads from it
  whether the text was scrolled (12 px, 10 when narrow): change the padding, the scroll margin and that
  figure together.
- **A paste is taken out before the harness's tags are read** (`askedIn`), so a tag inside what was
  pasted is not taken for the harness's own, and a wrapper's name is on no page and is no match.
- **Nobody's words but the person's stand as theirs.** A teammate's message (under who sent it), a
  skill's text with the words it was called with (a model's: the `skill.invoke` before it is), Codex's `AGENTS.md` and its
  context, and `[Request interrupted by user]` are the harness's (`spokenIn`, `lib/opening.ts`), as
  they are to the titles (`src/siftd/index/_rules.py`).
- **Every turn is there**, also one nobody typed: it says `HARNESS`, a line of what was written
  there, and `NO REPLY` when nothing answered. Leaving it out made the numbers skip.
- **A conversation's link is a visit, a step is not.** A link pressed in the reader or its side
  list stands the conversation over the one it was opened from (`visit`, `app.contract`), so Back
  goes there; the arrows and the step keys put another in its place. Exact gives Back and Forward
  to the root's `navigate` as an address, the way it gives a press, so the two cannot be told
  apart: an address already in the stack is gone back to, and under one sift no conversation may be in
  it twice (`onto`). With two of one, Back is an address that changes nothing, which Exact refuses, and
  the key is dead.
- **A change of the sift is a visit too** (`setStack`), of the same page under another `m`. Every link
  is under the sift that stands, so an address under another can only be Back or Forward over such a
  step (`resift`). Whatever stands in for what is open (a face for a face, the pan for all) does so among
  the visits since the last such step (`over`), or it would take the step with it.
- **Come back to, a conversation stands as it was left**: the turns laid, the turn, the match, the
  open call, what passed (`Place`), and what was at the top of its room and of its `papers`' box,
  to the pixel. What had not been chosen stays so: one left at the turn its address names comes back
  under the same address. After a reload the page has no places, and `t` puts it at its turn.
  The page module puts that back and holds it while the text above is set (`data-place`), before
  any match.
- **A way to an agent is what the log ties, never a guess.** The server says it (`agents_started`,
  `src/siftd/index/lineage.py`): the id the harness gave back, else a task that one call gave and
  one agent has. Claude Code's early logs and Codex's present ones say neither, and a `workflow`
  call sends many: no key.
- **A table in a reply is a table.** Exact's Markdown reads one and draws its source, so
  `partsOf` (`lib/prose.ts`) cuts a reply at its tables by Exact's own rule, and the reader lays
  each as rows and cells (`Tabled`). It may be wider than the words' measure; wider than the slab,
  it scrolls sideways in its own box and the page does not, and a match in it is brought into that
  box. What Contract has no word for (rules that meet, cells that stand level, a row copied as one
  line with tabs) is four lines of CSS in the page module. Prompts are not cut: a table in one
  still shows its source.
- **The `core` opens painted.** Every bed's solid and flat bands are the stops of at most
  four gradients on one element (`coreArt`, `lib/transcript.ts`), and its beds are laid when a
  pointer first comes to it. Each Exact button brings its button machinery (inline custom
  properties, `:has()` rules): sixty of them made opening a conversation a third dearer, and
  even sixty bare boxes cost the opening frame 5 ms. So a long run of small things to press is
  views with `press`, not buttons, and is laid when it is first pointed at.
- **One moving box among many siblings restyles them all.** Exact's sibling `:has()` rules
  re-run on every sibling when one's inline style changes, so the `core`'s pyrite line lives in a
  box apart from its beds.
- **A transform must not reach past the content's foot.** A translated box gives `main` room to
  scroll, and a `scrollIntoView` (`j`, `k`) then scrolls the bar and the ribbon away. The `core`'s
  line is framed above the `core` and moved down into it.

### The X-Ray

`tests/xray-log.test.ts`, `xray-papers.test.ts` and `xray-view.test.ts` hold these.

- **Every name on the log is a measurement.** What was not measured draws nothing and is `–`,
  never nought: a turn only the harness answered (`<synthetic>`), a context under 1,000 tokens,
  an unpriced turn. `SWARM 6` counts agents sent: those linked to the turn, else its spawn calls
  (`task.spawn`, Codex's `spawn_agent`, Antigravity's `invoke_subagent`), never a poll or a
  message.
- **The `paper` pressed is the one in sight.** The three stand in one box that scrolls, so a key
  opens its `paper` and goes to it, and goes to one that is open but out of sight; only one in sight
  is put away (`paper`, `reader.contract`). `FILES` has what was changed before what was only read.
- **The `SWARM` `paper`'s head sums the agents alone**, without the session that sent them, and counts
  those with no price. Its rows are laid sixty at a time as they are scrolled to: a swarm of 230
  opened at once is 5,000 nodes more. Its drawing counts every group sent: where they left close
  together their combs are spread and lead back to their turns (`combOf`, `lib/lineage.ts`).
- **The axis is turns, not time**, so a night away is drawn as a break: where the next turn
  began 45 minutes or more after the last ended (`AWAY_MS`), with a name, `AWAY 3H`, that `[`
  and `]` step to. Time at work is the union of the turns' spans, so turns that overlap count
  once.
- **The log stands in the rail's place, at the rail's width**, so the `core` and the slab do not
  move. A scrub is one action, one commit and no fetch: the transcript is laid as a window round
  the turn.
- **A `paper` never moves the transcript.** Opened from deep in a conversation it is a sheet over
  it, at most 60% of its room (75% in a narrow window), so putting it away leaves you at your turn.
- **In a narrow window a `paper` is over the conversation it was opened in, and no other**
  (`papersOf`, `app.contract`): it would hide the agent pressed in it. It is kept there out of
  sight, so Back finds it as it was. What it draws goes by its width: no drawn turns, and under 520 px no
  file's strip and no agent's turns.
- **The readout never leaves the log's box**, and the cursor never strikes a name.

### The atlas

`tests/atlas-sheet.test.ts` holds these, and `tests/atlas-pin.test.ts` pins the names that
print, their boxes and the figures at every view it lists.

- **The ground does not move**, but under the dial. Conversations added since the map are set down
  among their nearest neighbours by the server; no old one moves. A filter of the atlas carries its
  map's name, and on another map keeps nothing.
- **A setting of the dial is an atlas of its own, with other positions and nothing else** (`atlasAt`,
  `lib/atlas/data.ts`): it has its own number (`seq`), so the relief, the names and the areas are made
  for it as for any map, and what goes by who is on the map (`index`) is not made again. The wire has a
  few stops; between two, everything is on the way from the one to the other, by the logarithm of the
  pull. The page names the stops at once and asks for where they put everything (`?dial=1`, about as
  much again as the atlas) when a pointer or the focus first comes to the dial.
  That answer is a whole map: where another was drawn since the page asked, it takes the old one's place.
- **The map is asked for again once a later list is shown** (`atlasNews`, `renewAtlas`). siftd draws it in its own time,
  after it has answered whoever said a project, so asking at once would bring the old one: that the index is another is
  what says that the map may be. The one on show stays until another comes, and the same changes nothing.
- **While the dial turns the sheet has the dots alone** (`turning`): the ground and the names are a
  setting's, and take 100 to 200 ms to make at 20,000, so they come once it rests.
- **An area goes by the map it was drawn on.** Its filter names the setting, keeps the same
  conversations wherever the dial is turned, and is drawn at that setting alone. A place is the same one
  at all of them.
- **A sift never moves a name.** Names are placed on the map, the window's size and the zoom
  step alone. Under a narrow sift a name whose clearing would hide a kept dot is not printed at
  that view; it steps down and never moves.
- **A name never covers a dot it does not say it covers.** It takes open ground first, 6 px
  clear of every dot (`NAME_CLEAR`), within 48 px of its place's contour, its leader 64 px at
  most. The largest places left stand on a **clearing**, which hides at most 160 dots
  (`CLEARING_HIDES`); a dot under one is not drawn at all, and the legend counts them.
- **A name is whole or not printed.** It wraps once at most, and never breaks at a hyphen of its
  own.
- **Rank sets the size, truth sets the face.** The five largest places are large; a stamp is
  used only when the name begins with the project most of it is in.
- **Each place is anchored at its own peak**, not at the densest ground near it, which may be
  another's.
- **The relief is one scale at every zoom**: levels double, and count dots per map cell.
  While the hand moves the last cut is drawn; it is cut again 180 ms after the hand rests.
- **What is not kept is matte, with no lab's hue**, by Day as by Night, or the kept are lost among
  them. For the same reason no contour is drawn in `ink`: the ground lies under the kept.
- **The ground runs on under a name.** A contour is faded there, not cut (`UNDER_NAME`,
  `lib/atlas/draw.ts`), as far as leaves the name at Lc 60 over it.
- **The days keep no filter of their own.** The span on the strip is the `on:` of whole days in the draft,
  else the last one that stands; what moves it writes that token and nothing else (`daysToken`). The strip
  runs over all the archive in view, whatever is filtered, so that nothing slides under the hand; its bars
  count what the filters other than the span keep.
- **What moves is drawn apart.** While a span is in the hand or `PLAY` runs, `atlasDays` has the span's dots,
  sixty times a second and with no commit, and the sheet lies still under it with every dot held (`moves`).
  The figures, the places and the box follow about three times a second, since a sift costs some 45 ms at
  20,000. At rest the sheet has the dots itself and `atlasDays` is empty. While a span that stands is moved it
  is out of the sift (`tlift`, `sifts` in `app.contract`), and it goes back as one step that Back undoes.
- **The margin says what the page does not.** How many are kept is in the bar and what filters
  stand is in the ribbon, so the title block has neither: it has what the kept cost, their labs
  (which sum to the bar's count), and how many of them are not on the map and why. A place is
  given by what was said, so a conversation of tool calls alone, or of a harness's own note, has
  none, and no rebuild gives it one; siftd's `conversations_empty` counts those.

### The assay

- **A plate draws nothing when nothing it shows changed.** A pointer move changes a plate's
  arguments on every event; `unchanged` (`lib/plates/index.ts`) keeps a signature of what each
  plate last drew and leaves the bitmap as it is. Put anything a plate's picture depends on into
  its signature.
- **At rest a figure's label is whole or absent**; only a morph fades one.

### Writing contracts

- **A build's exit code is the check, not a grep for "error".** Exact's `lower-attr-value`
  failures print without that word (a `calc()` in a gradient stop is one) and leave the old
  build in place.
- **A source answers exactly its declared shape.** An extra field fails the resource: build each
  record field by field, and change `shapes.contract` in the same commit (`bun exact.mjs
  contract types app.contract -o app.contract.d.ts` regenerates the types, which are not in
  git).
- **The data module reads no clock.** Exact refuses it there; the launch time arrives as an
  argument (`with time.epochAtZero`), and a draw's only time is `frame.time`.
- **A second top-level route is a tab**, and the router will not replace one tab's root with
  another's. So every face of the page is a child of `home`.
- **A component is inlined at every use.** A key with travel costs about 16 KB of `app.js` a use
  (about 1 KB gzipped), a transition gated on reduced motion about 13 KB. So `PanHead` (the
  stage's, with the keys that arrange) and `PanTally` (the tally and the faces alone) are two
  components, and the assay's hour, weekday and week keys neither travel nor ease.
- **So is a `fn`.** A count grouped by hand, two branches and three `floor`s, is 29 KB of
  `app.js` (gzipped) over the hundred places that say one; `formatNumber(n, "decimal")` is not.
- **A pointer handler on a key costs at the press.** It forces style reads at pointerup, 3 to 16
  ms on removing a filter. The keys that start a heavy redraw (remove, reverse, the `hopper`, the atlas's
  zoom) are `KeyHeavy`, which shrinks under `:active` and has no handler.
- **A token inside a gradient is named, not `var()`'d** (`ink.soft`, not `var(--ink.soft)`). The
  build folds a literal's `var()`; in a computed string it stays, the browser refuses it, and
  the background is `none`.
- **A box that scrolls across says what it does down.** `overflow-x="auto"` alone makes the other
  way `auto` too, and one pixel of a child is then a scroll bar wherever bars take room.
- **A computed `clip-path` is refused** unless it is `path()`, `url()` or `none`. The `core`'s
  wash was cut to its bed by an `inset()` and washed every bed instead, so it is a window placed
  by `top` and `height`.
- **A refused style is said only in the runtime's journal** (`invalid <row> value …; unset`),
  and the build passes. The field's probe reads the journal (`probed.refused`, `refusedStyles`
  in `lib/field/sources.ts`) and journeys expect it empty. A computed length that can go
  negative while its data loads (`crop - 7`) is one: hold it at zero.
- **`::placeholder` takes a colour only**, and on `sunk` it is `ink.soft`.

## Identity: concrete and the bath

Day is poured concrete under one sun, upper left: what stands above the floor casts a hard
shadow down-right as long as it is high, and ink is Prussian slate, never black. Night is the
same print in its cyanotype bath: chalk line on Prussian blue, nothing casts, and only what is
kept glows (pyrite). Geometry never changes between the two; only the material does.

### What Kyle has settled

Kyle said these from the running app. They come before any rule of taste in this file, and a
change that touches one is theirs to make.

- They love the identity, the motion, `PLATE` and the sound. There is one identity: a choice of
  three (`Stark`, `Instrument`, `Folio`) was proposed and not built, and is a question for them.
- The pan's first floor was "busy and hard on the eyes". So the panel joints are a small cross
  at every fifth intersection, the tie holes are at about a tenth of the ink, and nothing is
  drawn behind the head's text.
- The first stamps, at 8 px, were "tiny as hell". So the stamp face is Departure Mono at 11 px,
  its own bitmap size.
- On the assay the way back "drops down a level". So the page's faces are latched keys in the
  bar, in the same place on every route.
- "No difference between 'strata' and the things you click." So whatever is pressed is a boxed
  key, and a caption is never boxed and never in the keys' stamp.
- Night is approved as it stands, with moss as seafoam, by name. On `PLATE` the stones are
  luminous, translucent discs.
- The stage's height and how its `bays` give way are approved, and so is a clean `+N` on the assay
  strip: it is not pressable, its hidden text names what it stands for, and `by:` or `via:`
  typed reaches them.
- The assay's prose was locked, and is open again since December 22, 2026: its words change with
  the rest, to the list they approved that day ("Words").
- Of the atlas: "I love the atlas concept, even if it seems slightly sparse at the moment."

### Colour

The tokens are in `app.tamber`. A canvas and the page module cannot name one, so they are copied
in `lib/field/palette.ts`, `lib/plates/palette.ts` and `modules/web/index.js`, and tests hold
the copies equal. `tests/identity.test.ts` proves the pairs with APCA 0.0.98G-4g and the ores
apart in OKLab.

| Token | Day | Night | For |
|---|---|---|---|
| `page` / `raised` / `sunk` | `#e3e5df` / `#f2f3ee` / `#d8dbd3` | `#0b1421` / `#121f31` / `#070e18` | the floor, a slab, a recess |
| `ink` / `ink.soft` / `ink.mute` | `#131f2e` / `#3d4b5c` / `#566270` | `#eaf0f6` / `#becde1` / `#a8bbd3` | text: body, secondary, quiet (all >= Lc 60) |
| `ink.faint` | `#8b949e` | `#415978` | hairlines and marks, never text |
| `line` / `line.soft` | `#bdc3ba` / `#cdd2ca` | `#213552` / `#17273e` | rules |
| `line.strong` | `#131f2e` | `#406291` | structural borders: a slab's edge, a key's |
| `kept` / `kept.ink` / `kept.wash` | `#ad7408` / `#7d5402` / `#e8dfc5` | `#f4be42` / `#f4be42` / `#2a2715` | pyrite, for what the sift kept and what waits for you (below): fills and large numerals / small text / the selected row |
| `moss` | `#4a6718` | `#9edcae` | the one living accent: text and hairlines, never a data fill |
| `shadow` | `#131f2e` | `#040810` | the one cast colour (a slab's and a key's offsets are `slab.*` and `key.edge`, equal to it by Day) |
| `key.on` / `key.on.ink` | `#131f2e` / `#e3e5df` | `#406291` / `#eaf0f6` | a latched key: ink and page by Day; the structural blue and chalk by Night, so a latch never outshines the pyrite (no canvas draws it, so it has no mirror) |
| `key.edge` | `#131f2e` | `#243b5c` | a key's 2 px offset: the sun's shadow by Day, a solid deep cobalt edge by Night |
| `slab.fill` / `slab.edge` | `#131f2e` ×2 | `#0b1421` / `#406291` | a lifted slab's 4 px offset (`Slab`, the pyrite-edged loupe's too): solid shadow by Day; by Night the displaced slab's 1 px outline in blueprint line with the bath inside |
| `ore.clay` / `ore.jade` / `ore.lapis` / `ore.slate` | `#bc533b` / `#1d716b` / `#2658a8` / `#6f7e8d` | `#e6836b` / `#54c6bd` / `#61a2ea` / `#77889b` | a lab, everywhere; never chrome |

**Pyrite is what the sift kept, and what waits for you**: the count in the bar, the pan's edge, the
filter being written, the row or dot you are on, a word that was found, `YOUR TURN`, and on the
assay the one figure that sums the kept. A caption is ink, money is ink, so are a needle and a
hover, and a key that is on or open is `key.on`. Hue is the lab, everywhere: a legend's sample that
is no lab's is in ink. Moss is what is alive.

Small text in pyrite is `kept.ink`; `kept` is for fills, borders and numerals of 18 px and more.
On a P3 canvas Night's ores and pyrite are pushed past sRGB at their own lightness and hue
(`p3Pushed`). Jade and slate are close for a person with deuteranopia, so a lab's colour is
never alone: a mark or a name stands beside it.

- **The mass is quiet, its peaks are not** (`QUIET`, `lib/field/palette.ts`). A body keeps a share of
  its ore, laid over the floor as one opaque colour: 0.62 by Day and 0.46 by Night for the pan's
  horizon (which keeps its ramp) and for its dots. All of the ore is in the line (the crest, 1.5
  px by Day, the contact between two labs, the 1 px rim of a dot) and in the 60 to 120 costliest,
  the same count in every arrangement (`dearOf`, `lib/field/draw.ts`), and only those glow by
  Night. Nothing is quiet where nothing need stand out: 60 kept or fewer, `PLATE`, which stands the
  cost itself up, and the narrow strip's 2 px dots. Less ore, and a dot reads as a hollow one and
  two labs as one; `tests/identity.test.ts` holds the four bodies apart.
- **What is held back is quieter still, and flat.** A `bay`'s band has no tone ramp: by Day 0.30 of
  its ore; by Night the unexposed paper of the print (`PAPER`, chalk at 0.16 over the bath, the
  same for every lab). Its crest, its contacts and the rim of its dots are 1 px in the ore, no
  light added (`lib/field/strata.ts`).
- **Two shadow densities, by what casts.** What lies on the floor (a dot, a fin, and the wall
  seen through a fin's openings) casts `shadow` at 0.30 (`CAST_ALPHA`); what stands in the
  chrome (a key, a slab) casts it solid.
- **Nothing in the chrome wears a lab's ore**, and a failure is never red: it is a notch, a
  hatch, or a word.

### Type

There are four roles, one class each in `parts.contract`, so a face changes in one line;
`lib/type.ts` gives the canvases the same stacks.

| Role | Face | Contract | Canvas |
|---|---|---|---|
| UI and prose | Schibsted Grotesk 400, 400 italic, 500, 600, 700 | the root's face (no class) | `sans()` |
| Telemetry | Martian Mono 400, 500, 600 | `Fact` (11.5 px), `Meta` (10 px, names as written) | `mono()` |
| Stamps | Departure Mono 400 | `Stamp`, `Tag`, `Key` (11 px on a 12 px line, untracked) | `stampText()` |
| Display | Syne 700 | `Display` | `display()` |

- A stamp is 11 px (22 for a rare large one, never between: the face is a bitmap drawn for 11
  px, a capital 8 px tall in a 7 px cell), untracked (the face keeps 2 px between letters), on a
  12 px line, capitals and ASCII only. `STAMP_PX` and `STAMP_TRACK` in `lib/type.ts` are the
  canvases' and the counts'; `tests/identity.test.ts` holds the classes to them. A `·` between
  stamped words is `Fact`'s: split the text, as `PlateHead` does; "and" is `+`.
- A stamp is sharp only where its text starts on a whole pixel: first in its box, or after
  things of whole-pixel width (a key, a mark, a stamp, a fixed box; the loupe's `·` is a 6 px
  box for this). After proportional or Martian Mono text it starts on a fraction and the browser
  draws it soft (a tag after a title, `held` after a count). Contract cannot round a box's own
  width (`calc-size()` is refused), so a run of Martian Mono before a stamp sits in a box of
  whole pixels (`monoW` in `parts.contract`, `monoBox` in the Reader and the assay: 0.65 em a
  letter, rounded up), or the stamp goes first. A place given in percent can be rounded:
  `left=round(nearest, calc(…), 1px)` is taken (the narrow `core`'s depth stamps). The canvases
  round their stamps' origins (`stampText`, the reading's tag).
- The data module cannot measure text, so `lib/type.ts` carries each face's advances
  (`tests/identity.test.ts` reads them back from the font files). What counts on a class's size
  or tracking: `READ_CHAR` and `READ_TRACK` (a `bay`'s readout), `LABEL_CHAR` (the columns' names,
  `Meta`), `STRIP` (the share strip: names in Schibsted at 12 px, counts in Martian Mono at 11),
  `CARD` (the loupe's card, `Meta` and `Fact`; its eyebrow `STAMP_PX + 2`), `captionW` (the
  arcs' counts) and `READING` (the crosshair's tag, `STAMP_PX + 5`). Change a size and change
  its constant.
- Exact's markdown sets inline `code` in `ui-monospace, monospace` itself, so code in the
  Reader's prose is the system's mono, not Martian Mono.
- The cuts: from google/fonts (`ofl/syne`, `ofl/schibstedgrotesk`, `ofl/martianmono`, November
  2026) and Departure Mono 1.500's release (github.com/rektdeckard/departure-mono; its OTF's
  outlines converted to TrueType, exactly, since every point is a whole design pixel), instanced
  to static weights with fontTools (Martian Mono at width 87.5, where every dense row's figures
  still fit their columns at 12 px; 100 overflows them), subset to Latin with the punctuation,
  currency, arrows, mathematical, box-drawing and geometric blocks a face has, keeping `kern
  liga calt ccmp locl mark mkmk case tnum pnum lnum onum zero frac numr dnom sups subs sinf
  ordn`. Martian Mono's cuts have five glyphs drawn for siftd on its advance, the symbols the
  app writes that no face had: `◆ ▾ ▴ ▸ ⑂`. Syne has no tilde of its own (its `asciitilde` is a
  raised period), so the cut of `Syne-Bold.ttf` leaves U+007E out and the display stack's
  Schibsted Grotesk draws it (commit `4e8f4c2e`).

### Slabs and keys

What stands 4 px above the floor (the loupe's card, a `tray`, the help card) takes `class=Slab`,
the pyrite-edged loupe too, one declaration that never branches on the scheme:

```contract
style Slab
  box-shadow="4px 4px 0 -1px var(--slab.fill), 4px 4px 0 0 var(--slab.edge)"
```

A copy of the slab 4 px down-right in the edge, and over it a copy 1 px smaller in the fill. By
Day both are `shadow`, so it is the sun's solid offset; by Night nothing casts, so it is the
displaced slab drawn as a wireframe: its outline, 1 px of blueprint line, with the bath inside
it. The slab's border, radius and ground stay its own. Write no `4px 4px 0` by hand
(`tests/identity.test.ts`). There are two offset recipes and only two, the slab's and the key's
(below): a pyrite rim never gets a pyrite offset behind it.

A control in a box is the `Key` style: a 1.5 px `line.strong` border, radius 2, the sun's `2px
2px 0` offset in `key.edge` (solid deep cobalt by Night: a 1 px wireframe at 2 px doubles every
key's edge at 1x), a stamp for its label. Exact's `:active` takes paint only (no translate, no
shadow), so the travel down the shadow is each key's own pointer state (about 4 ms an edge at
20,000, measured; the action is the button's `press` and never waits on it). Focus is Exact's
own ring, a solid 2 px line in AccentColor (`kept.ink`) 2 px out. `:checked` (from
`aria-pressed`) inverts a latched key. `aria-pressed` and `aria-expanded` cannot be left out
conditionally, so there is one key a semantics:

| Part | Is | Used for |
|---|---|---|
| `KeyButton(label, said, tip, tid, still, press)` | a key that presses | keep these instead, esc, try again |
| `KeySwitch(label, said, tip, tid, on, still, press)` | a switch, latched down and inverted while on | sound, the keys that arrange |
| `KeyPick(name, said, tid, on, still, press)` + face | one of a bank, latched down in pyrite while picked (`name` is its id) | the suggestions: Tab moves the latch, Return takes it |
| `KeyOpen(name, said, tip, tid, open, still, press)` + face | opens something; latched as `KeySwitch` is while open; `name` is its id, so the focus can come back | the help, a ribbon or strip chip's `tray`, the `papers`' keys, `BY KIND` and `MORE`, `+ TAG` |
| `KeyLink(label, href, tid, current, still)` | a link in a box, latched while it is the page you are on | `PAN`, `ASSAY` and `ATLAS` in the bar, a running conversation's agents, back to the pan |
| `KeyGlyph(glyph, …)`, `KeyGlyphSwitch(glyph, …, on, …)`, `KeyAim(glyph, …, aim, unaim)` | 24 square, a pixel glyph for a face; the switch latches; `KeyAim` says when it has the focus | remove, shut; keep what it holds back (latched while it does); a `bay`'s remove, whose focus shows its arcs |
| `Glyph(name)` | `turn` (two opposed arrows), `lift`/`shut` (an X): whole-pixel rects in an 8 by 8 box (a capital's height), the stamp face's own grid | inside a glyph key |
| `KeyName(name)` | a key drawn, never pressed: a stamp in a 1 px box with a 2 px skirt, no shadow | the bar's hint, the help's keys, `tab` on a suggestion |
| `Rivets(tone)` | four 2 px squares 2 px in from a plate's corners | a `bay`'s nameplate |
| `LayerKey`, `StepKey`, `LineKey` (`reader.contract`) | the same box, travel and latch: a switch with a face and an id; a glyph key that sits flush when there is nowhere to step; a key whose tip is the line it stands for | the Reader's layer keys; before and after; `RESUME`, `REF`, `EXPORT .MD` |

A pressed key darkens its face and keeps its words. One that is latched or leads has a dark face
already, and one that waits for you a gold one: where its face carries its own ink it says its pressed
face itself (`:active`), and it is marked `data-lit` (or `aria-pressed`), so that the pointer moves its
face away from its ink (`OVER`, `modules/web/index.js`) and not toward it, as Exact's own hover does. A
boxed button that says no `:active` fades to 0.65, words and all (`tests/chrome.test.ts`).

The keys that start a heavy redraw are `KeyHeavy` and do not travel: they shrink under the
pointer ("Writing contracts", above). Used like this:

```contract
// A plain key that travels.
KeyButton(label="esc", said="Close", tip="", tid="legend-shut", still=still, press=shut)
// A latched switch.
KeySwitch(label="sound", said="Sound", tip="", tid="sound", on=soundOn, still=still, press=toggleSound)
// A segmented row: one switch a choice, latched while it is the one.
row gap=6 role="group" aria-label="Arrange the conversations"
  KeySwitch(label="when", said="Arrange by start time", tip="The picture by start time, from left to right", tid="arrange-when", on=(arrange == "when"), still=still, press=byWhen)
  KeySwitch(label="plate", said="Arrange by start time across and cost up", tip="The picture by start time across and by cost up: the higher, the costlier", tid="arrange-plate", on=(arrange == "plate"), still=still, press=byPlate)
```

### The bar and the stage

- `PAN`, `ASSAY` and (on a wide window) `ATLAS` stand right of the wordmark on every route. In a
  conversation the one it was opened from is latched, and is Escape's way back.
- Below 900 px the bar is two rows (`BAR_NARROW`): the mark and wordmark, the faces, help and
  the count (and the sound key from 440 px, since a phone plays nothing), then the well at full
  width, so the query keeps its room.
- The **well** is where you write, one component (`Well`) in either place. It is sunk into the
  bar, its rim pyrite while it has the focus; at its head is the `SIFT` die, on a latched key's
  ground at rest (`key.on`) and pyrite while a draft is live.
- The count is the bar's one loud number, in Syne's tabular figures, its room kept for the most
  it can be.
- `1 YOUR TURN` has a room that is always kept (`waitRoom`), so nothing in the bar moves when it
  comes or goes; where there is little room it shows the count alone.
- A `bay`'s nameplate is a riveted plate; a draft's is a dashed outline, not bolted yet; while its
  `tray` is out it is latched like any key, and the `tray` is one lifted slab. The `hopper`'s key sits flush until there is a filter to remove.
- A filter added or reversed is **struck**: the die is driven 1 px into the plate and the
  nameplate comes off it hot and cools (`MOTION.md`, "The strike").
- A note that a filter is odd or failed is italic `ink.soft`. Words beside keys (`via`, `by`,
  `or`, the bar's hint, a `tray`'s `held back by`) are telemetry (`Meta`).
- Nothing a person reads to act sits on a fixed stamp line: keys are 24 high with the stamp
  inside, tags and plates are sized by their padding, so the stamp face can grow.

### A conversation

It is laid as a geologist lays a core: one lifted slab on the floor, the Reader's only offset, and nothing
inside it is a card.

- **The head is three lines, so what was said begins near the top**: by 300 px in a window 1440 by
  900, by 340 at 700 wide, two lines of title or not. The title in Syne (19 px past one line's
  length, 25 under it), with `242 OF 600` beside the keys that step through the kept; one quiet
  line of facts in Martian Mono, no stamp in it; one row of keys. The head does not say what the
  column of turns says. Tags, or a match in a narrow window, may take a row more.
- **One key leads.** `RESUME` is on the ink (`key.on`) with a pixel arrow, and raised, where a latched
  key is flush. A sub-agent has the way to its sender in that place.
- **The second row of keys** (`BY KIND`, `MORE` when narrow) opens by its key, and by itself with the
  X-Ray on or while something in it is on, so nothing that is on is out of sight; its key is gone
  then. `REF`'s and the others' answer stands under the keys, in a field that can be selected.
- The layer keys are latched down while their layer passes. They are also the `core`'s legend,
  each carrying the hatch it lights. `WORDS ONLY` is there once something passes, to shut it all.
- A turn's heading is a section line: a plug cut from its own bed, `TURN 07` (ink for the
  turn you are on), its time, then its calls and failures.
- What was asked is Schibsted 500 under a 3 px ink rule; what was said is plain 16 px prose,
  about 72 characters a line; thought is true italic under a moss rule; a call is a line of
  telemetry on `sunk`, and opened it is the log's selected row (`kept.wash`, a 3 px pyrite
  rule).
- The **turns** (`core`) stand in a recess sunk into the floor beside the slab (across the top on a
  narrow window): a bed a turn from the top down, as thick as the root of what it holds and
  never thinner than 0.4 of the average bed, the depth stamped every ten turns. Past 60 turns
  neighbours share a bed. A pyrite line stands at the turn you are on.
- Inside a bed its kinds lie in the order a turn runs, told apart by ink and hatch: asked is
  solid ink, said is ruled like lines of prose, thought leans in moss hairlines, tools stand
  upright, a failure is a cross-hatched notch in the `core`'s edge. A kind the layers hold back is
  a flat matte band.

### The assay

It is a drafting table: a ground of tie holes every 14 px with a small cross at every fifth
crossing, and on it five flat slabs, one a question, so nothing of the ground lies behind text.

- Every section's heading is `Display` at 22 px. The first section is the page's one lifted slab
  (`Struck`), in a 2 px ink border, and its figure is the page's one pyrite: what the kept come to. It stands 6 px
  short of the table's edge, where the scroll would clip its offset.
- A section says its answer before how to read the picture that shows it. How many are
  kept is in the bar and how many are set aside is in the ribbon, so neither is said again; the
  card, which stands alone, says the first.
- An unknown cost has an unknown part of the whole: both are `–`.
- The bars of failures share one scale. A rate past its end is drawn broken near the end, and the
  sentence over the bars says what that means: a scale that held `100%` would leave the rest stubs.
- A figure stands `CROP` (14 px) inside its canvas, and the margin carries corner brackets; the
  token bars have a drafted scale too.
- The kinds of token are an architect's section: poché (uncached), a grey poché (output),
  45-degree hatching (cache reads), courses and cross-hatching (the writes), stipple
  (reasoning), each bar in a cut line; ink by Day, chalk on the bath by Night. What caching saved
  is hollow in a dashed line, since it was never charged.
- The calendar runs from the first month that has something to the last, in as many rows as give
  the largest dots (`bandsOf` in `lib/days.ts`). The dial is a surveyor's, with one ink needle
  on the busiest hour.
- The card (`/assay/card`) is one lifted slab with the page's heading and figure, its offset drawn
  into the picture. It names no conversation, project or model, and shows the filters only when
  asked. Its themes are `day` and `night` (`paper` and `obsidian` still read).
- What is pressed is a key, or a name in its line. The hours and weekdays are switches latched
  while their filter is on; the weeks open from a key that is latched while open.

### The mark

`PanMark(size=, state=)` draws a riffled pan in the text colour with a `kept` fleck; `state` is
`kept`, `empty` (nothing got through: no fleck) or `dashed` (siftd is not answering). The
favicon is `app.json`'s first `icons` entry: Exact's web build writes the page's `<link
rel="icon">` from it, one link without `sizes`, so that one file holds both drawings and picks
by the width it is drawn at: under 24 px the 16 px snap (two riffles on the pixel grid), from 24
px the master's three riffles, each in the scheme's ink and pyrite. The second entry, the 64 px
master, reaches only `manifest.json`.

## Exact

Exact is pre-1.0 and has no packaged release: this app runs from a checkout, by default the
sibling `../../exact` (`EXACT` names another). `exact.rev` is the revision it is built with;
upgrade on purpose. Exact's guide for agents is `docs/start-here.md` in that checkout, and
`bun exact.mjs contract vocab <name>` answers any name.

What this revision does on the web that shaped the code (timed in headless Chromium at 1440 by
900 with software raster, so pessimistic for the main thread):

- **Every commit scans the document.** Exact's sibling `:has()` rules and its whole-tree hooks
  run after each one, so a commit costs by how many elements are mounted, and two commits cost
  twice. That is why the list mounts about 40 rows, the card is answered in the move's own
  commit, and a poll that brings nothing new must commit nothing.
- **One layout persists across routes**: nothing remounts, so the table, the canvases and their
  running state survive opening a conversation.
- **Transitions run on translate, scale, rotate, opacity, colours, box-shadow and a numeric
  height.** They are refused on width, flex, left, filter and clip-path, which is why the pan's
  edge is its own translated line.
- **A spring costs about 1.3 ms of main thread per node per commit; a CSS easing costs
  nothing.** Every DOM curve here is a CSS easing. The field's springs are in the data module,
  on typed arrays, in closed form.
- **No `-exact-layout-transition` on a page with the canvases.** One such transition made the
  framework flush style and layout around every update and call `getAnimations()` on every
  frame: removing a filter at 20,000 took 1,739 ms with it and 420 without.
- **Why a canvas.** As DOM boxes 20,000 dots cost 41 ms of main thread per hover and a 330 to
  450 ms long frame per sift. On a canvas, 20,000 `fillRect` squares in full flight hold 60
  frames a second (the frame callback is 4.4 to 4.8 ms median), and a resting field costs
  nothing.
- **Two canvases, because one cannot be drawn onto another.** `fieldStill` keeps every resting
  dot in its bitmap and is redrawn whole once per answer; `fieldFly` clears and draws only
  what moves, plus the wires and rings; the loupe and the hovered dot have a third,
  `fieldLoupe`, 480 px wide, that stands round the pointer, so a move redraws that alone. The
  atlas has two for the same reason.
- **A draw runs on the main thread, in the same module instance as the sources.** A source
  writes the answer into module state under a sequence number (a small ring, since a draft may
  never be committed) and the view passes the number. Nothing per dot crosses the view. Each
  canvas call is a record the recorder replays, so fewest calls per dot wins.
- **A canvas has no way back to the view**: no `postMessage`, no sound. Pointer input goes
  through ordinary actions into state that is a surface argument.
- **A canvas sees one colour of the design**, its own `currentColor`, so the palettes are tables
  in TypeScript. The assay's canvases are Display-P3 (`color-space="display-p3"`). The field's
  are sRGB: a P3 bitmap added 1.5 to 1.8 ms to a pointer move at device scale 2. The ramps for
  it stay (`RAMPS_P3_DARK`), so turning it on is one attribute a canvas.
- **Timing traps.** The step clock restarts on a retarget, or the first step after an idle spell
  covers minutes and the dots teleport. An args draw runs in the input's task and a frame draw
  in the animation frame, so a pointer move during flight draws twice unless the args draw
  defers. `wheel` is not coalesced.
- **Sound needs a first press or key**; a voice before it is dropped, and hover alone never
  unlocks it. At most 32 voices sound.
- **A canvas cannot save itself to a file**: `tools/card.mjs` photographs the card's own address
  in headless Chromium.
- **Markdown is rendered by a WebAssembly module**, so `siftd serve` with a page adds
  `'wasm-unsafe-eval'` to its Content-Security-Policy (and only then).
- **A data module cannot see the page's `location`, `history`, `document` or storage**: the
  bundler hands it `undefined` for each, even through `globalThis`. Any other page global it can
  read, and call in the page. Its `fetch` is Exact's wrapper over the page's, captured when the
  app boots, so a later wrapper on `window.fetch` never sees its requests. That is why sign-in
  is a plain script in the head (`/static/oidc.js`, which owns the address and sessionStorage)
  and the token is put on in `send`, from its one global, `siftdAuth`.
- **What only the page can do is a page module** (`modules/web/`), which a source calls with
  `native.later`.

## How it gets into a release

`./dev ui` builds `ui/dist` and puts what a browser asks for into `src/siftd/serve/page`, where
`siftd serve` looks (`serve/ui_static.py`). git ignores that folder and hatch packs it, into the
wheel and into the sdist, which is what Homebrew installs from. `./dev package` makes both and
fails when one of them lacks the page. A build adds 1.3 MB to each, and would add as much to the
repository with every commit that changes it: that is why none is committed.

- **CI builds the page in every run**, so a release is no first try: the job `page` in
  `.github/workflows/ci.yml`. It takes the last build while the sources are the same, but a
  release makes its own. `publish.yml` publishes the archives that run has made and tested, and
  puts the formula of `./dev formula` into the tap, which the run has installed on a Mac.
- **`./dev exact DIR`** is how a machine gets Exact that has nothing of it: that revision, with
  Bun, Rust and Binaryen at the versions it names (4 GB, some 4 minutes on 10 cores).
- **To go to another revision of Exact**: change `exact.rev`, and the `exact-builder` image that
  `.gitlab-ci.yml` names, which has Exact ready for the container image. `./dev ui` says when
  its checkout is at another revision, and refuses to build with that in CI.
- **Two of Exact's own files, `markdown.wasm` and `grant-admission.js`, may differ by a few
  bytes** (18 at most, so far) between a fresh checkout of one revision and one long in use.
  Nobody knows why. All the others, and all that is siftd's, came out byte for byte the same
  wherever they were built, so a difference in those two alone is not of your making.
- **A siftd without a page** is made and installed all the same, from a checkout where nobody ran
  `./dev ui`. It serves the API, and says what it lacks when it starts and at `/`.

## Testing and measuring

```sh
export EXACT=~/code/exact EXACT_FEEDBACK=0 CHROME=/usr/bin/chromium   # a worktree has no sibling checkout
(cd ui && bun test tests)                                             # unit tests, about 15 s
flock /tmp/siftd-ui-journeys.lock ./dev ui --test                     # the same, then the browser journeys
(cd ui && SIFTD_API=http://127.0.0.1:8793 bun exact.mjs test web live.test.contract)   # one file of journeys
./dev test-serve                                                      # siftd's side: routes, sign-in, owners
bun ui/tools/check-wire.ts http://127.0.0.1:8484                      # does a running siftd answer what the UI reads
```

- The journeys run against `ui/server.ts` on the fixed port 8793. When several people or agents
  share a machine, each takes the lock first.
- **Do not edit a contract while the journeys run**: each test checks that the build is fresh,
  and an edit leaves the run reporting nothing.
- `./dev ui` overwrites the page in `src/siftd/serve/page` (and `ui/dist`), which a server
  running from this checkout serves at once. To build beside it, use
  `bun exact.mjs web-build --out target/next` (Exact refuses an `--out` outside `dist` or
  `target`) and `siftd serve --ui ui/target/next`.
- `bun exact.mjs verify` also runs the compiler's difference test, at about 5 GB a process. It
  has not run whole since the atlas was first built: this machine has 15 GB. The journeys are
  the same in `./dev ui --test`.

**The stand-in's switches**, each a `POST` of JSON to `ui/server.ts`; a journey sets one and
puts it back.

| To | Post |
|---|---|
| have a big pan | `/__fixture {"n": 1201}`, then reload; `"run": K` adds a batch of K, `"aside": K` K that are set aside, `"people": true` makes them two people's, `"projects": true` says some things of projects (`placeOf`). Each post forgets what was said of projects since |
| hold an answer back, refuse it, or answer as an older siftd | `/__fault {"list": …, "search": …}` with `"hold"`, `"fail"`, or (the list) `"rows"` or `"barred"`, a 403; `{"file": "fail"}` refuses the export; `""` answers |
| have a long conversation | `/__long {"on": true}`: 01A is 30 turns |
| have no embeddings | `/__index {"on": false}` |
| have sessions run | `/__live {"step": "working"}`; the steps are in `ui/server-live.ts` |
| have a conversation begun after `/clear`, its prompt pasted | `/__quiet {"on": true}`: 01D has two turns more at its start |
| have a swarm, and a call tied to its agent | `/__kin {"on": true}`: 01A has two more sub-agents, and `"more": 90` gives it that many again |
| have somebody ask, and something in the way of erasing | `/__erase {"name": "ada", "erase": "own"}` (or `"any"`, `"none"`; `"tag": false`; `"project"`, which is as `"erase"` when it is left out), then reload; `"way"` is `shared_log`, `old_database`, `late`, `mute` or `slow` (`/__fault {}` lets it go on), and `"keptBy": ["bob"]` who else has a copy. `{}` is nobody by name, and puts back what was erased |

**What a journey can and cannot read.** It reads text, the tree and the App's state. It cannot
read pixels, positions or attributes, and `clock settle` does not move a canvas: use `clock +N`,
and read the draw through the `fieldProbe` source. What it cannot reach is held by a unit test
that reads the contract (`tests/reader-view.test.ts`, `xray-view.test.ts`), or the canvas
(`field-canvas.ts`). `testId="grains"` stays on the first canvas, inside the wide branch,
because a journey asserts it is missing on a narrow window; `testId="field"` is the text input.
When the atlas's names are meant to change, `ATLAS_PIN_WRITE=1 bun test tests/atlas-pin.test.ts`
writes the pin again.

**Measuring.** `tools/README.md` has every action and flag. Compare medians of interleaved runs
on a quiet machine: a figure moves by a millisecond or two on a busy one. What a person feels,
on 21,094 conversations (20,440 since siftd leaves out the empty ones) and in headless Chromium at 1440 by 900 (December 22, 2026):

| | Now | Aim |
|---|---|---|
| The list on the wire, gzipped (20,440) | 1,255,762 B | 1.2 MB |
| siftd's answer for it, kept / not kept | 1.6 ms / 0.75 s | 30 / 700 ms |
| The list on screen: a first visit, a revisit | 594, 567 ms | 900, 600 ms |
| The same on a busy machine (load 5 to 11) | 973 to 1,089, 925 to 1,023 ms | |
| Return on a file filter, to the list with its lines (1,100 kept) | 135 ms | |
| Return on two words, to the list / to its passages (1,166 kept, load 14 to 16) | 540, 908 ms | |
| Elements mounted on the pan | 761 | |
| A pointer move over the field / the list | 9.4, 6.8 ms (load 12 to 19) | 4 ms |
| A letter typed / the sift it settles into | 3.9, 37 ms (the same) | 16 ms |
| Scrolling at 90 px a frame | 13 ms a frame (the same) | |
| A look at the board that brings nothing new | 0 DOM changes | 0 |
| `app.js`, `gzip -9` of `./dev ui`'s | 584,720 B | |

The aims missed are the pointer move, the sift behind a letter, and siftd's answer when it has
kept none. The pointer move is no longer the list's doing: what is left is the loupe's card and
canvas and the browser's layers. The frames of the flights are in `MOTION.md`. `./dev ui --test`
builds another artefact (`target/web-dist`), whose size does not compare.

## Not here yet

**Finding**

- **A word said only in a tool call keeps no conversation**, and an empty pan says so. The search index holds prompts and
  replies: `uvicorn` keeps 150 conversations and is said in the calls of 900. The reader finds
  such words once a conversation is open. Mending it means indexing the text of calls, a rebuild
  and a bigger index.
- **A few words find a harness's tags.** `stdout`, `command` and `message` keep conversations
  whose log has a tag of that name. The reader drops those matches, so such a row opens with
  nothing marked.
- **A meaning's passage is not marked in the text.** Its turn is brought to the top.
- **A very long call is searched to its first 200,000 characters**, and the reader does not say
  so.
- **One file under many roots.** `+n OTHERS` stands the file's whole path, so it keeps exactly
  the conversations it counts, and not those that touched the same file in a worktree or on
  another machine. `file:lib/corpus.ts`, typed, keeps all of them, and with them any other
  project's file of that name.
- **Suggestions for a file are the archive's top 16**, then counted within the sift, so under a
  narrow sift one or two letters can miss a name that a third would find. On a narrow window a
  file's chip does not say `no record of it`.
- **Under a file filter a running session is judged by what siftd has ingested of it**, and a word
  is looked for in the archive's cut of it (the `lane` also looks at its title and last words).
- **The first search after a start is slow on a large index.** With none of its 7.9 GB (20,440
  conversations) in the disk's cache, a word took 1.2 to 1.7 s, against 30 to 45 ms after; the page
  says it is searching.

**What things are called**

- **105 of the 16,213 real conversations in view have no title** and go by their project, or by
  `no project`: nothing in their logs says what they were.
- **A typed `in:siftd` keeps more than the column called `siftd` counts**, where another name or
  path has that in it. `in:=siftd` is the column's.
- **A continued session's summary reads as the person's words**, because Claude Code writes it
  as a prompt without a tag of its own. Nerd Font glyphs print as empty boxes.
- **A batch can be a person's.** One prompt given to three agents at once folds like a machine's.

**What runs now**

- **The `lane` is on the pan only**, no key goes to it but Tab, and siftd reads only its own
  machine's logs. With sign-in on it is shown only where `serve.live` says so, and then to
  everyone who may read, because a log does not say whose it is.
- **A call that waits for a permission looks like one that runs**: both turn `QUIET`. Copilot,
  Aider, OpenCode and VS Code do not record the end of a turn, so they only say `ACTIVE`.
- **A session you left for good waits in the bar** until you open it, because a log does not say
  that its terminal was closed. For the same reason a session you have just closed has no
  `RESUME` for 15 minutes.
- **A running session the archive does not hold** cannot be tagged or saved, and the conversation's
  `papers` have nothing to read.
- **`RESUME`'s commands were read from each harness's `--help`**; none has been run end to end.
  Copilot, Gemini, Aider and VS Code have none.
- **Antigravity's sub-agents** have a parent in the `lane` and none in the archive: only a
  message's text names it.
- **A hidden tab learns late.** Chromium slows its timers; after five minutes hidden a change
  took 54 s to reach the title.
- **On a browser's very first visit** the list moves down once, by the running rows' height; the
  `lane`'s head and the bar's `YOUR TURN` have their room from the start. Where siftd reads no logs
  that room goes once, instead.

**The field**

- **Above 1,200 kept, `PLATE`, `WHERE`, `VIA` and `BY` are small squares**; only `WHEN` is a
  horizon with jewels. Arranging 20,000 onto `PLATE` costs the frame callback 16 to 17 ms a
  frame, over its 8 ms aim.
- **A standing brush cannot be dragged.** A brush writes a range into the draft; once it stands
  as a filter it is a filter.
- **The narrow strip has ticks and no dates.**
- **A conversation with two models, one without a known price, shows the cost of the other** and
  does not say so: the list gets one cost for it and not of how many of its tokens (19 of 20,440
  in one archive). So the assay counts conversations with a cost, never tokens with a price.
- **The pan's `$` total does not say how many are unpriced.**

**A conversation**

- **A project is said of one conversation, or of a whole place**, and not of all that is in the pan: for a list of
  them there is `siftd project NAME ID ID`. A project's own tags are shown and taken off one conversation; putting
  one on a project is `siftd tag --project`.
- **The address keeps the turn, not the line**: after a reload a long turn stands at its first
  line.
- **A quotation's second line stands outside it** where its first is too long for the measure: Exact's
  Markdown draws a quotation's bar as a letter (`▎`) at the head of each line that was written, and
  the browser wraps after it.
- **The first tap on the `core` lays its beds; the second goes to a turn.**
- **A log of 420 turns is 1.7 px a turn** on a window 1440 by 900. The scrub and the readout
  resolve it, the tracks do not.
- **Tags** can be put on and taken off one conversation at a time. Renaming a tag,
  deleting it everywhere, and tagging all that is in the pan are not here: a write to many
  wants a confirmation of its own.

**The assay**

- **Pointing at a line lights nothing else on the page.**
- **`/assay/card` opened cold can draw with fallback faces** until its next answer. The saved
  PNG waits for them.

**The atlas**

- **It is thin at the closest zoom and under a narrow sift.** On the real archive 15 to 18 of 40
  places are named at the whole view, and none twenty steps of the wheel in. The rest are still
  named by `IN VIEW`, the list of places and the card.
- **Ordinary rings under dense dots read as stipple**, and most names cross some of the
  relief's lines.
- **With a place held, a zoom drops a few frames** (5 of about 115 on a wheel run): the stroke
  of about 1,100 rings. Left on purpose, since every cure tried draws something else while the
  hand moves.
- **The map is today's, whatever the days say.** A span lights its conversations where they lie now; the map as it
  was drawn then is not kept, and nothing in it moves.
- **The dial's stops are the server's four.** Between two the figure is about: the map was measured at the
  stops, and a point half way is within half a percent of the map's width of where that pull would put it.
- **The days are whole days.** A span of minutes (`on:…T10:15..12:30`) and `7d` are filters like any other: the
  bars show what they leave, and the strip does not take hold of them.
- **It has no pinch on a touch screen**: Exact's web input gives a handler one pointer at a
  time. The levels are in the legend and not along the lines.
- **It needs siftd's embeddings** on the machine that serves it.

**Around it**

- **Nobody has run a screen reader on it.** The tree, the names and the keys were checked
  without one. Only Chromium was tried; Safari's scroll anchoring in particular was not.
- **Shift and Tab do not walk the suggestions backwards**: the key handler is given the key's
  name only.
- **On a server that offers no browser sign-in** (a static token, introspection, or an issuer
  without `browser_client_id`) the panel says so and there is no way in: a token cannot be
  pasted.
- **`SIGN OUT` forgets the page's tokens**, and not the identity provider's session, so `SIGN
  IN` may come straight back.

**Set aside**, each for a reason of its own, and any of them could be taken up: a finder on the
`hopper`; the atlas's soundings, an inset map, and a tag put on a whole area; a tier of names
clear of the relief's lines too, which would move most names on the sheet; a replay of a
conversation's tools; and by Night the stage printed on a true Prussian ground (about
`#173a6b`), for which every ore, the chalk and the pyrite would have to be proved again.
