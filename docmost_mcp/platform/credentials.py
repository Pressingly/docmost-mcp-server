"""Platform-mode credentials, token renewal and the fail-closed tier resolver.

- :class:`MintedCredentialProvider` implements
  :class:`docmost_mcp.credentials.CredentialProvider` with the caller's minted
  token. ``identity`` is ``sha256(cognito:username)[:16]``, stable across
  re-mints, so a confirmation survives a token change.
- :meth:`MintedCredentialProvider.on_rejected` is the steady-state client's
  ``on_rejected`` hook: a 401 re-mints once and the client retries with the
  new token. A 403 is Docmost's own permission answer and is returned as is.
- :func:`platform_tier_resolver` decides tool visibility. Unlike community
  mode it fails closed: no identity, a mint error or any exception yields
  ``Tier.NONE``, which leaves only the tier-free tool (``get_me``) visible so
  the caller can still read why. Results are memoised per identity for 60
  seconds, so a ``tools/list`` costs one lookup, not one per tool.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from fastmcp.server.auth import AccessToken

from docmost_mcp.client.errors import AuthError, DocmostAPIError, MissingTokenError
from docmost_mcp.credentials.base import DocmostCredential, Profile, ProfileMemo
from docmost_mcp.platform.identity import Identity, current_identity, identity_for
from docmost_mcp.platform.mint import MintedToken, TokenMinter
from docmost_mcp.tiers import Tier, TierResolver

logger = logging.getLogger(__name__)

TIER_MEMO_SECONDS = 60.0

IdentitySource = Callable[[], Identity | None]
TokenIdentity = Callable[[AccessToken | None], Identity | None]


def _credential(identity: Identity, minted: MintedToken) -> DocmostCredential:
    return DocmostCredential(token=minted.token, identity=identity.short_key, tier=minted.tier, scopes=minted.scopes)


class MintedCredentialProvider:
    def __init__(self, minter: TokenMinter, *, identity_source: IdentitySource = current_identity) -> None:
        self._minter = minter
        self._identity_source = identity_source

    def _identity(self) -> Identity:
        identity = self._identity_source()
        if identity is None:
            raise MissingTokenError("this request carries no signed-in identity; reconnect and sign in again")
        return identity

    async def resolve(self) -> DocmostCredential:
        identity = self._identity()
        return _credential(identity, await self._minter.token_for(identity))

    async def profile_for(self, identity: Identity) -> Profile:
        minted = await self._minter.token_for(identity)
        return Profile(tier=minted.tier, scopes=minted.scopes)

    async def on_rejected(self, error: DocmostAPIError, token: str) -> str | None:
        """Return a replacement token after a 401; ``None`` means "raise the original error"."""
        identity = self._identity_source()
        if identity is None or not isinstance(error, AuthError):
            return None
        return (await self._minter.renew(identity, token)).token


def platform_tier_resolver(
    credentials: MintedCredentialProvider,
    *,
    memo: ProfileMemo | None = None,
    identity_of: TokenIdentity = identity_for,
) -> TierResolver:
    profiles = memo if memo is not None else ProfileMemo(ttl_seconds=TIER_MEMO_SECONDS)

    async def resolve(token: AccessToken | None) -> Tier:
        try:
            identity = identity_of(token)
            if identity is None:
                return Tier.NONE
            profile = await profiles.get(identity.key, lambda: credentials.profile_for(identity))
        except Exception:
            logger.warning("could not resolve the caller's tier; hiding tier-gated tools", exc_info=True)
            return Tier.NONE
        return profile.tier if profile.tier is not None else Tier.NONE

    return resolve
