"""Pages: ``get_page``, ``list_pages`` and ``list_recent_pages``. Enabled by ``DOCMOST_ENABLE_PAGES`` (default on).

Page bodies are read as Markdown (``format: "markdown"`` on ``/pages/info``),
which Docmost converts from its own document model.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from docmost_mcp.client import DocmostError, to_tool_error
from docmost_mcp.client.models import Page, Paginated, TreePage
from docmost_mcp.shaping import MAX_BODY_CHARS, UNTRUSTED_NOTICE, shape_page, shape_page_summary, shape_tree_page
from docmost_mcp.tiers import Tier
from docmost_mcp.tools.context import READ, DocmostSession, ToolContext
from docmost_mcp.tools.paging import Cursor, Limit, PageId, SpaceId, cursor_body, page_of

MODULE = "pages"
MAX_CHARS_LIMIT = 50_000


async def read_page(session: DocmostSession, page_id: str) -> Page:
    return Page.parse(await session.read("/pages/info", {"pageId": page_id, "format": "markdown"}))


def register(mcp: FastMCP, context: ToolContext) -> None:
    @mcp.tool(**context.tool("Get page", READ, module=MODULE, tier=Tier.READ))
    async def get_page(
        page_id: PageId,
        offset: Annotated[int, Field(ge=0, description="Start reading at this character")] = 0,
        max_chars: Annotated[int, Field(ge=100, le=MAX_CHARS_LIMIT)] = MAX_BODY_CHARS,
    ) -> dict[str, Any] | str:
        """Read one page: title, space, authors and its content as Markdown, cut to max_chars from offset."""
        try:
            session = await context.session()
            page = await read_page(session, page_id)
        except DocmostError as error:
            return to_tool_error(error)
        return {**shape_page(page, context.links, max_chars=max_chars, offset=offset), "notice": UNTRUSTED_NOTICE}

    @mcp.tool(**context.tool("List pages", READ, module=MODULE, tier=Tier.READ))
    async def list_pages(
        space_id: SpaceId | None = None,
        parent_page_id: PageId | None = None,
        limit: Limit = 50,
        cursor: Cursor = None,
    ) -> dict[str, Any] | str:
        """List the top-level pages of a space, or the child pages of parent_page_id, in sidebar order.

        Give space_id for the top level, or parent_page_id for one page's children.
        """
        if not space_id and not parent_page_id:
            return "Error: give space_id (top-level pages) or parent_page_id (child pages)"
        target = {"pageId": parent_page_id} if parent_page_id else {"spaceId": space_id}
        try:
            session = await context.session()
            result = Paginated.parse(
                await session.read("/pages/sidebar-pages", {**target, **cursor_body(limit, cursor)})
            )
            pages = result.parse_items(TreePage)
        except DocmostError as error:
            return to_tool_error(error)
        return page_of([shape_tree_page(page, context.links) for page in pages], result)

    @mcp.tool(**context.tool("List recent pages", READ, module=MODULE, tier=Tier.READ))
    async def list_recent_pages(
        space_id: SpaceId | None = None, limit: Limit = 20, cursor: Cursor = None
    ) -> dict[str, Any] | str:
        """List recently updated pages you can see, across all your spaces or in one space."""
        body = {**({"spaceId": space_id} if space_id else {}), **cursor_body(limit, cursor)}
        try:
            session = await context.session()
            result = Paginated.parse(await session.read("/pages/recent", body))
            pages = result.parse_items(Page)
        except DocmostError as error:
            return to_tool_error(error)
        return page_of([shape_page_summary(page, context.links) for page in pages], result)
