"""Keys from the port; the same inputs were checked against fractional-indexing-jittered itself."""

from __future__ import annotations

import random

import pytest

from docmost_mcp.positions import PositionError, integer_part, key_after


@pytest.mark.parametrize("last", [None, "a0", "a1", "az", "azzzz", "Zz", "Zzzzz", "b00", "b0zzz", "bkX73x", "a5Kq9"])
def test_keys_sort_after_the_last_sibling_and_fit_docmost(last):
    rng = random.Random(3)
    for _ in range(200):
        key = key_after(last, rng)
        assert 5 <= len(key) <= 12
        assert last is None or key > last
        integer_part(key)


def test_known_values():
    assert key_after(None, random.Random(0)).startswith("a0")
    assert key_after("a0", random.Random(0)).startswith("a1")
    assert key_after("az", random.Random(0)).startswith("b00")
    assert key_after("Zz", random.Random(0)).startswith("a0")


@pytest.mark.parametrize("bad", ["", "a", "a0-x", "zzzzzzzz", "!"])
def test_invalid_keys_are_refused(bad):
    with pytest.raises(PositionError):
        key_after(bad)
