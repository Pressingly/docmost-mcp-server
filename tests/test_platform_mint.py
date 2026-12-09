from __future__ import annotations

import asyncio
import dataclasses
import json
import logging

import httpx
import pytest
from cryptography.fernet import Fernet

from docmost_mcp.client.errors import DocmostTransportError
from docmost_mcp.platform.mint import (
    CACHE_KEY_PREFIX,
    AccessTokenStrippedError,
    AccountRefusedError,
    MintEndpoint,
    MintError,
    MintSecretRejectedError,
    MintUnavailableError,
    MissingSignInError,
    SignInRejectedError,
    SyntheticIdentityError,
    TokenCache,
    TokenCacheError,
    TokenMinter,
    issued_at,
    mint_secret_problem,
)
from docmost_mcp.platform.storage import MemoryKeyValue
from docmost_mcp.tiers import Tier
from tests.platform_fakes import MINT_SECRET, FakeMintDocmost, identity

INTERNAL = "http://docmost:3000/api"
FERNET = Fernet(Fernet.generate_key())


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def make_minter(docmost, store, clock, *, scope="read write", secret=MINT_SECRET, domain="users.example.com"):
    endpoint = MintEndpoint(INTERNAL, mint_secret=secret, timeout=httpx.Timeout(5.0), transport=docmost)
    return TokenMinter(
        endpoint, TokenCache(store, FERNET, namespace="ns"), scope=scope, default_email_domain=domain, clock=clock
    )


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def docmost() -> FakeMintDocmost:
    fake = FakeMintDocmost()
    fake.linked.update({"sub-ada", "sub-bob"})
    return fake


@pytest.fixture
def store(clock) -> MemoryKeyValue:
    return MemoryKeyValue(clock)


def who(clock, username="sub-ada", age=0.0, **options):
    return identity(username, issued_at=clock.now - age, **options)


async def test_mint_posts_both_tokens_and_the_secret_to_the_internal_route(docmost, store, clock):
    caller = who(clock)
    minted = await make_minter(docmost, store, clock).token_for(caller)

    request = docmost.mints()[0]
    assert str(request.url) == f"{INTERNAL}/mpass/mcp/token"
    assert request.headers["x-docmost-mcp-mint-secret"] == MINT_SECRET
    assert docmost.mint_body() == {"idToken": caller.id_token, "scope": "read write"}
    assert docmost.mint_access_token() == caller.access_token
    identity_headers = [name for name in request.headers if name.lower().startswith("x-auth-request")]
    assert identity_headers == ["x-auth-request-access-token"]
    assert "cookie" not in request.headers
    assert minted.token == "mcp-1"
    assert minted.tier is Tier.WRITE
    assert minted.expires_at == clock.now + 3600


async def test_read_only_deployment_asks_for_read_and_gets_the_read_tier(docmost, store, clock):
    minted = await make_minter(docmost, store, clock, scope="read").token_for(who(clock))
    assert docmost.mint_body()["scope"] == "read"
    assert minted.tier is Tier.READ


async def test_cached_token_is_reused(docmost, store, clock):
    minter = make_minter(docmost, store, clock)
    caller = who(clock)
    first = await minter.token_for(caller)
    clock.now += 1200
    assert (await minter.token_for(caller)).token == first.token
    assert len(docmost.mints()) == 1


async def test_concurrent_first_calls_mint_once(docmost, store, clock):
    minter = make_minter(docmost, store, clock)
    caller = who(clock)
    tokens = await asyncio.gather(*(minter.token_for(caller) for _ in range(10)))
    assert {token.token for token in tokens} == {"mcp-1"}
    assert len(docmost.mints()) == 1
    assert minter.lock_count == 0


async def test_token_near_expiry_is_reminted_with_the_current_pair(docmost, store, clock):
    minter = make_minter(docmost, store, clock)
    await minter.token_for(who(clock))
    clock.now += 3600 - 30
    refreshed = who(clock)
    assert (await minter.token_for(refreshed)).token == "mcp-2"
    assert docmost.mint_body()["idToken"] == refreshed.id_token


async def test_a_refreshed_pair_remints_and_revokes_the_old_token(docmost, store, clock):
    minter = make_minter(docmost, store, clock)
    await minter.token_for(who(clock))
    clock.now += 600
    assert (await minter.token_for(who(clock))).token == "mcp-2"
    assert docmost.live_tokens() == ["mcp-2"]


async def test_an_older_pair_from_a_second_client_reuses_the_token(docmost, store, clock):
    """Two MCP clients of one user must not revoke each other's token on every call."""
    minter = make_minter(docmost, store, clock)
    newer = who(clock)
    older = who(clock, age=900)
    await minter.token_for(newer)
    for _ in range(3):
        assert (await minter.token_for(older)).token == "mcp-1"
        assert (await minter.token_for(newer)).token == "mcp-1"
    assert len(docmost.mints()) == 1


async def test_a_token_in_its_last_minute_from_the_same_pair_is_kept(docmost, store, clock):
    """Docmost caps the token at the upstream expiry: re-minting from the same pair would only revoke it."""
    docmost.ttl = 45
    minter = make_minter(docmost, store, clock)
    caller = who(clock)
    tokens = [await minter.token_for(caller) for _ in range(3)]
    tokens += await asyncio.gather(*(minter.token_for(caller) for _ in range(4)))
    assert {token.token for token in tokens} == {"mcp-1"}
    renewed = await asyncio.gather(*(minter.renew(caller, "mcp-0") for _ in range(3)))
    assert {token.token for token in renewed} == {"mcp-1"}
    assert len(docmost.mints()) == 1
    clock.now += 46
    assert (await minter.token_for(caller)).token == "mcp-2"


async def test_an_older_pair_keeps_a_newer_token_in_its_last_minute(docmost, store, clock):
    """A second client holding an older pair must not revoke the newer client's token near its expiry."""
    docmost.ttl = 900
    minter = make_minter(docmost, store, clock)
    newer = who(clock)
    older = who(clock, age=600)
    await minter.token_for(newer)
    clock.now += 870
    assert (await minter.token_for(older)).token == "mcp-1"
    assert (await minter.token_for(newer)).token == "mcp-1"
    assert len(docmost.mints()) == 1


async def test_users_never_share_a_token(docmost, store, clock):
    minter = make_minter(docmost, store, clock)
    ada = await minter.token_for(who(clock, "sub-ada"))
    bob = await minter.token_for(who(clock, "sub-bob", email="sub-ada@example.com"))
    assert ada.token != bob.token


async def test_renew_after_401_mints_once_and_reuses_a_replacement(docmost, store, clock):
    minter = make_minter(docmost, store, clock)
    caller = who(clock)
    first = await minter.token_for(caller)
    renewed = await asyncio.gather(*(minter.renew(caller, first.token) for _ in range(5)))
    assert {token.token for token in renewed} == {"mcp-2"}
    assert len(docmost.mints()) == 2


async def test_synthetic_identity_is_refused_before_any_request(docmost, store, clock, caplog):
    minter = make_minter(docmost, store, clock)
    synthetic = who(clock, "sub-zed", email="sub-zed@users.example.com")
    with caplog.at_level(logging.INFO, logger="docmost_mcp.audit"), pytest.raises(SyntheticIdentityError):
        await minter.token_for(synthetic)
    assert docmost.requests == []
    assert '"token.refused"' in caplog.text


async def test_missing_upstream_tokens_fail_closed(docmost, store, clock):
    with pytest.raises(MissingSignInError):
        await make_minter(docmost, store, clock).token_for(who(clock, with_tokens=False))
    assert docmost.requests == []


async def test_an_id_token_without_its_access_token_fails_closed(docmost, store, clock, caplog):
    without_access_token = dataclasses.replace(who(clock), access_token=None)
    with caplog.at_level(logging.INFO, logger="docmost_mcp.audit"), pytest.raises(MissingSignInError):
        await make_minter(docmost, store, clock).token_for(without_access_token)
    assert docmost.requests == []
    assert '"missing_sign_in"' in caplog.text


@pytest.mark.parametrize(
    ("status", "message", "error"),
    [
        (401, "invalid_id_token", SignInRejectedError),
        (403, "invalid_access_token", SignInRejectedError),
        (403, "token_subject_mismatch", SignInRejectedError),
        (401, "token_subject_mismatch", SignInRejectedError),
        (403, "missing_access_token", AccessTokenStrippedError),
        (403, "Your mPass account cannot access this workspace.", AccountRefusedError),
        (503, "The mPass signing keys are unavailable, retry shortly.", MintError),
        (400, 'scope must be "read", "write" or "read write"', MintError),
    ],
)
async def test_mint_refusals_are_named(docmost, store, clock, status, message, error):
    docmost.refusal = (status, message)
    with pytest.raises(error):
        await make_minter(docmost, store, clock).token_for(who(clock))


async def test_unlinked_user_hears_docmost_message(docmost, store, clock):
    with pytest.raises(AccountRefusedError, match="Open Docmost once in your browser"):
        await make_minter(docmost, store, clock).token_for(who(clock, "sub-new"))


async def test_disabled_endpoint_and_wrong_secret(docmost, store, clock):
    with pytest.raises(MintSecretRejectedError):
        await make_minter(docmost, store, clock, secret="x" * 40).token_for(who(clock))
    docmost.enabled = False
    with pytest.raises(MintUnavailableError):
        await make_minter(docmost, store, clock).token_for(who(clock))


async def test_a_wider_scope_than_requested_is_refused(docmost, store, clock):
    minter = make_minter(docmost, store, clock, scope="read")
    first = await minter.token_for(who(clock))
    docmost.grant_scope = "read write"
    with pytest.raises(MintError, match="unrequested scope write"):
        await minter.renew(who(clock), first.token)
    assert await store.get(f"{CACHE_KEY_PREFIX}ns:{who(clock).key}") is None


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"access_token": "bad token", "expires_in": 60, "scope": "read"},
        {"access_token": "t", "expires_in": 0, "scope": "read"},
        {"access_token": "t", "expires_in": 60, "scope": "read", "token_type": "Basic"},
    ],
)
async def test_unusable_grants_are_refused(store, clock, body):
    transport = httpx.MockTransport(lambda _r: httpx.Response(200, json=body))
    with pytest.raises(MintError):
        await make_minter(transport, store, clock).token_for(who(clock))


async def test_unreachable_docmost_is_a_transport_error(store, clock):
    def refuse(_request):
        raise httpx.ConnectError("down")

    with pytest.raises(DocmostTransportError):
        await make_minter(httpx.MockTransport(refuse), store, clock).token_for(who(clock))


async def test_cache_is_encrypted_namespaced_and_lives_as_long_as_the_token(docmost, store, clock):
    caller = who(clock)
    await make_minter(docmost, store, clock).token_for(caller)
    key = f"{CACHE_KEY_PREFIX}ns:{caller.key}"
    raw = await store.get(key)
    assert raw is not None and "mcp-1" not in raw and "sub-ada" not in key
    clock.now += 3601
    assert await store.get(key) is None


async def test_undecryptable_cache_entry_is_treated_as_absent(docmost, store, clock):
    caller = who(clock)
    await store.set(f"{CACHE_KEY_PREFIX}ns:{caller.key}", "garbage", 600)
    assert (await make_minter(docmost, store, clock).token_for(caller)).token == "mcp-1"


async def test_unavailable_cache_fails_closed(docmost, clock):
    class Broken(MemoryKeyValue):
        async def get(self, key):
            raise ConnectionError("valkey down")

    with pytest.raises(TokenCacheError):
        await make_minter(docmost, Broken(clock), clock).token_for(who(clock))


async def test_audit_line_never_carries_token_or_subject(docmost, store, clock, caplog):
    with caplog.at_level(logging.INFO, logger="docmost_mcp.audit"):
        await make_minter(docmost, store, clock).token_for(who(clock))
    line = json.loads(caplog.records[-1].getMessage())
    assert line["event"] == "token.minted" and line["scopes"] == ["read", "write"] and line["tier"] == "write"
    assert "mcp-1" not in caplog.text and "sub-ada" not in caplog.text


def test_issued_at_reads_iat_and_tolerates_junk(clock):
    assert issued_at(who(clock).access_token) == clock.now
    assert issued_at("not-a-jwt") is None
    assert issued_at(None) is None


@pytest.mark.parametrize(
    ("secret", "problem"),
    [
        ("", "unset"),
        ("CHANGE_ME_" + "x" * 40, "a placeholder"),
        ("short", "shorter than 32 characters"),
        ("é" * 40, "not printable ASCII"),
        (MINT_SECRET, None),
    ],
)
def test_mint_secret_problem(secret, problem):
    assert mint_secret_problem(secret) == problem
