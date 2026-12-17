from __future__ import annotations

import pytest

from docmost_mcp.platform.ceiling import CeilingError, requested_scopes, validate_granted, validate_request


def test_the_request_is_the_configured_scope_in_a_fixed_order():
    assert validate_request(requested_scopes("write read", {})) == "read write"
    assert validate_request(requested_scopes("read", {})) == "read"


def test_narrowing_only_ever_removes():
    widen = lambda _claims, scopes: scopes | {"admin"}  # noqa: E731
    assert requested_scopes("read", {}, widen) == frozenset({"read"})
    drop_write = lambda _claims, scopes: scopes - {"write"}  # noqa: E731
    assert requested_scopes("read write", {}, drop_write) == frozenset({"read"})


@pytest.mark.parametrize("scopes", [set(), {"admin"}, {"read", "workspace"}])
def test_an_empty_or_unknown_request_fails_closed(scopes):
    with pytest.raises(CeilingError):
        validate_request(scopes)


def test_the_granted_scope_must_sit_inside_the_request():
    assert validate_granted("read", frozenset({"read", "write"})) == frozenset({"read"})
    with pytest.raises(CeilingError, match="unrequested scope write"):
        validate_granted("read write", frozenset({"read"}))
    with pytest.raises(CeilingError, match="without a scope"):
        validate_granted("", frozenset({"read"}))
