"""``list_comments``: a page's comments. Enabled by ``DOCMOST_ENABLE_COMMENTS`` (default on)."""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from docmost_mcp.client import DocmostError, to_tool_error
from docmost_mcp.client.models import Comment, Paginated
from docmost_mcp.shaping import shape_comment
from docmost_mcp.tiers import Tier
from docmost_mcp.tools.context import READ, ToolContext
from docmost_mcp.tools.paging import Cursor, Limit, PageId, cursor_body, page_of

MODULE = "comments"


def register(mcp: FastMCP, context: ToolContext) -> None:
    @mcp.tool(**context.tool("List comments", READ, module=MODULE, tier=Tier.READ))
    async def list_comments(page_id: PageId, limit: Limit = 50, cursor: Cursor = None) -> dict[str, Any] | str:
        """List the comments on a page, with the text each inline comment quotes."""
        try:
            session = await context.session()
            result = Paginated.parse(await session.read("/comments", {"pageId": page_id, **cursor_body(limit, cursor)}))
            comments = result.parse_items(Comment)
        except DocmostError as error:
            return to_tool_error(error)
        return page_of([shape_comment(comment) for comment in comments], result)
