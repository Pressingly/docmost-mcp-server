"""The credential every tool call runs with, and how a mode supplies it.

A :class:`CredentialProvider` answers "which Docmost token, and whose, does
this request use?". Community mode has two (``static``, ``header``); platform
mode adds a minting one. Tools only ever see the protocol.

The identity of a token-based credential is ``sha256(token)[:16]``: stable
enough to key a confirmation on, and never the raw token.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from docmost_mcp.client import DocmostError
from docmost_mcp.tiers import Tier

IDENTITY_LENGTH = 16

Clock = Callable[[], float]


def token_identity(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:IDENTITY_LENGTH]


@dataclass(frozen=True)
class Profile:
    """What the caller's token may do: its tier and scopes."""

    tier: Tier | None = None
    scopes: frozenset[str] = frozenset()

    @property
    def known(self) -> bool:
        return self.tier is not None


UNKNOWN_PROFILE = Profile()


@dataclass(frozen=True)
class DocmostCredential:
    token: str = field(repr=False)
    identity: str
    tier: Tier | None
    scopes: frozenset[str] = frozenset()

    @classmethod
    def for_token(cls, token: str) -> DocmostCredential:
        """A personal token: its scope is unknown, so nothing is filtered and Docmost decides."""
        return cls(token=token, identity=token_identity(token), tier=None)


class CredentialProvider(Protocol):
    async def resolve(self) -> DocmostCredential:
        """Return the credential for the current request, or raise a :class:`DocmostError`."""
        ...


ProfileLoader = Callable[[], Awaitable[Profile]]


class ProfileMemo:
    """In-process memo of profiles, keyed by caller identity.

    Holds at most ``max_entries`` identities and evicts the least recently
    stored first. A failed lookup is remembered as unknown for
    ``failure_ttl`` seconds, so a broken mint costs one extra request a
    minute, not one per ``tools/list`` entry. The memo is the one deliberately
    mutable object here: it is a cache, and copying it on every store would
    be O(n).
    """

    def __init__(
        self,
        *,
        ttl_seconds: float | None,
        failure_ttl_seconds: float = 60.0,
        max_entries: int = 1024,
        clock: Clock = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._failure_ttl = failure_ttl_seconds
        self._max_entries = max(1, max_entries)
        self._clock = clock
        self._entries: OrderedDict[str, tuple[Profile, float]] = OrderedDict()
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def size(self) -> int:
        return len(self._entries)

    @property
    def lock_count(self) -> int:
        return len(self._locks)

    def _fresh(self, identity: str) -> Profile | None:
        entry = self._entries.get(identity)
        if entry is None or entry[1] <= self._clock():
            return None
        return entry[0]

    def _store(self, identity: str, profile: Profile) -> None:
        ttl = self._ttl if profile.known else self._failure_ttl
        self._entries[identity] = (profile, float("inf") if ttl is None else self._clock() + ttl)
        self._entries.move_to_end(identity)
        while len(self._entries) > self._max_entries:
            evicted, _ = self._entries.popitem(last=False)
            self._release_idle_lock(evicted)

    def _release_idle_lock(self, identity: str) -> None:
        lock = self._locks.get(identity)
        if lock is not None and not lock.locked():
            del self._locks[identity]

    async def get(self, identity: str, load: ProfileLoader) -> Profile:
        cached = self._fresh(identity)
        if cached is not None:
            return cached
        lock = self._locks.setdefault(identity, asyncio.Lock())
        try:
            async with lock:
                cached = self._fresh(identity)
                if cached is not None:
                    return cached
                profile = await _load_or_unknown(load)
                self._store(identity, profile)
                return profile
        finally:
            if identity not in self._entries:
                self._release_idle_lock(identity)


async def _load_or_unknown(load: ProfileLoader) -> Profile:
    try:
        return await load()
    except DocmostError:
        return UNKNOWN_PROFILE
