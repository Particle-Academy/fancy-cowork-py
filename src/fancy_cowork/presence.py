"""Who is still here. Pure: no I/O and no clock of its own.

A closed browser never says goodbye. Every accepted request from a live participant,
a heartbeat included, refreshes its `lastSeen`; someone unseen for `idle_ms` is removed
as if they had left, and a session nobody is running any more ends.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from .engine import evaluate_leave
from .pipeline import same_identity
from .types import Event, ParticipantState, SessionState
from .wire import number_setting


@dataclass(frozen=True)
class Presence:
    """How long someone may go unseen, how long an empty session lives, and whether
    the starter's leaving ends it.
    """

    idle_ms: int = 120_000
    empty_ms: int = 600_000
    end_when_starter_leaves: bool = True

    def __post_init__(self) -> None:
        number_setting("presence.idle_ms", self.idle_ms)
        number_setting("presence.empty_ms", self.empty_ms)
        if self.idle_ms < 1:
            raise ValueError("Presence needs idle_ms of at least 1.")


@dataclass(frozen=True)
class Swept:
    """What a sweep did. `state` is the object passed in when nothing was due."""

    state: SessionState
    events: list[Event] = field(default_factory=list)
    expired: int = 0
    ended: bool = False


def last_seen(participant: ParticipantState) -> int:
    return participant.get("lastSeen", participant["joinedAt"])


def touch(state: SessionState, ref: str, acting_for: str | None, now: int) -> SessionState:
    """Record that `ref` was seen, if it is a live participant with the identity it
    joined with. Anyone else on that ref proves nothing about them.
    """
    joined = state["participants"].get(ref)
    if joined is None or not same_identity(joined.get("actingFor"), acting_for) or joined.get("lastSeen") == now:
        return state
    after = copy.deepcopy(state)
    after["participants"][ref]["lastSeen"] = now
    return after


def end_if_abandoned(state: SessionState, now: int, policy: Presence) -> Swept:
    """End a session whose starter is gone, or that has been empty for `empty_ms`."""
    if state["state"] == "ended":
        return Swept(state)
    since = state["emptySince"]
    if policy.end_when_starter_leaves and state["starter"] not in state["participants"]:
        reason = "starter-left"
    elif not state["participants"] and now - (state["createdAt"] if since is None else since) >= policy.empty_ms:
        reason = "empty"
    else:
        return Swept(state)
    after = copy.deepcopy(state)
    after["state"] = "ended"
    after["endedAt"] = now
    after["endReason"] = reason
    after["revision"] += 1
    event: Event = {"type": "SessionEnded", "session": state["id"], "ref": state["starter"], "reason": reason}
    return Swept(after, [{**event, "at": now}], ended=True)


def expire(state: SessionState, now: int, policy: Presence) -> Swept:
    """Remove everyone unseen for `idle_ms`, then end the session if it is abandoned."""
    if state["state"] == "ended":
        return Swept(state)
    events: list[Event] = []
    idle = [p for p in state["participants"].values() if now - last_seen(p) >= policy.idle_ms]
    for participant in idle:
        left = evaluate_leave(state, sender=participant["ref"], acting_for=participant.get("actingFor"), now=now)
        state = left.state
        events += [{**e, "reason": "expired"} if e["type"] == "PeerLeft" else e for e in left.events]
    closed = end_if_abandoned(state, now, policy)
    return Swept(closed.state, [*events, *closed.events], len(idle), closed.ended)
