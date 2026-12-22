"""Deprecated surface still accepted, each with its stated removal version.

The release rule: a breaking change ships behind this ledger, so every state
of `main` between deprecation and removal is a working surface. An entry
leaves when its removal version ships. CHANGELOG.md's "Deprecated" section
says the same thing to users.
"""

from __future__ import annotations

from dataclasses import dataclass

# --- surface the 0.18.0 rebuild does not carry -------------------------------
# 0.18.0 is built on separate libraries (harnesslog decodes, ftsvec ranks,
# faceplate serves), and what each entry below names does not move to them. All of
# it works unchanged until then. The tables are the one list: the notices and the
# "(deprecated, ...)" help text (cli/_deprecations.py) both read them.
REBUILD_REMOVAL = "0.18.0"


@dataclass(frozen=True)
class SurfaceDeprecation:
    """A command, option or extension point that leaves, and what to do about it."""

    surface: str
    hint: str
    removed_in: str = REBUILD_REMOVAL

    def message(self) -> str:
        return f"Deprecated: {self.surface} will be removed in {self.removed_in}"


_NO_SESSION_HOOK = "'siftd tag --current' stays, and will not need it."
_NO_AGENT_FILES = "Give agents 'siftd mcp' instead ('siftd install mcp' installs it)."

# Top-level commands, by name.
DEPRECATED_COMMANDS: dict[str, SurfaceDeprecation] = {
    "report": SurfaceDeprecation(
        "'siftd report' (and saved .sql reports)",
        "It has no replacement. 'siftd db stats' shows the archive's totals.",
    ),
    "adapters": SurfaceDeprecation(
        "'siftd adapters'", "It has no replacement. 'siftd ingest' still finds every supported tool."
    ),
    "copy": SurfaceDeprecation(
        "'siftd copy'", "It copies files for custom adapters, formatters and reports, which go with it."
    ),
    "backfill": SurfaceDeprecation(
        "'siftd backfill'", "It will not be needed: derived data is rebuilt from the captured logs."
    ),
    "id": SurfaceDeprecation("'siftd id'", "'siftd show ID' opens a conversation or an event by its id."),
    "register": SurfaceDeprecation("'siftd register'", _NO_SESSION_HOOK),
    "session-id": SurfaceDeprecation("'siftd session-id'", _NO_SESSION_HOOK),
}

# What `siftd install` can no longer be asked for. The command itself stays.
DEPRECATED_INSTALLS: dict[str, SurfaceDeprecation] = {
    "skill": SurfaceDeprecation("'siftd install skill'", _NO_AGENT_FILES),
    "plugin": SurfaceDeprecation("'siftd install plugin'", _NO_AGENT_FILES),
}

_USE_HTTP = "Run 'siftd serve' on the other machine and use its http(s):// address as the remote."

_USE_BACKUP = "'siftd db backup PATH' copies the database. To combine machines, push them to one server."

# How a remote is reached (domain.sync.remote_kind). HTTP is the kind that stays.
DEPRECATED_REMOTES: dict[str, SurfaceDeprecation] = {
    "ssh": SurfaceDeprecation("sync over SSH", _USE_HTTP),
    "local": SurfaceDeprecation("sync to a local path", _USE_BACKUP),
}

DEPRECATED_DB_COMMANDS: dict[str, SurfaceDeprecation] = {
    name: SurfaceDeprecation(f"'siftd db {name}'", _USE_BACKUP) for name in ("merge", "slice")
}

# `siftd db` commands that only the far end of an SSH push or pull runs, by name.
SSH_FAR_END: dict[str, SurfaceDeprecation] = {
    name: SurfaceDeprecation(f"'siftd db {name}'", f"It is part of sync over SSH. {_USE_HTTP}")
    for name in ("send", "receive", "process", "sync-status")
}

SEARCH_TUNING_HINT = "Ranking will have no settings. Drop the option to get the default order."

HTML_UI = SurfaceDeprecation(
    "the built-in web UI",
    "The new web UI will ship in the package and take its place.",
)
HTML_FORMAT = SurfaceDeprecation("'--format html'", "Use '--format markdown' or '--json'.")


def custom_adapters(names: list[str]) -> SurfaceDeprecation:
    return SurfaceDeprecation(
        f"support for custom adapters ({', '.join(names)})",
        "Log formats will come from the harnesslog library; add yours there.",
    )


def custom_formatter(name: str) -> SurfaceDeprecation:
    return SurfaceDeprecation(
        f"support for custom formatters ({name})", "Format the output of '--json' instead."
    )


# --- version-1 adapter interface (#93) --------------------------------------
# One lifetime for everything a version-1 adapter needs: the interface itself
# (adapters/validation.py, LEGACY_VERSION), the record folds that give such an
# adapter peek (sdk.peek_scan_from_records, sdk.peek_exchanges_from_records and
# the derivation in adapters/contract.py, LegacyAdapter), and the SDK helpers
# only a legacy parse() builds its tree with (sdk.load_jsonl, sdk.ToolCallLinker,
# sdk.timestamp_bounds). They leave together with V1_INTERFACE_REMOVAL. No
# built-in is on version 1; the last, gemini_cli, left in 0.13.0.
# Custom adapters leave in the rebuild, so the interface leaves with them.
V1_INTERFACE_REMOVAL = REBUILD_REMOVAL


# --- `<root>::agent::<id>` sub-agent parent (#93) -----------------------------
# Schema v13 records a sub-agent's parent as a conversation_links edge, and its
# migration writes that edge for every row that named its parent only in the
# marker. The marker fallback (storage/links.py, subagent_parent_sql) is then
# redundant for any migrated database, and leaves with LEGACY_AGENT_EDGE_REMOVAL.
LEGACY_AGENT_EDGE_REMOVAL = "1.0.0"


# --- `[embed]` optional extra / `siftd install embed` rename ------------------
# API/Ollama embeddings ship in base, so the optional extra was renamed to
# `embed-local` (local ONNX via fastembed). `[embed]` and `siftd install embed`
# remain as deprecated aliases until EMBED_EXTRA_REMOVAL.
EMBED_EXTRA_REMOVAL = "1.0.0"


@dataclass(frozen=True)
class Deprecation:
    """A deprecated adapter: the successor to name, and the version it leaves."""

    successor: str
    removed_in: str

    def message(self, adapter: str) -> str:
        return f"Adapter '{adapter}' is deprecated and is removed in {self.removed_in}"

    def hint(self) -> str:
        return f"Its successor is '{self.successor}'."


# Named where a user meets the adapter: the `siftd adapters` listing (and its
# JSON `deprecated` field) and the ingest summary when the adapter contributed
# sources. An entry names a `*_REMOVAL` constant above and leaves with it, when
# that version ships. Empty since gemini_cli left in 0.13.0.
DEPRECATED_ADAPTERS: dict[str, Deprecation] = {}


def adapter_deprecation(name: str) -> Deprecation | None:
    """The deprecation recorded for adapter ``name``, or None."""
    return DEPRECATED_ADAPTERS.get(name)
