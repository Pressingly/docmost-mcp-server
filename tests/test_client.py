from __future__ import annotations

import random

import httpx
import pytest

from docmost_mcp.client import DocmostClient, RetryPolicy
from docmost_mcp.client.errors import (
    AuthError,
    BadRequestError,
    ConflictError,
    DocmostAPIError,
    DocmostTransportError,
    EndpointClosedError,
    IdentityHeaderError,
    InvalidTokenError,
    MissingTokenError,
    NotFoundError,
    PermissionDenied,
    RateLimitedError,
    ScopeDenied,
    ServerError,
    UnexpectedResponseError,
    error_for_status,
    to_tool_error,
)
from docmost_mcp.client.http import accepted_but_unreadable, is_trust_header, never_sent, outcome_unknown
from tests.conftest import RecordingTransport, envelope

BASE = "http://docmost:3000/api"


async def no_sleep(_seconds: float) -> None:
    return None


def client_for(handler, **options) -> tuple[DocmostClient, RecordingTransport]:
    transport = RecordingTransport(handler)
    client = DocmostClient(BASE, transport=transport, sleep=no_sleep, rng=random.Random(1), **options)
    return client, transport


async def test_call_posts_json_with_a_bearer_and_unwraps_data():
    client, transport = client_for(lambda _r: envelope({"ok": True}))
    assert await client.call("/pages/info", {"pageId": "p"}, token="tok", read=True) == {"ok": True}
    (request,) = transport.requests
    assert request.method == "POST" and str(request.url) == f"{BASE}/pages/info"
    assert request.headers["authorization"] == "Bearer tok"
    assert request.content == b'{"pageId":"p"}'


@pytest.mark.parametrize(
    "header",
    [
        "X-Auth-Request-Email",
        "x-auth-request-email",
        "X_AUTH_REQUEST_EMAIL",
        "X-Auth-Request-Access-Token",
        "X-Mpass-Edge-Secret",
        "x_mpass_edge_secret",
        "X-Docmost-Mcp-Mint-Secret",
        "X_DOCMOST_MCP_MINT_SECRET",
    ],
)
async def test_trust_headers_never_leave_the_process(header):
    client, transport = client_for(lambda _r: envelope({}))
    with pytest.raises(IdentityHeaderError):
        await client.call("/users/me", token="tok", read=True, headers={header: "victim@example.com"})
    assert transport.requests == []
    assert is_trust_header(header)


async def test_cookies_are_never_stored_or_sent():
    def handler(_request):
        return httpx.Response(200, json={"data": {}}, headers={"set-cookie": "authToken=stolen; Path=/"})

    client, transport = client_for(handler)
    await client.call("/users/me", token="tok", read=True)
    await client.call("/users/me", token="tok", read=True)
    assert all("cookie" not in request.headers for request in transport.requests)


@pytest.mark.parametrize(
    ("token", "error"),
    [(None, MissingTokenError), ("", MissingTokenError), ("has space", InvalidTokenError), ("tök", InvalidTokenError)],
)
async def test_unusable_tokens_are_refused_before_sending(token, error):
    client, transport = client_for(lambda _r: envelope({}))
    with pytest.raises(error):
        await client.call("/users/me", token=token, read=True)
    assert transport.requests == []


async def test_a_body_without_the_envelope_is_unexpected():
    client, _ = client_for(lambda _r: httpx.Response(200, json={"items": []}))
    with pytest.raises(UnexpectedResponseError):
        await client.call("/search", token="tok", read=True)


async def test_a_non_json_body_is_an_api_error_that_reads_as_accepted():
    client, _ = client_for(lambda _r: httpx.Response(200, content=b"<html>"))
    with pytest.raises(DocmostAPIError) as raised:
        await client.call("/pages/create", token="tok", read=False)
    assert accepted_but_unreadable(raised.value)


async def test_reads_retry_a_mid_request_failure_and_writes_do_not():
    attempts = {"n": 0}

    def flaky(request):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return envelope({"ok": True})

    client, _ = client_for(flaky)
    assert await client.call("/search", token="tok", read=True) == {"ok": True}

    attempts["n"] = 0
    client, transport = client_for(flaky)
    with pytest.raises(DocmostTransportError) as raised:
        await client.call("/pages/create", token="tok", read=False)
    assert len(transport.requests) == 1
    assert outcome_unknown(raised.value) and not never_sent(raised.value)


async def test_writes_retry_only_when_never_sent():
    attempts = {"n": 0}

    def refused_once(request):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.ConnectError("refused", request=request)
        return envelope({"id": "p"})

    client, transport = client_for(refused_once)
    assert await client.call("/pages/create", token="tok", read=False) == {"id": "p"}
    assert len(transport.requests) == 2


async def test_a_dead_host_is_reported_as_never_sent():
    def down(request):
        raise httpx.ConnectError("refused", request=request)

    client, transport = client_for(down, retry=RetryPolicy(max_retries=1))
    with pytest.raises(DocmostTransportError) as raised:
        await client.call("/pages/create", token="tok", read=False)
    assert never_sent(raised.value)
    assert len(transport.requests) == 2


async def test_gateway_errors_retry_reads_only():
    client, transport = client_for(lambda _r: httpx.Response(503, json={"message": "down"}))
    with pytest.raises(ServerError):
        await client.call("/search", token="tok", read=True)
    assert len(transport.requests) == 3
    client, transport = client_for(lambda _r: httpx.Response(503, json={"message": "down"}))
    with pytest.raises(ServerError):
        await client.call("/pages/update", token="tok", read=False)
    assert len(transport.requests) == 1


async def test_a_429_is_retried_once_after_retry_after():
    waits: list[float] = []

    async def sleep(seconds):
        waits.append(seconds)

    responses = iter([httpx.Response(429, headers={"retry-after": "3"}), envelope({"ok": 1})])
    transport = RecordingTransport(lambda _r: next(responses))
    client = DocmostClient(BASE, transport=transport, sleep=sleep)
    assert await client.call("/pages/create", token="tok", read=False) == {"ok": 1}
    assert waits == [3.0]

    client, transport = client_for(lambda _r: httpx.Response(429))
    with pytest.raises(RateLimitedError):
        await client.call("/search", token="tok", read=True)
    assert len(transport.requests) == 2


async def test_a_401_is_retried_once_with_the_replacement_token():
    seen: list[str] = []

    def handler(request):
        seen.append(request.headers["authorization"])
        if request.headers["authorization"] == "Bearer old":
            return httpx.Response(401, json={"message": "Unauthorized"})
        return envelope({"ok": True})

    async def replace(error, token):
        assert isinstance(error, AuthError) and token == "old"
        return "new"

    client, _ = client_for(handler, on_rejected=replace)
    assert await client.call("/pages/create", token="old", read=False) == {"ok": True}
    assert seen == ["Bearer old", "Bearer new"]


@pytest.mark.parametrize("replacement", [None, "old"])
async def test_no_new_replacement_raises_the_original_error(replacement):
    async def replace(_error, _token):
        return replacement

    client, transport = client_for(
        lambda _r: httpx.Response(401, json={"message": "Unauthorized"}), on_rejected=replace
    )
    with pytest.raises(AuthError):
        await client.call("/users/me", token="old", read=True)
    assert len(transport.requests) == 1


async def test_other_errors_never_reach_the_hook():
    called: list[object] = []

    async def replace(error, _token):
        called.append(error)
        return "new"

    client, _ = client_for(lambda _r: httpx.Response(404, json={"message": "Page not found"}), on_rejected=replace)
    with pytest.raises(NotFoundError):
        await client.call("/pages/info", token="old", read=True)
    assert called == []


async def test_aclose_drops_the_shared_client():
    client, _ = client_for(lambda _r: envelope({}))
    await client.call("/users/me", token="tok", read=True)
    await client.aclose()
    await client.aclose()
    assert await client.call("/users/me", token="tok", read=True) == {}


@pytest.mark.parametrize(
    ("status", "detail", "error"),
    [
        (400, "x", BadRequestError),
        (401, "Unauthorized", AuthError),
        (403, "insufficient_scope", ScopeDenied),
        (403, "OAuth tokens cannot access this endpoint", EndpointClosedError),
        (403, "Forbidden", PermissionDenied),
        (404, "x", NotFoundError),
        (409, "x", ConflictError),
        (429, "x", RateLimitedError),
        (502, "x", ServerError),
        (418, "x", DocmostAPIError),
    ],
)
def test_errors_map_by_status_and_read_as_tool_errors(status, detail, error):
    mapped = error_for_status(status, detail)
    assert type(mapped) is error
    assert to_tool_error(mapped).startswith("Error: ")


async def test_nest_validation_messages_are_joined():
    body = {"message": ["title must be a string", "spaceId must be a UUID"], "error": "Bad Request", "statusCode": 400}
    client, _ = client_for(lambda _r: httpx.Response(400, json=body))
    with pytest.raises(BadRequestError, match="title must be a string; spaceId must be a UUID"):
        await client.call("/pages/create", token="tok", read=False)


def test_tool_errors_for_plain_failures():
    assert to_tool_error(MissingTokenError("no token")) == "Error: no token"
