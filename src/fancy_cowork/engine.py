"""The co-work engine: no I/O, no clock, no storage. Every function takes a session
state and returns a `Result`.

The contract is pinned in `conformance/cowork-v1.json`, the same bytes as in the PHP
and Node packages. Where this file and that table disagree, the table is right.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .pipeline import (
    EngineHost,
    Middleware,
    PipelineContext,
    ask_authorize,
    holder_of,
    intent_sizes,
    no_times,
    resolve_stack,
    run_stack,
    same_identity,
)
from .reasons import Reasons, allow, refuse
from .types import Config, Decision, Event, Intent, ParticipantState, Result, SessionState
from .wire import MAX_ROUTE, is_ref, is_same_origin_path, is_view_kind, route_of, valid_intent


def create_session_state(
    session_id: str,
    state: str,
    starter: str,
    participants: Iterable[ParticipantState] = (),
    *,
    now: int = 0,
) -> SessionState:
    """A fresh session. The participants given here have already joined."""
    return {
        "id": session_id,
        "state": state,
        "starter": starter,
        "consented": False,
        "revision": 0,
        "createdAt": now,
        "endedAt": None,
        "endReason": None,
        "emptySince": None,
        "participants": {p["ref"]: p for p in participants},
        "control": {},
        "last": {},
        "rate": {},
    }


def new_participant(
    ref: str,
    *,
    now: int,
    acting_for: str | None = None,
    label: str | None = None,
    attributes: Mapping[str, Any] | None = None,
    route: object = None,
) -> ParticipantState:
    """A participant who joins now. `route` comes from the client: anything but a
    same-origin path of at most 2048 characters is `/`.
    """
    participant: ParticipantState = {"ref": ref, "route": "/", "revision": 0, "follows": None, "joinedAt": now}
    if label is not None:
        participant["label"] = label
    if attributes is not None:
        participant["attributes"] = copy.deepcopy(dict(attributes))
    if acting_for is not None:
        participant["actingFor"] = acting_for
    if isinstance(route, str) and len(route) <= MAX_ROUTE and is_same_origin_path(route):
        participant["route"] = route_of(route)
    return participant


def _event(type_: str, state: SessionState, ref: str, acting_for: str | None, now: int) -> Event:
    event: Event = {"type": type_, "session": state["id"], "ref": ref}
    if acting_for is not None:
        event["actingFor"] = acting_for
    event["at"] = now
    return event


# -- the gates, in the order they are asked --------------------------------


def _prelude(host: EngineHost, sender: object) -> Decision | None:
    if not host.identity:
        return refuse(Reasons.UNCONFIGURED_IDENTITY, 403)
    if host.config is None:
        return refuse(Reasons.UNCONFIGURED_CONFIG, 403)
    if not is_ref(sender):
        return refuse(Reasons.UNIDENTIFIED, 401)
    return None


def _ended(state: SessionState) -> Decision | None:
    return refuse(Reasons.ENDED, 410) if state["state"] == "ended" else None


def _live(state: SessionState) -> Decision | None:
    if state["state"] == "live":
        return None
    return _ended(state) or refuse(Reasons.NOT_LIVE, 409)


def _admitted(host: EngineHost, ref: str) -> Decision | None:
    if host.members is None:
        return refuse(Reasons.UNCONFIGURED_MEMBERS, 403)
    return None if host.members(ref) is True else refuse(Reasons.MEMBERSHIP, 403)


def _present(host: EngineHost, state: SessionState, ref: str) -> Decision | None:
    """Admitted by the host, and a live participant."""
    if host.members is None:
        return refuse(Reasons.UNCONFIGURED_MEMBERS, 403)
    return _admitted(host, ref) if ref in state["participants"] else refuse(Reasons.MEMBERSHIP, 403)


def _able(host: EngineHost, ref: str, ability: str) -> Decision | None:
    if host.authorize is None:
        return refuse(Reasons.UNCONFIGURED_AUTHORIZE, 403)
    decision = ask_authorize(host, ref, ability)
    return None if decision["allow"] is True else decision


def identity_gate(state: SessionState, ref: str, acting_for: str | None) -> Decision | None:
    """Refuse a second identity on a live participant's ref."""
    joined = state["participants"].get(ref)
    if joined is None or same_identity(joined.get("actingFor"), acting_for):
        return None
    return refuse(Reasons.REF_IN_USE, 409)


def _subject(state: SessionState, config: Config) -> str:
    subject: str | None = config.get("subject")
    return state["starter"] if subject is None else subject


def _room(host: EngineHost, state: SessionState, sender: str) -> Decision | None:
    """The consent and the size of the session, for someone about to join it."""
    config = host.config
    assert config is not None
    if config["consent"] == "accept" and not state["consented"] and sender != _subject(state, config):
        return refuse(Reasons.CONSENT_PENDING, 403)
    if sender not in state["participants"] and len(state["participants"]) >= config["maxParticipants"]:
        return refuse(Reasons.FULL, 409)
    return None


# -- the operations --------------------------------------------------------


@dataclass(frozen=True)
class PreparedIntent:
    """What takes time in proportion to an intent, done before its session is locked."""

    valid: bool
    #: A copy for the middleware, and its sizes. `None` when none of them will look at it.
    shown: Intent | None = None
    sizes: tuple[int, int] | None = None


def is_read(middleware: Sequence[str | Middleware] | None, state: SessionState, sender: str) -> bool:
    """Whether the stack looks at `sender`'s intent. With `membership` first, as by default,
    someone who is not in the session is refused before that.
    """
    return sender in state["participants"] or not (middleware is None or list(middleware[:1]) == ["membership"])


def prepare_intent(intent: object, envelope: Mapping[str, Any], *, read: bool) -> PreparedIntent:
    """Check an intent; copy and measure it too when `is_read` says the stack will read it."""
    if not valid_intent(intent, envelope):
        return PreparedIntent(False)
    return PreparedIntent(True, copy.deepcopy(intent), intent_sizes(intent)) if read else PreparedIntent(True)


def evaluate_intent(
    host: EngineHost,
    state: SessionState,
    *,
    sender: str,
    acting_for: str | None = None,
    envelope: object,
    intent: Any,
    now: int,
    prepared: PreparedIntent | None = None,
) -> Result:
    """One intent through validation, the session's state and the middleware stack.
    `prepared` is `prepare_intent` of the same intent and envelope, to keep that work out
    of a lock.
    """
    if refusal := _prelude(host, sender):
        return Result(refusal, state)
    if not isinstance(envelope, dict):
        envelope = {}
    read = is_read(host.middleware, state, sender)
    prepared = prepared or prepare_intent(intent, envelope, read=read)
    if not prepared.valid:
        return Result(refuse(Reasons.INVALID, 422), state)
    if refusal := _live(state):
        return Result(refusal, state)

    assert host.config is not None
    shown = prepared.shown
    if shown is None:  # not read, unless the sender joined after it was prepared
        shown = copy.deepcopy(intent) if read else intent
    view: str | None = envelope.get("view")
    ctx = PipelineContext(
        # Copies: a host function that changes what it was shown changes nothing kept.
        session=copy.deepcopy(state),
        sender=sender,
        acting_for=acting_for,
        envelope=copy.deepcopy(envelope),
        view=view,
        config=host.config,
        now=now,
        host=host,
        sizes=prepared.sizes,
    )
    decision = run_stack(resolve_stack(host.middleware), ctx, shown)
    if decision["allow"] is not True:
        return Result(decision, state)

    after = copy.deepcopy(state)
    _spend(after, sender, intent["kind"], now)
    events = list(ctx.events)
    if view is not None and is_view_kind(intent["kind"]):
        after["last"].setdefault(view, {})[sender] = now
        owner = after["participants"].get(view)
        if intent["kind"] == "visit" and owner is not None:
            owner["route"] = route_of(intent["url"])
            owner["revision"] += 1
    if view is not None and intent["kind"] == "control":
        holder = _move_baton(after, view, sender, intent["op"], intent.get("target"))
        if holder is not None:
            changed = _event("ControlChanged", after, sender, acting_for, now)
            events.append({**changed, "view": view, "holder": holder, "op": intent["op"]})
    after["revision"] += 1
    return Result(allow(), after, events)


def _spend(state: SessionState, sender: str, kind: str, now: int) -> None:
    """Record one committed intent in the rate windows it counts against."""
    rate = state["rate"]
    mine = rate.setdefault(sender, no_times())
    if kind == "cursor":
        mine["cursor"] = [*(at for at in mine["cursor"] if at > now - 1000), now]
    else:
        mine["all"] = [*(at for at in mine["all"] if at > now - 1000), now]
    if kind == "visit":
        mine["visit"] = [*(at for at in mine["visit"] if at > now - 1000), now]
    if kind == "app":
        mine["app"] = [*(at for at in mine["app"] if at > now - 60_000), now]
    # Times outlive their sender, or leaving and joining again would reset the limit.
    # Once every window has passed they mean nothing, so a busy session stays small.
    for ref in [ref for ref in rate if ref not in state["participants"]]:
        times = rate[ref]
        if max([*times["all"], *times["visit"], *times["app"], *times["cursor"]], default=0) <= now - 60_000:
            del rate[ref]


def _move_baton(state: SessionState, view: str, sender: str, op: str, target: str | None) -> str | None:
    """Apply a control op. Returns the holder when it was set, `None` for a request."""
    current = holder_of(state, view)
    if op == "request":
        if sender != current["holder"] and sender not in current["requests"]:
            state["control"][view] = {"holder": current["holder"], "requests": [*current["requests"], sender]}
        return None
    if op == "grant":
        assert target is not None
        state["control"][view] = {
            "holder": target,
            "requests": [ref for ref in current["requests"] if ref != target],
        }
        return target
    state["control"][view] = {"holder": view, "requests": current["requests"] if op == "release" else []}
    return view


def evaluate_join(
    host: EngineHost,
    state: SessionState,
    *,
    sender: str,
    acting_for: str | None = None,
    label: str | None = None,
    attributes: Mapping[str, Any] | None = None,
    route: object = None,
    now: int,
) -> Result:
    """Join. The same person again, in a second tab, is allowed and changes nothing."""
    refusal = (
        _prelude(host, sender)
        or _live(state)
        or _admitted(host, sender)
        or _able(host, sender, "join")
        or identity_gate(state, sender, acting_for)
    )
    if refusal:
        return Result(refusal, state)
    if sender in state["participants"]:
        return Result(allow(), state)
    if refusal := _room(host, state, sender):
        return Result(refusal, state)
    after = copy.deepcopy(state)
    after["participants"][sender] = new_participant(
        sender, now=now, acting_for=acting_for, label=label, attributes=attributes, route=route
    )
    after["emptySince"] = None
    after["revision"] += 1
    return Result(allow(), after, [_event("PeerJoined", after, sender, acting_for, now)])


def evaluate_activate(
    host: EngineHost,
    state: SessionState,
    *,
    sender: str,
    acting_for: str | None = None,
    label: str | None = None,
    attributes: Mapping[str, Any] | None = None,
    route: object = None,
    now: int,
) -> Result:
    """Turn a requested session live, and join it."""
    refusal = _prelude(host, sender) or _ended(state)
    if refusal is None and state["state"] != "requested":
        refusal = refuse(Reasons.NOT_REQUESTED, 409)
    refusal = (
        refusal
        or _admitted(host, sender)
        or _able(host, sender, "activate")
        or identity_gate(state, sender, acting_for)
        or _room(host, state, sender)
    )
    if refusal:
        return Result(refusal, state)
    after = copy.deepcopy(state)
    after["state"] = "live"
    events = [_event("SessionActivated", after, sender, acting_for, now)]
    if sender not in after["participants"]:
        after["participants"][sender] = new_participant(
            sender, now=now, acting_for=acting_for, label=label, attributes=attributes, route=route
        )
        after["emptySince"] = None
        events.append(_event("PeerJoined", after, sender, acting_for, now))
    after["revision"] += 1
    return Result(allow(), after, events)


def evaluate_consent(
    host: EngineHost, state: SessionState, *, sender: str, acting_for: str | None = None, now: int
) -> Result:
    """The subject agrees. Only the subject can."""
    refusal = _prelude(host, sender) or _ended(state)
    if refusal is None:
        assert host.config is not None
        if sender != _subject(state, host.config):
            refusal = refuse(Reasons.NOT_SUBJECT, 403)
    refusal = refusal or identity_gate(state, sender, acting_for)
    if refusal:
        return Result(refusal, state)
    after = copy.deepcopy(state)
    after["consented"] = True
    after["revision"] += 1
    return Result(allow(), after, [_event("ConsentGiven", after, sender, acting_for, now)])


def evaluate_end(
    host: EngineHost, state: SessionState, *, sender: str, acting_for: str | None = None, now: int
) -> Result:
    """End the session for everyone. Asks the ability `end`."""
    refusal = (
        _prelude(host, sender)
        or _ended(state)
        or _present(host, state, sender)
        or identity_gate(state, sender, acting_for)
        or _able(host, sender, "end")
    )
    if refusal:
        return Result(refusal, state)
    after = copy.deepcopy(state)
    after["state"] = "ended"
    after["endedAt"] = now
    after["endReason"] = "ended"
    after["revision"] += 1
    return Result(allow(), after, [_event("SessionEnded", after, sender, acting_for, now)])


def evaluate_leave(state: SessionState, *, sender: str, acting_for: str | None = None, now: int) -> Result:
    """Leave. Being a participant is all it takes, so nobody can be kept in a session."""
    if not is_ref(sender):
        return Result(refuse(Reasons.UNIDENTIFIED, 401), state)
    if sender not in state["participants"]:
        return Result(refuse(Reasons.MEMBERSHIP, 403), state)
    if refusal := identity_gate(state, sender, acting_for):
        return Result(refusal, state)
    after = copy.deepcopy(state)
    events = [_event("PeerLeft", after, sender, acting_for, now)]
    del after["participants"][sender]
    after["control"].pop(sender, None)
    after["last"].pop(sender, None)
    for view, control in after["control"].items():
        control["requests"] = [ref for ref in control["requests"] if ref != sender]
        if control["holder"] == sender:
            control["holder"] = view
            back = _event("ControlChanged", after, sender, None, now)
            events.append({**back, "view": view, "holder": view, "op": "leave"})
    for participant in after["participants"].values():
        if participant["follows"] == sender:
            participant["follows"] = None
    for times in after["last"].values():
        times.pop(sender, None)
    if not after["participants"]:
        after["emptySince"] = now
    after["revision"] += 1
    return Result(allow(), after, events)


def evaluate_follow(
    host: EngineHost, state: SessionState, *, sender: str, acting_for: str | None = None, target: object
) -> Result:
    """Follow another participant, or stop with `target=None`. Asks the ability `follow`."""
    refusal = _prelude(host, sender) or _live(state)
    if refusal is None and host.members is None:
        refusal = refuse(Reasons.UNCONFIGURED_MEMBERS, 403)
    if refusal is None and target is not None and not is_ref(target):
        refusal = refuse(Reasons.INVALID, 422)
    refusal = refusal or _present(host, state, sender)
    if target is not None:
        refusal = refusal or _present(host, state, str(target))
    refusal = refusal or identity_gate(state, sender, acting_for)
    if target is not None:
        refusal = refusal or _able(host, sender, "follow")
    if refusal:
        return Result(refusal, state)
    after = copy.deepcopy(state)
    after["participants"][sender]["follows"] = None if target is None or target == sender else str(target)
    after["revision"] += 1
    return Result(allow(), after)
