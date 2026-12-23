"""Which requests a server without sign-in answers.

A browser lets every page it has open send requests to ``localhost`` and to the machines around it. With a sign-in
such a request comes without a token. Without one, nothing else tells it from the person's own, and an erasure needs
no more than to arrive. So the request has to say whose page sent it, and by which name it found the server.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Collection, Mapping

_READS = frozenset({"GET", "HEAD", "OPTIONS"})
_HOST = re.compile(r"(\[[0-9a-f:.]+\]|[^\[\]:@/?#\\\s]+)(:[0-9]*)?\Z", re.IGNORECASE)


def _is_ours(host: str, names: Collection[str]) -> bool:
    """Whether a site cannot have pointed the name in ``host`` here: anybody's name can be made to lead to 127.0.0.1,
    but not loopback's own, an address, or one of the server's ``names``."""
    if not (found := _HOST.match(host)):
        return False
    name = found[1].strip("[]").rstrip(".").lower()
    if name == "localhost" or name.endswith(".localhost") or name in {n.rstrip(".").lower() for n in names}:
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def _is_own_page(host: str, headers: Mapping[str, str]) -> bool:
    """Whether the server's own page sent this, or no page: a browser says which, in one header or the other."""
    if site := headers.get("sec-fetch-site"):
        return site in ("same-origin", "none")
    origin = headers.get("origin")
    return origin is None or origin.partition("://")[2].lower() == host.lower()


def refusal(method: str, headers: Mapping[str, str], names: Collection[str] | None) -> str | None:
    """Why a request is not answered, or None. ``headers`` go by lower-case names. ``names`` are the server's; without
    them, what it is called is not looked at."""
    host = headers.get("host", "")
    if names is not None and not _is_ours(host, names):
        return (
            f"this siftd has no sign-in, so it answers only to names that it knows. If {host!r:.200} is one of them, "
            "add it to `hosts` under [serve] in config.toml"
        )
    if method not in _READS and not _is_own_page(host, headers):
        return "a page of another site may change nothing here"
    return None
