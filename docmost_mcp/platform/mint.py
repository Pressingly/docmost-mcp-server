"""Per-user Docmost tokens, minted from the caller's own mPass sign-in.

The mint is one request, on a fresh httpx client of its own and Docmost's
internal URL::

    POST {internal}/api/mpass/mcp/token
    X-Docmost-Mcp-Mint-Secret: <DOCMOST_MCP_MINT_SECRET>
    X-Auth-Request-Access-Token: <raw Cognito access token>
    {"idToken": ..., "scope": "read" | "read write"}

Both tokens come from the same Cognito token response, which the OAuth
provider keeps for this MCP session (:mod:`.cognito`). The access token rides
in the header oauth2-proxy uses on the browser path, as outline-mcp and
zammad-mcp forward it on their bootstrap calls; this is the only request that
carries it. Docmost verifies both against the pool's JWKS, checks that they
name the same subject, applies its corporate-ID gate to the access token
(refusing with 403 when it is missing or invalid), finds the Docmost user already linked
to that subject (it never creates one: an unlinked user is told to open
Docmost once in a browser), and answers with a Bearer token whose lifetime is
capped by ``DOCMOST_MCP_TOKEN_TTL`` and by both tokens' ``exp``. The mint
secret is the only credential this server holds; the steady-state client
refuses to send it.

Minting again revokes the user's previous Docmost MCP token, so there is one
cached token per user (keyed on ``sha256(cognito:username)``), minted under a
per-user lock, and a new one is minted only when:

- there is none, or it is within a minute of its expiry;
- Docmost rejected it with a 401 (once; a token another request already
  replaced is reused instead);
- the caller's upstream access token was issued after the one the cached
  token came from, i.e. the MCP session refreshed its mPass tokens. A merely
  *different* upstream token is not enough: two MCP clients of one user each
  hold their own pair, and re-minting on every difference would have them
  revoke each other's token forever.

The cache entry is Fernet-encrypted under the deployment namespace and lives
exactly as long as the token. Every mint and refusal writes one
``docmost_mcp.audit`` line, with the identity hash and never the token.

Synthetic identities are refused before any request. Every other failure
fails closed: there is no fallback to another token.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken

from docmost_mcp.client.errors import DocmostError, DocmostTransportError, error_detail
from docmost_mcp.client.http import MINT_SECRET_HEADER, USER_AGENT, cookieless_jar, is_valid_token
from docmost_mcp.platform.ceiling import (
    CeilingError,
    ScopeNarrower,
    narrow_scopes,
    requested_scopes,
    validate_granted,
    validate_request,
)
from docmost_mcp.platform.identity import Identity
from docmost_mcp.platform.storage import KeyValue
from docmost_mcp.tiers import Tier, tier_for

logger = logging.getLogger(__name__)
audit = logging.getLogger("docmost_mcp.audit")

MINT_PATH = "/mpass/mcp/token"
EXPIRY_MARGIN_SECONDS = 60
# Refresh the upstream Cognito pair before the minted token enters its last minute, so a mint always has room.
UPSTREAM_REFRESH_LEAD_SECONDS = 2 * EXPIRY_MARGIN_SECONDS
CACHE_KEY_PREFIX = "docmost-mcp:token:v1:"
CACHE_SALT = "docmost-mcp-token-cache"
DEFAULT_NAMESPACE = "local"
MIN_MINT_SECRET_LENGTH = 32
MINT_SECRET_PLACEHOLDER_PREFIX = "CHANGE_ME"
ACCESS_TOKEN_HEADER = "X-Auth-Request-Access-Token"
SIGN_IN_REFUSALS = frozenset({"invalid_id_token", "invalid_access_token", "token_subject_mismatch"})
ACCESS_TOKEN_MISSING = "missing_access_token"

Clock = Callable[[], float]


def mint_secret_problem(secret: str) -> str | None:
    """Why Docmost would refuse ``secret``, matching its own rule; ``None`` when it is usable."""
    if not secret:
        return "unset"
    if secret.startswith(MINT_SECRET_PLACEHOLDER_PREFIX):
        return "a placeholder"
    if not (secret.isascii() and secret.isprintable()):
        return "not printable ASCII"
    if len(secret) < MIN_MINT_SECRET_LENGTH:
        return f"shorter than {MIN_MINT_SECRET_LENGTH} characters"
    return None


class SyntheticIdentityError(DocmostError):
    def __init__(self) -> None:
        super().__init__(
            "your account has no verified email address yet; verify your email in the portal first, "
            "then reconnect this MCP server"
        )


class MissingSignInError(DocmostError):
    def __init__(self) -> None:
        super().__init__("this MCP session holds no mPass id_token and access token; reconnect and sign in again")


class MintError(DocmostError):
    """Docmost did not hand out a usable token."""


class MintUnavailableError(MintError):
    def __init__(self) -> None:
        super().__init__(
            "Docmost's MCP token endpoint is not enabled (HTTP 404); an operator must set DOCMOST_MCP_MINT_SECRET "
            "and the DOCMOST_MCP_* verifier settings on Docmost"
        )


class MintSecretRejectedError(MintError):
    def __init__(self) -> None:
        super().__init__(
            "Docmost refused this server's mint secret (HTTP 401); an operator must make DOCMOST_MCP_MINT_SECRET "
            "match on both sides"
        )


class SignInRejectedError(MintError):
    def __init__(self, reason: str) -> None:
        super().__init__(
            f"Docmost could not verify your mPass sign-in ({reason}); disconnect and reconnect this MCP server"
        )


class AccessTokenStrippedError(MintError):
    def __init__(self) -> None:
        super().__init__(
            "Docmost received no mPass access token with the mint (HTTP 403: missing_access_token); an operator must "
            "point DOCMOST_INTERNAL_BASE_URL at Docmost directly, not through a proxy that strips X-Auth-Request-*"
        )


class AccountRefusedError(MintError):
    """HTTP 403 from the mint: no linked Docmost account, an inactive one, or the corporate-ID gate."""


class TokenCacheError(DocmostError):
    """The token cache could not be read or written; the request fails closed."""


def issued_at(access_token: str | None) -> float | None:
    """The upstream access token's ``iat``, read without verification: it comes from this server's own store."""
    if not access_token:
        return None
    try:
        value = jwt.decode(access_token, options={"verify_signature": False}).get("iat")
    except jwt.PyJWTError:
        return None
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


@dataclass(frozen=True)
class MintedToken:
    token: str = field(repr=False)
    scopes: frozenset[str]
    tier: Tier
    expires_at: float
    source_issued_at: float | None = None

    def usable(self, now: float) -> bool:
        return now < self.expires_at - EXPIRY_MARGIN_SECONDS

    def alive(self, now: float) -> bool:
        return now < self.expires_at

    def not_older_than(self, identity: Identity) -> bool:
        """Minted from the caller's upstream tokens or newer ones, so a mint from the caller's could not outlive it."""
        current = issued_at(identity.access_token)
        return current is not None and self.source_issued_at is not None and current <= self.source_issued_at

    def worth_keeping(self, identity: Identity, now: float) -> bool:
        """Usable, or in its last minute with nothing newer to mint from: re-minting would only revoke it."""
        if self.superseded_by(identity):
            return False
        return self.usable(now) or (self.alive(now) and self.not_older_than(identity))

    def superseded_by(self, identity: Identity) -> bool:
        """The caller's upstream tokens were issued after the ones this token came from: a refresh happened."""
        current = issued_at(identity.access_token)
        return current is not None and self.source_issued_at is not None and current > self.source_issued_at

    def to_json(self) -> str:
        return json.dumps(
            {
                "token": self.token,
                "scopes": sorted(self.scopes),
                "tier": self.tier.name.lower(),
                "expires_at": self.expires_at,
                "source_issued_at": self.source_issued_at,
            }
        )

    @classmethod
    def from_json(cls, raw: str) -> MintedToken:
        data = json.loads(raw)
        source = data.get("source_issued_at")
        return cls(
            token=str(data["token"]),
            scopes=frozenset(data["scopes"]),
            tier=Tier[str(data["tier"]).upper()],
            expires_at=float(data["expires_at"]),
            source_issued_at=float(source) if source is not None else None,
        )


class TokenCache:
    """Minted tokens under one deployment's namespace, Fernet-encrypted, each kept exactly as long as it lives."""

    def __init__(self, store: KeyValue, fernet: Fernet, *, namespace: str = DEFAULT_NAMESPACE) -> None:
        self._store = store
        self._fernet = fernet
        self._namespace = namespace

    def token_key(self, identity_key: str) -> str:
        return f"{CACHE_KEY_PREFIX}{self._namespace}:{identity_key}"

    async def load(self, identity_key: str) -> MintedToken | None:
        try:
            raw = await self._store.get(self.token_key(identity_key))
        except Exception as exc:
            raise TokenCacheError("the Docmost token cache is unavailable; try again shortly") from exc
        return self._decode(raw)

    def _decode(self, raw: str | None) -> MintedToken | None:
        if not raw:
            return None
        try:
            return MintedToken.from_json(self._fernet.decrypt(raw.encode()).decode())
        except (InvalidToken, ValueError, KeyError, TypeError):
            logger.warning("discarding an unreadable token cache entry; minting a new token")
            return None

    async def put(self, identity_key: str, minted: MintedToken, now: float) -> None:
        value = self._fernet.encrypt(minted.to_json().encode()).decode()
        try:
            await self._store.set(self.token_key(identity_key), value, max(1, int(minted.expires_at - now)))
        except Exception as exc:
            raise TokenCacheError("the Docmost token cache is unavailable; try again shortly") from exc

    async def drop(self, identity_key: str) -> None:
        try:
            await self._store.delete(self.token_key(identity_key))
        except Exception:
            logger.warning("could not drop a token cache entry", exc_info=True)


@dataclass(frozen=True)
class Grant:
    token: str = field(repr=False)
    expires_in: int
    scope: str


def _body(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError as exc:
        raise MintError(
            f"Docmost answered the mint with something other than JSON (HTTP {response.status_code})"
        ) from exc
    if not isinstance(body, dict):
        raise MintError("Docmost answered the mint with an unexpected shape")
    return body


def mint_error(response: httpx.Response) -> DocmostError:
    """Name the refusal: endpoint off, wrong secret, a sign-in Docmost could not verify, or a refused account."""
    detail = error_detail(response)
    status = response.status_code
    if status == 404:
        return MintUnavailableError()
    reason = detail.strip().lower()
    if status in (401, 403) and reason in SIGN_IN_REFUSALS:
        return SignInRejectedError(reason)
    if status == 401:
        return MintSecretRejectedError()
    if status == 403:
        return AccessTokenStrippedError() if reason == ACCESS_TOKEN_MISSING else AccountRefusedError(detail)
    if status == 503:
        return MintError("Docmost could not reach the mPass signing keys (HTTP 503); try again shortly")
    return MintError(f"Docmost refused to mint a token (HTTP {status}: {detail})")


def parse_grant(body: dict[str, Any]) -> Grant:
    token, expires_in, scope = body.get("access_token"), body.get("expires_in"), body.get("scope")
    if not isinstance(token, str) or not token or not is_valid_token(token):
        raise MintError("Docmost minted a token but did not return a usable value")
    if isinstance(expires_in, bool) or not isinstance(expires_in, int) or expires_in <= 0:
        raise MintError("Docmost minted a token without a usable lifetime")
    if body.get("token_type", "Bearer") != "Bearer" or not isinstance(scope, str):
        raise MintError("Docmost minted a token of an unexpected type")
    return Grant(token=token, expires_in=expires_in, scope=scope)


class MintEndpoint:
    """``POST {internal}/api/mpass/mcp/token``, each call on a fresh, cookieless client of its own."""

    def __init__(
        self,
        api_base_url: str,
        *,
        mint_secret: str,
        timeout: httpx.Timeout,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = api_base_url.rstrip("/")
        self._mint_secret = mint_secret
        self._timeout = timeout
        self._transport = transport

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[httpx.AsyncClient]:
        async with httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout,
            transport=self._transport,
            cookies=cookieless_jar(),
            follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
        ) as client:
            yield client

    async def mint(self, *, id_token: str, access_token: str, scope: str) -> Grant:
        body = {"idToken": id_token, "scope": scope}
        headers = {MINT_SECRET_HEADER: self._mint_secret, ACCESS_TOKEN_HEADER: access_token}
        try:
            async with self._client() as client:
                response = await client.post(MINT_PATH, json=body, headers=headers)
        except httpx.TransportError as exc:
            raise DocmostTransportError(f"could not reach Docmost to mint a token ({type(exc).__name__})") from exc
        if not response.is_success:
            raise mint_error(response)
        return parse_grant(_body(response))


class KeyedLocks:
    """One asyncio lock per key, dropped once nobody holds or waits on it."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._users: dict[str, int] = {}

    def __len__(self) -> int:
        return len(self._locks)

    @asynccontextmanager
    async def hold(self, key: str) -> AsyncIterator[None]:
        lock = self._locks.setdefault(key, asyncio.Lock())
        self._users[key] = self._users.get(key, 0) + 1
        try:
            async with lock:
                yield
        finally:
            self._users[key] -= 1
            if not self._users[key]:
                del self._users[key]
                del self._locks[key]


def _audit(event: str, identity: Identity, minted: MintedToken | None = None, **details: Any) -> None:
    """One JSON line per token decision: the identity hash, never the email, the subject or the token."""
    entry: dict[str, Any] = {"event": f"token.{event}", "identity": identity.short_key, **details}
    if minted is not None:
        entry.update(tier=minted.tier.name.lower(), scopes=sorted(minted.scopes))
    audit.info(json.dumps(entry, sort_keys=True))


class TokenMinter:
    def __init__(
        self,
        endpoint: MintEndpoint,
        cache: TokenCache,
        *,
        scope: str,
        default_email_domain: str | None,
        narrow: ScopeNarrower = narrow_scopes,
        clock: Clock = time.time,
    ) -> None:
        self._endpoint = endpoint
        self._cache = cache
        self._scope = scope
        self._default_email_domain = default_email_domain
        self._narrow = narrow
        self._clock = clock
        self._locks = KeyedLocks()

    @property
    def lock_count(self) -> int:
        return len(self._locks)

    def _refuse_synthetic(self, identity: Identity) -> None:
        if identity.is_synthetic(self._default_email_domain):
            _audit("refused", identity, reason="synthetic_identity")
            raise SyntheticIdentityError()

    def _ready(self, cached: MintedToken | None, identity: Identity) -> bool:
        return cached is not None and cached.worth_keeping(identity, self._clock())

    async def token_for(self, identity: Identity) -> MintedToken:
        """The cached token, or a new one when there is none, it is about to expire, or a refresh superseded it."""
        self._refuse_synthetic(identity)
        cached = await self._cache.load(identity.key)
        if self._ready(cached, identity):
            return cached
        async with self._locks.hold(identity.key):
            cached = await self._cache.load(identity.key)
            if self._ready(cached, identity):
                return cached
            reason = "first" if cached is None else ("refreshed" if cached.usable(self._clock()) else "expired")
            return await self._mint(identity, reason=reason)

    async def renew(self, identity: Identity, rejected_token: str) -> MintedToken:
        """After a 401: mint a replacement, unless another request already has."""
        self._refuse_synthetic(identity)
        async with self._locks.hold(identity.key):
            cached = await self._cache.load(identity.key)
            if cached is not None and cached.token != rejected_token and cached.worth_keeping(identity, self._clock()):
                _audit("renew_reused", identity, cached)
                return cached
            await self._cache.drop(identity.key)
            return await self._mint(identity, reason="rejected")

    def _scope_for(self, identity: Identity) -> tuple[str, frozenset[str]]:
        scopes = requested_scopes(self._scope, identity.claims, self._narrow)
        return validate_request(scopes), scopes

    async def _mint(self, identity: Identity, *, reason: str) -> MintedToken:
        id_token, access_token = identity.id_token, identity.access_token
        if not id_token or not access_token:
            _audit("denied", identity, reason="missing_sign_in")
            raise MissingSignInError()
        try:
            scope, requested = self._scope_for(identity)
        except CeilingError as error:
            _audit("denied", identity, reason="empty_scope")
            raise MintError(str(error)) from error
        try:
            grant = await self._endpoint.mint(id_token=id_token, access_token=access_token, scope=scope)
            granted = validate_granted(grant.scope, requested)
        except CeilingError as error:
            await self._cache.drop(identity.key)
            _audit("denied", identity, reason="scope_ceiling")
            raise MintError(str(error)) from error
        except DocmostError as error:
            await self._cache.drop(identity.key)
            _audit("denied", identity, reason=type(error).__name__)
            raise
        now = self._clock()
        minted = MintedToken(
            token=grant.token,
            scopes=granted,
            tier=tier_for(granted),
            expires_at=now + grant.expires_in,
            source_issued_at=issued_at(access_token),
        )
        await self._cache.put(identity.key, minted, now)
        _audit("minted", identity, minted, reason=reason, expires_in=grant.expires_in)
        return minted
