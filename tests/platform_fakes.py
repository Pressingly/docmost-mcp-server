"""A fake Docmost with the fork's MCP mint endpoint, modelled on ``mpass-mcp-token.service.ts``."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt

from docmost_mcp.platform.identity import Identity
from tests.conftest import FakeDocmost, envelope

MINT_SECRET = "mint-secret-for-tests-0123456789abcdef"
MINT_PATH = "/api/mpass/mcp/token"
NOT_LINKED = (
    "No Docmost account is linked to this mPass identity yet. Open Docmost once in your browser, then try again."
)
WRITE_ROUTES = frozenset(
    {
        "/api/pages/create",
        "/api/pages/update",
        "/api/pages/move",
        "/api/pages/move-to-space",
        "/api/comments/create",
        "/api/comments/update",
    }
)
JWT_KEY = "test-signing-key-that-is-long-enough-0123456789"


def make_jwt(claims: dict[str, Any]) -> str:
    return jwt.encode(claims, JWT_KEY, algorithm="HS256")


def cognito_pair(username: str = "sub-ada", *, issued_at: float | None = None, lifetime: int = 3600) -> tuple[str, str]:
    """An id_token and access token from one Cognito response: same subject, same iat."""
    iat = int(issued_at if issued_at is not None else time.time())
    common = {"sub": username, "iat": iat, "exp": iat + lifetime}
    id_token = make_jwt({**common, "cognito:username": username, "email": f"{username}@example.com"})
    return id_token, make_jwt({**common, "username": username, "token_use": "access"})


@dataclass
class Minted:
    username: str
    scope: str


class FakeMintDocmost(FakeDocmost):
    """Mints per-user tokens like the fork: one live MCP token per user, minting again revokes the old one."""

    def __init__(self, *, enabled: bool = True, ttl: int = 3600) -> None:
        super().__init__()
        self.enabled = enabled
        self.ttl = ttl
        self.linked: set[str] = set()
        self.minted: dict[str, Minted] = {}
        self.revoked: set[str] = set()
        self.refusal: tuple[int, str] | None = None
        self.grant_scope: str | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0)
        return await super().handle_async_request(request)

    def mints(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path == MINT_PATH]

    def mint_body(self, index: int = -1) -> dict[str, Any]:
        return json.loads(self.mints()[index].content)

    def _dispatch(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == MINT_PATH:
            return self._mint(request)
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        grant = self.minted.get(token)
        if grant is None or token in self.revoked:
            return httpx.Response(401, json={"message": "Unauthorized", "statusCode": 401})
        if request.url.path in WRITE_ROUTES and "write" not in grant.scope.split():
            return httpx.Response(403, json={"message": "insufficient_scope", "statusCode": 403})
        if request.url.path == "/api/users/me":
            user = {"id": f"user-{grant.username}", "name": grant.username, "email": f"{grant.username}@example.com"}
            return envelope({"user": user, "workspace": {"id": "w-1", "name": "Example"}})
        return super()._dispatch(request)

    def _mint(self, request: httpx.Request) -> httpx.Response:
        if not self.enabled:
            return httpx.Response(404, json={"message": "Not Found", "statusCode": 404})
        if request.headers.get("x-docmost-mcp-mint-secret") != MINT_SECRET:
            return httpx.Response(401, json={"message": "Unauthorized", "statusCode": 401})
        if self.refusal is not None:
            status, message = self.refusal
            return httpx.Response(status, json={"message": message, "statusCode": status})
        if not request.headers.get("x-auth-request-access-token"):
            return httpx.Response(403, json={"message": "missing_access_token", "statusCode": 403})
        body = json.loads(request.content)
        username = jwt.decode(body["idToken"], options={"verify_signature": False}).get("cognito:username")
        if username not in self.linked:
            return httpx.Response(403, json={"message": NOT_LINKED, "statusCode": 403})
        for token, grant in self.minted.items():
            if grant.username == username:
                self.revoked.add(token)
        token = f"mcp-{len(self.minted) + 1}"
        scope = self.grant_scope or body["scope"]
        self.minted[token] = Minted(username=username, scope=scope)
        return httpx.Response(
            200, json={"access_token": token, "token_type": "Bearer", "expires_in": self.ttl, "scope": scope}
        )

    def mint_access_token(self, index: int = -1) -> str | None:
        return self.mints()[index].headers.get("x-auth-request-access-token")

    def live_tokens(self) -> list[str]:
        return [token for token in self.minted if token not in self.revoked]


def identity(
    username: str = "sub-ada",
    *,
    email: str | None = None,
    issued_at: float | None = None,
    stamped: bool = False,
    with_tokens: bool = True,
) -> Identity:
    id_token, access_token = cognito_pair(username, issued_at=issued_at)
    claims: dict[str, Any] = {"cognito:username": username}
    if with_tokens:
        claims["id_token"] = id_token
    if stamped:
        claims["preferred_username"] = username
    return Identity(
        email=email or f"{username}@example.com", access_token=access_token if with_tokens else None, claims=claims
    )
