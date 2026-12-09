"""Docmost's cursor pagination, as tool arguments and results."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field

from docmost_mcp.client.models import Paginated
from docmost_mcp.shaping import UNTRUSTED_NOTICE

Limit = Annotated[int, Field(ge=1, le=100)]
Cursor = Annotated[str | None, Field(max_length=512, description="next_cursor from the previous call")]


def page_of(items: list[dict[str, Any]], result: Paginated) -> dict[str, Any]:
    paged: dict[str, Any] = {"items": items, "notice": UNTRUSTED_NOTICE}
    if result.meta.has_next_page and result.meta.next_cursor:
        paged["next_cursor"] = result.meta.next_cursor
    return paged


def cursor_body(limit: int, cursor: str | None) -> dict[str, Any]:
    return {"limit": limit, **({"cursor": cursor} if cursor else {})}


Id = Annotated[str, Field(min_length=1, max_length=64)]
SpaceId = Annotated[str, Field(min_length=1, max_length=64, description="A space id from list_spaces")]
PageId = Annotated[str, Field(min_length=1, max_length=64, description="A page id from search_pages or list_pages")]
