from __future__ import annotations

from types import SimpleNamespace

import pytest

from docmost_mcp.tiers import Tier, no_filtering, require_tier, required_tier, tier_allows, tier_for


def test_tier_follows_the_scope():
    assert tier_for(["read", "write"]) is Tier.WRITE
    assert tier_for(["read"]) is Tier.READ
    assert tier_for([]) is Tier.NONE


def test_required_tier_and_allows():
    assert required_tier({"tier:write", "module:x"}) is Tier.WRITE
    assert required_tier({"module:x"}) is None
    assert tier_allows(None, Tier.WRITE)
    assert not tier_allows(Tier.READ, Tier.WRITE)
    assert not tier_allows(Tier.NONE, Tier.READ)
    assert tier_allows(Tier.NONE, Tier.NONE)


def context(tags):
    return SimpleNamespace(token=None, component=SimpleNamespace(tags=tags))


@pytest.mark.parametrize(
    ("caller", "tags", "allowed"),
    [
        (Tier.READ, {"tier:read"}, True),
        (Tier.READ, {"tier:write"}, False),
        (Tier.NONE, {"tier:read"}, False),
        (Tier.NONE, {"tier:none"}, True),
        (Tier.NONE, set(), True),
    ],
)
async def test_the_check_compares_tiers(caller, tags, allowed):
    async def resolver(_token):
        return caller

    assert await require_tier(resolver)(context(tags)) is allowed


async def test_community_mode_does_not_filter():
    assert await require_tier(no_filtering)(context({"tier:write"})) is True


async def test_a_raising_resolver_shows_the_tool():
    async def broken(_token):
        raise RuntimeError("x")

    assert await require_tier(broken)(context({"tier:write"})) is True
