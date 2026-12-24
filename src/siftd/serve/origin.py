"""Which requests a server without sign-in answers.

A browser lets every page it has open send requests to ``localhost`` and to
the machines around it. The page needs no permission for that, only to read the
answer, and a tag, a pin or a push has done its work by the time it is refused
the answer. With sign-in such a request comes without a token. Without it,
nothing else tells it from the person's own. So a request has to say two
things, and both are what the browser says, not the page:

- by which name it found the server. Whoever owns a name can point it at
  127.0.0.1 ("DNS rebinding"), and to the browser this server is then their own
  site, whose answers their page may read.
- whose page sent it, when it changes something, or when that page loads the
  answer into itself. A link to siftd still opens.

This is no sign-in: a program that is not a browser says what it likes, and is
answered as before.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Collection, Mapping

_READS = frozenset({"GET", "HEAD", "OPTIONS"})
_NAME = r"[a-z0-9_.-]+"
_HOST = re.compile(rf"(?P<name>{_NAME}|\[[0-9a-f:.]+\])(:[0-9]*)?", re.IGNORECASE)


def _plain(name: str) -> str:
    return name.strip("[]").rstrip(".").lower()


def _is_address(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def _name_in(host: str) -> str | None:
    """The name a ``Host`` gives, without its port; None when it gives none."""
    found = _HOST.fullmatch(host)
    return _plain(found["name"]) if found else None


def _is_ours(name: str, names: Collection[str]) -> bool:
    """Whether a site cannot have pointed ``name`` here.

    Nobody can do that to loopback's own names, to an address, or to one of
    the server's ``names``.
    """
    return name == "localhost" or name.endswith(".localhost") or _is_address(name) or name in map(_plain, names)


def _is_own_page(host: str, headers: Mapping[str, str]) -> bool:
    """Whether the server's own page sent this, or no page at all.

    Newer browsers say it in ``Sec-Fetch-Site``, but leave that out over plain
    http to anything but loopback. ``Origin`` is there on every request that
    can change something.
    """
    if site := headers.get("sec-fetch-site"):
        return site in ("same-origin", "none")
    origin = headers.get("origin")
    return origin is None or origin.partition("://")[2].lower() == host.lower()


def _is_part_of_another_page(headers: Mapping[str, str]) -> bool:
    """Whether another site's page loads this for itself: a picture, a script, a frame, a ``fetch``.

    The browser keeps the answer from that page, but making it can cost much,
    and one page can ask for it many times over. A link that a person follows is
    a ``document`` of its own. A browser that says neither, as over plain http,
    is not told apart here.
    """
    return headers.get("sec-fetch-site") in ("cross-site", "same-site") and headers.get("sec-fetch-dest") != "document"


def refusal(method: str, headers: Mapping[str, str], names: Collection[str] | None) -> str | None:
    """Why a request is not answered, or None when it is.

    ``headers`` are looked up by their lower-case names. ``names`` are the
    server's own; with None, the name it was asked by is not looked at.
    """
    host = headers.get("host", "")
    if names is not None:
        name = _name_in(host)
        if name is None:
            return "this siftd serve has no sign-in, so it answers only to names it knows, and this request gives none"
        if not _is_ours(name, names):
            return (
                "this siftd serve has no sign-in, so it answers only to names it knows, "
                f"and {name[:253]!r} is not one. "
                "If that is a name of this server, put it into hosts under [serve] in the config.toml on its machine, "
                f'as in hosts = ["{name[:253]}"], and start it again'
            )
    if _is_part_of_another_page(headers):
        return "this siftd serve has no sign-in, so a page of another site may link to it and load nothing of it"
    if method not in _READS and not _is_own_page(host, headers):
        return (
            "this siftd serve has no sign-in, so a page of another site may change nothing on it. "
            "If this was its own page, a proxy in between has to pass on the Host it was asked for"
        )
    return None


def configured_hosts(value: object) -> tuple[str, ...]:
    """The names ``serve.hosts`` lists; ValueError if it is not a list of names.

    An address with ``http://`` or a port, a pattern, or a bare string (read as
    its characters) would match no request, silently.
    """
    if value is None:
        return ()
    names = value if isinstance(value, (list, tuple)) else [None]
    hosts = tuple(n for n in names if isinstance(n, str) and (re.fullmatch(_NAME, n, re.IGNORECASE) or _is_address(n)))
    if len(hosts) < len(names):
        raise ValueError(
            "[serve] hosts must be a list of the names this server is reached by, without http:// or a port, "
            f'as in ["siftd.lan"]; got {value!r}',
        )
    return hosts
