"""User-facing documentation surface stays indexed, link-valid, and faithful to the CLI.

Generated reference docs (`docs/reference/`) and per-folder READMEs are gated
by `./dev docs --check`. Hand-authored user docs (`README.md`, `docs/index.md`,
`docs/concepts/*.md`, `docs/guides/*.md`) sit outside that generator and drifted
silently when commands were renamed, removed, or added without updating the
front door.

This ratchet checks four structural properties across those user docs:

- **Indexed:** every concept and guide page is linked from `docs/index.md`, and
  every concept page is linked from `docs/concepts/index.md`.
- **Resolving links:** every relative Markdown link resolves to an existing
  file in the repository.
- **Real CLI commands:** every ``siftd <command>`` (and nested subcommand for
  branch commands like ``db``, ``config``, ``auth``) in shell code blocks and
  inline code exists in the CLI parser.
- **Commands table:** the ``## Commands`` table in ``README.md`` matches the
  public top-level commands registered in ``siftd.cli`` (excluding
  ``_PLUMBING``).
"""

import argparse
import re
from pathlib import Path

from architecture.support import REPO_ROOT

from siftd.cli import _PLUMBING, _build_parser

_CONCEPTS_DIR = REPO_ROOT / "docs" / "concepts"
_GUIDES_DIR = REPO_ROOT / "docs" / "guides"

_FENCE_RE = re.compile(r"```([^\n]*)\n(.*?)```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
_CMD_RE = re.compile(r"^(?:\$\s+)?siftd\s+(\S+)(?:\s+(\S+))?")
_SHELL_LANGS = frozenset({"", "bash", "sh", "shell", "console"})


def _user_doc_files() -> list[Path]:
    return [
        REPO_ROOT / "README.md",
        REPO_ROOT / "docs" / "index.md",
        *sorted(_CONCEPTS_DIR.glob("*.md")),
        *sorted(_GUIDES_DIR.glob("*.md")),
    ]


def _relative_link_targets(doc: Path) -> list[str]:
    text = _FENCE_RE.sub("", doc.read_text())
    targets = []
    for match in _LINK_RE.finditer(text):
        raw = match.group(1).strip().split()[0]
        if raw.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path_part = raw.split("#", 1)[0]
        if path_part:
            targets.append(path_part)
    return targets


def _resolved_links(doc: Path) -> set[Path]:
    return {(doc.parent / target).resolve() for target in _relative_link_targets(doc)}


def _parser_command_tree() -> dict[str, set[str]]:
    parser = _build_parser()
    tree: dict[str, set[str]] = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction) and isinstance(action.choices, dict):
            for name, subparser in action.choices.items():
                nested: set[str] = set()
                for sub_action in subparser._actions:
                    if isinstance(sub_action, argparse._SubParsersAction) and isinstance(sub_action.choices, dict):
                        nested.update(sub_action.choices.keys())
                tree[name] = nested
    return tree


def _is_concrete_token(token: str | None) -> bool:
    return bool(token) and not token.startswith(("-", "<", "[", "{", "\"", "'")) and bool(
        re.fullmatch(r"[a-z][a-z0-9-]*", token)
    )


def _cli_invocations(doc: Path) -> list[tuple[str, str | None, str]]:
    text = doc.read_text()
    invocations: list[tuple[str, str | None, str]] = []

    for match in _FENCE_RE.finditer(text):
        lang = match.group(1).strip().lower()
        if lang not in _SHELL_LANGS:
            continue
        for raw_line in match.group(2).splitlines():
            line = raw_line.strip()
            if cm := _CMD_RE.match(line):
                invocations.append((cm.group(1), cm.group(2), line))

    no_fences = _FENCE_RE.sub("", text)
    for match in _INLINE_CODE_RE.finditer(no_fences):
        snippet = match.group(1).strip()
        if cm := _CMD_RE.match(snippet):
            invocations.append((cm.group(1), cm.group(2), snippet))

    return invocations


def test_every_concept_and_guide_is_indexed():
    docs_index = REPO_ROOT / "docs" / "index.md"
    concepts_index = _CONCEPTS_DIR / "index.md"

    docs_index_links = _resolved_links(docs_index)
    concepts_index_links = _resolved_links(concepts_index)

    concepts = sorted(p for p in _CONCEPTS_DIR.glob("*.md") if p.name != "index.md")
    guides = sorted(_GUIDES_DIR.glob("*.md"))

    missing_from_docs_index = [
        p.relative_to(REPO_ROOT).as_posix()
        for p in [*concepts, *guides]
        if p.resolve() not in docs_index_links
    ]
    missing_from_concepts_index = [
        p.relative_to(REPO_ROOT).as_posix()
        for p in concepts
        if p.resolve() not in concepts_index_links
    ]

    assert not missing_from_docs_index, f"Unindexed user docs in docs/index.md: {missing_from_docs_index}"
    assert not missing_from_concepts_index, (
        f"Unindexed concept docs in docs/concepts/index.md: {missing_from_concepts_index}"
    )


def test_user_doc_relative_links_resolve():
    broken = []
    for doc in _user_doc_files():
        for target in _relative_link_targets(doc):
            if not (doc.parent / target).resolve().exists():
                broken.append(f"{doc.relative_to(REPO_ROOT)} -> {target}")
    assert not broken, f"Broken relative links in user docs: {broken}"


def test_user_doc_cli_commands_exist():
    tree = _parser_command_tree()
    bad = []

    for doc in _user_doc_files():
        rel = doc.relative_to(REPO_ROOT)
        for cmd, subcmd, snippet in _cli_invocations(doc):
            if not _is_concrete_token(cmd):
                continue
            if cmd not in tree:
                bad.append(f"{rel}: unknown command {cmd!r} in `{snippet}`")
                continue
            if tree[cmd] and _is_concrete_token(subcmd) and subcmd not in tree[cmd]:
                bad.append(f"{rel}: unknown subcommand '{cmd} {subcmd}' in `{snippet}`")

    assert not bad, f"Stale CLI commands in user docs: {bad}"


def test_readme_commands_table_matches_public_cli():
    readme = (REPO_ROOT / "README.md").read_text()
    match = re.search(r"^## Commands\s*\n(.*?)(?=^## |\Z)", readme, re.MULTILINE | re.DOTALL)
    assert match is not None, "README.md is missing a '## Commands' section"

    documented = set(re.findall(r"^\|\s*`([a-z][a-z0-9-]*)`\s*\|", match.group(1), re.MULTILINE))
    expected = set(_parser_command_tree()) - _PLUMBING

    missing = sorted(expected - documented)
    extra = sorted(documented - expected)
    assert documented == expected, (
        f"README.md ## Commands table drifted from public CLI (missing={missing}, extra={extra})"
    )
