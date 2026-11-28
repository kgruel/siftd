# ui: the sieve

A web front end for siftd, built with [Exact](https://github.com/expo/exact) and
served by `siftd serve --ui ui/dist`. It is opt-in and experimental: without
`--ui`, `siftd serve` serves the built-in htmx UI exactly as before.

```sh
./dev ui                         # build ui/dist
siftd serve --ui ui/dist         # serve it at / beside the API
./dev ui --test                  # unit tests, then browser journeys
```

## The idea

One instrument instead of pages. Every conversation is a **grain**. A **mesh**
is one test: a word, a workspace, a model, a span of days, a cost. Grains a mesh
holds rest in a pile on top of it; the rest fall to the next mesh; what passes
them all lands in the **pan**, which is the list beside the tower. Because every
mesh shows what it holds, a sift is legible: you can see which test removed
what, look at any pile, turn a mesh over to keep what it was holding, or lift it
out.

| You write | It keeps conversations that |
|---|---|
| `sqlite migration` | mention every word (each as a prefix); quote a phrase to match it exactly |
| `ws:siftd` `model:fable` `tag:review` `#review` | are in that workspace, used that model, carry that tag |
| `7d` `24h` `2w` | started within that long |
| `$>5` `$<1` `tokens:>1m` `turns:>10` | cost, weigh or run that much |
| `-ws:bench` | fail the test: a leading `-` turns any mesh over |

The stack lives in the address (`/?m=ws:siftd|sqlite`), so a sift survives a
reload and can be sent. Keys: `/` focuses the field, Return adds the mesh, Tab
takes the first suggestion, Backspace on an empty field lifts the last mesh, the
arrows walk the pan, Return opens the selected conversation, Escape steps back
out. In a conversation, `j`/`k` move by turn and Escape returns to the sift.

## How it is put together

| File | Holds |
|---|---|
| `app.contract` | The view, in Exact's Contract language: shapes, routes, state, the keyboard, layout and motion. |
| `app.tamber` | The palette ("assay"): paper and ink, one accent for what is kept, a mineral tint per model vendor. |
| `app.ts` | The data module. Loads every conversation once (`/api/v1/conversations?visible=opening`), then answers each sift from memory. Only a text mesh asks the server. |
| `lib/mesh.ts` | The mesh grammar above. |
| `lib/tower.ts` | Where each grain sits. |
| `lib/format.ts`, `lib/transcript.ts` | Numbers and dates; a conversation folded for reading. |
| `server.ts` | A five-conversation stand-in for `siftd serve`, for the tests only. |
| `app.test.contract`, `tests/` | Browser journeys; unit tests. |
| `assets/fonts/` | Ioskeley Mono and Newsreader, subset to Latin plus code symbols. Both are OFL; the licenses sit beside them. |

Rules that are easy to break:

- **Grains keep the corpus's order** in the list `app.ts` returns, whichever pile
  they are in. A node that changes place in a list is re-inserted by the browser,
  which ends its transition, and then nothing falls. `tests/tower.test.ts` holds this.
- **`app.ts` reads no clock.** Exact refuses it there; the launch time arrives as
  an argument (`with time.epochAtZero`), which also lets the last answer paint at
  once on the next launch.
- **Every request is same-origin.** `SIFTD_API` is unset in a real build. The
  tests set it to the stand-in, which is why `./dev ui` unsets it before building.
- **A source answers exactly its declared shape.** An extra field fails the
  resource: build each record field by field.

## Exact

Exact is pre-1.0 and has no packaged release: this app runs from a checkout,
by default the sibling `../../exact` (`EXACT` names another). It was built
against revision `bb94e796116ed257544b7bfa9d88bb4afd03af1b`; upgrade on purpose.
Its guide for agents is `docs/start-here.md` in that checkout, and
`bun exact.mjs contract vocab <name>` answers any name.

Two things this revision does on the web that shaped the code:

- A spring (`-exact-spring`) on a `translate` bound to data is not played, so
  the fall is a CSS easing with a little overshoot.
- Markdown is rendered by a WebAssembly module, so `siftd serve --ui` adds
  `'wasm-unsafe-eval'` to its Content-Security-Policy (and only then).

## Not here yet

- **Sign-in.** The UI sends no token. It works against `siftd serve --no-auth`
  or a server with no `[serve.auth]`; against an authenticated server every read
  is refused and the page says the archive is not answering.
- **Packaging.** `ui/dist` is not in the wheel. Shipping it means either
  committing the build or giving CI an Exact checkout.
- What the built-in UI has and this does not: live sessions, tag editing, export,
  the stats page, tool-call contents and thinking in a transcript.
