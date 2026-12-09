"""Community HTTP mode: each caller sends their own token as ``X-Docmost-Token``.

Only requests that arrive on the ``/http/api-key`` mount use this provider;
:func:`api_key_mount` marks them and strips every ``X-Auth-Request-*`` header
and the edge and mint secrets before anything else sees the request. Nothing
from the caller other than the token is ever forwarded to Docmost.
"""

from __future__ import annotations

from fastmcp.server.dependencies import get_http_request
from starlette.types import ASGIApp, Receive, Scope, Send

from docmost_mcp.client.errors import InvalidTokenError, MissingTokenError
from docmost_mcp.client.http import is_trust_header, is_valid_token
from docmost_mcp.credentials.base import CredentialProvider, DocmostCredential

API_KEY_MOUNT_PATH = "/http/api-key"
TOKEN_HEADER = "x-docmost-token"
_SCOPE_MARKER = "docmost_mcp.api_key_mount"


def _without_trust_headers(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    return [(name, value) for name, value in headers if not is_trust_header(name.decode("latin-1"))]


def api_key_mount(app: ASGIApp) -> ASGIApp:
    """Wrap the MCP app for the ``/http/api-key`` mount."""

    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            scope = {**scope, "headers": _without_trust_headers(list(scope.get("headers", []))), _SCOPE_MARKER: True}
        await app(scope, receive, send)

    return wrapped


def _current_scope() -> Scope | None:
    try:
        return get_http_request().scope
    except RuntimeError:
        return None


def on_api_key_mount() -> bool:
    scope = _current_scope()
    return bool(scope and scope.get(_SCOPE_MARKER))


def request_token() -> str | None:
    scope = _current_scope()
    if scope is None:
        return None
    for name, value in scope.get("headers", []):
        if name.lower() == TOKEN_HEADER.encode():
            return value.decode("latin-1").strip() or None
    return None


class HeaderCredentialProvider:
    async def resolve(self) -> DocmostCredential:
        token = request_token()
        if not token:
            raise MissingTokenError("send your personal Docmost token in the X-Docmost-Token header")
        if not is_valid_token(token):
            raise InvalidTokenError("the X-Docmost-Token header must be printable ASCII without spaces")
        return DocmostCredential.for_token(token)


class MountRoutedCredentialProvider:
    """Header credentials on ``/http/api-key``, the default provider everywhere else."""

    def __init__(self, default: CredentialProvider, api_key: CredentialProvider) -> None:
        self._default = default
        self._api_key = api_key

    async def resolve(self) -> DocmostCredential:
        provider = self._api_key if on_api_key_mount() else self._default
        return await provider.resolve()
