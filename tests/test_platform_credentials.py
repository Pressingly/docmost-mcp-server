from __future__ import annotations

import pytest
from fastmcp import Client
from fastmcp.server.auth import AccessToken

from docmost_mcp.client import DocmostClient
from docmost_mcp.client.errors import MissingTokenError
from docmost_mcp.config import Settings
from docmost_mcp.credentials.base import ProfileMemo
from docmost_mcp.platform.credentials import MintedCredentialProvider, platform_tier_resolver
from docmost_mcp.platform.storage import MemoryKeyValue
from docmost_mcp.server import build_server
from docmost_mcp.tiers import Tier
from tests.platform_fakes import FakeMintDocmost, identity
from tests.test_platform_mint import Clock, make_minter

SETTINGS = Settings(docmost_url="http://docmost:3000", public_url="https://docs.example.com")
TOKEN = AccessToken(token="t", client_id="c", scopes=[])


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def docmost() -> FakeMintDocmost:
    fake = FakeMintDocmost()
    fake.linked.add("sub-ada")
    return fake


def provider(docmost, clock, who, *, scope="read write"):
    minter = make_minter(docmost, MemoryKeyValue(clock), clock, scope=scope)
    return MintedCredentialProvider(minter, identity_source=lambda: who)


def platform_server(docmost, clock, who, *, scope="read write"):
    credentials = provider(docmost, clock, who, scope=scope)
    client = DocmostClient(SETTINGS.api_base_url, transport=docmost, on_rejected=credentials.on_rejected)
    return build_server(
        SETTINGS,
        client=client,
        credentials=credentials,
        tier_resolver=platform_tier_resolver(credentials, identity_of=lambda _token: who),
    )


async def resolve_tier(docmost, clock, who, **options) -> Tier:
    credentials = provider(docmost, clock, who, **options)
    return await platform_tier_resolver(credentials, identity_of=lambda _token: who)(TOKEN)


async def test_the_tier_follows_the_minted_scope(docmost, clock):
    assert await resolve_tier(docmost, clock, identity(issued_at=clock.now)) is Tier.WRITE
    assert await resolve_tier(docmost, clock, identity(issued_at=clock.now), scope="read") is Tier.READ


@pytest.mark.parametrize(
    "who",
    [None, identity("sub-unlinked"), identity("sub-zed", email="sub-zed@users.example.com")],
)
async def test_the_resolver_fails_closed(docmost, clock, who):
    credentials = provider(docmost, clock, who)
    assert await platform_tier_resolver(credentials, identity_of=lambda _token: who)(TOKEN) is Tier.NONE


async def test_an_exception_fails_closed(docmost, clock):
    def explode(_token):
        raise RuntimeError("boom")

    credentials = provider(docmost, clock, None)
    assert await platform_tier_resolver(credentials, identity_of=explode)(TOKEN) is Tier.NONE


async def test_the_tier_is_memoised(docmost, clock):
    who = identity(issued_at=clock.now)
    credentials = provider(docmost, clock, who)
    resolve = platform_tier_resolver(credentials, memo=ProfileMemo(ttl_seconds=60), identity_of=lambda _token: who)
    for _ in range(5):
        await resolve(TOKEN)
    assert len(docmost.mints()) == 1


async def test_no_identity_is_a_missing_token(docmost, clock):
    with pytest.raises(MissingTokenError):
        await provider(docmost, clock, None).resolve()


async def test_a_401_remints_once_and_the_call_succeeds(docmost, clock):
    who = identity(issued_at=clock.now)
    mcp = platform_server(docmost, clock, who)
    async with Client(mcp) as client:
        await client.call_tool("get_me", {})
        docmost.revoked.add("mcp-1")
        me = (await client.call_tool("get_me", {})).data
    assert me["id"] == "user-sub-ada"
    assert len(docmost.mints()) == 2


async def test_a_failed_mint_is_reported_by_get_me(docmost, clock):
    mcp = platform_server(docmost, clock, identity("sub-unlinked", issued_at=clock.now))
    async with Client(mcp) as client:
        text = (await client.call_tool("get_me", {})).data
    assert text.startswith("Error: No Docmost account is linked to this mPass identity yet")


async def test_a_403_is_returned_without_reminting(docmost, clock):
    who = identity(issued_at=clock.now)
    docmost.on("/spaces/info", "Forbidden", status=403)
    async with Client(platform_server(docmost, clock, who)) as client:
        text = (await client.call_tool("get_space", {"space_id": "s-9"})).data
    assert text.startswith("Error: permission denied (HTTP 403")
    assert len(docmost.mints()) == 1


async def test_a_read_token_hides_the_write_tools(docmost, clock):
    who = identity(issued_at=clock.now)
    async with Client(platform_server(docmost, clock, who, scope="read")) as client:
        names = {tool.name for tool in await client.list_tools()}
    assert docmost.mint_body()["scope"] == "read"
    assert "search_pages" in names and "prepare_create_page" not in names and "create_page" not in names
