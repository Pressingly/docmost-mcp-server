"""Part 2's confirmations (email replies, per-identity limits) on the platform Valkey backend."""

from __future__ import annotations

import json

import pytest
from fakeredis import FakeAsyncRedis
from fastmcp import Client

from docmost_mcp import server
from docmost_mcp.client import DocmostClient
from docmost_mcp.config import Settings
from docmost_mcp.confirmations import ConfirmationLimitError, Confirmations
from docmost_mcp.platform.credentials import MintedCredentialProvider, platform_tier_resolver
from docmost_mcp.platform.storage import (
    CONFIRMATION_SALT,
    ConfirmationStoreFullError,
    MemoryKeyValue,
    ValkeyConfirmationBackend,
    fernet_for,
)
from tests.conftest import FakeDocmost, envelope
from tests.platform_fakes import FakeMintDocmost, identity
from tests.test_platform_mint import Clock, make_minter

FERNET = fernet_for("client-secret", CONFIRMATION_SALT)
NON_ASCII_BODY = "Wir kümmern uns darum. 我们正在处理. SECRET-BODY-TEXT"
PREPARED = {"space_id": "s-1", "title": "Plan", "content": NON_ASCII_BODY}


@pytest.fixture
def redis() -> FakeAsyncRedis:
    return FakeAsyncRedis(decode_responses=True)


def valkey(redis, **options) -> ValkeyConfirmationBackend:
    return ValkeyConfirmationBackend(redis, FERNET, namespace="test", **options)


async def stored_values(redis) -> list[str]:
    return [await redis.get(key) for key in await redis.keys("docmost-mcp:confirm:v1:*")]


def creating(fake: FakeDocmost) -> FakeDocmost:
    return fake.on(
        "/pages/create",
        handler=lambda request: envelope(
            {**json.loads(request.content), "id": "p-9", "slugId": "n9", "spaceId": "s-1"}
        ),
    )


async def test_a_kept_page_payload_round_trips_encrypted(settings, redis):
    docmost = creating(FakeDocmost())
    backend = valkey(redis)
    built = server.build_server(settings, transport=docmost, confirmation_backend=backend)

    async with Client(built) as client:
        preview = (await client.call_tool("prepare_create_page", PREPARED)).data
        (sealed,) = await stored_values(redis)
        held = await backend.held_bytes()
        created = (await client.call_tool("create_page", {"confirmation_token": preview["confirmation_token"]})).data

    assert "SECRET-BODY-TEXT" not in sealed
    assert "create_page" not in sealed
    plain = FERNET.decrypt(sealed.encode()).decode()
    assert held == len(plain.encode("utf-8"))
    assert "kümmern" in plain, "records keep non-ASCII text as is (ensure_ascii=False)"
    assert json.loads(plain)["payload"]["content"] == NON_ASCII_BODY
    assert created["status"] == "created"
    assert docmost.last_json("/pages/create")["content"] == NON_ASCII_BODY
    assert await stored_values(redis) == []
    assert await backend.held_bytes() == 0


async def test_a_full_valkey_store_is_a_clean_tool_error(settings, redis):
    backend = valkey(redis, max_bytes=256, small_record_reserve=0)
    built = server.build_server(settings, transport=FakeDocmost(), confirmation_backend=backend)

    async with Client(built) as client:
        result = (await client.call_tool("prepare_create_page", PREPARED)).data

    assert isinstance(ConfirmationStoreFullError("x"), ConfirmationLimitError)
    assert result == (
        "Error: too many large actions are waiting for confirmation on this server; "
        "confirm or abandon some and try again in a few minutes"
    )
    assert await stored_values(redis) == []


async def test_the_per_identity_share_holds_on_valkey(redis):
    backend = valkey(redis)
    confirmations = Confirmations(backend, ttl_seconds=600, max_bytes_per_identity=4096)
    payload = {"body": "x" * 1500}

    first = await confirmations.issue(identity="ada-hash", action="create_page", payload=payload, keep_payload=True)
    await confirmations.issue(identity="ada-hash", action="create_page", payload=payload, keep_payload=True)
    with pytest.raises(ConfirmationLimitError, match="share of the confirmation store"):
        await confirmations.issue(identity="ada-hash", action="create_page", payload=payload, keep_payload=True)
    await confirmations.issue(identity="cara-hash", action="create_page", payload=payload, keep_payload=True)

    assert await backend.held_bytes() == confirmations.held_bytes("ada-hash") + confirmations.held_bytes("cara-hash")
    assert await confirmations.redeem(first, identity="ada-hash", action="create_page") == payload
    await confirmations.issue(identity="ada-hash", action="create_page", payload=payload, keep_payload=True)


async def test_the_slot_cap_holds_on_valkey(redis):
    confirmations = Confirmations(valkey(redis), ttl_seconds=600, max_outstanding_per_identity=2)
    for _ in range(2):
        await confirmations.issue(identity="ada-hash", action="merge", payload={})

    with pytest.raises(ConfirmationLimitError, match="already have 2 actions"):
        await confirmations.issue(identity="ada-hash", action="merge", payload={})


async def test_platform_confirmations_are_bound_to_the_identity_hash(redis):
    docmost = FakeMintDocmost()
    docmost.linked.add("sub-ada")
    clock = Clock()
    who = identity("sub-ada", issued_at=clock.now)
    minter = make_minter(docmost, MemoryKeyValue(clock), clock)
    credentials = MintedCredentialProvider(minter, identity_source=lambda: who)
    settings = Settings(docmost_url="http://docmost:3000")
    built = server.build_server(
        settings,
        client=DocmostClient(settings.api_base_url, transport=docmost, on_rejected=credentials.on_rejected),
        credentials=credentials,
        tier_resolver=platform_tier_resolver(credentials, identity_of=lambda _token: who),
        confirmation_backend=valkey(redis),
    )

    async with Client(built) as client:
        preview = (await client.call_tool("prepare_create_page", PREPARED)).data

    assert "confirmation_token" in preview
    (sealed,) = await stored_values(redis)
    record = json.loads(FERNET.decrypt(sealed.encode()).decode())
    assert record["identity"] == who.short_key
    assert "sub-ada" not in json.dumps(record)
