"""The scope ceiling of a minted token.

Docmost's mint endpoint knows two scopes, ``read`` and ``write``, and its
JWT guard refuses a write route to a token without ``write``. The server asks
for exactly what its registered tools need (``read``, or ``read write`` when
a write module is on), and accepts the minted token only when the scope it
carries is non-empty and inside what was asked for. A token that came back
with more, or with a scope this server does not know, is refused rather
than used.

Which spaces and pages the token reaches is the user's own Docmost role,
checked by Docmost on every call; the scope only ever narrows it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

MINTABLE_SCOPES = frozenset({"read", "write"})

ScopeNarrower = Callable[[Mapping[str, Any], frozenset[str]], Iterable[str]]


class CeilingError(ValueError):
    """The scope is empty, unknown, or wider than what was asked for."""


def narrow_scopes(claims: Mapping[str, Any], scopes: frozenset[str]) -> frozenset[str]:
    """Hook for a future mPass/RBAC claim to drop scopes; the identity today."""
    return scopes


def parse_scope(raw: str) -> frozenset[str]:
    return frozenset(part for part in raw.split(" ") if part)


def requested_scopes(raw: str, claims: Mapping[str, Any], narrow: ScopeNarrower = narrow_scopes) -> frozenset[str]:
    """What to ask Docmost for: the configured scope after ``narrow``, which may only ever remove scopes."""
    wanted = parse_scope(raw)
    return wanted & frozenset(narrow(claims, wanted))


def validate_request(scopes: Iterable[str]) -> str:
    """The ``scope`` string to POST; raises :class:`CeilingError` unless it is non-empty and mintable."""
    chosen = frozenset(scopes)
    if not chosen:
        raise CeilingError("the requested scope is empty")
    unknown = sorted(chosen - MINTABLE_SCOPES)
    if unknown:
        raise CeilingError(f"refusing to request the scope {', '.join(unknown)}")
    return " ".join(scope for scope in ("read", "write") if scope in chosen)


def validate_granted(granted: str, requested: frozenset[str]) -> frozenset[str]:
    """The scopes a minted token carries, refused when empty or wider than ``requested``."""
    scopes = parse_scope(granted)
    if not scopes:
        raise CeilingError("Docmost minted a token without a scope")
    extra = sorted(scopes - requested)
    if extra:
        raise CeilingError(f"Docmost minted a token with the unrequested scope {', '.join(extra)}")
    return scopes
