"""Per-request Docmost credential resolution.

- ``base.py``: the :class:`CredentialProvider` protocol and :class:`DocmostCredential`.
- ``static.py``: the ``DOCMOST_HTTP_TOKEN`` environment token.
- ``header.py``: a per-request ``X-Docmost-Token`` header on ``/http/api-key/mcp``.
"""

from docmost_mcp.credentials.base import CredentialProvider, DocmostCredential, Profile, token_identity
from docmost_mcp.credentials.header import HeaderCredentialProvider, MountRoutedCredentialProvider, api_key_mount
from docmost_mcp.credentials.static import StaticCredentialProvider

__all__ = [
    "CredentialProvider",
    "HeaderCredentialProvider",
    "MountRoutedCredentialProvider",
    "Profile",
    "StaticCredentialProvider",
    "DocmostCredential",
    "api_key_mount",
    "token_identity",
]
