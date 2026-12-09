"""MCP tool modules, one per Docmost domain.

Each module exposes ``register(mcp, context)``. Every tool carries all four
MCP ``ToolAnnotations`` hints, a ``tier:*`` tag and a ``module:*`` tag, and
returns an ``Error: ...`` string instead of raising.

A module whose ``DOCMOST_ENABLE_<MODULE>`` flag is false never registers, and
``DOCMOST_READ_ONLY`` keeps every write tool unregistered. ``get_me`` is
always on.
"""

from __future__ import annotations

from types import ModuleType

from fastmcp import FastMCP

from docmost_mcp.config import Settings
from docmost_mcp.tools import comment_writes, comments, me, page_writes, pages, search, spaces
from docmost_mcp.tools.context import ToolContext

__all__ = ["MODULES", "ToolContext", "register_tools"]

MODULES: dict[str, ModuleType] = {
    "spaces": spaces,
    "pages": pages,
    "search": search,
    "comments": comments,
    "page_writes": page_writes,
    "comment_writes": comment_writes,
}


def register_tools(mcp: FastMCP, context: ToolContext, settings: Settings) -> None:
    me.register(mcp, context)
    for name, module in MODULES.items():
        if settings.module_enabled(name):
            module.register(mcp, context)
