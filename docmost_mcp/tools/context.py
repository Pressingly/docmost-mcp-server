"""What every tool module needs, and the per-call Docmost session.

Tools call ``await context.session()`` once, then talk to Docmost through the
returned :class:`DocmostSession`, which carries the caller's token.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from fastmcp.server.auth import AuthCheck
from mcp.types import ToolAnnotations

from docmost_mcp.client import DocmostClient, DocmostError, to_tool_error
from docmost_mcp.client.http import accepted_but_unreadable, never_sent, outcome_unknown
from docmost_mcp.confirmations import ConfirmationError, Confirmations
from docmost_mcp.credentials import CredentialProvider, DocmostCredential
from docmost_mcp.shaping import Links
from docmost_mcp.tiers import Tier

logger = logging.getLogger(__name__)

CONFIRMATION_STORE_DOWN = "Error: the confirmation store is unavailable, so nothing was changed; try again shortly"


@dataclass(frozen=True)
class DocmostSession:
    client: DocmostClient
    credential: DocmostCredential

    @property
    def identity(self) -> str:
        return self.credential.identity

    async def read(self, path: str, body: dict[str, Any] | None = None) -> Any:
        """A route that changes nothing: safe to retry after a mid-request failure."""
        return await self.client.call(path, body, token=self.credential.token, read=True)

    async def write(self, path: str, body: dict[str, Any]) -> Any:
        """A route that changes something: retried only when it provably never left the process."""
        return await self.client.call(path, body, token=self.credential.token, read=False)


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


@dataclass(frozen=True)
class ToolSpec:
    """Annotation presets; every tool picks one so all four hints are always set."""

    read_only: bool
    destructive: bool
    idempotent: bool

    def annotations(self, title: str) -> ToolAnnotations:
        return ToolAnnotations(
            title=title,
            readOnlyHint=self.read_only,
            destructiveHint=self.destructive,
            idempotentHint=self.idempotent,
            openWorldHint=True,
        )


READ = ToolSpec(read_only=True, destructive=False, idempotent=True)
PREPARE = ToolSpec(read_only=False, destructive=False, idempotent=False)
CREATE = ToolSpec(read_only=False, destructive=False, idempotent=False)
OVERWRITE = ToolSpec(read_only=False, destructive=True, idempotent=False)


def write_failure(error: DocmostError, what: str) -> str:
    """Say whether the write happened: surely not, maybe, or yes with an unreadable answer."""
    if accepted_but_unreadable(error):
        return f"Error: Docmost accepted the {what}, so it happened, but its answer could not be read; check first"
    if never_sent(error):
        return f"{to_tool_error(error)}; nothing was changed, prepare the {what} again"
    if outcome_unknown(error):
        return f"{to_tool_error(error)}; the {what} may or may not have happened. Check before preparing it again"
    return to_tool_error(error)


@dataclass(frozen=True)
class ToolContext:
    client: DocmostClient
    credentials: CredentialProvider
    links: Links
    tier_check: AuthCheck
    confirmations: Confirmations
    read_only: bool = False

    async def session(self) -> DocmostSession:
        return DocmostSession(self.client, await self.credentials.resolve())

    def tool(self, title: str, spec: ToolSpec, *, module: str, tier: Tier) -> dict[str, Any]:
        """Keyword arguments for ``@mcp.tool``: annotations, tier and module tags, and the tier check."""
        kind = "read" if spec.read_only else "write"
        return {
            "annotations": spec.annotations(title),
            "tags": {tier.tag, f"module:{module}", kind},
            "auth": self.tier_check,
        }

    @property
    def writes_enabled(self) -> bool:
        return not self.read_only

    async def issue_confirmation(
        self, session: DocmostSession, action: str, payload: dict[str, Any]
    ) -> dict[str, Any] | str:
        """A single-use token bound to the caller, the action and the exact payload, which it keeps."""
        try:
            token = await self.confirmations.issue(
                identity=session.identity, action=action, payload=payload, keep_payload=True
            )
        except ConfirmationError as error:
            return f"Error: {error}"
        except Exception:
            logger.warning("could not store a %s confirmation", action, exc_info=True)
            return CONFIRMATION_STORE_DOWN
        return {"confirmation_token": token, "expires_in_seconds": self.confirmations.ttl_seconds}

    async def redeem_confirmation(self, session: DocmostSession, action: str, token: str) -> dict[str, Any] | str:
        """The payload ``issue_confirmation`` kept, or an ``Error:`` string; the token is spent either way."""
        try:
            payload = await self.confirmations.redeem(token, identity=session.identity, action=action)
        except ConfirmationError as error:
            return f"Error: {error}"
        except Exception:
            logger.warning("could not read a %s confirmation", action, exc_info=True)
            return CONFIRMATION_STORE_DOWN
        return as_dict(payload)
