"""Errors raised by the Docmost client.

Tools never let these escape: :func:`to_tool_error` turns any of them into
the short ``Error: ...`` string a tool returns to the model.
"""

from __future__ import annotations

import httpx

INSUFFICIENT_SCOPE = "insufficient_scope"
ENDPOINT_CLOSED_TO_TOKENS = "oauth tokens cannot access this endpoint"


class DocmostError(Exception):
    """Base class for every failure talking to Docmost."""


class IdentityHeaderError(DocmostError):
    """An identity or trust header was about to leave the process.

    ``X-Auth-Request-*`` and the edge secret make an SSO-fronted Docmost
    trust the named identity; the mint secret makes it hand out tokens. The
    steady-state client must never send one, whatever the caller supplied.
    """


class MissingTokenError(DocmostError):
    """No Docmost token is available for this call."""


class InvalidTokenError(DocmostError):
    """The token cannot be sent as a header (non-ASCII, control characters or spaces)."""


class UnexpectedResponseError(DocmostError):
    """Docmost answered successfully, but not with the shape this server expects."""


class DocmostTransportError(DocmostError):
    """The request never produced a response (DNS, connect, timeout)."""


class DocmostAPIError(DocmostError):
    """Docmost answered with a non-success HTTP status."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class BadRequestError(DocmostAPIError):
    """HTTP 400: Docmost rejected the request body."""


class AuthError(DocmostAPIError):
    """HTTP 401: the token is invalid, expired or revoked."""


class PermissionDenied(DocmostAPIError):
    """HTTP 403: the user's space or page permissions forbid the action."""


class ScopeDenied(PermissionDenied):
    """HTTP 403 ``insufficient_scope``: the token was minted read-only."""


class EndpointClosedError(PermissionDenied):
    """HTTP 403: Docmost does not open this endpoint to MCP or OAuth tokens."""


class NotFoundError(DocmostAPIError):
    """HTTP 404: the object does not exist or is not visible to this user."""


class ConflictError(DocmostAPIError):
    """HTTP 409: the object changed under the request; retry."""


class RateLimitedError(DocmostAPIError):
    """HTTP 429: Docmost is throttling this client."""


class ServerError(DocmostAPIError):
    """HTTP 5xx: Docmost, or the proxy in front of it, failed."""


_ERRORS_BY_STATUS: dict[int, type[DocmostAPIError]] = {
    400: BadRequestError,
    401: AuthError,
    404: NotFoundError,
    409: ConflictError,
    429: RateLimitedError,
}


def _forbidden(detail: str) -> type[PermissionDenied]:
    lowered = detail.strip().lower()
    if lowered == INSUFFICIENT_SCOPE:
        return ScopeDenied
    if lowered == ENDPOINT_CLOSED_TO_TOKENS:
        return EndpointClosedError
    return PermissionDenied


def error_for_status(status_code: int, detail: str) -> DocmostAPIError:
    if status_code == 403:
        return _forbidden(detail)(status_code, detail)
    if status_code >= 500:
        return ServerError(status_code, detail)
    return _ERRORS_BY_STATUS.get(status_code, DocmostAPIError)(status_code, detail)


def _message(body: dict) -> str | None:
    """NestJS errors: ``{"message": str | [str], "error": str, "statusCode": int}``."""
    message = body.get("message")
    if isinstance(message, list):
        parts = [str(item) for item in message if isinstance(item, str | int | float)]
        return "; ".join(parts) or None
    if isinstance(message, str) and message:
        return message
    error = body.get("error")
    return error if isinstance(error, str) and error else None


def error_detail(response: httpx.Response) -> str:
    fallback = response.reason_phrase or "unexpected response"
    try:
        body = response.json()
    except ValueError:
        return fallback
    if not isinstance(body, dict):
        return fallback
    return _message(body) or fallback


def to_tool_error(error: DocmostError) -> str:
    match error:
        case ScopeDenied():
            return (
                "Error: this server's Docmost token is read-only (HTTP 403 insufficient_scope); "
                "write tools are disabled for this deployment"
            )
        case EndpointClosedError():
            return "Error: Docmost does not open this action to MCP tokens (HTTP 403)"
        case AuthError():
            return "Error: Docmost rejected the token (HTTP 401); it is invalid, expired or revoked"
        case PermissionDenied():
            return (
                f"Error: permission denied (HTTP 403: {error.detail}); "
                "your Docmost space or page permissions do not allow this"
            )
        case NotFoundError():
            return "Error: not found (HTTP 404), or not visible to this user"
        case BadRequestError():
            return f"Error: Docmost rejected the request (HTTP 400): {error.detail}"
        case ConflictError():
            return f"Error: the item changed while this request ran (HTTP 409: {error.detail}); try again"
        case RateLimitedError():
            return "Error: Docmost is rate limiting requests (HTTP 429); try again shortly"
        case ServerError():
            return f"Error: Docmost had a server error (HTTP {error.status_code}); try again later"
        case DocmostAPIError():
            return f"Error: Docmost returned HTTP {error.status_code} ({error.detail})"
    return f"Error: {error}"
