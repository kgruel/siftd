"""Every `serve.*` config key the code reads is declared in the config schema.

An undeclared key works when written by hand, so the gap stays invisible:
`siftd config set` refuses it, every config load warns about it, and the
generated `docs/reference/config.md` omits it. `serve.ui_dir` was found that
way, then `serve.rate_limit_per_minute`, `serve.allow_live_endpoints` and
`serve.trusted_proxies`. Both read shapes are enumerated: a dotted literal
passed to `get_config`/`get_config_table` anywhere under `src/siftd`, and a key
read off the `[serve.auth]` dict in the modules and receivers named below (a
new module or a renamed receiver is not seen: a ratchet, not a proof).
"""

from __future__ import annotations

import ast

from architecture.support import parsed_sources
from siftd.config import _CONFIG_SCHEMA, _match_schema

# Modules that read the [serve.auth] dict, and the spellings of that dict there.
_AUTH_TABLE_READERS = {"serve/auth.py", "serve/app.py", "serve/html_routes.py", "cli/serve.py"}
_AUTH_TABLE_RECEIVERS = {"auth_config", "self._config", "auth_config or {}", "cfg"}

# Read on purpose although undeclared. Shrink-only; say why.
_UNDECLARED_ON_PURPOSE = {
    # A client key ([auth].token) misplaced under [serve.auth]; read only to
    # name it in the boot error. Declaring it would invite the mistake.
    "serve.auth.delegation_token",
}


def _dotted_reads() -> dict[str, str]:
    """Literal key -> first site, for `get_config("serve...")` and `get_config_table(...)`."""
    found: dict[str, str] = {}
    for rel, tree, _prose in parsed_sources():
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            key = node.args[0].value
            if name in ("get_config", "get_config_table") and isinstance(key, str) and key.startswith("serve"):
                found.setdefault(key, f"{rel}:{node.lineno}")
    return found


def _auth_table_reads() -> dict[str, str]:
    """`serve.auth.<key>` -> first site, for `.get("k")`, `["k"]` and `"k" in` on the auth dict."""
    found: dict[str, str] = {}
    for rel, tree, _prose in parsed_sources():
        if rel not in _AUTH_TABLE_READERS:
            continue
        for node in ast.walk(tree):
            receiver = key = None
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
                receiver, key = node.func.value, node.args[0] if node.args else None
            elif isinstance(node, ast.Subscript):
                receiver, key = node.value, node.slice
            elif isinstance(node, ast.Compare) and isinstance(node.ops[0], ast.In):
                receiver, key = node.comparators[0], node.left
            if receiver is None or ast.unparse(receiver) not in _AUTH_TABLE_RECEIVERS:
                continue
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                found.setdefault(f"serve.auth.{key.value}", f"{rel}:{node.lineno}")
    return found


def _declared_table(prefix: str) -> bool:
    return any(entry.pattern.startswith(prefix + ".") for entry in _CONFIG_SCHEMA)


def test_every_serve_key_read_is_declared():
    dotted = _dotted_reads()
    table = _auth_table_reads()
    assert "serve.auth" in dotted and table, "the sweep found nothing: its patterns are stale"
    undeclared = sorted(
        f"{key} ({site})"
        for key, site in {**dotted, **table}.items()
        if key not in _UNDECLARED_ON_PURPOSE
        and _match_schema(key) is None
        and not (key in dotted and _declared_table(key))
    )
    assert not undeclared, (
        "serve keys read but not declared in config._CONFIG_SCHEMA (declare them, "
        f"as serve.ui_dir was): {undeclared}"
    )


def test_the_on_purpose_list_is_not_stale():
    read = set(_dotted_reads()) | set(_auth_table_reads())
    stale = sorted(_UNDECLARED_ON_PURPOSE - read)
    assert not stale, f"no longer read; drop from _UNDECLARED_ON_PURPOSE: {stale}"
    declared = sorted(k for k in _UNDECLARED_ON_PURPOSE if _match_schema(k) is not None)
    assert not declared, f"now declared; drop from _UNDECLARED_ON_PURPOSE: {declared}"
