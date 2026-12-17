"""Runtime settings, read once from the environment.

``Settings.from_env`` is pure over the mapping it is given, so tests pass a
dict instead of patching ``os.environ``.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass

from docmost_mcp.env_flags import env_flag

DEFAULT_HTTP_PORT = 8215
DEFAULT_CONFIRM_TTL_SECONDS = 600
READ_MODULES = ("spaces", "pages", "search", "comments")
WRITE_MODULES = ("page_writes", "comment_writes")
TOOL_MODULES = (*READ_MODULES, *WRITE_MODULES)
DEFAULT_ENABLED_MODULES = frozenset(TOOL_MODULES)
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_CONNECT_TIMEOUT_SECONDS = 10.0
READ_SCOPE = "read"
READ_WRITE_SCOPE = "read write"


class ConfigError(ValueError):
    """Raised when a required setting is missing or malformed."""


def config_flag(name: str, default: bool = False, environ: Mapping[str, str] | None = None) -> bool:
    """Read a boolean flag through :func:`env_flag`, refusing a non-boolean value as a :class:`ConfigError`."""
    try:
        return env_flag(name, default, environ)
    except ValueError as error:
        raise ConfigError(str(error)) from None


@dataclass(frozen=True)
class Settings:
    docmost_url: str
    http_token: str | None = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS
    http_port: int = DEFAULT_HTTP_PORT
    public_url: str = ""
    read_only: bool = False
    confirm_ttl_seconds: int = DEFAULT_CONFIRM_TTL_SECONDS
    enabled_modules: frozenset[str] = DEFAULT_ENABLED_MODULES
    http_shared_token_route: bool = False

    @property
    def api_base_url(self) -> str:
        return f"{self.docmost_url}/api"

    @property
    def browser_url(self) -> str:
        return self.public_url or self.docmost_url

    def module_enabled(self, module: str) -> bool:
        return module in self.enabled_modules

    @property
    def writes_enabled(self) -> bool:
        return not self.read_only and any(self.module_enabled(module) for module in WRITE_MODULES)

    @property
    def requested_scope(self) -> str:
        """The scope a minted token asks for: write only when a write tool can be registered."""
        return READ_WRITE_SCOPE if self.writes_enabled else READ_SCOPE

    def check_http(self) -> None:
        """Refuse an HTTP setup that would hand ``DOCMOST_HTTP_TOKEN`` to anyone who can reach ``/mcp``."""
        if self.http_token and not self.http_shared_token_route:
            raise ConfigError(
                "DOCMOST_HTTP_TOKEN is set in http mode: /mcp would act as that token's owner for anyone who can "
                "reach it. Unset it and have each user send X-Docmost-Token to /http/api-key/mcp, or set "
                "DOCMOST_HTTP_SHARED_TOKEN_ROUTE=true to accept that"
            )
        if self.http_shared_token_route and not self.http_token:
            raise ConfigError("DOCMOST_HTTP_SHARED_TOKEN_ROUTE=true needs DOCMOST_HTTP_TOKEN")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if environ is None else environ
        docmost_url = _read(env, "DOCMOST_URL").rstrip("/")
        if not docmost_url:
            raise ConfigError("DOCMOST_URL is required (e.g. https://docs.example.com)")
        return cls(
            docmost_url=docmost_url,
            http_token=_read(env, "DOCMOST_HTTP_TOKEN") or None,
            timeout_seconds=_positive_float(env, "DOCMOST_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS),
            connect_timeout_seconds=_positive_float(
                env, "DOCMOST_CONNECT_TIMEOUT_SECONDS", DEFAULT_CONNECT_TIMEOUT_SECONDS
            ),
            http_port=_port(env, "MCP_HTTP_PORT", DEFAULT_HTTP_PORT),
            public_url=_read(env, "DOCMOST_PUBLIC_URL").rstrip("/"),
            read_only=config_flag("DOCMOST_READ_ONLY", environ=env),
            confirm_ttl_seconds=_positive_int(env, "DOCMOST_CONFIRM_TTL_SECONDS", DEFAULT_CONFIRM_TTL_SECONDS),
            enabled_modules=frozenset(
                module
                for module in TOOL_MODULES
                if config_flag(module_flag(module), default=module in DEFAULT_ENABLED_MODULES, environ=env)
            ),
            http_shared_token_route=config_flag("DOCMOST_HTTP_SHARED_TOKEN_ROUTE", environ=env),
        )


def module_flag(module: str) -> str:
    return f"DOCMOST_ENABLE_{module.upper()}"


def _read(env: Mapping[str, str], name: str) -> str:
    return env.get(name, "").strip()


def _positive_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = _read(env, name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name}={raw!r} is not a number") from exc
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} must be a finite number greater than zero")
    return value


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = _read(env, name)
    if not raw:
        return default
    if not (raw.isascii() and raw.isdigit()) or int(raw) < 1:
        raise ConfigError(f"{name}={raw!r} must be a whole number of at least 1")
    return int(raw)


def _port(env: Mapping[str, str], name: str, default: int) -> int:
    raw = _read(env, name)
    if not raw:
        return default
    if not (raw.isascii() and raw.isdigit()) or not 1 <= int(raw) <= 65535:
        raise ConfigError(f"{name}={raw!r} is not a valid TCP port")
    return int(raw)
