"""``search_pages``: Docmost's full-text page search. Enabled by ``DOCMOST_ENABLE_SEARCH`` (default on).

Only the core search filters are exposed. ``verifiedOnly`` is left out: it
needs a licensed feature and is refused otherwise.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from docmost_mcp.client import DocmostError, to_tool_error
from docmost_mcp.client.models import Paginated, SearchHit
from docmost_mcp.shaping import shape_search_hit
from docmost_mcp.tiers import Tier
from docmost_mcp.tools.context import READ, ToolContext
from docmost_mcp.tools.paging import SpaceId, page_of

MODULE = "search"
MAX_QUERY_CHARS = 200
MAX_OFFSET = 200


def register(mcp: FastMCP, context: ToolContext) -> None:
    @mcp.tool(**context.tool("Search pages", READ, module=MODULE, tier=Tier.READ))
    async def search_pages(
        query: Annotated[str, Field(min_length=1, max_length=MAX_QUERY_CHARS)],
        space_id: SpaceId | None = None,
        title_only: bool = False,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0, le=MAX_OFFSET)] = 0,
    ) -> dict[str, Any] | str:
        """Search the pages you can see by text, best match first, with a highlighted snippet of each."""
        body: dict[str, Any] = {"query": query, "limit": limit, "offset": offset}
        if space_id:
            body["spaceId"] = space_id
        if title_only:
            body["titleOnly"] = True
        try:
            session = await context.session()
            result = Paginated.parse(await session.read("/search", body))
            hits = result.parse_items(SearchHit)
        except DocmostError as error:
            return to_tool_error(error)
        shaped = page_of([shape_search_hit(hit, context.links) for hit in hits], result)
        if len(hits) == limit and offset + limit <= MAX_OFFSET:
            shaped["next_offset"] = offset + limit
        return shaped
