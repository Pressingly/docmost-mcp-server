"""Spaces: ``list_spaces`` and ``get_space``. Enabled by ``DOCMOST_ENABLE_SPACES`` (default on)."""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from docmost_mcp.client import DocmostError, to_tool_error
from docmost_mcp.client.models import Paginated, Space
from docmost_mcp.shaping import UNTRUSTED_NOTICE, shape_space
from docmost_mcp.tiers import Tier
from docmost_mcp.tools.context import READ, ToolContext
from docmost_mcp.tools.paging import Cursor, Limit, SpaceId, cursor_body, page_of

MODULE = "spaces"


def register(mcp: FastMCP, context: ToolContext) -> None:
    @mcp.tool(**context.tool("List spaces", READ, module=MODULE, tier=Tier.READ))
    async def list_spaces(limit: Limit = 50, cursor: Cursor = None) -> dict[str, Any] | str:
        """List the Docmost spaces you are a member of, with your role in each."""
        try:
            session = await context.session()
            result = Paginated.parse(await session.read("/spaces", cursor_body(limit, cursor)))
            spaces = result.parse_items(Space)
        except DocmostError as error:
            return to_tool_error(error)
        return page_of([shape_space(space, context.links) for space in spaces], result)

    @mcp.tool(**context.tool("Get space", READ, module=MODULE, tier=Tier.READ))
    async def get_space(space_id: SpaceId) -> dict[str, Any] | str:
        """Return one space: name, description, visibility, member count and your role in it."""
        try:
            session = await context.session()
            space = Space.parse(await session.read("/spaces/info", {"spaceId": space_id}))
        except DocmostError as error:
            return to_tool_error(error)
        return {**shape_space(space, context.links), "notice": UNTRUSTED_NOTICE}
