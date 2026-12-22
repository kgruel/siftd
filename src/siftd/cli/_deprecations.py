"""Where the CLI shows the deprecations ``siftd.api.compat`` records.

``notices(args)`` answers which deprecated surface one invocation used, and ``main``
prints them before the command runs, so a long-running or failing command shows them
too. They go to stderr: a piped stdout or a ``--json`` payload stays clean.
Some commands show what only they can see: ``cmd_ingest`` a custom adapter that was
loaded, ``cmd_serve`` a server started without ``--ui``, and the ``db`` sync commands
a remote that is not HTTP.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from siftd.api import compat
from siftd.output import status


def deprecated_help(text: str) -> str:
    """``text`` with the deprecation a ``--help`` reader needs."""
    return f"{text} (deprecated, removed in {compat.REBUILD_REMOVAL})"


class _Recorded(argparse.Action):
    """Records the option on the namespace when it is given, whatever its value.

    Comparing the value with the default would miss ``--lambda 0.7``, which breaks
    in the removal version like any other use.
    """

    def __init__(self, option_strings: list[str], dest: str, **kwargs: Any) -> None:
        kwargs["help"] = deprecated_help(kwargs["help"])
        super().__init__(option_strings, dest, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None) -> None:
        super().__call__(parser, namespace, values, option_string)
        used = getattr(namespace, "deprecated_options", ())
        namespace.deprecated_options = (*used, self.option_strings[0])


class DeprecatedStore(_Recorded, argparse._StoreAction):
    """``action="store"`` for a deprecated option."""


class DeprecatedStoreTrue(_Recorded, argparse._StoreTrueAction):
    """``action="store_true"`` for a deprecated option."""


def _format_notice(name: str) -> compat.SurfaceDeprecation | None:
    from siftd.output.format_registry import load_all_formats

    origin = {plugin.name: plugin.origin for plugin in load_all_formats()}.get(name)
    if origin in (None, "builtin"):
        return compat.HTML_FORMAT if name == "html" else None
    return compat.custom_formatter(name)


def notices(args: argparse.Namespace) -> list[compat.SurfaceDeprecation]:
    """Every deprecated surface this invocation used."""
    command = getattr(args, "command", None)
    found = [compat.DEPRECATED_COMMANDS.get(command or "")]
    if command == "install":
        found.append(compat.DEPRECATED_INSTALLS.get(args.extra or ""))
    if command == "db":
        found.append(compat.DEPRECATED_DB_COMMANDS.get(args.db_command or ""))
        # The stderr of an SSH push's far end becomes the client's error text.
        if sys.stderr.isatty():
            found.append(compat.SSH_FAR_END.get(args.db_command or ""))
    if options := dict.fromkeys(getattr(args, "deprecated_options", ())):
        found.append(
            compat.SurfaceDeprecation(f"'siftd {command} {' '.join(options)}'", compat.SEARCH_TUNING_HINT)
        )
    if name := getattr(args, "format", None):
        found.append(_format_notice(name))
    return [notice for notice in found if notice is not None]


def show(notice: compat.SurfaceDeprecation) -> None:
    status.warning(notice.message(), hint=notice.hint)
