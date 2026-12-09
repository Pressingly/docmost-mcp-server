"""Async Docmost REST client.

- One shared ``httpx.AsyncClient`` per process, created lazily so it binds to
  the running event loop, and dropped again by :meth:`DocmostClient.aclose`.
- Every Docmost route is ``POST /api/<resource>/<action>`` with a JSON body.
  The token travels per call as ``Authorization: Bearer <token>``; the shared
  client carries no credential of its own.
- Docmost wraps every answer as ``{"data": ..., "success": true, "status": n}``;
  :meth:`DocmostClient.call` returns ``data``.
- Cookies are refused outright. Docmost's JWT strategy prefers its auth
  cookie over the bearer token, so a stored cookie could make a call run as
  someone else. The refusing ``CookieJar`` is handed to httpx as is:
  wrapping it in ``httpx.Cookies()`` copies the cookies into a fresh jar with
  the default policy and silently drops the refusal.
- A request hook makes it impossible to send any ``X-Auth-Request-*``
  header, the ``X-Mpass-Edge-Secret`` that makes Docmost trust one, or the
  ``X-Docmost-Mcp-Mint-Secret`` that makes it hand out tokens. Only the mint,
  on a client of its own, sends the last one.
- Retries (see :class:`RetryPolicy`): a read (``read=True``) retries on
  connect errors, read and write failures, protocol errors and 502/503/504. A
  write retries only when the request provably never left the process
  (``ConnectError``, ``ConnectTimeout``, ``PoolTimeout``), so a page or
  comment is never created twice. A 429 is retried once, after
  ``Retry-After``, because Docmost did not process it.
- An optional ``on_rejected`` hook sees every 401 and 403. When it returns a
  different token the request is sent once more with it (a 401 means Docmost
  did not process the request, so this is safe for writes too). Platform mode
  uses it to re-mint an expired or revoked per-user token.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from http.cookiejar import CookieJar, CookiePolicy
from typing import Any

import httpx

from docmost_mcp.client.errors import (
    AuthError,
    DocmostAPIError,
    DocmostError,
    DocmostTransportError,
    IdentityHeaderError,
    InvalidTokenError,
    MissingTokenError,
    PermissionDenied,
    ServerError,
    UnexpectedResponseError,
    error_detail,
    error_for_status,
)

IDENTITY_HEADER_PREFIX = "x-auth-request-"
EDGE_SECRET_HEADER = "X-Mpass-Edge-Secret"
MINT_SECRET_HEADER = "X-Docmost-Mcp-Mint-Secret"
TRUST_HEADERS = frozenset({EDGE_SECRET_HEADER.lower(), MINT_SECRET_HEADER.lower()})
USER_AGENT = "docmost-mcp-server"
RETRYABLE_STATUSES = frozenset({502, 503, 504})
PRE_SEND_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
IN_FLIGHT_ERRORS = (httpx.ReadTimeout, httpx.ReadError, httpx.WriteTimeout, httpx.RemoteProtocolError)

Sleep = Callable[[float], Awaitable[None]]
RejectionHook = Callable[[DocmostAPIError, str], Awaitable[str | None]]


def is_ascii_digits(value: str) -> bool:
    return value.isascii() and value.isdigit()


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 2
    base_delay_seconds: float = 0.25
    rate_limit_cap_seconds: float = 10.0
    rate_limit_default_seconds: float = 1.0

    def backoff(self, attempt: int, rng: random.Random) -> float:
        delay = self.base_delay_seconds * 2**attempt
        return delay + rng.uniform(0, delay)

    def rate_limit_wait(self, response: httpx.Response) -> float:
        raw = response.headers.get("retry-after", "").strip()
        seconds = float(raw) if is_ascii_digits(raw) else self.rate_limit_default_seconds
        return min(seconds, self.rate_limit_cap_seconds)


class _RefuseAllCookies(CookiePolicy):
    netscape = True
    rfc2965 = False
    hide_cookie2 = True

    def set_ok(self, cookie, request) -> bool:
        return False

    def return_ok(self, cookie, request) -> bool:
        return False

    def domain_return_ok(self, domain, request) -> bool:
        return False

    def path_return_ok(self, path, request) -> bool:
        return False


def cookieless_jar() -> CookieJar:
    return CookieJar(policy=_RefuseAllCookies())


def _normalised(name: str) -> str:
    return name.lower().replace("_", "-")


def is_identity_header(name: str) -> bool:
    """``X-Auth-Request-*`` in any case, with ``_`` treated as ``-`` (some proxies map one to the other)."""
    return _normalised(name).startswith(IDENTITY_HEADER_PREFIX)


def is_trust_header(name: str) -> bool:
    """An identity header, the edge secret or the mint secret; the steady-state client sends none of them."""
    return is_identity_header(name) or _normalised(name) in TRUST_HEADERS


def is_valid_token(token: str) -> bool:
    return token.isascii() and token.isprintable() and " " not in token


async def reject_identity_headers(request: httpx.Request) -> None:
    leaked = [name for name in request.headers if is_trust_header(name)]
    if leaked:
        raise IdentityHeaderError(f"refusing to send identity header(s) {', '.join(sorted(leaked))} to Docmost")


def never_sent(error: DocmostError) -> bool:
    """The request provably never left the process, so Docmost did nothing."""
    return isinstance(error, DocmostTransportError) and isinstance(error.__cause__, PRE_SEND_ERRORS)


def outcome_unknown(error: DocmostError) -> bool:
    """Docmost may or may not have acted: the connection failed mid-request, or a 5xx came back."""
    return isinstance(error, ServerError) or (isinstance(error, DocmostTransportError) and not never_sent(error))


def accepted_but_unreadable(error: DocmostError) -> bool:
    """Docmost answered 2xx, so it acted, but the body could not be decoded or had an unexpected shape."""
    if isinstance(error, UnexpectedResponseError):
        return True
    return isinstance(error, DocmostAPIError) and error.status_code < 300


def bearer_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def unwrap(response: httpx.Response) -> Any:
    """``data`` from Docmost's ``{"data": ..., "success": true}`` envelope."""
    if not response.content:
        return None
    try:
        body = response.json()
    except ValueError as exc:
        raise DocmostAPIError(response.status_code, "response was not JSON") from exc
    if not isinstance(body, dict) or "data" not in body:
        raise UnexpectedResponseError("Docmost answered without its usual data envelope")
    return body["data"]


def _retryable_transport_error(error: httpx.TransportError, read: bool) -> bool:
    if isinstance(error, PRE_SEND_ERRORS):
        return True
    return read and isinstance(error, IN_FLIGHT_ERRORS)


class DocmostClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = 30.0,
        connect_timeout_seconds: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        retry: RetryPolicy | None = None,
        sleep: Sleep | None = None,
        rng: random.Random | None = None,
        on_rejected: RejectionHook | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = httpx.Timeout(timeout_seconds, connect=connect_timeout_seconds)
        self._transport = transport
        self._retry = retry or RetryPolicy()
        self._sleep = sleep or asyncio.sleep
        self._rng = rng or random.Random()
        self._on_rejected = on_rejected
        self._http: httpx.AsyncClient | None = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                transport=self._transport,
                cookies=cookieless_jar(),
                headers={"Accept": "application/json", "User-Agent": USER_AGENT},
                event_hooks={"request": [reject_identity_headers]},
                follow_redirects=False,
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def call(
        self,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        token: str | None,
        read: bool,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """``POST`` one Docmost route and return its ``data``.

        ``read=True`` marks a route that changes nothing, so it may be retried
        after a mid-request failure.
        """
        response = await self._send(path, body or {}, token=token, read=read, headers=headers)
        return unwrap(response)

    async def _send(self, path: str, body: dict[str, Any], *, token: str | None, **options: Any) -> httpx.Response:
        try:
            return await self._attempt(path, body, token=token, **options)
        except (AuthError, PermissionDenied) as error:
            replacement = await self._on_rejected(error, token) if self._on_rejected and token else None
            if not replacement or replacement == token:
                raise
        return await self._attempt(path, body, token=replacement, **options)

    async def _attempt(
        self,
        path: str,
        body: dict[str, Any],
        *,
        token: str | None,
        read: bool,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        if not token:
            raise MissingTokenError("no Docmost token is configured for this request")
        if not is_valid_token(token):
            raise InvalidTokenError("the Docmost token must be printable ASCII without spaces")
        client = self._client()
        attempt = 0
        rate_limit_retried = False
        while True:
            request = client.build_request("POST", path, json=body, headers={**(headers or {}), **bearer_header(token)})
            try:
                response = await client.send(request)
            except httpx.TransportError as exc:
                if attempt < self._retry.max_retries and _retryable_transport_error(exc, read):
                    await self._sleep(self._retry.backoff(attempt, self._rng))
                    attempt += 1
                    continue
                raise DocmostTransportError(f"could not reach Docmost ({type(exc).__name__})") from exc

            if response.status_code == 429 and not rate_limit_retried:
                rate_limit_retried = True
                await self._sleep(self._retry.rate_limit_wait(response))
                continue
            if response.status_code in RETRYABLE_STATUSES and read and attempt < self._retry.max_retries:
                await self._sleep(self._retry.backoff(attempt, self._rng))
                attempt += 1
                continue
            if not response.is_success:
                raise error_for_status(response.status_code, error_detail(response))
            return response
