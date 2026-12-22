"""Where sessions live. The package has no schema and no ORM: implement
`CoworkStore` on whatever your app stores things in.
"""

from __future__ import annotations

import copy
import threading
from collections import deque
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Protocol

from .types import SessionState


class CoworkStore(Protocol):
    """Five operations. A state is a JSON-safe dict, so one JSON column holds it."""

    def lock(self, session_id: str) -> AbstractContextManager[object]:
        """Hold ONE session, across every process that serves it, for a read and a
        write (a row lock in a transaction, a Redis lock). If the block raises,
        nothing written inside it may be kept.
        """

    def read(self, session_id: str) -> SessionState | None: ...

    def write(self, state: SessionState) -> None: ...

    def claim_start(self, ref: str, at: int, window_ms: int, limit: int) -> bool:
        """Count one started session for `ref`, unless it already has `limit` of them
        later than `at - window_ms`; then count nothing and return False. One atomic
        step, or concurrent requests pass the limit together.
        """

    def open_ids(self) -> Iterable[str]:
        """Every session that has not ended, for `Cowork.prune`."""


class MemoryStore:
    """Sessions in this process, for tests, demos and an app that runs as ONE process.
    Safe across threads. Nothing survives a restart, and an ended session stays until
    you `delete` it.
    """

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._sessions: dict[str, SessionState] = {}
        self._starts: deque[tuple[int, str]] = deque()
        # session id -> its lock, and how many threads hold or wait for it
        self._locks: dict[str, tuple[threading.Lock, list[int]]] = {}

    @contextmanager
    def lock(self, session_id: str) -> Iterator[None]:
        me = threading.get_ident()
        with self._guard:
            held, users = self._locks.setdefault(session_id, (threading.Lock(), []))
            if me in users:
                raise RuntimeError("This thread already holds this session; a resolver may not call back into it.")
            users.append(me)
        try:
            with held:
                yield
        finally:
            with self._guard:
                users.remove(me)
                if not users:
                    del self._locks[session_id]

    def read(self, session_id: str) -> SessionState | None:
        with self._guard:
            return copy.deepcopy(self._sessions.get(session_id))

    def write(self, state: SessionState) -> None:
        with self._guard:
            self._sessions[state["id"]] = copy.deepcopy(state)

    def delete(self, session_id: str) -> None:
        with self._guard:
            self._sessions.pop(session_id, None)

    def claim_start(self, ref: str, at: int, window_ms: int, limit: int) -> bool:
        with self._guard:
            while self._starts and self._starts[0][0] <= at - window_ms:
                self._starts.popleft()
            if sum(1 for _, who in self._starts if who == ref) >= limit:
                return False
            self._starts.append((at, ref))
            return True

    def open_ids(self) -> list[str]:
        with self._guard:
            return [id_ for id_, state in self._sessions.items() if state["state"] != "ended"]
