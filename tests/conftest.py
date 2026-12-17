from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from docmost_mcp.config import Settings

Handler = Callable[[httpx.Request], httpx.Response]

ME = {
    "user": {"id": "u-1", "name": "Ada Writer", "email": "ada@example.com", "role": "member"},
    "workspace": {"id": "w-1", "name": "Example"},
}
SPACE = {
    "id": "s-1",
    "name": "Engineering",
    "description": "Docs",
    "slug": "eng",
    "visibility": "private",
    "memberCount": 4,
    "membership": {"userId": "u-1", "role": "writer"},
}
PAGE = {
    "id": "p-1",
    "slugId": "abc123",
    "title": "Runbook",
    "content": "# Runbook\n\nStep one.",
    "spaceId": "s-1",
    "parentPageId": None,
    "position": "a0",
    "space": {"id": "s-1", "name": "Engineering", "slug": "eng"},
    "creator": {"id": "u-2", "name": "Bob"},
    "lastUpdatedBy": {"id": "u-1", "name": "Ada Writer"},
    "permissions": {"canEdit": True, "hasRestriction": False},
    "createdAt": "2026-12-01T10:00:00.000Z",
    "updatedAt": "2026-12-02T10:00:00.000Z",
}
COMMENT = {
    "id": "c-1",
    "pageId": "p-1",
    "content": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Looks good"}]}]},
    "selection": None,
    "type": "page",
    "creator": {"id": "u-2", "name": "Bob"},
    "createdAt": "2026-12-03T10:00:00.000Z",
}


def envelope(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"data": data, "success": True, "status": status})


def paginated(items: list[dict[str, Any]], next_cursor: str | None = None) -> dict[str, Any]:
    return {"items": items, "meta": {"limit": 20, "hasNextPage": next_cursor is not None, "nextCursor": next_cursor}}


@pytest.fixture
def settings() -> Settings:
    return Settings(docmost_url="https://docmost.test", http_token="secret-token")


@pytest.fixture
def shared_settings(settings) -> Settings:
    """HTTP settings that opt in to serving ``/mcp`` with the static token."""
    return dataclasses.replace(settings, http_shared_token_route=True)


@pytest.fixture
def api_key_settings(settings) -> Settings:
    """HTTP settings with no static token: only ``/http/api-key/mcp`` is served."""
    return dataclasses.replace(settings, http_token=None)


class RecordingTransport(httpx.MockTransport):
    def __init__(self, handler: Handler) -> None:
        self.requests: list[httpx.Request] = []

        def record(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        super().__init__(record)


@pytest.fixture
def recording_transport() -> Callable[[Handler], RecordingTransport]:
    return RecordingTransport


class FakeDocmost(RecordingTransport):
    """A routed fake of Docmost's ``POST /api/...`` routes; answers are wrapped in Docmost's data envelope."""

    def __init__(self) -> None:
        self.routes: dict[str, Handler] = {}
        super().__init__(self._dispatch)
        self.on("/users/me", ME)
        self.on("/pages/info", PAGE)

    def on(self, path: str, data: Any = None, *, status: int = 200, handler: Handler | None = None) -> FakeDocmost:
        if handler is not None:
            self.routes[f"/api{path}"] = handler
        elif status >= 400:
            self.routes[f"/api{path}"] = lambda _r: httpx.Response(
                status, json={"message": data, "error": "Error", "statusCode": status}
            )
        else:
            self.routes[f"/api{path}"] = lambda _r: envelope(data, status)
        return self

    def _dispatch(self, request: httpx.Request) -> httpx.Response:
        route = self.routes.get(request.url.path)
        if request.method != "POST" or route is None:
            return httpx.Response(404, json={"message": "Cannot POST", "statusCode": 404})
        return route(request)

    def calls(self, path: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path == f"/api{path}"]

    def last_json(self, path: str) -> Any:
        return json.loads(self.calls(path)[-1].content)


@pytest.fixture
def fake() -> FakeDocmost:
    return FakeDocmost()
