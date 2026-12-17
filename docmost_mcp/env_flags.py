"""Shared parsing for the server's boolean environment flags.

Every gate (``DOCMOST_READ_ONLY``, ``DOCMOST_ENABLE_PAGE_WRITES``,
``DOCMOST_REAL_EMAILS_ONLY``, ...) is read through :func:`parse_flag` so
that all of them agree on what "true" means. Values are stripped before
comparison: ``DOCMOST_READ_ONLY="true "`` with a trailing space is routine in
Docker ``.env`` files and compose ``environment:`` blocks, and must not
silently fall back to "false" and re-expose write tools. Any other value is
refused rather than read as "false": ``DOCMOST_READ_ONLY=ture`` must not
register the write tools.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

_TRUTHY = ("true", "1", "yes", "on")
_FALSY = ("false", "0", "no", "off")


def parse_flag(raw: str | None, default: bool = False) -> bool:
    """Interpret one raw flag value.

    Args:
        raw: The variable's value, or ``None`` when unset.
        default: Returned when the value is unset or blank.

    Returns:
        ``True`` when the stripped, lower-cased value is one of ``true``,
        ``1``, ``yes`` or ``on``; ``False`` for ``false``, ``0``, ``no`` or
        ``off``.

    Raises:
        ValueError: For any other non-blank value.
    """
    value = (raw or "").strip().lower()
    if not value:
        return default
    if value in _TRUTHY:
        return True
    if value in _FALSY:
        return False
    raise ValueError(f"{value!r} is not a boolean: use true or false")


def env_flag(name: str, default: bool = False, environ: Mapping[str, str] | None = None) -> bool:
    """Return whether the named environment variable is set to a truthy value.

    Args:
        name: Environment variable name.
        default: Returned when the variable is unset or blank.
        environ: Mapping to read instead of ``os.environ``.

    Raises:
        ValueError: When the value is neither truthy nor falsy, naming the variable.
    """
    env = os.environ if environ is None else environ
    try:
        return parse_flag(env.get(name), default)
    except ValueError as error:
        raise ValueError(f"{name}: {error}") from None
