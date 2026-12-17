from __future__ import annotations

import pytest

from docmost_mcp.config import (
    DEFAULT_ENABLED_MODULES,
    TOOL_MODULES,
    ConfigError,
    Settings,
    module_flag,
)
from docmost_mcp.env_flags import env_flag, parse_flag


def test_from_env_reads_everything():
    settings = Settings.from_env(
        {
            "DOCMOST_URL": "https://docs.example.com/",
            "DOCMOST_HTTP_TOKEN": " tok ",
            "DOCMOST_TIMEOUT_SECONDS": "12.5",
            "DOCMOST_CONNECT_TIMEOUT_SECONDS": "3",
            "MCP_HTTP_PORT": "9000",
            "DOCMOST_PUBLIC_URL": "https://wiki.example.com/",
            "DOCMOST_READ_ONLY": "true ",
            "DOCMOST_CONFIRM_TTL_SECONDS": "120",
            "DOCMOST_ENABLE_COMMENTS": "false",
            "DOCMOST_HTTP_SHARED_TOKEN_ROUTE": "1",
        }
    )
    assert settings.docmost_url == "https://docs.example.com"
    assert settings.api_base_url == "https://docs.example.com/api"
    assert settings.browser_url == "https://wiki.example.com"
    assert settings.http_token == "tok"
    assert (settings.timeout_seconds, settings.connect_timeout_seconds) == (12.5, 3.0)
    assert settings.http_port == 9000
    assert settings.read_only is True
    assert settings.confirm_ttl_seconds == 120
    assert not settings.module_enabled("comments")
    assert settings.http_shared_token_route is True


def test_defaults():
    settings = Settings.from_env({"DOCMOST_URL": "https://docs.example.com"})
    assert settings.http_port == 8215
    assert settings.enabled_modules == DEFAULT_ENABLED_MODULES == frozenset(TOOL_MODULES)
    assert settings.browser_url == "https://docs.example.com"
    assert settings.requested_scope == "read write"


@pytest.mark.parametrize(
    ("env", "scope"),
    [
        ({}, "read write"),
        ({"DOCMOST_READ_ONLY": "true"}, "read"),
        ({"DOCMOST_ENABLE_PAGE_WRITES": "false", "DOCMOST_ENABLE_COMMENT_WRITES": "false"}, "read"),
        ({"DOCMOST_ENABLE_PAGE_WRITES": "false"}, "read write"),
    ],
)
def test_the_minted_scope_follows_the_write_tools(env, scope):
    assert Settings.from_env({"DOCMOST_URL": "https://d.test", **env}).requested_scope == scope


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({}, "DOCMOST_URL is required"),
        ({"DOCMOST_TIMEOUT_SECONDS": "x"}, "not a number"),
        ({"DOCMOST_TIMEOUT_SECONDS": "inf"}, "finite"),
        ({"DOCMOST_CONFIRM_TTL_SECONDS": "0"}, "at least 1"),
        ({"MCP_HTTP_PORT": "70000"}, "not a valid TCP port"),
    ],
)
def test_bad_values_are_refused(env, message):
    base = {} if message.startswith("DOCMOST_URL") else {"DOCMOST_URL": "https://d.test"}
    with pytest.raises(ConfigError, match=message):
        Settings.from_env({**base, **env})


def test_http_refuses_a_shared_token_without_the_opt_in():
    with pytest.raises(ConfigError, match="DOCMOST_HTTP_SHARED_TOKEN_ROUTE=true"):
        Settings(docmost_url="https://d.test", http_token="t").check_http()
    with pytest.raises(ConfigError, match="needs DOCMOST_HTTP_TOKEN"):
        Settings(docmost_url="https://d.test", http_shared_token_route=True).check_http()
    Settings(docmost_url="https://d.test").check_http()


def test_module_flags_and_parsing():
    assert module_flag("page_writes") == "DOCMOST_ENABLE_PAGE_WRITES"
    assert parse_flag(" On ") is True and parse_flag(" off") is False and parse_flag(None, True) is True
    with pytest.raises(ValueError, match="not a boolean"):
        parse_flag("ture")
    assert env_flag("X", environ={"X": "yes"}) is True


@pytest.mark.parametrize("name", ["DOCMOST_READ_ONLY", "DOCMOST_ENABLE_PAGE_WRITES", "DOCMOST_HTTP_SHARED_TOKEN_ROUTE"])
def test_a_misspelt_flag_refuses_to_start(name):
    with pytest.raises(ConfigError, match=f"{name}: 'ture' is not a boolean"):
        Settings.from_env({"DOCMOST_URL": "https://d.test", name: "ture"})
