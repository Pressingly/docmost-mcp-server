"""Sibling order keys for ``POST /pages/move``: a key after the last sibling.

Docmost orders pages by a base62 fractional key from the CC0
``fractional-indexing-jittered`` library and refuses a move whose
``position`` that library cannot extend, or that is not 5 to 12 characters
long. A move here only ever appends a page to the end of its new parent, so
this is a port of ``generateJitteredKeyBetween(last, null)`` alone: the
integer part of ``last`` incremented, padded and jittered exactly as the
library does it.
"""

from __future__ import annotations

import random

CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
BASE = len(CHARS)
DIGIT = {char: index for index, char in enumerate(CHARS)}
FIRST_POSITIVE = "a"
MOST_POSITIVE = "z"
MOST_NEGATIVE = "A"
FIRST_NEGATIVE = CHARS[DIGIT[FIRST_POSITIVE] - 1]
JITTER_RANGE = BASE**3 // 5
START_KEY = FIRST_POSITIVE + CHARS[0]


class PositionError(ValueError):
    """A sibling's key is not a valid order key."""


def _padding_dict() -> dict[int, int]:
    padding: dict[int, int] = {}
    for exponent in range(100):
        padding[exponent] = BASE**exponent
        if padding[exponent] > JITTER_RANGE:
            break
    return padding


PADDING = _padding_dict()


def _distance(a: str, b: str) -> int:
    return abs(DIGIT[a] - DIGIT[b])


def _check_char(char: str) -> None:
    if char not in DIGIT or char > MOST_POSITIVE or char < MOST_NEGATIVE:
        raise PositionError("invalid first character in an order key")


def _length_from_second_level(key: str, positive: bool) -> int:
    if not key:
        raise PositionError("order key ends inside its integer head")
    first = key[0]
    _check_char(first)
    if first == MOST_POSITIVE and positive:
        return _distance(first, MOST_NEGATIVE) + 1 + _length_from_second_level(key[1:], positive)
    if first == MOST_NEGATIVE and not positive:
        return _distance(first, MOST_POSITIVE) + 1 + _length_from_second_level(key[1:], positive)
    return _distance(first, MOST_NEGATIVE if positive else MOST_POSITIVE) + 2


def integer_length(head: str) -> int:
    first = head[0]
    _check_char(first)
    if first == MOST_POSITIVE:
        return _distance(first, FIRST_POSITIVE) + 1 + _length_from_second_level(head[1:], True)
    if first == MOST_NEGATIVE:
        return _distance(first, FIRST_NEGATIVE) + 1 + _length_from_second_level(head[1:], False)
    if first >= FIRST_POSITIVE:
        return _distance(first, FIRST_POSITIVE) + 2
    return _distance(first, FIRST_NEGATIVE) + 2


def integer_head(key: str) -> str:
    index = 0
    for limit in (MOST_POSITIVE, MOST_NEGATIVE):
        if key[:1] == limit:
            while index < len(key) and key[index] == limit:
                index += 1
    return key[: index + 1]


def integer_part(key: str) -> str:
    if not key or any(char not in DIGIT for char in key):
        raise PositionError("order key is empty or not base62")
    length = integer_length(integer_head(key))
    if length > len(key):
        raise PositionError("order key is shorter than its integer part")
    return key[:length]


def _to_number(key: str) -> int:
    number = 0
    for char in key:
        number = number * BASE + DIGIT[char]
    return number


def _encode(number: int) -> str:
    if number == 0:
        return CHARS[0]
    digits = ""
    while number > 0:
        number, remainder = divmod(number, BASE)
        digits = CHARS[remainder] + digits
    return digits


def add_keys(a: str, b: str) -> str:
    """Base62 sum, keeping leading zeros of the wider operand (the library's ``addCharSetKeys``)."""
    width = max(len(a), len(b))
    total = _encode(_to_number(a) + _to_number(b))
    return total.rjust(width, CHARS[0])


def _subtract(a: str, b: str) -> str:
    """``a - b`` for ``a >= b``, leading zeros stripped."""
    return _encode(_to_number(a) - _to_number(b))


def _increment_head(head: str) -> str:
    positive = head >= FIRST_POSITIVE
    next_head = add_keys(head, CHARS[1])
    if positive and next_head[-1] == MOST_POSITIVE:
        return next_head + MOST_NEGATIVE
    if not positive and head[-1] == MOST_POSITIVE:
        return head[:-1]
    return next_head


def increment_integer(integer: str) -> str:
    if integer_length(integer_head(integer)) != len(integer):
        raise PositionError("invalid integer length")
    head = integer_head(integer)
    digits = integer[len(head) :]
    if any(char != CHARS[-1] for char in digits):
        return head + add_keys(digits, CHARS[1])
    next_head = _increment_head(head)
    return next_head + CHARS[0] * (integer_length(next_head) - len(next_head))


def lexical_distance(a: str, b: str) -> int:
    width = max(len(a), len(b))
    lower, upper = sorted((a.ljust(width, CHARS[0]), b.ljust(width, CHARS[0])))
    return _to_number(_subtract(upper, lower))


def _padding_needed(key: str) -> int:
    distance = lexical_distance(key, increment_integer(integer_part(key)))
    if distance >= JITTER_RANGE + 1:
        return 0
    gap = JITTER_RANGE - distance
    return next((exponent for exponent, value in PADDING.items() if value > gap), 0)


def key_after(last: str | None, rng: random.Random | None = None) -> str:
    """A jittered key that sorts after ``last`` (or the first key of an empty list)."""
    chooser = rng or random.SystemRandom()
    key = START_KEY if last is None else increment_integer(integer_part(last))
    padded = key + CHARS[0] * _padding_needed(key)
    return add_keys(padded, _encode(chooser.randrange(JITTER_RANGE)))
