"""Comment writes, each in two steps. Enabled by ``DOCMOST_ENABLE_COMMENT_WRITES`` (default on), off with
``DOCMOST_READ_ONLY``.

``prepare_add_comment`` and ``prepare_update_comment`` return a preview and a
confirmation token that keeps the exact text; ``add_comment`` and
``update_comment`` take only the token. Text is plain: each line becomes a
paragraph of the ProseMirror document Docmost stores. Docmost lets only a
comment's author edit it. Deleting a comment is not offered: Docmost does not
open ``/comments/delete`` to MCP tokens.
"""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from docmost_mcp.client import DocmostError, to_tool_error
from docmost_mcp.client.models import Comment
from docmost_mcp.shaping import UNTRUSTED_NOTICE, plain_text_document, shape_comment, shape_page_summary
from docmost_mcp.tiers import Tier
from docmost_mcp.tools.context import CREATE, OVERWRITE, PREPARE, ToolContext, write_failure
from docmost_mcp.tools.page_writes import ConfirmationToken, next_step, preview_text
from docmost_mcp.tools.pages import read_page
from docmost_mcp.tools.paging import Id, PageId

MODULE = "comment_writes"
ADD_ACTION = "add_comment"
UPDATE_ACTION = "update_comment"
MAX_COMMENT_CHARS = 20_000

CommentText = Annotated[str, Field(min_length=1, max_length=MAX_COMMENT_CHARS, description="Plain text")]


def comment_content(text: str) -> str:
    """Docmost validates comment content with ``@IsJSON``: a JSON string, not an object."""
    return json.dumps(plain_text_document(text), ensure_ascii=False)


def register(mcp: FastMCP, context: ToolContext) -> None:
    if not context.writes_enabled:
        return

    @mcp.tool(**context.tool("Prepare to add comment", PREPARE, module=MODULE, tier=Tier.WRITE))
    async def prepare_add_comment(
        page_id: PageId, text: CommentText, parent_comment_id: Id | None = None
    ) -> dict[str, Any] | str:
        """Preview a comment on a page, or a reply to parent_comment_id, and get a confirmation token."""
        try:
            session = await context.session()
            page = await read_page(session, page_id)
        except DocmostError as error:
            return to_tool_error(error)
        payload = {"pageId": page_id, "text": text, "parentCommentId": parent_comment_id}
        issued = await context.issue_confirmation(session, ADD_ACTION, payload)
        if isinstance(issued, str):
            return issued
        return {
            **issued,
            "page": shape_page_summary(page, context.links),
            "preview": {"reply_to": parent_comment_id, "text": preview_text(text)},
            "next_step": next_step(ADD_ACTION),
            "notice": UNTRUSTED_NOTICE,
        }

    @mcp.tool(**context.tool("Add comment", CREATE, module=MODULE, tier=Tier.WRITE))
    async def add_comment(confirmation_token: ConfirmationToken) -> dict[str, Any] | str:
        """Post the comment the user approved in prepare_add_comment's preview. The token works once."""
        try:
            session = await context.session()
        except DocmostError as error:
            return to_tool_error(error)
        payload = await context.redeem_confirmation(session, ADD_ACTION, confirmation_token)
        if isinstance(payload, str):
            return payload
        body = {"pageId": payload["pageId"], "content": comment_content(payload["text"]), "type": "page"}
        if payload.get("parentCommentId"):
            body["parentCommentId"] = payload["parentCommentId"]
        try:
            comment = Comment.parse(await session.write("/comments/create", body))
        except DocmostError as error:
            return write_failure(error, "comment")
        return {**shape_comment(comment), "status": "created"}

    @mcp.tool(**context.tool("Prepare to update comment", PREPARE, module=MODULE, tier=Tier.WRITE))
    async def prepare_update_comment(comment_id: Id, text: CommentText) -> dict[str, Any] | str:
        """Preview replacing the text of one of your comments and get a confirmation token."""
        try:
            session = await context.session()
        except DocmostError as error:
            return to_tool_error(error)
        payload = {"commentId": comment_id, "text": text}
        issued = await context.issue_confirmation(session, UPDATE_ACTION, payload)
        if isinstance(issued, str):
            return issued
        return {
            **issued,
            "preview": {"comment_id": comment_id, "new_text": preview_text(text)},
            "next_step": next_step(UPDATE_ACTION),
        }

    @mcp.tool(**context.tool("Update comment", OVERWRITE, module=MODULE, tier=Tier.WRITE))
    async def update_comment(confirmation_token: ConfirmationToken) -> dict[str, Any] | str:
        """Replace a comment's text as the user approved in prepare_update_comment's preview. The token works once."""
        try:
            session = await context.session()
        except DocmostError as error:
            return to_tool_error(error)
        payload = await context.redeem_confirmation(session, UPDATE_ACTION, confirmation_token)
        if isinstance(payload, str):
            return payload
        body = {"commentId": payload["commentId"], "content": comment_content(payload["text"])}
        try:
            comment = Comment.parse(await session.write("/comments/update", body))
        except DocmostError as error:
            return write_failure(error, "comment update")
        return {**shape_comment(comment), "status": "updated"}
