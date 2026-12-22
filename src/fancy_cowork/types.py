"""The shapes on the wire and in the store.

Everything that travels or is stored is a plain JSON dict with the same keys as
in the PHP and Node packages (`actingFor`, `blockedUntil`, `idleMs`). Only the
Python API around them uses snake_case.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, NotRequired, TypeAlias, TypedDict

INTENT_KINDS = ("visit", "scroll", "field", "focus", "click", "submit", "control", "app", "cursor", "activity")

#: Kinds that act on a view: they need an envelope `view` and `revision`.
VIEW_KINDS = ("visit", "scroll", "field", "focus", "click", "submit")

#: Presence kinds: no view, no revision, no change to the session.
PRESENCE_KINDS = ("cursor", "activity")

CONTROL_OPS = ("request", "grant", "release", "revoke")

Intent: TypeAlias = dict[str, Any]
Envelope: TypeAlias = dict[str, Any]
Event: TypeAlias = dict[str, Any]
Config: TypeAlias = dict[str, Any]

#: `{"allow": True}`, or `{"allow": False, "reason": ..., "status": ...}` with an
#: optional `blockedUntil`.
Decision: TypeAlias = dict[str, Any]


class ParticipantState(TypedDict):
    """One live participant, as it is stored."""

    ref: str
    label: NotRequired[str]
    attributes: NotRequired[dict[str, Any]]
    actingFor: NotRequired[str]
    route: str
    revision: int
    follows: str | None
    joinedAt: int
    lastSeen: NotRequired[int]


class ViewControl(TypedDict):
    """Who holds a view's baton, and who asked for it, in order."""

    holder: str
    requests: list[str]


class RateTimes(TypedDict):
    """When a sender's committed intents happened, for the rate windows."""

    all: list[int]
    visit: list[int]
    app: list[int]
    cursor: list[int]


class SessionState(TypedDict):
    """A whole session. JSON-safe, so a store can keep it as one document."""

    id: str
    state: str
    starter: str
    consented: bool
    revision: int
    createdAt: int
    endedAt: int | None
    endReason: str | None
    emptySince: int | None
    participants: dict[str, ParticipantState]
    control: dict[str, ViewControl]
    last: dict[str, dict[str, int]]
    rate: dict[str, RateTimes]


@dataclass(frozen=True)
class Participant:
    """Who a request is, as your `identify` says.

    `ref` is the person at the keyboard. `acting_for` is the account they act in,
    when your own sign-in runs one person inside another's account. The package
    records both and interprets neither.
    """

    ref: str
    label: str | None = None
    attributes: Mapping[str, Any] | None = None
    acting_for: str | None = None

    def __post_init__(self) -> None:
        for name in ("label", "acting_for"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise TypeError(f"Participant.{name} must be text or None, got {type(value).__name__}.")


@dataclass(frozen=True)
class Session:
    """A read-only look at a session, as your resolvers see it."""

    id: str
    state: str
    starter: str
    consented: bool
    revision: int
    #: Live participants, in the order they joined.
    participants: tuple[Participant, ...]

    def has(self, ref: str) -> bool:
        return any(p.ref == ref for p in self.participants)


@dataclass(frozen=True)
class Result:
    """A decision and the state to keep.

    On a refusal `state` is the very object that was passed in and `events` is
    empty, so a refusal never leaves a half-applied change behind.
    """

    decision: Decision
    state: SessionState
    events: list[Event] = field(default_factory=list)

    @property
    def allowed(self) -> bool:
        return self.decision["allow"] is True
