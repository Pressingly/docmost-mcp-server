from __future__ import annotations

import dataclasses
import json

import httpx
import pytest
from fastmcp import Client

from docmost_mcp.config import WRITE_MODULES, Settings
from docmost_mcp.server import build_server
from docmost_mcp.tiers import Tier
from tests.conftest import COMMENT, PAGE, SPACE, FakeDocmost, envelope, paginated
from tests.helpers import call, data, tools

READ_TOOLS = {
    "get_me",
    "list_spaces",
    "get_space",
    "get_page",
    "list_pages",
    "list_recent_pages",
    "search_pages",
    "list_comments",
}
CONFIRMING = {
    "prepare_create_page": "create_page",
    "prepare_update_page": "update_page",
    "prepare_move_page": "move_page",
    "prepare_add_comment": "add_comment",
    "prepare_update_comment": "update_comment",
}
WRITE_TOOLS = set(CONFIRMING) | set(CONFIRMING.values())


def framed(value: str) -> bool:
    return value.startswith("<untrusted_content ") and value.endswith("</untrusted_content>")


async def test_every_tool_sets_all_four_hints_a_tier_and_a_module(settings, fake):
    registered = await tools(settings, fake)
    assert set(registered) == READ_TOOLS | WRITE_TOOLS
    for name, tool in registered.items():
        hints = tool.annotations
        assert None not in (hints.readOnlyHint, hints.destructiveHint, hints.idempotentHint, hints.openWorldHint), name
        tags = set((tool.meta or {}).get("fastmcp", {}).get("tags", []))
        assert any(tag.startswith("tier:") for tag in tags), name
        assert any(tag.startswith("module:") for tag in tags), name
        expected_tier = Tier.NONE if name == "get_me" else (Tier.WRITE if name in WRITE_TOOLS else Tier.READ)
        assert expected_tier.tag in tags, name
        assert hints.readOnlyHint is (name in READ_TOOLS), name


async def test_confirming_tools_take_only_the_token(settings, fake):
    registered = await tools(settings, fake)
    for confirming in CONFIRMING.values():
        assert set(registered[confirming].inputSchema["properties"]) == {"confirmation_token"}
    assert registered["update_page"].annotations.destructiveHint is True
    assert registered["move_page"].annotations.destructiveHint is True


async def test_read_only_registers_no_write_tool(settings, fake):
    assert set(await tools(dataclasses.replace(settings, read_only=True), fake)) == READ_TOOLS


@pytest.mark.parametrize("module", ["spaces", "pages", "search", "comments", *WRITE_MODULES])
async def test_a_disabled_module_never_registers(settings, fake, module):
    enabled = settings.enabled_modules - {module}
    names = set(await tools(dataclasses.replace(settings, enabled_modules=enabled), fake))
    assert "get_me" in names
    assert len(names) < len(READ_TOOLS | WRITE_TOOLS)


async def test_get_me(settings, fake):
    me = await data(settings, fake, "get_me")
    assert me["id"] == "u-1" and me["access"] == "unknown" and framed(me["name"])


async def test_get_me_reports_a_rejected_token(settings):
    fake = FakeDocmost().on("/users/me", "Unauthorized", status=401)
    assert (await data(settings, fake, "get_me")).startswith("Error: Docmost rejected the token (HTTP 401)")


async def test_list_spaces_pages_with_a_cursor(settings, fake):
    fake.on("/spaces", paginated([SPACE], next_cursor="c2"))
    result = await data(settings, fake, "list_spaces", {"limit": 10, "cursor": "c1"})
    assert fake.last_json("/spaces") == {"limit": 10, "cursor": "c1"}
    assert result["next_cursor"] == "c2"
    assert result["items"][0]["your_role"] == "writer"
    assert result["items"][0]["url"] == "https://docmost.test/s/eng"


async def test_get_space(settings, fake):
    fake.on("/spaces/info", SPACE)
    assert (await data(settings, fake, "get_space", {"space_id": "s-1"}))["slug"] == "eng"
    assert fake.last_json("/spaces/info") == {"spaceId": "s-1"}


async def test_get_page_reads_markdown(settings, fake):
    page = await data(settings, fake, "get_page", {"page_id": "p-1"})
    assert fake.last_json("/pages/info") == {"pageId": "p-1", "format": "markdown"}
    assert "Step one." in page["content"] and framed(page["content"])
    assert page["url"] == "https://docmost.test/s/eng/p/runbook-abc123"
    assert page["can_edit"] is True


async def test_list_pages_needs_a_space_or_parent(settings, fake):
    assert (await data(settings, fake, "list_pages")).startswith("Error: give space_id")
    fake.on("/pages/sidebar-pages", paginated([{"id": "p-2", "slugId": "z", "title": "Child", "hasChildren": True}]))
    children = await data(settings, fake, "list_pages", {"parent_page_id": "p-1"})
    assert fake.last_json("/pages/sidebar-pages") == {"pageId": "p-1", "limit": 50}
    assert children["items"][0]["has_children"] is True
    await data(settings, fake, "list_pages", {"space_id": "s-1"})
    assert fake.last_json("/pages/sidebar-pages") == {"spaceId": "s-1", "limit": 50}


async def test_list_recent_pages(settings, fake):
    fake.on("/pages/recent", paginated([PAGE]))
    result = await data(settings, fake, "list_recent_pages", {"space_id": "s-1", "limit": 5})
    assert fake.last_json("/pages/recent") == {"spaceId": "s-1", "limit": 5}
    assert result["items"][0]["id"] == "p-1"


async def test_search_pages(settings, fake):
    hit = {"id": "p-1", "slugId": "abc123", "title": "Runbook", "highlight": "a <b>step</b>", "space": SPACE}
    fake.on("/search", {"items": [hit]})
    result = await data(
        settings, fake, "search_pages", {"query": "step", "space_id": "s-1", "title_only": True, "limit": 1}
    )
    assert fake.last_json("/search") == {"query": "step", "limit": 1, "offset": 0, "spaceId": "s-1", "titleOnly": True}
    assert "a step" in result["items"][0]["highlight"]
    assert result["next_offset"] == 1


async def test_list_comments(settings, fake):
    fake.on("/comments", paginated([COMMENT]))
    result = await data(settings, fake, "list_comments", {"page_id": "p-1"})
    assert fake.last_json("/comments") == {"pageId": "p-1", "limit": 50}
    assert "Looks good" in result["items"][0]["content"]


def echo(extra: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        return envelope({**PAGE, **json.loads(request.content), **(extra or {})})

    return handler


async def run(client: Client, name: str, arguments: dict):
    return (await client.call_tool(name, arguments)).data


async def prepare_and_confirm(settings, fake, prepare: str, arguments: dict):
    async with Client(build_server(settings, transport=fake)) as client:
        preview = await run(client, prepare, arguments)
        assert isinstance(preview, dict), preview
        result = await run(client, CONFIRMING[prepare], {"confirmation_token": preview["confirmation_token"]})
        again = await run(client, CONFIRMING[prepare], {"confirmation_token": preview["confirmation_token"]})
    assert again.startswith("Error: confirmation token is unknown, already used or expired")
    return preview, result


async def test_create_page_runs_only_the_previewed_change(settings, fake):
    fake.on("/pages/create", handler=echo({"id": "p-9", "slugId": "n9"}))
    arguments = {"space_id": "s-1", "title": "Plan", "content": "# Plan", "parent_page_id": "p-1"}
    preview, created = await prepare_and_confirm(settings, fake, "prepare_create_page", arguments)
    assert fake.calls("/pages/create") and preview["preview"]["title"] == "Plan"
    assert fake.last_json("/pages/create") == {
        "spaceId": "s-1",
        "title": "Plan",
        "content": "# Plan",
        "parentPageId": "p-1",
        "format": "markdown",
    }
    assert created["status"] == "created" and created["id"] == "p-9"


async def test_create_page_refuses_a_parent_in_another_space(settings, fake):
    result = await data(settings, fake, "prepare_create_page", {"space_id": "s-2", "title": "x", "parent_page_id": "p"})
    assert result.startswith("Error: parent_page_id is in another space")


async def test_nothing_is_written_without_confirmation(settings, fake):
    await data(settings, fake, "prepare_create_page", {"space_id": "s-1", "title": "Plan"})
    assert fake.calls("/pages/create") == []
    assert (await data(settings, fake, "create_page", {"confirmation_token": "forged"})).startswith("Error:")
    assert fake.calls("/pages/create") == []


async def test_update_page_sends_markdown_with_the_operation(settings, fake):
    fake.on("/pages/update", handler=echo())
    arguments = {"page_id": "p-1", "content": "more", "operation": "append"}
    preview, updated = await prepare_and_confirm(settings, fake, "prepare_update_page", arguments)
    assert preview["preview"]["operation"] == "append"
    assert fake.last_json("/pages/update") == {
        "pageId": "p-1",
        "content": "more",
        "operation": "append",
        "format": "markdown",
    }
    assert updated["status"] == "updated"


async def test_update_page_title_only_sends_no_content(settings, fake):
    fake.on("/pages/update", handler=echo())
    await prepare_and_confirm(settings, fake, "prepare_update_page", {"page_id": "p-1", "title": "New"})
    assert fake.last_json("/pages/update") == {"pageId": "p-1", "title": "New"}


async def test_update_page_refuses_after_a_concurrent_edit(settings, fake):
    fake.on("/pages/update", handler=echo())
    async with Client(build_server(settings, transport=fake)) as client:
        preview = await run(client, "prepare_update_page", {"page_id": "p-1", "content": "x"})
        fake.on("/pages/info", {**PAGE, "updatedAt": "2026-12-09T00:00:00.000Z"})
        result = await run(client, "update_page", {"confirmation_token": preview["confirmation_token"]})
    assert result.startswith("Error: the page changed after the preview")
    assert fake.calls("/pages/update") == []


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"page_id": "p-1"}, "give a new title"),
    ],
)
async def test_update_page_needs_a_change(settings, fake, arguments, message):
    assert message in await data(settings, fake, "prepare_update_page", arguments)


async def test_update_page_refuses_a_read_only_page(settings, fake):
    fake.on("/pages/info", {**PAGE, "permissions": {"canEdit": False}})
    result = await data(settings, fake, "prepare_update_page", {"page_id": "p-1", "title": "x"})
    assert result == "Error: you can read this page but not edit it"


async def test_move_page_appends_after_the_last_sibling(settings, fake):
    siblings = [
        paginated(
            [{"id": "p-3", "slugId": "a", "position": "a0"}, {"id": "p-1", "slugId": "b", "position": "a5"}],
            next_cursor="n",
        ),
        paginated([{"id": "p-4", "slugId": "c", "position": "a2"}]),
    ]
    pages = iter(siblings)
    fake.on("/pages/sidebar-pages", handler=lambda _r: envelope(next(pages)))
    fake.on("/pages/move", {})
    arguments = {"page_id": "p-1", "parent_page_id": "p-8"}
    fake.on("/pages/info", handler=lambda r: envelope({**PAGE, "id": json.loads(r.content)["pageId"]}))
    preview, moved = await prepare_and_confirm(settings, fake, "prepare_move_page", arguments)
    assert preview["to"]["parent_page_id"] == "p-8"
    body = fake.last_json("/pages/move")
    assert body["pageId"] == "p-1" and body["parentPageId"] == "p-8"
    assert body["position"] > "a2" and 5 <= len(body["position"]) <= 12
    assert [json.loads(r.content).get("cursor") for r in fake.calls("/pages/sidebar-pages")] == [None, "n"]
    assert moved["status"] == "moved"


async def test_move_page_to_another_space(settings, fake):
    fake.on("/pages/move-to-space", {})
    await prepare_and_confirm(settings, fake, "prepare_move_page", {"page_id": "p-1", "target_space_id": "s-2"})
    assert fake.last_json("/pages/move-to-space") == {"pageId": "p-1", "spaceId": "s-2"}
    assert fake.calls("/pages/move") == []


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"page_id": "p-1", "parent_page_id": "p-2", "target_space_id": "s-2"}, "goes to its top level"),
        ({"page_id": "p-1", "parent_page_id": "p-1"}, "cannot be its own parent"),
    ],
)
async def test_move_page_refuses_impossible_moves(settings, fake, arguments, message):
    assert message in await data(settings, fake, "prepare_move_page", arguments)


async def test_add_comment_stores_a_prosemirror_json_string(settings, fake):
    fake.on("/comments/create", COMMENT)
    arguments = {"page_id": "p-1", "text": "line one\nline two", "parent_comment_id": "c-0"}
    _preview, created = await prepare_and_confirm(settings, fake, "prepare_add_comment", arguments)
    body = fake.last_json("/comments/create")
    assert body["pageId"] == "p-1" and body["type"] == "page" and body["parentCommentId"] == "c-0"
    document = json.loads(body["content"])
    assert [p["content"][0]["text"] for p in document["content"]] == ["line one", "line two"]
    assert created["status"] == "created"


async def test_update_comment(settings, fake):
    fake.on("/comments/update", COMMENT)
    await prepare_and_confirm(settings, fake, "prepare_update_comment", {"comment_id": "c-1", "text": "edited"})
    body = fake.last_json("/comments/update")
    assert body["commentId"] == "c-1" and json.loads(body["content"])["type"] == "doc"


async def test_a_write_failure_says_whether_it_happened(settings, fake):
    fake.on("/pages/create", "boom", status=500)
    _preview, result = await prepare_and_confirm(
        settings, fake, "prepare_create_page", {"space_id": "s-1", "title": "x"}
    )
    assert "may or may not have happened" in result


async def test_a_confirmation_is_bound_to_the_caller(fake):
    first = Settings(docmost_url="https://docmost.test", http_token="token-a")
    second = Settings(docmost_url="https://docmost.test", http_token="token-b")
    async with Client(build_server(first, transport=fake)) as client:
        preview = await run(client, "prepare_add_comment", {"page_id": "p-1", "text": "hi"})
    result = await call(second, fake, "add_comment", {"confirmation_token": preview["confirmation_token"]})
    assert result.data.startswith("Error: confirmation token")
    assert fake.calls("/comments/create") == []


async def test_a_read_only_token_gets_a_clear_scope_error(settings):
    fake = FakeDocmost().on("/comments/create", "insufficient_scope", status=403)
    _preview, result = await prepare_and_confirm(settings, fake, "prepare_add_comment", {"page_id": "p-1", "text": "x"})
    assert "read-only" in result


@pytest.mark.parametrize("answer", [httpx.Response(200, json={"success": True}), envelope({}), httpx.Response(200)])
@pytest.mark.parametrize(
    ("prepare", "route", "arguments"),
    [
        ("prepare_create_page", "/pages/create", {"space_id": "s-1", "title": "x"}),
        ("prepare_add_comment", "/comments/create", {"page_id": "p-1", "text": "x"}),
    ],
)
async def test_an_accepted_write_with_an_unreadable_answer_says_it_happened(
    settings, fake, answer, prepare, route, arguments
):
    fake.on(route, handler=lambda _r: answer)
    _preview, result = await prepare_and_confirm(settings, fake, prepare, arguments)
    assert "so it happened" in result


async def test_a_failed_read_before_a_move_says_nothing_moved(settings, fake):
    async with Client(build_server(settings, transport=fake)) as client:
        preview = await run(client, "prepare_move_page", {"page_id": "p-1", "parent_page_id": "p-8"})
        fake.on("/pages/sidebar-pages", "down", status=502)
        result = await run(client, "move_page", {"confirmation_token": preview["confirmation_token"]})
    assert result.endswith("; nothing was moved")
    assert fake.calls("/pages/move") == []
