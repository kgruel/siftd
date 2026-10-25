# Importing web chat history

siftd can import official exports from Claude, ChatGPT and Gemini Apps. These imports
write provider data to a local mirror; the existing adapters then ingest those files into
the database. You do not need to enable web pull to use exports.

## Request an export

- **Claude:** In Claude's settings, choose **Privacy → Export data**. The emailed download
  link expires after 24 hours; download the `conversations-000.zip` archive while it is
  available.
- **ChatGPT:** Choose **Settings → Data Controls → Export data**. Download the ZIP, or
  extract its `conversations.json` file.
- **Gemini Apps:** In Google **My Activity**, open **Gemini Apps** and export as **JSON**.
  Takeout can schedule recurring exports (for example, every two months) directly to a
  Google Drive folder. siftd accepts the Takeout ZIP or the extracted activity directory.
  HTML Takeout is not supported; request JSON instead.

The export formats and provider interfaces can change. Fixtures for these adapters are
synthetic until real exports are supplied and checked; siftd does not claim these examples
were captured from a user's account.

## Import an export once

Pass a downloaded archive or supported extracted export to `siftd ingest --import`:

```sh
siftd ingest --import ~/Downloads/conversations-000.zip
siftd ingest --import ~/Downloads/chatgpt-export.zip
siftd ingest --import ~/Downloads/takeout-activity
```

An explicit import can be a file or directory. Supported JSON files can also be passed
explicitly; Gemini's extracted Takeout directory is a supported directory import. Import
happens before the ordinary local-log ingest. Repeating the same ZIP at the same path and
with unchanged contents does not decode it again; changing the archive content makes it a
new import.

## Watch export directories

To have `siftd ingest` notice downloaded archives automatically, add a watch directory to
each provider's settings:

```toml
[adapters.claude_web]
imports = ["~/Downloads"]

[adapters.chatgpt_web]
imports = ["~/Downloads"]

[adapters.gemini_web]
imports = ["~/Google Drive/My Drive/Takeout"]
```

On each ingest, siftd checks the immediate children of each configured directory for ZIP
archives and imports recognized exports. It does not recursively walk the directory, and
plain JSON files are not watched; pass those with `--import`. A ZIP is considered imported
for a provider only after a successful import receipt is written. Remove or move an archive
after import if you do not want it left in the watch directory; its unchanged receipt
prevents repeated processing.

## Mirror and retention

Raw imported conversations are stored under
`~/.local/share/siftd/mirror/<adapter>/<conversation-id>.json` (or under the equivalent
`$XDG_DATA_HOME/siftd/mirror/` path). `siftd adapters` shows whether each web adapter's
mirror directory exists and how many conversation files it contains. Non-web adapters have
no mirror status. The `last pull` column is `—` until a pull has actually run; imports do
not create a pull timestamp.

The mirror is the durable source used by the web adapters. If a conversation is deleted
from the provider, siftd retains its local mirror file and the imported conversation; a
remote deletion does not delete local history. Newer whole-conversation snapshots replace
older ones, while Gemini Takeout windows are unioned so a later rolling export cannot erase
older activity that has left Google's export window.

## About web pull and terms of service

Web pull is not implemented in this release. The reserved `pull`, `pull_budget` and
`pull_interval` settings are inert and make no network requests. The design proposes pull
as an explicit opt-in, read-only feature, but automated access carries terms-of-service risk:
Anthropic's consumer terms prohibit automated or non-human access, OpenAI's prohibit
programmatic extraction, and Google's Gemini app is disallowed by its `robots.txt`. The
official exports above are the clean channel. If you later choose to use a pull feature,
review the current provider terms and accept that risk yourself; pull must never be assumed
or enabled merely because an export directory is configured.
