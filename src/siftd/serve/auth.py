"""Authentication and authorization for siftd serve.

Authentication supports three modes:
- static_token: Compare against a configured secret (local dev/testing)
- OIDC: JWT validation against a configurable issuer's JWKS
- Introspection: RFC 7662 token introspection

When no auth_config is provided, middleware is not installed.

Authorization is the rest of this module. A server is one pool: whoever may read,
reads every conversation in it, and a group that needs privacy runs a server of
its own. The middleware turns a token's scopes (the names its ``scope_claims``
carry) into the four things a caller may do — read, tag, push, erase anybody's
— (:class:`ScopePolicy`, per app), and every route that reads or writes
conversations goes through :func:`owner_filter` — the one door — which refuses
who may not, by the route's :class:`Access` class. Whose a conversation is stands
on its row, to be read and filtered by. Who the caller is, for their own state
and for the record, is :func:`viewer` and :func:`actor_identity`.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from litestar.connection import ASGIConnection
from litestar.exceptions import ImproperlyConfiguredException, NotAuthorizedException, PermissionDeniedException
from litestar.middleware import AbstractAuthenticationMiddleware, AuthenticationResult

# JWKS cache lifetime, and the minimum interval between forced refetches (a
# forced refetch happens on an unknown-kid miss so IdP key rotation is picked up
# without waiting out the TTL — rate-limited so bogus-kid tokens can't hammer it).
_JWKS_CACHE_TTL_S = 3600
_JWKS_FORCE_REFETCH_MIN_S = 60

# The identity the middleware gives a request it let through without a token
# (``/static/*`` and ``no_auth`` routes). It is nobody and may do nothing, so
# no token may carry it (nor the empty identity) as its own.
ANONYMOUS = "anonymous"

# What a signed-in caller who may not read is told. They cannot mend it, so it says who can.
_READ_REFUSAL = (
    "You are signed in, but you may not read this server's conversations: your sign-in carries none of the "
    "scopes the server lets read. Ask its admin for one ([serve.auth] read_scopes lists them)"
)

# ``read_scopes`` set to this instead of a list: whoever can sign in reads everything.
EVERYONE = "everyone"

# The refusal a caller without the tagging permission gets. A server that names
# no annotate_scopes tags with write, so it refuses in write's words, as it did
# before tagging was a permission of its own.
_TAG_REFUSAL = "Insufficient scope for tagging"
_WRITE_REFUSAL = "Insufficient scope for write operation"

# The token claims a caller's scopes are read from when ``scope_claims`` is unset.
_SCOPE_CLAIMS = ("scope",)


def _names_nobody(sub: str) -> bool:
    """True for an identity no caller may hold: empty, or the token-less ``anonymous``."""
    return not sub or sub == ANONYMOUS


@dataclass(frozen=True)
class UserIdentity:
    """Authenticated user from token validation, and what the token permits.

    The token validators fill ``sub`` and ``scopes``; the middleware then sets
    the permissions from the app's :class:`ScopePolicy`, so an identity built
    any other way permits nothing.
    """

    sub: str  # subject / identity string
    scopes: frozenset[str] = frozenset()  # every name the policy's scope claims carry (ScopePolicy.scopes_in)
    may_write: bool = False  # push (and everything annotate permits)
    may_annotate: bool = False  # tag conversations, for a caller who may read them
    may_read: bool = False  # read every conversation on the server
    is_admin: bool = False  # erase any conversation on the server
    tag_refusal: str = _WRITE_REFUSAL  # what a refused tag write says (see ScopePolicy.grant)


@dataclass(frozen=True)
class ScopePolicy:
    """The ``[serve.auth]`` scope lists, and what a set of token scopes permits.

    A token's scopes are one set: every name its listed ``claims`` carry,
    pooled (:meth:`scopes_in`), so a role or group named like a scope grants
    it. Every list matches by exact membership in that set: no prefix,
    substring or pattern matching anywhere, and no claim weighs more than
    another. ``read`` has no default: a config says who reads, by scopes or by
    ``"everyone"`` (:func:`_readers`). Each other list left unset keeps the
    behaviour from before it existed: no ``annotate`` means tagging needs
    write; ``claims`` unset reads ``scope`` alone.
    """

    required: frozenset[str] = frozenset()  # all-of, for any access
    write: frozenset[str] = frozenset()  # any-of; empty means every caller may write
    annotate: frozenset[str] = frozenset()  # any-of; write satisfies it too
    read: frozenset[str] = frozenset()  # any-of; empty means nobody
    everyone_reads: bool = False  # whoever can sign in reads, whatever their scopes
    admin: frozenset[str] = frozenset()  # any-of; empty means nobody
    claims: tuple[str, ...] = _SCOPE_CLAIMS  # the token claims the scopes are read from

    @classmethod
    def from_config(cls, auth_config: dict) -> ScopePolicy:
        """The policy the table names; ValueError if a list is not a list of scope (or claim) names, or if the table
        does not say who reads."""
        read, everyone_reads = _readers(auth_config)
        return cls(
            required=_scope_names("required_scopes", auth_config.get("required_scopes", [])),
            write=_scope_names("write_scopes", auth_config.get("write_scopes", [])),
            annotate=_scope_names("annotate_scopes", auth_config.get("annotate_scopes", [])),
            read=read,
            everyone_reads=everyone_reads,
            admin=_scope_names("admin_scopes", auth_config.get("admin_scopes", [])),
            claims=_claim_names(auth_config.get("scope_claims", list(_SCOPE_CLAIMS))),
        )

    def scopes_in(self, token: Mapping[str, object]) -> frozenset[str]:
        """A token's scopes: every name the listed claims carry, pooled.

        ``token`` is the JWT payload or the introspection reply. Each listed
        claim is read as a scope claim is (:func:`_parse_scope_string`); one
        the token lacks, or of a shape that names nothing, adds nothing. Only
        the listed claims are read: with ``("roles",)`` the ``scope`` claim
        grants nothing.
        """
        return frozenset().union(*(_parse_scope_string(token.get(claim)) for claim in self.claims))

    @property
    def every_scope(self) -> frozenset[str]:
        """Every configured scope: what a static token holds.

        A static token is one shared secret for one identity, the operator's
        own, so it carries the whole policy: whatever the operator configured,
        that token may do.
        """
        return self.required | self.write | self.annotate | self.read | self.admin

    def grant(self, identity: UserIdentity) -> UserIdentity:
        """``identity`` with the permissions its scopes earn under this policy.

        A refused tag write names the missing permission: tagging when this
        policy lists annotate scopes, write when it does not (tagging is then
        write's, and the refusal reads as it always has).
        """
        may_write = not self.write or bool(identity.scopes & self.write)
        return UserIdentity(
            sub=identity.sub,
            scopes=identity.scopes,
            may_write=may_write,
            may_annotate=may_write or bool(identity.scopes & self.annotate),
            may_read=self.everyone_reads or bool(identity.scopes & self.read),
            is_admin=bool(identity.scopes & self.admin),
            tag_refusal=_TAG_REFUSAL if self.annotate else _WRITE_REFUSAL,
        )


def _scope_names(key: str, value: object) -> frozenset[str]:
    """A configured scope list as the set of the names it lists.

    Scopes match by exact name, so the list must hold single words: a bare
    string would otherwise be read as the set of its characters, and a name
    with a space in it could never match a token's scope.
    """
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(name, str) and name and not any(c.isspace() for c in name) for name in value
    ):
        raise ValueError(
            f'[serve.auth] {key} must be a list of scope names, one word each, as in ["siftd:write"]; got {value!r}',
        )
    return frozenset(value)


def _readers(auth_config: Mapping[str, object]) -> tuple[frozenset[str], bool]:
    """The configured ``read_scopes``: the scopes that let a caller read, or that everyone who signs in may.

    A server that upgrades from 0.17 has no such key, and must not start by showing people each other's
    conversations unannounced, nor by showing them nothing unexplained. So there is no default, and each refusal
    says what changed and what to write, to an admin who has read no changelog.
    """
    if "read_all_scopes" in auth_config:
        old = auth_config["read_all_scopes"]
        named = isinstance(old, list) and old and all(isinstance(name, str) for name in old)
        keep = f"read_scopes = {json.dumps(old if named else ['siftd:read'])}"
        raise ValueError(
            "[serve.auth] read_all_scopes is no longer a setting. Up to siftd 0.17 it named who read everyone's "
            "conversations, and everybody else who signed in read only their own. Now whoever may read reads every "
            f"conversation on this server, and nobody else reads any. In its place write {keep} to let in callers "
            f'with one of those scopes, or read_scopes = "{EVERYONE}" to let in whoever can sign in',
        )
    value = auth_config.get("read_scopes")
    if value == EVERYONE:
        return frozenset(), True
    if isinstance(value, list) and value:
        return _scope_names("read_scopes", value), False
    said = "does not say who may read" if value is None else f"has read_scopes = {value!r}, which names nobody"
    if isinstance(value, str) and value:
        said = f"has read_scopes = {value!r}, which is neither a list of scopes nor the word {EVERYONE!r}"
    raise ValueError(
        f"[serve.auth] {said}. Up to siftd 0.17 a caller who signed in read only their own conversations. Now whoever "
        "may read reads every conversation on this server, and siftd does not start until you have said who that is. "
        'Write read_scopes = ["siftd:read"], with the scopes of your own sign-in service, to let in callers with one '
        f'of them, or read_scopes = "{EVERYONE}" to let in whoever can sign in',
    )


def _claim_names(value: object) -> tuple[str, ...]:
    """The configured ``scope_claims``: the names of the token claims scopes are read from.

    An empty list would read no claim, so no caller could hold any scope; a
    bare string would be the set of its characters. Both are refused, as a
    malformed scope list is. Each name is a top-level claim, read as spelled,
    so a blank or space-padded name, or one holding a control or other
    unprintable character, is a typo that would silently match nothing:
    refused too. Inner spaces, dots and non-ASCII letters are kept as written.
    """
    if not isinstance(value, (list, tuple)) or not value or not all(_is_claim_name(name) for name in value):
        raise ValueError(
            f'[serve.auth] scope_claims must be a non-empty list of claim names, as in ["scope", "roles"] '
            f"(printable, with no leading or trailing space); got {value!r}",
        )
    return tuple(dict.fromkeys(value))


def _is_claim_name(name: object) -> bool:
    return isinstance(name, str) and bool(name) and name.isprintable() and name == name.strip()


class Access(StrEnum):
    """What a route does with conversations, which decides who may use it.

    Routes that touch no conversation data are not classed here; the exact
    route-to-class table is ``tests/architecture/test_serve_routes.py``.
    """

    READ = "read"  # reads of any conversation on the server
    ANNOTATE = "annotate"  # tag writes on any conversation on the server
    SYNC = "sync"  # push and pull: always the caller's own conversations
    ERASE = "erase"  # erase the caller's own conversations, or as an admin anybody's


def caller(request) -> UserIdentity | None:
    """The authenticated caller, or None when the server runs without auth.

    Without auth middleware Litestar refuses ``request.user``; a request built
    by hand in a test simply has no ``user``. Both mean auth is off.
    """
    try:
        return request.user
    except (AttributeError, ImproperlyConfiguredException):
        return None


def owner_filter(request, access: Access, requested: str | None = None) -> str | None:
    """The one door: refuses who may not come in, and answers whose conversations the client asked to filter by.

    - Auth off: everyone may do everything, and ``requested`` comes back as it is.
    - ``READ`` needs a caller who may read; ``ANNOTATE`` one who may read and
      tag, since nobody tags what they may not read. Anyone else gets a 403,
      before anything is looked up, so the refusal says nothing about what
      exists. Whoever comes in reaches every conversation: ``requested``, the
      ``owner`` of a route that takes one, is a filter like any other.
    - ``SYNC`` is always the caller's own identity: a device pushes and pulls
      as whoever it signed in as.
    - ``ERASE`` needs a caller who may read, as ``ANNOTATE`` does, and answers
      whose conversations they may erase: an admin's answer is None,
      everybody's; whoever may push gets their own identity, since what they
      may send they may take back.

    A caller with no identity of their own (``anonymous``, the identity the
    middleware gives a request it let through without a token, or an empty
    one) is refused, never shown everything. The validators refuse such
    tokens; this is the door's own guard.
    """
    who = caller(request)
    if who is None:
        return requested
    if _names_nobody(who.sub):
        raise PermissionDeniedException("Authentication required")
    if access is Access.SYNC:
        return who.sub
    if not who.may_read:
        raise PermissionDeniedException(_READ_REFUSAL)
    if access is Access.ERASE:
        if who.is_admin:
            return None
        if not who.may_write:
            raise PermissionDeniedException(_WRITE_REFUSAL)
        return who.sub
    if access is Access.ANNOTATE and not who.may_annotate:
        raise PermissionDeniedException(who.tag_refusal)
    return requested


def require_write(request) -> None:
    """403 unless the caller may write (push). A no-op when auth is off."""
    who = caller(request)
    if who is None:
        return
    if _names_nobody(who.sub):
        raise PermissionDeniedException("Authentication required for write operation")
    if not who.may_write:
        raise PermissionDeniedException(_WRITE_REFUSAL)


def viewer(request, requested: str | None = None) -> str | None:
    """Whose personal state a request reads and writes: pins, the search log, opened signals.

    The caller's own identity, never the owner filter: a caller who narrows
    the conversations with ``owner`` still pins, searches and opens as
    themselves. With auth off there is one user and the
    ``owner`` parameter is advisory, so personal state follows ``requested``
    as it always has.
    """
    who = caller(request)
    if who is None:
        return requested
    if _names_nobody(who.sub):
        raise PermissionDeniedException("Authentication required")
    return who.sub


def permissions(request) -> dict[str, object]:
    """What the caller may do, for a page to show the keys that work."""
    who = caller(request)
    if who is None:
        return {"tag": True, "erase": "any"}
    own = "own" if who.may_read and who.may_write else "none"
    return {"tag": who.may_read and who.may_annotate, "erase": "any" if who.may_read and who.is_admin else own}


def erased_by(request) -> str | None:
    """Who erases, for the record of it. None without sign-in, where nobody knows."""
    who = caller(request)
    return who.sub if who is not None else None


def actor_identity(request) -> str:
    """Who did it, for audit records: the caller's own identity, or ``anonymous``.

    Never the owner filter: a caller who tags another's conversation is
    recorded as themselves.
    """
    who = caller(request)
    return who.sub if who is not None else ANONYMOUS


def _token_identity(identity: object, claim: str) -> str:
    """The identity a token's claim names; 401 when it names nobody a caller may be.

    Missing or empty is refused rather than collapsed under a synthetic owner,
    which would conflate distinct subjects in ``conversation_owners``; and
    ``anonymous`` is the token-less caller's, which no token may claim.
    """
    if not isinstance(identity, str) or not identity:
        raise NotAuthorizedException(f"Token missing required identity claim: {claim!r}")
    if _names_nobody(identity):
        raise NotAuthorizedException(f"Token identity claim {claim!r} names a reserved identity")
    return identity


def _parse_scope_string(scope_value: object) -> frozenset[str]:
    """One scope claim's value, as the set of exact names the policy matches against.

    RFC 6749 spells scopes as one string delimited by spaces (SP only: a tab or
    any other whitespace is not a delimiter, and a name holding one matches no
    configured scope, which may hold none); some issuers send a list, as role
    and group claims usually are. A list keeps only its strings, each one whole
    name: an entry with a space in it is one name, which no configured scope
    can match, never the words it holds (a group called "no siftd:read-all"
    grants nothing). Any other value carries no scopes: the token is otherwise
    valid, and no scopes is the least it may do.
    """
    if isinstance(scope_value, str):
        return frozenset(name for name in scope_value.split(" ") if name)
    if isinstance(scope_value, list):
        return frozenset(name for name in scope_value if isinstance(name, str) and name)
    return frozenset()


def _jwks_origin_matches_issuer(jwks_uri: str, issuer: str) -> bool:
    """Return True when jwks_uri is on the same origin as the issuer.

    "Same origin" means scheme + host + port match exactly. We don't allow
    cross-origin JWKS even when both URIs share a parent domain: the issuer
    declares the trust boundary, and any redirection to a different host
    expands that boundary in a way an OIDC client cannot reason about.

    Returns False on any parsing failure — including malformed ports (which
    ``urlparse().port`` raises ``ValueError`` for on access, not at parse
    time) — so a hostile discovery document can't escape as a 500.
    """
    from urllib.parse import urlparse

    try:
        a = urlparse(jwks_uri)
        b = urlparse(issuer)
        if not a.scheme or not a.hostname:
            return False
        a_port = a.port or _default_port(a.scheme)
        b_port = b.port or _default_port(b.scheme)
    except (ValueError, Exception):
        return False
    return a.scheme == b.scheme and a.hostname == b.hostname and a_port == b_port


def _default_port(scheme: str) -> int:
    return 443 if scheme == "https" else 80


def _identity_from_introspection(body: dict, identity_claim: str, policy: ScopePolicy) -> UserIdentity:
    """Build a UserIdentity from an introspection response, fresh or cached.

    Mirrors the OIDC-path policy (:func:`_token_identity`): reject if the
    configured identity claim is missing, empty or reserved. The scopes are
    what ``policy``'s scope claims carry in the reply.
    """
    identity = body.get(identity_claim)
    if not isinstance(identity, str) or not identity:
        raise NotAuthorizedException(
            f"Introspection response missing identity claim: {identity_claim!r}",
        )
    return UserIdentity(
        sub=_token_identity(identity, identity_claim),
        scopes=policy.scopes_in(body),
    )


# The auth modes the server can validate. A non-empty serve.auth table must
# select exactly one of these; otherwise middleware installs but every request
# falls through to "No auth mode configured" (a fail-closed 401 on everything).
_AUTH_MODES = ("static_token", "issuer", "introspection_url")

# Who a static token is when ``[serve.auth] identity`` is unset.
_STATIC_IDENTITY = "local"


def validate_auth_config(auth_config: dict | None) -> None:
    """Startup preflight for the serve.auth table.

    Raises ValueError if the table is non-empty but names no recognized auth
    mode — turning a per-request, opaque "No auth mode configured" 401 into a
    loud, single boot-time error. A common cause is a stale ``delegation_token``
    (now a client-side ``[auth]`` key), so that case gets a targeted hint.

    Also refuses an issuer where siftd was installed without what checks its
    tokens (``siftd[serve]`` has it), a table that does not say who reads
    (:func:`_readers`), a scope list that is not a list of scope names
    (:func:`_scope_names`), a ``scope_claims`` that is not a non-empty list of claim names
    (:func:`_claim_names`), ``annotate_scopes`` without ``write_scopes`` (with
    no write scopes every caller may already push and tag, so the annotate
    list would grant nothing, silently), and a static token whose
    ``identity`` names nobody: its pushes and tags would be no one's, and
    ``anonymous`` is the token-less caller's.
    """
    if not auth_config:
        return  # empty/None → no middleware installed → nothing to validate
    if not any(auth_config.get(m) for m in _AUTH_MODES):
        hint = ""
        if auth_config.get("delegation_token"):
            hint = (
                " — `delegation_token` is a CLIENT key: set it under [auth].token, and "
                "for a shared secret set serve.auth.static_token to the same value"
            )
        raise ValueError(
            f"[serve.auth] is configured but names no auth mode (one of: {', '.join(_AUTH_MODES)}){hint}",
        )
    signs_in = "issuer" in auth_config and "static_token" not in auth_config
    if signs_in and not all(map(importlib.util.find_spec, ("jwt", "cryptography"))):
        raise ValueError(
            "[serve.auth] issuer: checking who signed in takes PyJWT and cryptography, and this siftd was installed "
            "without them. Install siftd[serve] in its place, with uv tool install 'siftd[serve]' say",
        )
    ScopePolicy.from_config(auth_config)
    if "static_token" in auth_config:
        identity = auth_config.get("identity", _STATIC_IDENTITY)
        if not isinstance(identity, str) or _names_nobody(identity):
            raise ValueError(
                f"[serve.auth] identity must name the static token's owner (the default is "
                f"{_STATIC_IDENTITY!r}); {identity!r} names nobody, so its pushes would be owned by "
                f"no one and its tags put on by no one",
            )
    if auth_config.get("annotate_scopes") and not auth_config.get("write_scopes"):
        raise ValueError(
            "[serve.auth] annotate_scopes is set without write_scopes: with write_scopes unset every "
            "caller may already push and tag, so annotate_scopes would grant nothing. Set write_scopes "
            "to the scopes that may push, or drop annotate_scopes",
        )


def create_auth_middleware(auth_config: dict) -> type[AbstractAuthenticationMiddleware]:
    """Create an auth middleware class bound to the given config.

    Uses a closure because AbstractAuthenticationMiddleware.__init__ doesn't
    accept custom kwargs. The scope policy rides on the class for the same
    reason, so each app's permissions are its own.
    """
    policy = ScopePolicy.from_config(auth_config)

    class SiftdAuthMiddleware(AbstractAuthenticationMiddleware):
        """Bearer token authentication middleware."""

        _config = auth_config
        _policy = policy
        _jwks_cache: object | None = None
        _jwks_fetched_at: float = 0
        # Keyed by sha256(token) (not the raw bearer) and size-capped, so a
        # long-running introspection server neither grows unbounded nor retains
        # plaintext tokens in memory.
        _introspection_cache: dict[str, tuple[dict, float]] = {}
        _introspection_cache_max: int = 1024

        async def authenticate_request(
            self,
            connection: ASGIConnection,
        ) -> AuthenticationResult:
            # Static assets and opt-out routes bypass auth
            path = connection.scope.get("path", "")
            if path.startswith("/static/"):
                return AuthenticationResult(user=UserIdentity(sub=ANONYMOUS), auth=None)

            handler = connection.scope.get("route_handler")
            if handler and getattr(handler, "opt", {}).get("no_auth"):
                return AuthenticationResult(user=UserIdentity(sub=ANONYMOUS), auth=None)

            auth_header = connection.headers.get("authorization", "")
            if not auth_header.startswith("Bearer "):
                raise NotAuthorizedException("Missing bearer token")

            token = auth_header[7:]

            if "static_token" in self._config:
                identity = self._validate_static(token)
            elif "issuer" in self._config:
                identity = await self._validate_oidc(token)
            elif "introspection_url" in self._config:
                identity = await self._validate_introspection(token)
            else:
                raise NotAuthorizedException("No auth mode configured")

            # Check required scopes (applies to all modes)
            required = self._policy.required
            if required and not required <= identity.scopes:
                missing = required - identity.scopes
                raise NotAuthorizedException(f"Missing required scopes: {', '.join(sorted(missing))}")

            return AuthenticationResult(user=self._policy.grant(identity), auth=token)

        def _validate_static(self, token: str) -> UserIdentity:
            """Compare token against a configured static secret."""
            import hmac

            expected = self._config["static_token"]
            # Resolve env: prefix
            if expected.startswith("env:"):
                import os

                expected = os.environ.get(expected[4:], "")

            if not expected:
                raise NotAuthorizedException("Static token is not configured (empty or missing env var)")
            if not hmac.compare_digest(token, expected):
                raise NotAuthorizedException("Invalid token")
            # Static tokens get all configured scopes (full access for dev).
            # validate_auth_config refused an identity that names nobody at boot.
            return UserIdentity(
                sub=_token_identity(self._config.get("identity", _STATIC_IDENTITY), "identity"),
                scopes=self._policy.every_scope,
            )

        async def _validate_oidc(self, token: str) -> UserIdentity:
            """Validate JWT against OIDC issuer's JWKS."""
            import jwt

            jwks = await self._get_jwks()
            identity_claim = self._config.get("identity_claim", "sub")
            audience = self._config.get("audience", "siftd")
            issuer = self._config["issuer"].rstrip("/")

            try:
                header = jwt.get_unverified_header(token)
                kid = header.get("kid")
                signing_key = self._signing_key_for_kid(jwks, kid)
                if signing_key is None:
                    # kid absent from the cached JWKS — the IdP may have rotated
                    # signing keys. Force one (rate-limited) refetch before
                    # rejecting, mirroring PyJWKClient.get_signing_key's
                    # refresh-and-retry-once. Without this, a rotation rejects
                    # every fresh token until the TTL lapses (a ~1h auth outage).
                    jwks = await self._get_jwks(force=True)
                    signing_key = self._signing_key_for_kid(jwks, kid)
                if signing_key is None:
                    raise NotAuthorizedException("No matching JWKS key for token")
                try:
                    payload = jwt.decode(
                        token,
                        signing_key.key,
                        algorithms=["RS256", "ES256"],
                        audience=audience,
                        # Validate `iss` ourselves below rather than via PyJWT's
                        # exact-string equality: some IdPs (e.g. Authentik) emit a
                        # trailing-slash issuer (`.../o/<slug>/`) while the configured
                        # issuer is rstripped for JWKS discovery. Compare normalized
                        # so a trailing slash on either side doesn't reject every token.
                        options={"require": ["exp", "iss", "aud"]},
                    )
                except TypeError as e:
                    logging.getLogger(__name__).debug("OIDC key/decode type error: %s", e)
                    raise NotAuthorizedException("Invalid token") from e
                token_iss = payload.get("iss")
                if not isinstance(token_iss, str) or token_iss.rstrip("/") != issuer:
                    # iss and the configured issuer are both non-secret. Log loudly:
                    # the client only sees a bare 401 and would otherwise retry-
                    # refresh in a loop, so a config mismatch is invisible without
                    # this. (The token's signature already validated above.)
                    logging.getLogger(__name__).warning(
                        "OIDC token iss %r does not match configured serve.auth.issuer %r",
                        token_iss,
                        issuer,
                    )
                    raise NotAuthorizedException("Token issuer mismatch")
                # Reject an identity claim that is missing, empty or reserved
                # (see _token_identity).
                return UserIdentity(
                    sub=_token_identity(payload.get(identity_claim), identity_claim),
                    scopes=self._policy.scopes_in(payload),
                )
            except jwt.PyJWTError as e:
                logging.getLogger(__name__).debug("OIDC token validation failed: %s", e)
                raise NotAuthorizedException("Invalid token") from e

        async def _validate_introspection(self, token: str) -> UserIdentity:
            """Validate token via RFC 7662 introspection endpoint."""
            import httpx

            now = time.time()
            cache_key = SiftdAuthMiddleware._cache_key(token)
            cached_entry = SiftdAuthMiddleware._introspection_cache.get(cache_key)
            if cached_entry is not None:
                cached, expires_at = cached_entry
                if now < expires_at:
                    identity_claim = self._config.get("identity_claim", "username")
                    return _identity_from_introspection(cached, identity_claim, self._policy)

            url = self._config["introspection_url"]
            client_id = self._config.get("client_id", "")
            client_secret = self._config.get("client_secret", "")

            # Resolve env: prefix on client_secret
            if client_secret.startswith("env:"):
                import os

                client_secret = os.environ.get(client_secret[4:], "")

            kwargs: dict = {"data": {"token": token}}
            if client_id:
                kwargs["auth"] = (client_id, client_secret)

            async with httpx.AsyncClient() as client:
                resp = await client.post(url, **kwargs)

            if resp.status_code != 200:
                raise NotAuthorizedException("Introspection request failed")

            body = resp.json()
            if not body.get("active", False):
                raise NotAuthorizedException("Token is not active")

            # Bound cache TTL by token exp claim — never cache past expiry
            cache_deadline = now + 60
            token_exp = body.get("exp")
            if isinstance(token_exp, (int, float)) and token_exp > 0:
                cache_deadline = min(cache_deadline, float(token_exp))
            self._store_introspection(cache_key, body, cache_deadline, now)
            identity_claim = self._config.get("identity_claim", "username")
            return _identity_from_introspection(body, identity_claim, self._policy)

        @staticmethod
        def _cache_key(token: str) -> str:
            """sha256 of the bearer — so plaintext tokens aren't kept as keys."""
            import hashlib

            return hashlib.sha256(token.encode()).hexdigest()

        @staticmethod
        def _store_introspection(key: str, body: dict, deadline: float, now: float) -> None:
            """Insert a cache entry, enforcing the size cap.

            When full and inserting a new key, drop expired entries first; if
            still at the cap, evict in insertion (roughly oldest-first) order.
            """
            cache = SiftdAuthMiddleware._introspection_cache
            cap = SiftdAuthMiddleware._introspection_cache_max
            if key not in cache and len(cache) >= cap:
                for expired in [k for k, (_, exp) in cache.items() if exp <= now]:
                    del cache[expired]
                while len(cache) >= cap:
                    cache.pop(next(iter(cache)))
            cache[key] = (body, deadline)

        @staticmethod
        def _signing_key_for_kid(jwks, kid):
            """Return the JWKS key matching ``kid``, or None (exact match only)."""
            return next((k for k in jwks.keys if k.key_id == kid), None)

        async def _get_jwks(self, *, force: bool = False):
            """Fetch and cache JWKS from OIDC issuer.

            ``force=True`` bypasses the TTL to pick up a freshly-rotated signing
            key on an unknown-kid miss, but is itself rate-limited
            (``_JWKS_FORCE_REFETCH_MIN_S``) so a flood of bogus-kid tokens can't
            hammer the JWKS endpoint.

            The discovered ``jwks_uri`` must live under the configured issuer's
            origin (scheme + host[:port]); otherwise a compromised or misconfigured
            issuer endpoint could redirect us to an attacker-controlled JWKS, and
            issuer-claim validation on the JWT wouldn't help because the attacker
            could mint tokens with the configured ``iss`` value.
            """
            import httpx
            import jwt

            now = time.time()
            if SiftdAuthMiddleware._jwks_cache is not None:
                age = now - SiftdAuthMiddleware._jwks_fetched_at
                if not force and age < _JWKS_CACHE_TTL_S:
                    return SiftdAuthMiddleware._jwks_cache
                if force and age < _JWKS_FORCE_REFETCH_MIN_S:
                    return SiftdAuthMiddleware._jwks_cache

            issuer = self._config["issuer"].rstrip("/")
            jwks_url = self._config.get("jwks_url")

            if not jwks_url:
                async with httpx.AsyncClient() as client:
                    disco = await client.get(f"{issuer}/.well-known/openid-configuration")
                    jwks_url = disco.json()["jwks_uri"]
                if not _jwks_origin_matches_issuer(jwks_url, issuer):
                    raise NotAuthorizedException(
                        "Discovered jwks_uri origin does not match issuer",
                    )

            async with httpx.AsyncClient() as client:
                resp = await client.get(jwks_url)

            SiftdAuthMiddleware._jwks_cache = jwt.PyJWKSet.from_dict(resp.json())
            SiftdAuthMiddleware._jwks_fetched_at = now
            return SiftdAuthMiddleware._jwks_cache

    return SiftdAuthMiddleware
