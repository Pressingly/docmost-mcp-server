"""Who a tool is for, and the ``auth=`` check that hides it from everyone else.

A minted Docmost token carries an OAuth-style scope, ``read`` or ``read
write``, and Docmost refuses a write route to a read-only token. The tier
mirrors that scope: ``tier:read`` tools need a token at all, ``tier:write``
tools need the ``write`` scope. Which spaces and pages a user may read or edit
is Docmost's own business, checked on every call.

FastMCP 3.4.7 facts this relies on (``fastmcp/utilities/authorization.py``
and ``fastmcp/server/server.py``):

- A check receives ``AuthContext(token, component)`` and may be async.
- It runs for ``tools/list``, ``get_tool`` and ``tools/call``; a denied tool
  is left out of the list and reported as unknown when called.
- On stdio FastMCP skips every check. Over HTTP without an auth provider
  ``token`` is ``None``.
- Any exception other than ``AuthorizationError`` is logged and treated as
  a denial, so the resolver must never raise.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from enum import IntEnum
from typing import TYPE_CHECKING

from fastmcp.server.auth import AuthCheck, AuthContext

if TYPE_CHECKING:
    from fastmcp.server.auth import AccessToken

logger = logging.getLogger(__name__)

TIER_TAG_PREFIX = "tier:"
READ_SCOPE = "read"
WRITE_SCOPE = "write"


class Tier(IntEnum):
    """``NONE`` means no usable Docmost token: only ``get_me`` is listed, to say why."""

    NONE = 0
    READ = 1
    WRITE = 2

    @property
    def tag(self) -> str:
        return f"{TIER_TAG_PREFIX}{self.name.lower()}"


TierResolver = Callable[["AccessToken | None"], Awaitable[Tier | None]]


def tier_for(scopes: Iterable[str]) -> Tier:
    held = frozenset(scopes)
    if WRITE_SCOPE in held:
        return Tier.WRITE
    if READ_SCOPE in held:
        return Tier.READ
    return Tier.NONE


_TIERS_BY_TAG = {tier.tag: tier for tier in Tier}


def required_tier(tags: Iterable[str]) -> Tier | None:
    return max((_TIERS_BY_TAG[tag] for tag in tags if tag in _TIERS_BY_TAG), default=None)


def tier_allows(caller: Tier | None, needed: Tier | None) -> bool:
    return needed is None or caller is None or caller >= needed


def require_tier(resolver: TierResolver) -> AuthCheck:
    """Build the ``auth=`` check shared by every tool.

    An unknown caller tier (``None``) means "do not filter". Platform mode's
    resolver never answers ``None``: it fails closed to ``Tier.NONE``.
    """

    async def check(ctx: AuthContext) -> bool:
        needed = required_tier(ctx.component.tags)
        if needed is None:
            return True
        try:
            caller = await resolver(ctx.token)
        except Exception:
            logger.warning("tier resolver failed; showing the tool unfiltered", exc_info=True)
            caller = None
        return tier_allows(caller, needed)

    return check


async def no_filtering(_token: AccessToken | None) -> Tier | None:
    """Community mode: a personal token's scope is unknown, so Docmost alone decides."""
    return None
