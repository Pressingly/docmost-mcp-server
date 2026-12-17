"""Docmost REST client and its error types."""

from docmost_mcp.client.errors import DocmostError, to_tool_error
from docmost_mcp.client.http import DocmostClient, RetryPolicy

__all__ = ["DocmostClient", "DocmostError", "RetryPolicy", "to_tool_error"]
