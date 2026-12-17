"""Typed views of the Docmost answers the tools read.

Every model ignores fields it does not name, so a Docmost upgrade that adds
fields changes nothing. ``Model.parse`` turns a shape mismatch into an
:class:`UnexpectedResponseError`, which a tool reports as an ``Error:`` string.
"""

from __future__ import annotations

from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from docmost_mcp.client.errors import UnexpectedResponseError


class DocmostModel(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True, frozen=True)

    @classmethod
    def parse(cls, raw: Any) -> Self:
        try:
            return cls.model_validate(raw)
        except ValidationError as exc:
            raise UnexpectedResponseError(f"Docmost answered with an unexpected {cls.__name__} shape") from exc


class Person(DocmostModel):
    id: str
    name: str | None = None


class User(DocmostModel):
    id: str
    name: str | None = None
    email: str | None = None
    role: str | None = None
    locale: str | None = None


class Workspace(DocmostModel):
    id: str
    name: str | None = None
    hostname: str | None = None


class Me(DocmostModel):
    user: User
    workspace: Workspace | None = None


class SpaceRef(DocmostModel):
    id: str
    name: str | None = None
    slug: str | None = None


class Membership(DocmostModel):
    role: str | None = None


class Space(DocmostModel):
    id: str
    name: str | None = None
    description: str | None = None
    slug: str | None = None
    visibility: str | None = None
    member_count: int | None = Field(default=None, alias="memberCount")
    membership: Membership | None = None


class Permissions(DocmostModel):
    can_edit: bool | None = Field(default=None, alias="canEdit")


class Page(DocmostModel):
    id: str
    slug_id: str = Field(alias="slugId")
    title: str | None = None
    icon: str | None = None
    content: Any = None
    space_id: str = Field(alias="spaceId")
    parent_page_id: str | None = Field(default=None, alias="parentPageId")
    position: str | None = None
    space: SpaceRef | None = None
    creator: Person | None = None
    last_updated_by: Person | None = Field(default=None, alias="lastUpdatedBy")
    permissions: Permissions | None = None
    created_at: str | None = Field(default=None, alias="createdAt")
    updated_at: str | None = Field(default=None, alias="updatedAt")
    deleted_at: str | None = Field(default=None, alias="deletedAt")


class TreePage(DocmostModel):
    id: str
    slug_id: str = Field(alias="slugId")
    title: str | None = None
    icon: str | None = None
    position: str | None = None
    space_id: str | None = Field(default=None, alias="spaceId")
    parent_page_id: str | None = Field(default=None, alias="parentPageId")
    has_children: bool | None = Field(default=None, alias="hasChildren")
    updated_at: str | None = Field(default=None, alias="updatedAt")


class SearchHit(DocmostModel):
    id: str
    slug_id: str = Field(alias="slugId")
    title: str | None = None
    highlight: str | None = None
    space: SpaceRef | None = None
    space_id: str | None = Field(default=None, alias="spaceId")
    parent_page_id: str | None = Field(default=None, alias="parentPageId")
    updated_at: str | None = Field(default=None, alias="updatedAt")


class Comment(DocmostModel):
    id: str
    page_id: str = Field(alias="pageId")
    content: Any = None
    selection: str | None = None
    type: str | None = None
    parent_comment_id: str | None = Field(default=None, alias="parentCommentId")
    creator: Person | None = None
    resolved_at: str | None = Field(default=None, alias="resolvedAt")
    created_at: str | None = Field(default=None, alias="createdAt")
    edited_at: str | None = Field(default=None, alias="editedAt")


class PageMeta(DocmostModel):
    has_next_page: bool = Field(default=False, alias="hasNextPage")
    next_cursor: str | None = Field(default=None, alias="nextCursor")


class Paginated(DocmostModel):
    """Docmost's cursor pages: ``{"items": [...], "meta": {"hasNextPage", "nextCursor", ...}}``."""

    items: list[dict[str, Any]]
    meta: PageMeta = PageMeta()

    def parse_items[M: DocmostModel](self, model: type[M]) -> list[M]:
        return [model.parse(item) for item in self.items]
