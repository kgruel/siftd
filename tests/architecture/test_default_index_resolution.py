"""The configured embeddings index is reached through the pairing resolver; the sites that name it are enumerated.

`paths.embeddings_db_path()` is the index *of the configured database*. Named
directly, it is the configured corpus's vectors whatever database the caller is
serving: `siftd --db other.db serve` decided its search engine on
`embeddings_db_path().exists()` and then searched that index, another
database's vectors. `paths.resolve_embed_db(db, explicit)` is the door: the
explicit index, the configured one only for the configured database, else None;
`api.search.semantic_index` adds the backend and asks it for every surface.

This is a location claim. It lists every place in `src/siftd` that names
`embeddings_db_path` (a call, a bare reference, or an import under any alias)
or writes the literal `"embeddings.db"` or `"embed.db_path"`, keyed by module
and enclosing function, and holds that population to SITES exactly: a new site
fails until it is declared with its reason, and a site that goes away fails
until its entry is removed. SITES is shrink-only; an addition is the
conversation.

Limits: a path assembled from pieces (`data_dir() / ("embeddings" + ".db")`)
or a config read through a variable key is invisible, and two same-named
functions in one module share a row.
"""

import ast

from architecture.support import literal_text, sites_by_function

NAME = "embeddings_db_path"
LITERALS = ("embeddings.db", "embed.db_path")

# (module, enclosing function) -> why naming the configured index there is legitimate. Shrink-only.
SITES: dict[tuple[str, str], str] = {
    ("paths.py", "embeddings_db_path"): "Defines the configured index's path.",
    ("paths.py", "resolve_embed_db"): "The door: the configured index only for the configured database.",
    ("config.py", "<module>"): "Declares the `embed.db_path` key for `siftd config`; reads nothing.",
    ("embeddings/egress.py", "egress_notice_pending"): (
        "Where the first-egress disclosure flag is read when a caller names no index; every caller "
        "in src passes the index it resolved. Reads no vectors."
    ),
    ("embeddings/egress.py", "mark_egress_notified_default"): (
        "Where that flag is written when a caller names no index; every caller in src passes one."
    ),
}


def _names_the_configured_index(node: ast.AST, prose: frozenset[int]) -> str | None:
    if isinstance(node, ast.alias) and node.name == NAME:
        return NAME
    if isinstance(node, ast.Name) and node.id == NAME:
        return NAME
    if isinstance(node, ast.Attribute) and node.attr == NAME:
        return NAME
    text = literal_text(node) if id(node) not in prose else None
    return text if text in LITERALS else None


def _sites() -> set[tuple[str, str]]:
    return set(sites_by_function(_names_the_configured_index))


def test_every_site_naming_the_configured_index_is_declared():
    offenders = sorted(_sites() - set(SITES))
    assert not offenders, (
        f"{offenders} name the configured embeddings index directly. Resolve the index paired with "
        "the database you were given: `siftd.paths.resolve_embed_db(db)`, or "
        "`siftd.api.search.semantic_index(db)` to also ask whether embeddings are enabled. If this "
        "site truly belongs to the configured database alone, write why in SITES."
    )


def test_every_declared_site_still_names_it():
    stale = sorted(set(SITES) - _sites())
    assert not stale, f"drop {stale} from SITES: they no longer name the configured index"


def test_the_matcher_sees_each_spelling_and_skips_prose(monkeypatch):
    from architecture import support

    tree = ast.parse(
        "from siftd.paths import embeddings_db_path as default_index\n"
        "def by_module(): return paths.embeddings_db_path()\n"
        "def by_name(): return data_dir() / 'embeddings.db'\n"
        "def by_config(): return get_config('embed.db_path')\n"
        "def prose():\n    'embeddings.db'\n"
    )
    monkeypatch.setattr(support, "parsed_sources", lambda: [
        ("example.py", tree, frozenset(support.docstring_ids(tree))),
    ])
    assert _sites() == {
        ("example.py", "<module>"), ("example.py", "by_module"),
        ("example.py", "by_name"), ("example.py", "by_config"),
    }
