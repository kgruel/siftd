# siftd.fetch

Acquisition writes provider payloads into the local raw mirror; it never opens the database. Provider modules declare a registry NAME and KIND and implement sniff/explode for explicit user imports. Keep pull/network and credential handling out of this initial import-only slice. The mirror is the durable source read by ordinary interface-v2 adapters.

The mirror owns the shared persistence rules: snapshots compare `updated_at` as instants and rank `api` above `export`/`takeout` on ties; log entries append unseen `(time, prompt digest)` records and never remove stored records. `write_entry()` dispatches by the provider's `KIND`. IDs must be safe single path components before any mirror or lock path is accessed. Provider conversation mappings retain their insertion order in serialized JSON, since some payloads encode meaningful sequence that way. XDG mirror and state paths are resolved when used, not when modules are imported.
