"""``get_me``: the smoke tool that proves the token and the connection work, and says why when they do not."""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from docmost_mcp.client import DocmostError, to_tool_error
from docmost_mcp.client.models import Me
from docmost_mcp.shaping import shape_me
from docmost_mcp.tiers import Tier
from docmost_mcp.tools.context import READ, ToolContext


def describe_tier(tier: Tier | None) -> str:
    return "unknown" if tier is None else tier.name.lower()


def register(mcp: FastMCP, context: ToolContext) -> None:
    @mcp.tool(**context.tool("Get current Docmost user", READ, module="me", tier=Tier.NONE))
    async def get_me() -> dict[str, Any] | str:
        """Return the Docmost user this server acts as: id, name, email, workspace role and access.

        ``access`` is ``write`` (read and write tools), ``read`` (read tools
        only) or ``unknown`` (a personal token, whose scope Docmost alone
        knows). When no other tool is listed, call this to read why.
        """
        try:
            session = await context.session()
            me = Me.parse(await session.read("/users/me"))
        except DocmostError as error:
            return to_tool_error(error)
        return {**shape_me(me), "access": describe_tier(session.credential.tier)}
