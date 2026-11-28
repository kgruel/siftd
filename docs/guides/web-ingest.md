# Importing web chat history

siftd imports official exports from Claude, ChatGPT and Gemini Apps. Imports write
provider data to a local mirror; ordinary adapters then ingest it into the database.
Acquisition is explicit: pass an export file or folder with `--import`.

## Request an export

- **Claude:** Choose **Settings → Privacy → Export data**. The emailed download link
  expires after 24 hours; download `conversations-000.zip` while it is available.
- **ChatGPT:** Choose **Settings → Data Controls → Export data**. Download the ZIP, or
  extract its `conversations.json` file.
- **Gemini Apps:** Export **My Activity → Gemini Apps** as **JSON** through Google
  Takeout. Use the Takeout ZIP or its extracted folder. HTML Takeout is not supported;
  request JSON instead.

## Import files or folders

```sh
siftd ingest --import ~/Downloads/conversations-000.zip
siftd ingest --import ~/Downloads/conversations.json --import ~/Downloads/takeout.zip
siftd ingest --import ~/Downloads/extracted-exports
```

`--import` is repeatable. A file must be recognised by a supported provider or siftd
reports an import error. A folder is walked recursively: every regular `.json` or `.zip`
file is offered to the provider sniffers, including Gemini's extracted `MyActivity.json`.
Recognised files are imported; others are skipped, with one notice reporting
“imported N, skipped M unrecognised files”. Other file types are ignored.

Imports run before ordinary local-log ingestion. Malformed entries are reported while
valid siblings are kept. A single ZIP can contain exports from multiple providers. `--no-fetch` skips imports, even when `--import` is supplied;
existing mirror files are still ingested.

## Mirror and retention

Raw conversations live under `~/.local/share/siftd/mirror/<adapter>/<conversation-id>.json`
(or `$XDG_DATA_HOME/siftd/mirror/`). `siftd adapters` shows mirror presence and conversation
file counts for web adapters; non-web adapters have no mirror status.

Re-importing the same export leaves the mirror files unchanged, so ordinary ingestion
skips them. Newer whole-conversation snapshots replace older ones; on equal timestamps,
an API-origin snapshot takes precedence over an export. Gemini Takeout records are unioned
by timestamp and prompt digest, so a later rolling export cannot erase older activity.
There is no separate import tracking state: idempotence comes from these mirror rules.

Before saving a ChatGPT or Claude snapshot, siftd runs its conversation decoder.
If the active message chain is broken, its records are malformed, or it yields no conversation,
siftd reports the entry and keeps the previous mirror and searchable transcript.
This also protects an existing message when an update reuses its ID but leaves its
previously readable text empty. New attachment-only messages are accepted.
You can retry with a corrected export at the rejected timestamp. A corrected export
at the same timestamp can also repair an unreadable mirror saved by an earlier version.

The mirror is the durable source for the web adapters, including `ingest --reparse`.
Deleting a chat at the provider does not delete its mirror file or local database history.

Web pull is not implemented; any future opt-in pull would carry provider terms-of-service
risk, unlike the official export channel.
