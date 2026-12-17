from __future__ import annotations

import json
import logging
import sys

import httpx
import pytest
from fakeredis import FakeAsyncRedis
from fastmcp.server.auth.oidc_proxy import OIDCConfiguration, OIDCProxy
from key_value.aio.stores.memory import MemoryStore
from starlette.applications import Starlette
from starlette.testclient import TestClient

from docmost_mcp import __main__ as cli
from docmost_mcp import platform
from docmost_mcp.config import ConfigError
from docmost_mcp.credentials.header import API_KEY_MOUNT_PATH
from docmost_mcp.platform import http as platform_http
from docmost_mcp.platform.mint import EXPIRY_MARGIN_SECONDS, UPSTREAM_REFRESH_LEAD_SECONDS
from docmost_mcp.platform.settings import (
    DEFAULT_ACCESS_TOKEN_TTL_SECONDS,
    REFRESH_TOKEN_FALLBACK_SECONDS,
    PlatformSettings,
    community_settings,
)
from docmost_mcp.platform.storage import MemoryKeyValue
from tests.conftest import FakeDocmost
from tests.helpers import MCP_HEADERS, rpc, tool_names

ISSUER = "https://cognito-idp.ap-southeast-1.amazonaws.com/ap-southeast-1_test"
DISCOVERY = OIDCConfiguration(
    strict=False,
    issuer=ISSUER,
    authorization_endpoint="https://auth.example.test/oauth2/authorize",
    token_endpoint="https://auth.example.test/oauth2/token",
    jwks_uri=f"{ISSUER}/.well-known/jwks.json",
)
ENV = {
    "MCP_BASE_URL": "https://docs-docmost-mcp.example.test/",
    "COGNITO_USER_POOL_ID": "ap-southeast-1_test",
    "COGNITO_AWS_REGION": "ap-southeast-1",
    "OIDC_CLIENT_ID": "cognito-app-client",
    "OIDC_CLIENT_SECRET": "cognito-app-secret",
    "DOCMOST_INTERNAL_BASE_URL": "http://docmost:3000/",
    "DOCMOST_MCP_MINT_SECRET": "mint-secret-for-tests-0123456789abcdef",
    "DOCMOST_URL": "https://docs.example.test",
    "DEFAULT_EMAIL_DOMAIN": "Users.Example.com",
    "MCP_ALLOWED_CLIENT_REDIRECT_URIS": "https://claude.ai/api/mcp/auth_callback",
}


@pytest.fixture(autouse=True)
def discovery(monkeypatch):
    monkeypatch.setattr(OIDCProxy, "get_oidc_configuration", lambda *_args, **_kwargs: DISCOVERY)


def test_settings_read_the_platform_env():
    settings = PlatformSettings.from_env(
        {
            **ENV,
            "MCP_OIDC_SCOPES": "openid, email profile",
            "MCP_ALLOWED_CLIENT_REDIRECT_URIS": "https://claude.ai/api/mcp/auth_callback, http://localhost:*/*",
            "MCP_ACCESS_TOKEN_TTL_SECONDS": "3600",
            "MCP_LOG_LEVEL": "debug",
            "MCP_ALLOWED_ORIGINS": "https://a.test,https://b.test",
            "MCP_ENV": "Production",
        }
    )

    assert settings.base_url == "https://docs-docmost-mcp.example.test"
    assert settings.internal_url == "http://docmost:3000"
    assert settings.default_email_domain == "users.example.com"
    assert settings.scopes == ("openid", "email", "profile")
    assert settings.redirect_allowlist == ["https://claude.ai/api/mcp/auth_callback", "http://localhost:*/*"]
    assert settings.access_token_ttl_seconds == 3600
    assert settings.log_level == "DEBUG"
    assert settings.cors_origins == ("https://a.test", "https://b.test")
    assert settings.production is True
    assert settings.http_api_key_route is False
    assert settings.key_material == "cognito-app-secret"
    assert "cognito-app-secret" not in repr(settings)


def test_settings_defaults():
    settings = PlatformSettings.from_env(
        {**ENV, "OIDC_CLIENT_SECRET": "", "MCP_JWT_SIGNING_KEY": "k", "MCP_LOG_LEVEL": "x"}
    )

    assert settings.scopes == ("openid",)
    assert settings.redirect_allowlist == ["https://claude.ai/api/mcp/auth_callback"]
    assert settings.access_token_ttl_seconds == DEFAULT_ACCESS_TOKEN_TTL_SECONDS
    assert settings.cors_origins == ("*",)
    assert settings.log_level == "INFO"
    assert settings.http_api_key_route is False
    assert settings.key_material == "k"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("true", True),
        (" TRUE ", True),
        ("1", True),
        ("false", False),
        ("no", False),
        ("", False),
    ],
)
def test_settings_read_the_api_key_route_flag(raw, expected):
    assert PlatformSettings.from_env({**ENV, "DOCMOST_HTTP_API_KEY_ROUTE": raw}).http_api_key_route is expected


@pytest.mark.parametrize(
    "name", ["DOCMOST_HTTP_API_KEY_ROUTE", "MCP_ALLOW_ANY_REDIRECT_URI", "DOCMOST_REAL_EMAILS_ONLY"]
)
@pytest.mark.parametrize("raw", ["ture", "enabled"])
def test_a_misspelt_safety_flag_refuses_to_start(name, raw):
    with pytest.raises(ConfigError, match=f"{name}: '{raw}' is not a boolean"):
        PlatformSettings.from_env({**ENV, name: raw})


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"DEFAULT_EMAIL_DOMAIN": ""}, "DEFAULT_EMAIL_DOMAIN"),
        ({"DOCMOST_INTERNAL_BASE_URL": " "}, "DOCMOST_INTERNAL_BASE_URL"),
        ({"DOCMOST_MCP_MINT_SECRET": ""}, "DOCMOST_MCP_MINT_SECRET"),
        ({"DOCMOST_MCP_MINT_SECRET": "x" * 31}, "shorter than 32 characters"),
        ({"DOCMOST_MCP_MINT_SECRET": "CHANGE_ME_" + "x" * 40}, "a placeholder"),
        ({"OIDC_CLIENT_SECRET": ""}, "MCP_JWT_SIGNING_KEY"),
        ({"DOCMOST_HTTP_TOKEN": "shared"}, "never uses a shared token"),
        ({"DOCMOST_HTTP_SHARED_TOKEN_ROUTE": "true"}, "never uses a shared token"),
        ({"MCP_ACCESS_TOKEN_TTL_SECONDS": "0"}, "at least 1"),
        ({"MCP_ALLOWED_CLIENT_REDIRECT_URIS": ""}, "MCP_ALLOW_ANY_REDIRECT_URI=true"),
        ({"MCP_ALLOWED_CLIENT_REDIRECT_URIS": " , "}, "MCP_ALLOW_ANY_REDIRECT_URI=true"),
        ({"MCP_ALLOWED_CLIENT_REDIRECT_URIS": "", "MCP_ALLOW_ANY_REDIRECT_URI": "false"}, "is empty"),
        ({"DEFAULT_EMAIL_DOMAIN": "user@users.example.com"}, "bare domain"),
        ({"DEFAULT_EMAIL_DOMAIN": "https://users.example.com"}, "bare domain"),
        ({"DEFAULT_EMAIL_DOMAIN": "users.example.com."}, "bare domain"),
        ({"DEFAULT_EMAIL_DOMAIN": "users.example.com/x"}, "bare domain"),
        ({"DEFAULT_EMAIL_DOMAIN": "-users.example.com"}, "bare domain"),
    ],
)
def test_settings_refuse_an_unsafe_or_incomplete_env(overrides, message):
    with pytest.raises(ConfigError, match=message):
        PlatformSettings.from_env({**ENV, **overrides})


def test_community_settings_call_the_internal_url_and_link_the_public_one():
    settings = community_settings(ENV)

    assert settings.api_base_url == "http://docmost:3000/api"
    assert settings.browser_url == "https://docs.example.test"
    assert community_settings({**ENV, "DOCMOST_PUBLIC_URL": "https://p.test"}).browser_url == "https://p.test"


def test_provider_carries_the_session_lifetimes_and_upstream_overrides():
    platform_settings = PlatformSettings.from_env(
        {
            **ENV,
            "MCP_ACCESS_TOKEN_TTL_SECONDS": "7200",
            "COGNITO_UPSTREAM_AUTH_URL": "https://mpass.example.test/authorize",
            "COGNITO_UPSTREAM_TOKEN_URL": "https://mpass.example.test/token",
        }
    )

    provider = platform_http.build_cognito_provider(platform_settings, None)

    assert provider._fallback_refresh_token_expiry_seconds == REFRESH_TOKEN_FALLBACK_SECONDS == 30 * 24 * 3600
    assert provider._fastmcp_access_token_expiry_seconds == 7200
    assert provider._upstream_authorization_endpoint == "https://mpass.example.test/authorize"
    assert provider._upstream_token_endpoint == "https://mpass.example.test/token"


def test_provider_keeps_discovered_endpoints_without_overrides():
    provider = platform_http.build_cognito_provider(PlatformSettings.from_env(ENV), None)

    assert provider._upstream_authorization_endpoint == DISCOVERY.authorization_endpoint
    assert provider._upstream_token_endpoint == DISCOVERY.token_endpoint


@pytest.fixture
def app_parts():
    fake = FakeDocmost()
    return community_settings(ENV), PlatformSettings.from_env(ENV), fake


TOOLS_LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
PERSONAL_TOKEN_HEADERS = {**MCP_HEADERS, "X-Docmost-Token": "personal"}
API_KEY_PATH_VARIANTS = (
    "/http/api-key/mcp",
    "/http%2Fapi-key/mcp",
    "/http%2fapi-key/mcp",
    "/%68ttp/api-key/mcp",
    "/http/api-key/mcp/",
    "/http/api-key",
)


def _api_key_mounts(app) -> list[str]:
    return [route.path for route in app.routes if route.path.startswith(API_KEY_MOUNT_PATH)]


def _assert_platform_routes_work(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    metadata = client.get("/.well-known/oauth-authorization-server").json()
    assert metadata["issuer"].startswith("https://docs-docmost-mcp.example.test")
    assert client.get("/.well-known/oauth-protected-resource/mcp").status_code == 200
    assert client.post("/mcp", json=TOOLS_LIST, headers=MCP_HEADERS).status_code == 401


def test_app_has_no_personal_token_route_by_default(app_parts):
    settings, platform_settings, fake = app_parts
    app = platform_http.build_platform_app(settings, platform_settings, transport=fake)

    with TestClient(app) as client:
        _assert_platform_routes_work(client)
        statuses = {
            path: client.post(path, json=TOOLS_LIST, headers=PERSONAL_TOKEN_HEADERS).status_code
            for path in API_KEY_PATH_VARIANTS
        }

    assert _api_key_mounts(app) == []
    assert statuses == dict.fromkeys(API_KEY_PATH_VARIANTS, 404)
    assert fake.requests == []


@pytest.mark.parametrize("path", ["/http/api-key/mcp", "/http%2Fapi-key/mcp"])
async def test_encoded_api_key_paths_never_reach_docmost_at_the_asgi_layer(app_parts, path):
    settings, platform_settings, fake = app_parts
    app = platform_http.build_platform_app(settings, platform_settings, transport=fake)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="https://docs-docmost-mcp.example.test") as client:
        response = await client.post(path, json=TOOLS_LIST, headers=PERSONAL_TOKEN_HEADERS)

    assert response.status_code == 404
    assert fake.requests == []


def test_app_serves_the_personal_token_route_on_the_opt_in(app_parts):
    settings, _, fake = app_parts
    platform_settings = PlatformSettings.from_env({**ENV, "DOCMOST_HTTP_API_KEY_ROUTE": "true"})
    app = platform_http.build_platform_app(settings, platform_settings, transport=fake)

    with TestClient(app) as client:
        _assert_platform_routes_work(client)
        listed = rpc(
            client,
            "/http/api-key/mcp",
            "tools/list",
            {},
            headers={"X-Docmost-Token": "personal", "X-Auth-Request-Email": "boss@example.com"},
        )
        encoded = rpc(client, "/http%2Fapi-key/mcp", "tools/list", {}, headers={"X-Docmost-Token": "personal"})

    assert _api_key_mounts(app) == [API_KEY_MOUNT_PATH]
    assert "get_me" in tool_names(listed)
    assert tool_names(encoded) == tool_names(listed)
    assert all("x-auth-request-email" not in request.headers for request in fake.requests)


def test_app_closes_valkey_on_shutdown(app_parts, monkeypatch):
    settings, platform_settings, fake = app_parts
    redis = FakeAsyncRedis(decode_responses=True)
    closed = []
    monkeypatch.setattr(redis, "aclose", lambda: closed.append(True) or _done())

    with TestClient(platform_http.build_platform_app(settings, platform_settings, redis=redis, transport=fake)):
        pass

    assert closed == [True]


async def _done() -> None:
    return None


def test_json_formatter_includes_the_error():
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord("docmost_mcp", logging.ERROR, __file__, 1, "failed %s", ("x",), sys.exc_info())

    entry = json.loads(platform_http.JSONFormatter().format(record))

    assert entry["message"] == "failed x"
    assert entry["level"] == "ERROR"
    assert entry["error"] == {"type": "ValueError", "message": "boom"}


def test_configure_logging_installs_one_json_handler(monkeypatch):
    for name in platform_http.LOGGERS:
        monkeypatch.setattr(logging.getLogger(name), "handlers", [])
    platform_http.configure_logging("WARNING")
    platform_http.configure_logging("WARNING")

    target = logging.getLogger("docmost_mcp")
    assert logging.getLogger(platform_http.AUDIT_LOGGER).getEffectiveLevel() == logging.INFO
    assert len(target.handlers) == 1
    assert isinstance(target.handlers[0].formatter, platform_http.JSONFormatter)
    assert target.level == logging.WARNING


@pytest.fixture
def platform_env(monkeypatch):
    for key in (
        "DOCMOST_HTTP_TOKEN",
        "DOCMOST_HTTP_SHARED_TOKEN_ROUTE",
        "DOCMOST_HTTP_API_KEY_ROUTE",
        "MCP_OAUTH_STORAGE_URL",
        "MCP_JWT_SIGNING_KEY",
        "MCP_HTTP_PORT",
        "DOCMOST_MCP_MINT_SECRET",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(platform_http, "configure_logging", lambda level, redact_values=(): None)


def _run_and_capture(monkeypatch, caplog) -> tuple[Starlette, dict]:
    calls = []
    monkeypatch.setattr(platform_http.uvicorn, "run", lambda app, **kwargs: calls.append((app, kwargs)))
    with caplog.at_level(logging.INFO, logger="docmost_mcp"):
        platform_http.run()
    ((app, kwargs),) = calls
    return app, kwargs


def test_run_serves_the_platform_app_without_the_personal_token_route(monkeypatch, platform_env, caplog):
    monkeypatch.setenv("MCP_OAUTH_STORAGE_URL", "valkey://valkey:6379/15")
    monkeypatch.setenv("MCP_HTTP_PORT", "9214")

    app, kwargs = _run_and_capture(monkeypatch, caplog)

    assert kwargs["port"] == 9214
    assert {route.path for route in app.routes} == {"/healthz", ""}
    disabled = [r for r in caplog.records if "personal-token route /http/api-key/mcp is disabled" in r.getMessage()]
    assert [record.levelno for record in disabled] == [logging.INFO]
    assert "serving /mcp, /healthz on :9214" in caplog.text
    assert "bypassing the SSO proxy" not in caplog.text


def test_run_mounts_the_personal_token_route_with_a_warning(monkeypatch, platform_env, caplog):
    monkeypatch.setenv("DOCMOST_HTTP_API_KEY_ROUTE", "true")

    app, _ = _run_and_capture(monkeypatch, caplog)

    assert {route.path for route in app.routes} == {"/healthz", "/http/api-key", ""}
    warnings = [
        r for r in caplog.records if r.levelno == logging.WARNING and "DOCMOST_HTTP_API_KEY_ROUTE" in r.getMessage()
    ]
    assert len(warnings) == 1
    assert "bypassing the SSO proxy (mPass/oauth2-proxy) and the corporate-ID gate" in warnings[0].getMessage()
    assert "is disabled" not in caplog.text
    assert "serving /mcp, /http/api-key/mcp, /healthz on :8215" in caplog.text


def test_run_exits_on_a_bad_env(monkeypatch, platform_env):
    monkeypatch.setenv("MCP_OAUTH_STORAGE_URL", "http://nope")

    with pytest.raises(SystemExit, match="scheme"):
        platform_http.run()


def test_enabled_reads_the_pool_id():
    assert platform.enabled({"COGNITO_USER_POOL_ID": "pool"}) is True
    assert platform.enabled({"COGNITO_USER_POOL_ID": "  "}) is False
    assert platform.enabled({}) is False


def test_main_hands_http_to_platform_mode(monkeypatch):
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool")
    runs = []
    monkeypatch.setattr(platform_http, "run", lambda: runs.append("platform"))

    cli.main(["http"])

    assert runs == ["platform"]


def test_main_keeps_stdio_in_community_mode(monkeypatch):
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool")
    monkeypatch.setenv("DOCMOST_URL", "https://docmost.test")
    runs = []
    monkeypatch.setattr("fastmcp.FastMCP.run", lambda self, *a, **k: runs.append(self.name))

    cli.main(["stdio"])

    assert runs == ["docmost"]


def test_startup_warns_when_links_would_point_at_the_internal_url(caplog):
    env = {
        **{key: value for key, value in ENV.items() if key not in ("DOCMOST_URL", "MCP_ALLOWED_CLIENT_REDIRECT_URIS")},
        "MCP_ALLOW_ANY_REDIRECT_URI": "true",
    }

    with caplog.at_level(logging.WARNING, logger="docmost_mcp"):
        platform_http._log_startup(community_settings(env), PlatformSettings.from_env(env))

    assert "point at the internal URL" in caplog.text
    assert "accepts any redirect_uri" in caplog.text


def test_an_unset_allowlist_refuses_to_start():
    env = {key: value for key, value in ENV.items() if key != "MCP_ALLOWED_CLIENT_REDIRECT_URIS"}

    with pytest.raises(ConfigError, match="MCP_ALLOWED_CLIENT_REDIRECT_URIS is empty"):
        PlatformSettings.from_env(env)


def test_the_explicit_opt_out_starts_with_a_warning(caplog):
    env = {**ENV, "MCP_ALLOWED_CLIENT_REDIRECT_URIS": "", "MCP_ALLOW_ANY_REDIRECT_URI": "true"}

    settings = PlatformSettings.from_env(env)
    with caplog.at_level(logging.WARNING, logger="docmost_mcp"):
        platform_http._log_startup(community_settings(env), settings)

    assert settings.redirect_allowlist is None
    assert "accepts any redirect_uri" in caplog.text


@pytest.mark.parametrize("domain", ["users.example.com", "mail.example.co.uk", "localhost", "a-b.example"])
def test_bare_domains_are_accepted(domain):
    assert PlatformSettings.from_env({**ENV, "DEFAULT_EMAIL_DOMAIN": domain.upper()}).default_email_domain == domain


def test_the_namespace_separates_deployments_sharing_one_valkey():
    first = PlatformSettings.from_env(ENV)
    second = PlatformSettings.from_env({**ENV, "DOCMOST_INTERNAL_BASE_URL": "http://other-docmost:8080"})
    third = PlatformSettings.from_env({**ENV, "OIDC_CLIENT_ID": "other-client"})

    assert len(first.namespace) == 12
    assert len({first.namespace, second.namespace, third.namespace}) == 3
    assert first.namespace == PlatformSettings.from_env(ENV).namespace


def test_mint_secret_is_read_trimmed_and_kept_out_of_repr():
    secret = "mint-" + "s" * 40
    platform = PlatformSettings.from_env({**ENV, "DOCMOST_MCP_MINT_SECRET": f"  {secret} "})

    assert platform.mint_secret == secret
    assert secret not in repr(platform)


def test_run_never_logs_the_mint_secret(monkeypatch, platform_env, caplog):
    _run_and_capture(monkeypatch, caplog)

    assert ENV["DOCMOST_MCP_MINT_SECRET"] not in caplog.text


def test_run_never_logs_the_user_pool_id(monkeypatch, platform_env, caplog):
    _run_and_capture(monkeypatch, caplog)

    assert "platform mode" in caplog.text
    assert ENV["COGNITO_USER_POOL_ID"] not in caplog.text


def test_run_never_logs_the_oidc_client_id(monkeypatch, platform_env, caplog):
    _run_and_capture(monkeypatch, caplog)

    assert "platform mode" in caplog.text
    assert ENV["OIDC_CLIENT_ID"] not in caplog.text
    assert PlatformSettings.from_env(ENV).namespace in caplog.text


@pytest.fixture
def restored_loggers():
    saved = {
        name: (logger.handlers[:], logger.level, logger.propagate)
        for name in (*platform_http.LOGGERS, None)
        for logger in [logging.getLogger(name)]
    }
    yield
    for name, (handlers, level, propagate) in saved.items():
        logger = logging.getLogger(name)
        logger.handlers, logger.propagate = handlers, propagate
        logger.setLevel(level)


def test_run_redacts_the_client_and_user_pool_ids_from_every_logger(monkeypatch, platform_env, caplog):
    calls = []
    monkeypatch.setattr(platform_http, "configure_logging", lambda level, redact_values=(): calls.append(redact_values))

    _run_and_capture(monkeypatch, caplog)

    assert calls == [(ENV["OIDC_CLIENT_ID"], ENV["COGNITO_USER_POOL_ID"])]


def test_fastmcp_debug_lines_are_redacted(restored_loggers, capfd):
    client_id, pool_id = ENV["OIDC_CLIENT_ID"], ENV["COGNITO_USER_POOL_ID"]
    platform_http.configure_logging("DEBUG", redact_values=(client_id, pool_id, ""))

    logging.getLogger("fastmcp.server.auth.providers.aws").debug("Initialized provider for client %s", client_id)
    try:
        raise RuntimeError(f"no config at https://cognito-idp.example/{pool_id}/.well-known")
    except RuntimeError:
        logging.getLogger("fastmcp.server.auth.oidc_proxy").exception("discovery failed")

    logging.getLogger("mcp.server.auth.handlers.authorize").warning("authorize failed for %s", client_id)

    lines = [json.loads(line) for line in capfd.readouterr().err.splitlines()]
    assert len(lines) == 3
    assert lines[2]["logger"] == "mcp.server.auth.handlers.authorize"
    assert client_id not in json.dumps(lines)
    assert pool_id not in json.dumps(lines)
    assert lines[0]["message"] == f"Initialized provider for client {platform_http.REDACTED}"
    assert platform_http.REDACTED in lines[1]["error"]["message"]


def test_the_upstream_pair_refreshes_before_the_minted_token_margin(app_parts):
    settings, platform, fake = app_parts
    mcp = platform_http.build_platform_server(
        settings, platform, store=MemoryKeyValue(), oauth_storage=MemoryStore(), transport=fake
    )
    assert mcp.auth._token_expiry_threshold_seconds == UPSTREAM_REFRESH_LEAD_SECONDS > EXPIRY_MARGIN_SECONDS
