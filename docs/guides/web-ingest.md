# Importing web-chat exports

The web adapters consume official exports through siftd's local mirror. They do not
make network requests. For example, configure a directory of downloaded ZIP exports:

```toml
[adapters.chatgpt_web]
imports = ["~/Downloads"]

[adapters.claude_web]
imports = ["~/Downloads"]

[adapters.gemini_web]
imports = ["~/Google Drive/My Drive/Takeout"]
```

On each `siftd ingest`, siftd checks immediate child `.zip` files in configured
`imports` directories. The configured adapter's registry sniffer must recognize the
archive before it is imported; other files and unrelated ZIPs are ignored. This is a
drop-folder scan, not a recursive search. Use `siftd ingest --import PATH` for a
standalone JSON export or a Takeout directory instead.

For ZIP files (including explicit imports), siftd records a receipt under
`mirror/.imports/`. The receipt identifies the resolved source path and its SHA-256
content digest, with the provider names successfully imported. An unchanged archive
is skipped before sniffing or extracting it; a changed file at the same path is
processed again. Receipts are written only after a complete successful import, so a
malformed archive remains retryable and its failure is surfaced as an ingest notice.
These small manifests live under the mirror they describe, rather than in a separate
state directory or database. A receipt is necessary because the conversation envelopes
alone do not say which source archive produced them, and re-exploding an archive is what
the receipt lets siftd avoid.

## Reserved pull settings

The schema also accepts `pull` (string), `pull_budget` (positive integer), and
`pull_interval` (positive integer seconds) under `[adapters.<name>]`. These settings
are reserved for later web-ingest slices and are currently inert: configuring them
will emit a notice during ingest, and siftd makes no network requests. The `pull`
value is not read, resolved, or included in that notice. These keys do not enable
pulling in this version.
