"""Two users at once, through the real Cognito provider, identity lookup, mint and steady-state client."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import jwt
import pytest
from fastmcp.server.auth.oauth_proxy.models import JTIMapping, UpstreamTokenSet
from fastmcp.server.auth.oidc_proxy import OIDCConfiguration, OIDCProxy
from fastmcp.server.auth.providers.jwt import RSAKeyPair
from key_value.aio.stores.memory import MemoryStore

from docmost_mcp.config import Settings
from docmost_mcp.platform.http import build_platform_server
from docmost_mcp.platform.settings import PlatformSettings
from docmost_mcp.platform.storage import MemoryKeyValue
from tests.helpers import MCP_HEADERS
from tests.platform_fakes import MINT_PATH, MINT_SECRET, FakeMintDocmost

ISSUER = "https://cognito-idp.ap-southeast-1.amazonaws.com/ap-southeast-1_test"
CLIENT_ID = "cognito-app-client"
ENV = {
    "MCP_BASE_URL": "https://docs-docmost-mcp.example.test",
    "COGNITO_USER_POOL_ID": "ap-southeast-1_test",
    "COGNITO_AWS_REGION": "ap-southeast-1",
    "OIDC_CLIENT_ID": CLIENT_ID,
    "OIDC_CLIENT_SECRET": "cognito-app-secret",
    "DOCMOST_INTERNAL_BASE_URL": "http://docmost:3000",
    "DOCMOST_MCP_MINT_SECRET": MINT_SECRET,
    "DEFAULT_EMAIL_DOMAIN": "users.example.com",
    "MCP_ALLOWED_CLIENT_REDIRECT_URIS": "https://claude.ai/api/mcp/auth_callback",
}
DISCOVERY = OIDCConfiguration(
    strict=False,
    issuer=ISSUER,
    authorization_endpoint="https://auth.example.test/oauth2/authorize",
    token_endpoint="https://auth.example.test/oauth2/token",
    jwks_uri=f"{ISSUER}/.well-known/jwks.json",
)
USERS = {"ada@example.com": "sid-ada", "bob@example.com": "sid-bob"}
WRITE_TOOLS = {"prepare_create_page", "create_page", "prepare_add_comment", "add_comment"}


@pytest.fixture
def docmost() -> FakeMintDocmost:
    fake = FakeMintDocmost()
    fake.linked.update(USERS.values())
    return fake


@pytest.fixture
def server(monkeypatch, docmost):
    monkeypatch.setattr(OIDCProxy, "get_oidc_configuration", lambda *_args, **_kwargs: DISCOVERY)
    mcp = build_platform_server(
        Settings(docmost_url=ENV["DOCMOST_INTERNAL_BASE_URL"]),
        PlatformSettings.from_env(ENV),
        store=MemoryKeyValue(),
        oauth_storage=MemoryStore(),
        transport=docmost,
    )
    app = mcp.http_app(path="/mcp", stateless_http=True)
    keys = RSAKeyPair.generate()
    mcp.auth._token_validator.public_key = keys.public_key
    mcp.auth._token_validator.jwks_uri = None
    return app, mcp.auth, keys


def cognito_response(keys: RSAKeyPair, email: str, username: str, *, issued_at: int) -> dict[str, str]:
    """One Cognito token response: an access token the provider verifies, and the id_token beside it."""
    access = keys.create_token(
        subject=f"uuid-{username}",
        issuer=ISSUER,
        scopes=["openid"],
        additional_claims={
            "token_use": "access",
            "username": f"uuid-{username}",
            "client_id": CLIENT_ID,
            "iat": issued_at,
        },
    )
    claims = {"email": email, "cognito:username": username, "preferred_username": username, "iat": issued_at}
    return {"access_token": access, "id_token": jwt.encode(claims, "k" * 32)}


async def store_tokens(provider, username: str, raw: dict[str, str]) -> None:
    now = time.time()
    upstream_id = f"up-{username}"
    await provider._upstream_token_store.put(
        key=upstream_id,
        value=UpstreamTokenSet(
            upstream_token_id=upstream_id,
            access_token=raw["access_token"],
            refresh_token=None,
            refresh_token_expires_at=None,
            expires_at=now + 3600,
            token_type="Bearer",
            scope="openid",
            client_id="mcp-client",
            created_at=now,
            raw_token_data=raw,
        ),
    )


async def sign_in(provider, keys: RSAKeyPair, email: str, username: str, *, sealed: dict | None = None) -> str:
    """Store what a finished OAuth flow leaves behind, and return the client's FastMCP token."""
    await store_tokens(provider, username, cognito_response(keys, email, username, issued_at=int(time.time())))
    jti = f"jti-{username}"
    await provider._jti_mapping_store.put(
        key=jti, value=JTIMapping(jti=jti, upstream_token_id=f"up-{username}", created_at=time.time())
    )
    return provider.jwt_issuer.issue_access_token(
        client_id="mcp-client", scopes=["openid"], jti=jti, upstream_claims=sealed
    )


async def rpc(client: httpx.AsyncClient, bearer: str, method: str, params: dict) -> dict:
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    response = await client.post("/mcp", json=message, headers={**MCP_HEADERS, "Authorization": f"Bearer {bearer}"})
    assert response.status_code == 200, response.text
    data = [line.removeprefix("data: ") for line in response.text.splitlines() if line.startswith("data: ")]
    return json.loads(data[-1])["result"]


async def call_get_me(client: httpx.AsyncClient, bearer: str) -> str:
    return (await rpc(client, bearer, "tools/call", {"name": "get_me", "arguments": {}}))["content"][0]["text"]


async def list_tools(client: httpx.AsyncClient, bearer: str) -> set[str]:
    return {tool["name"] for tool in (await rpc(client, bearer, "tools/list", {}))["tools"]}


def identity_headers(request: httpx.Request) -> list[str]:
    return [name for name in request.headers if name.lower().startswith("x-auth-request")]


def mcp_client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mcp.test")


async def test_two_concurrent_users_each_get_their_own_token(server, docmost):
    app, provider, keys = server
    bearers = {email: await sign_in(provider, keys, email, username) for email, username in USERS.items()}

    async with app.router.lifespan_context(app), mcp_client(app) as client:
        order = [email for email in USERS for _ in range(3)]
        texts = await asyncio.gather(*(call_get_me(client, bearers[email]) for email in order))

    for email, text in zip(order, texts, strict=True):
        assert USERS[email] in text
    assert len(docmost.mints()) == 2
    minted_for = sorted(
        jwt.decode(docmost.mint_body(i)["idToken"], options={"verify_signature": False})["cognito:username"]
        for i in range(2)
    )
    assert minted_for == sorted(USERS.values())
    steady = docmost.calls("/users/me")
    owners = [docmost.minted[r.headers["authorization"].removeprefix("Bearer ")].username for r in steady]
    assert sorted(owners) == sorted(order_name for order_name in [USERS[e] for e in order])
    assert not any(identity_headers(r) for r in docmost.requests if r.url.path != MINT_PATH)
    for i in range(2):
        id_claims = jwt.decode(docmost.mint_body(i)["idToken"], options={"verify_signature": False})
        access_claims = jwt.decode(docmost.mint_access_token(i), options={"verify_signature": False})
        assert identity_headers(docmost.mints()[i]) == ["x-auth-request-access-token"]
        assert access_claims["username"] == f"uuid-{id_claims['cognito:username']}"


async def test_an_unlinked_user_sees_only_get_me_and_reads_why(server, docmost):
    app, provider, keys = server
    docmost.linked.discard("sid-bob")
    linked = await sign_in(provider, keys, "ada@example.com", "sid-ada")
    unlinked = await sign_in(provider, keys, "bob@example.com", "sid-bob")

    async with app.router.lifespan_context(app), mcp_client(app) as client:
        allowed, refused = await asyncio.gather(list_tools(client, linked), list_tools(client, unlinked))
        reason = await call_get_me(client, unlinked)

    assert WRITE_TOOLS <= allowed and "search_pages" in allowed
    assert refused == {"get_me"}
    assert "Open Docmost once in your browser" in reason


async def test_a_refresh_remints_with_the_new_pair_from_the_same_response(server, docmost):
    app, provider, keys = server
    bearer = await sign_in(provider, keys, "ada@example.com", "sid-ada")

    async with app.router.lifespan_context(app), mcp_client(app) as client:
        await call_get_me(client, bearer)
        refreshed = cognito_response(keys, "ada@example.com", "sid-ada", issued_at=int(time.time()) + 60)
        await store_tokens(provider, "sid-ada", refreshed)
        await call_get_me(client, bearer)
        await call_get_me(client, bearer)

    assert len(docmost.mints()) == 2
    assert docmost.mint_body()["idToken"] == refreshed["id_token"]
    assert docmost.mint_access_token() == refreshed["access_token"]
    assert docmost.live_tokens() == ["mcp-2"]


async def test_the_identity_comes_from_the_stored_token_set_not_the_sealed_copy(server, docmost):
    app, provider, keys = server
    forged = jwt.encode({"email": "bob@example.com", "cognito:username": "sid-bob"}, "k" * 32)
    bearer = await sign_in(
        provider,
        keys,
        "ada@example.com",
        "sid-ada",
        sealed={"id_token": forged, "email": "bob@example.com", "cognito:username": "sid-bob"},
    )

    async with app.router.lifespan_context(app), mcp_client(app) as client:
        text = await call_get_me(client, bearer)

    assert "sid-ada" in text
    minted_for = jwt.decode(docmost.mint_body()["idToken"], options={"verify_signature": False})["cognito:username"]
    assert minted_for == "sid-ada"


async def test_a_session_without_a_stored_id_token_is_rejected(server, docmost):
    app, provider, keys = server
    bearer = await sign_in(provider, keys, "ada@example.com", "sid-ada")
    stored = await provider._upstream_token_store.get(key="up-sid-ada")
    await provider._upstream_token_store.put(
        key="up-sid-ada", value=stored.model_copy(update={"raw_token_data": {"access_token": stored.access_token}})
    )

    async with app.router.lifespan_context(app), mcp_client(app) as client:
        response = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={**MCP_HEADERS, "Authorization": f"Bearer {bearer}"},
        )

    assert response.status_code == 401
    assert docmost.requests == []
