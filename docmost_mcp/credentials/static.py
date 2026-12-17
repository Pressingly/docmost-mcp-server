"""Community mode: one operator-supplied token from ``DOCMOST_HTTP_TOKEN``."""

from __future__ import annotations

from docmost_mcp.client.errors import MissingTokenError
from docmost_mcp.credentials.base import DocmostCredential


class StaticCredentialProvider:
    def __init__(self, token: str | None) -> None:
        self._token = token

    async def resolve(self) -> DocmostCredential:
        if not self._token:
            raise MissingTokenError("no Docmost token is configured for this request")
        return DocmostCredential.for_token(self._token)
