"""Page writes, each in two steps. Enabled by ``DOCMOST_ENABLE_PAGE_WRITES``, off with ``DOCMOST_READ_ONLY``.

``prepare_create_page``, ``prepare_update_page`` and ``prepare_move_page``
change nothing: they check the request, return a preview and a confirmation
token bound to the caller, the action and the exact change, which the server
keeps. ``create_page``, ``update_page`` and ``move_page`` take only that
token, so the change that runs is the one the user saw.

- An update re-reads the page and refuses when it changed after the preview,
  so a ``replace`` never overwrites edits the user did not see.
- A move within a space appends the page after the last child of its new
  parent; Docmost needs an explicit order key for that (:mod:`docmost_mcp.positions`).
  A move to another space goes to that space's top level.
- Deleting a page is not offered: Docmost does not open ``/pages/delete`` to
  MCP tokens.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from pydantic import Field

from docmost_mcp.client import DocmostError, to_tool_error
from docmost_mcp.client.models import Page, Paginated, TreePage
from docmost_mcp.positions import PositionError, key_after
from docmost_mcp.shaping import UNTRUSTED_NOTICE, page_title, shape_page_summary
from docmost_mcp.tiers import Tier
from docmost_mcp.tools.context import CREATE, OVERWRITE, PREPARE, DocmostSession, ToolContext, write_failure
from docmost_mcp.tools.pages import read_page
from docmost_mcp.tools.paging import PageId, SpaceId

MODULE = "page_writes"
CREATE_ACTION = "create_page"
UPDATE_ACTION = "update_page"
MOVE_ACTION = "move_page"
MAX_CONTENT_CHARS = 200_000
MAX_TITLE_CHARS = 500
PREVIEW_CHARS = 600
SIBLING_PAGE_SIZE = 100
MAX_SIBLING_PAGES = 50

Title = Annotated[str, Field(min_length=1, max_length=MAX_TITLE_CHARS)]
Markdown = Annotated[str, Field(max_length=MAX_CONTENT_CHARS, description="Page body as Markdown")]
ConfirmationToken = Annotated[str, Field(min_length=1, max_length=200, description="From the matching prepare_ tool")]
Operation = Literal["replace", "append", "prepend"]


class SiblingLimitError(Exception):
    pass


def preview_text(text: str | None) -> dict[str, Any] | None:
    if text is None:
        return None
    cut = text[:PREVIEW_CHARS]
    return {"chars": len(text), "start": cut, **({"truncated": True} if len(text) > PREVIEW_CHARS else {})}


def next_step(confirm_tool: str) -> str:
    return (
        f"Show this preview to the user. Only after they approve it, call {confirm_tool} with confirmation_token. "
        "Nothing has changed yet."
    )


def location(page: Page) -> dict[str, Any]:
    return {"space_id": page.space_id, "parent_page_id": page.parent_page_id}


async def sibling_positions(session: DocmostSession, target: dict[str, str], moving_id: str) -> list[str]:
    """Order keys of every page under ``target`` but the one being moved, walking Docmost's cursor pages."""
    positions: list[str] = []
    cursor: str | None = None
    for _ in range(MAX_SIBLING_PAGES):
        body = {**target, "limit": SIBLING_PAGE_SIZE, **({"cursor": cursor} if cursor else {})}
        result = Paginated.parse(await session.read("/pages/sidebar-pages", body))
        positions += [page.position for page in result.parse_items(TreePage) if page.position and page.id != moving_id]
        if not (result.meta.has_next_page and result.meta.next_cursor):
            return positions
        cursor = result.meta.next_cursor
    raise SiblingLimitError(f"the new parent has more than {SIBLING_PAGE_SIZE * MAX_SIBLING_PAGES} pages")


async def end_position(session: DocmostSession, page: Page, parent_page_id: str | None) -> str:
    target = {"pageId": parent_page_id} if parent_page_id else {"spaceId": page.space_id}
    positions = await sibling_positions(session, target, page.id)
    return key_after(max(positions) if positions else None)


def register(mcp: FastMCP, context: ToolContext) -> None:
    if not context.writes_enabled:
        return

    @mcp.tool(**context.tool("Prepare to create page", PREPARE, module=MODULE, tier=Tier.WRITE))
    async def prepare_create_page(
        space_id: SpaceId, title: Title, content: Markdown = "", parent_page_id: PageId | None = None
    ) -> dict[str, Any] | str:
        """Preview a new page and get a confirmation token. Nothing is created yet.

        The page goes at the end of the space's top level, or under parent_page_id.
        """
        try:
            session = await context.session()
            parent = await read_page(session, parent_page_id) if parent_page_id else None
        except DocmostError as error:
            return to_tool_error(error)
        if parent is not None and parent.space_id != space_id:
            return "Error: parent_page_id is in another space; pass that page's space_id"
        payload = {"spaceId": space_id, "title": title, "content": content, "parentPageId": parent_page_id}
        issued = await context.issue_confirmation(session, CREATE_ACTION, payload)
        if isinstance(issued, str):
            return issued
        return {
            **issued,
            "preview": {
                "space_id": space_id,
                "parent": shape_page_summary(parent, context.links) if parent else None,
                "title": title,
                "content": preview_text(content),
            },
            "next_step": next_step(CREATE_ACTION),
            "notice": UNTRUSTED_NOTICE,
        }

    @mcp.tool(**context.tool("Create page", CREATE, module=MODULE, tier=Tier.WRITE))
    async def create_page(confirmation_token: ConfirmationToken) -> dict[str, Any] | str:
        """Create the page the user approved in prepare_create_page's preview. The token works once."""
        try:
            session = await context.session()
        except DocmostError as error:
            return to_tool_error(error)
        payload = await context.redeem_confirmation(session, CREATE_ACTION, confirmation_token)
        if isinstance(payload, str):
            return payload
        body = {key: value for key, value in payload.items() if value is not None}
        try:
            page = Page.parse(await session.write("/pages/create", {**body, "format": "markdown"}))
        except DocmostError as error:
            return write_failure(error, "page creation")
        return {**shape_page_summary(page, context.links), "status": "created"}

    @mcp.tool(**context.tool("Prepare to update page", PREPARE, module=MODULE, tier=Tier.WRITE))
    async def prepare_update_page(
        page_id: PageId,
        title: Title | None = None,
        content: Markdown | None = None,
        operation: Operation = "replace",
    ) -> dict[str, Any] | str:
        """Preview a change to a page's title and/or content and get a confirmation token. Nothing changes yet.

        ``operation`` says what to do with ``content``: replace the whole body,
        or append or prepend it.
        """
        if title is None and content is None:
            return "Error: give a new title, new content, or both"
        try:
            session = await context.session()
            page = await read_page(session, page_id)
        except DocmostError as error:
            return to_tool_error(error)
        if page.permissions and page.permissions.can_edit is False:
            return "Error: you can read this page but not edit it"
        change = {"title": title, "content": content, "operation": operation if content is not None else None}
        payload = {"pageId": page_id, "updatedAt": page.updated_at, **change}
        issued = await context.issue_confirmation(session, UPDATE_ACTION, payload)
        if isinstance(issued, str):
            return issued
        return {
            **issued,
            "page": shape_page_summary(page, context.links),
            "preview": {
                "new_title": title,
                "operation": change["operation"],
                "content": preview_text(content),
                "current_content_chars": len(page.content) if isinstance(page.content, str) else None,
            },
            "next_step": next_step(UPDATE_ACTION),
            "notice": UNTRUSTED_NOTICE,
        }

    @mcp.tool(**context.tool("Update page", OVERWRITE, module=MODULE, tier=Tier.WRITE))
    async def update_page(confirmation_token: ConfirmationToken) -> dict[str, Any] | str:
        """Apply the page change the user approved in prepare_update_page's preview. The token works once."""
        try:
            session = await context.session()
        except DocmostError as error:
            return to_tool_error(error)
        payload = await context.redeem_confirmation(session, UPDATE_ACTION, confirmation_token)
        if isinstance(payload, str):
            return payload
        try:
            current = await read_page(session, payload["pageId"])
        except DocmostError as error:
            return to_tool_error(error)
        if current.updated_at != payload["updatedAt"]:
            return "Error: the page changed after the preview, so nothing was changed; prepare the update again"
        body = {key: value for key, value in payload.items() if value is not None and key != "updatedAt"}
        if "content" in body:
            body["format"] = "markdown"
        try:
            page = Page.parse(await session.write("/pages/update", body))
        except DocmostError as error:
            return write_failure(error, "page update")
        return {**shape_page_summary(page, context.links), "status": "updated"}

    @mcp.tool(**context.tool("Prepare to move page", PREPARE, module=MODULE, tier=Tier.WRITE))
    async def prepare_move_page(
        page_id: PageId,
        parent_page_id: PageId | None = None,
        target_space_id: SpaceId | None = None,
    ) -> dict[str, Any] | str:
        """Preview moving a page (with its children) and get a confirmation token. Nothing moves yet.

        Give parent_page_id to move it under that page, neither argument to
        move it to its space's top level, or target_space_id to move it to
        another space's top level.
        """
        if parent_page_id and target_space_id:
            return "Error: a move to another space goes to its top level; give parent_page_id or target_space_id"
        if parent_page_id == page_id:
            return "Error: a page cannot be its own parent"
        try:
            session = await context.session()
            page = await read_page(session, page_id)
            parent = await read_page(session, parent_page_id) if parent_page_id else None
        except DocmostError as error:
            return to_tool_error(error)
        if parent is not None and parent.space_id != page.space_id:
            return "Error: the new parent is in another space; move the page to that space first"
        to_space = target_space_id if target_space_id and target_space_id != page.space_id else None
        payload = {"pageId": page_id, "parentPageId": parent_page_id, "spaceId": to_space}
        issued = await context.issue_confirmation(session, MOVE_ACTION, payload)
        if isinstance(issued, str):
            return issued
        return {
            **issued,
            "page": shape_page_summary(page, context.links),
            "from": location(page),
            "to": {
                "space_id": to_space or page.space_id,
                "parent_page_id": parent_page_id,
                "parent_title": page_title(parent.id, parent.title) if parent else None,
            },
            "next_step": next_step(MOVE_ACTION),
            "notice": UNTRUSTED_NOTICE,
        }

    @mcp.tool(**context.tool("Move page", OVERWRITE, module=MODULE, tier=Tier.WRITE))
    async def move_page(confirmation_token: ConfirmationToken) -> dict[str, Any] | str:
        """Move the page the user approved in prepare_move_page's preview. The token works once."""
        try:
            session = await context.session()
        except DocmostError as error:
            return to_tool_error(error)
        payload = await context.redeem_confirmation(session, MOVE_ACTION, confirmation_token)
        if isinstance(payload, str):
            return payload
        parent_page_id = payload.get("parentPageId")
        try:
            page = await read_page(session, payload["pageId"])
            position = None if payload.get("spaceId") else await end_position(session, page, parent_page_id)
        except (SiblingLimitError, PositionError) as error:
            return f"Error: {error}; nothing was moved"
        except DocmostError as error:
            return f"{to_tool_error(error)}; nothing was moved"
        try:
            if position is None:
                await session.write("/pages/move-to-space", {"pageId": page.id, "spaceId": payload["spaceId"]})
                destination = {"space_id": payload["spaceId"], "parent_page_id": None}
            else:
                body = {"pageId": page.id, "position": position, "parentPageId": parent_page_id}
                await session.write("/pages/move", body)
                destination = {"space_id": page.space_id, "parent_page_id": parent_page_id}
        except DocmostError as error:
            return write_failure(error, "move")
        return {"id": page.id, "status": "moved", **destination, "url": shape_page_summary(page, context.links)["url"]}
