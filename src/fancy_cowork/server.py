"""The host contracts and the handlers.

Every contract is optional to pass and mandatory to work: an unbound one refuses with
`cowork.unconfigured.<name>`, so a fresh install does nothing until you decide who may
do what. The handlers know no web framework. Each takes your own request object, which
only your `identify` looks at, and returns a status and a JSON body.
"""

from __future__ import annotations

import copy
import inspect
import json
import logging
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Generic, TypeVar

from .config import resolve_config
from .engine import (
    PreparedIntent,
    create_session_state,
    evaluate_activate,
    evaluate_consent,
    evaluate_end,
    evaluate_follow,
    evaluate_intent,
    evaluate_join,
    evaluate_leave,
    identity_gate,
    is_read,
    new_participant,
    prepare_intent,
)
from .pipeline import (
    DEFAULT_MIDDLEWARE,
    EngineHost,
    Middleware,
    PipelineContext,
    holder_of,
    ranked_summary,
    read_answer,
    resolve_stack,
)
from .presence import Presence, end_if_abandoned, expire, last_seen, touch
from .publisher import PublishError
from .pusher import participant_channel, sign_channel
from .reasons import Reasons, allow, refuse
from .store import CoworkStore, MemoryStore
from .types import Config, Decision, Envelope, Event, Intent, Participant, Result, Session, SessionState
from .wire import is_ref, is_session_id, is_socket_id

logger = logging.getLogger("fancy_cowork")

Req = TypeVar("Req")

_SESSION_CHANNEL = "presence-cowork.session."
_PARTICIPANT_PREFIX = "private-cowork.participant."


@dataclass(frozen=True)
class CoworkResponse:
    """What every handler returns. A refusal's body is `{"reason": ...}`, with
    `blockedUntil` when ranked control refused.
    """

    status: int
    body: dict[str, Any]

    #: Send these with every response: a session must never come from a cache.
    headers: ClassVar[Mapping[str, str]] = {"Cache-Control": "no-store, private"}


@dataclass(frozen=True)
class PusherApp:
    """The key and secret `Cowork.auth` signs channel subscriptions with."""

    key: str
    secret: str

    def __repr__(self) -> str:
        return f"PusherApp(key={self.key!r}, secret=...)"


@dataclass(frozen=True)
class BroadcastFailed:
    """A broadcast that was not delivered. Never carries the payload."""

    channel: str
    event: str
    session: str | None
    reason: str


@dataclass(frozen=True)
class DoctorReport:
    ok: bool
    unbound: list[str]
    middleware: list[str]
    #: `ok`, what is wrong with it, or `not checked` when it cannot answer for a sample session.
    config: str


@dataclass(frozen=True)
class PruneReport:
    checked: int
    expired: int
    ended: int


def public_session(
    state: SessionState, config: Config, now: int | None = None, idle_ms: int = 120_000
) -> dict[str, Any]:
    """What a participant may see of a session: never rate counters or ranked timings.
    With `now`, each participant also has `lastSeen` and `online`.
    """
    ranked = ranked_summary(state, config)
    participants = []
    for p in state["participants"].values():
        row: dict[str, Any] = {"ref": p["ref"]}
        if "label" in p:
            row["label"] = p["label"]
        if "actingFor" in p:
            row["actingFor"] = p["actingFor"]
        row |= {"route": p["route"], "revision": p["revision"], "follows": p["follows"]}
        if now is not None:
            row |= {"lastSeen": last_seen(p), "online": now - last_seen(p) < idle_ms}
        if ranked is not None:
            row["rank"] = ranked["ranks"][p["ref"]]
        participants.append(row)
    control: dict[str, Any] = {"mode": config["control"]["mode"]}
    if ranked is not None:
        control |= {"scope": ranked["scope"], "idleMs": ranked["idleMs"]}
    is_baton = config["control"]["mode"] == "baton"
    control["views"] = {ref: holder_of(state, ref) for ref in state["participants"]} if is_baton else {}
    return {
        "id": state["id"],
        "state": state["state"],
        "endReason": (state["endReason"] or "ended") if state["state"] == "ended" else None,
        "starter": state["starter"],
        "revision": state["revision"],
        "consent": config["consent"],
        "consented": state["consented"],
        "routing": config["routing"],
        "control": control,
        "participants": participants,
    }


def _refusal(decision: Decision) -> CoworkResponse:
    body = {"reason": decision["reason"]}
    if "blockedUntil" in decision:
        body["blockedUntil"] = decision["blockedUntil"]
    return CoworkResponse(decision["status"], body)


def _no(status: int, reason: str) -> CoworkResponse:
    return CoworkResponse(status, {"reason": reason})


class _RefusalError(Exception):
    """Ends a handler early, before anything is written."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.response = _no(status, reason)


def _session_view(state: SessionState) -> Session:
    participants = tuple(
        Participant(p["ref"], p.get("label"), copy.deepcopy(p.get("attributes")), p.get("actingFor"))
        for p in state["participants"].values()
    )
    return Session(state["id"], state["state"], state["starter"], state["consented"], state["revision"], participants)


def _object(body: object) -> Mapping[str, Any]:
    return body if isinstance(body, Mapping) else {}


Broadcast = Callable[[str, str, dict[str, Any], str | None], object]


class Cowork(Generic[Req]):
    """Co-working sessions for one app. Safe to share between threads.

    Everything is synchronous. In async code run a handler in a thread; an `async`
    contract raises `TypeError` here, because its coroutine would never be awaited.
    """

    def __init__(
        self,
        *,
        identify: Callable[[Req], Participant | None] | None = None,
        members: Callable[[Session, Participant], object] | None = None,
        authorize: Callable[[Participant, str, Session, Intent | None], object] | None = None,
        config: Callable[[Session], Mapping[str, Any]] | None = None,
        middleware: Sequence[str | Middleware] | Callable[[list[str]], Sequence[str | Middleware]] | None = None,
        predicates: Mapping[str, Callable[[PipelineContext, Intent], object]] | None = None,
        store: CoworkStore | None = None,
        broadcast: Broadcast | None = None,
        on_event: Callable[[Event], object] | None = None,
        on_broadcast_failed: Callable[[BroadcastFailed], object] | None = None,
        presence: Presence | None = None,
        pusher: PusherApp | None = None,
        clock: Callable[[], int] | None = None,
        new_id: Callable[[], str] | None = None,
    ) -> None:
        self._identify = identify
        self._members = members
        self._authorize = authorize
        self._config = config
        self._predicates = dict(predicates or {})
        self._store: CoworkStore = MemoryStore() if store is None else store
        self._broadcast = broadcast
        self._on_event = on_event
        self._on_broadcast_failed = on_broadcast_failed
        self._presence = presence or Presence()
        self._pusher = pusher
        self._now = clock or (lambda: time.time_ns() // 1_000_000)
        self._new_id = new_id or (lambda: uuid.uuid4().hex)
        stack = middleware(list(DEFAULT_MIDDLEWARE)) if callable(middleware) else middleware
        self._stack: list[str | Middleware] = list(DEFAULT_MIDDLEWARE if stack is None else stack)
        resolve_stack(self._stack)  # an unknown name fails here, not at the first intent
        functions = [identify, members, authorize, config, broadcast, on_event, on_broadcast_failed, clock, new_id]
        for function in [*functions, *self._predicates.values(), *self._stack]:
            if inspect.iscoroutinefunction(function):
                raise TypeError(f"{function!r} is async; every cowork contract is synchronous.")

    # -- handlers ----------------------------------------------------------

    def create(self, request: Req, body: object = None) -> CoworkResponse:
        """Body `{mode?: "start" | "request", route?}`. 201 with the session: live, or
        requested until someone activates it. `channel` is the caller's own private
        channel, which says when that happens. Asks the ability `start` or `request`.
        """
        return self._guarded(lambda: self._create(request, _object(body)))

    def start(self, request: Req, body: object = None) -> CoworkResponse:
        return self.create(request, {**_object(body), "mode": "start"})

    def request(self, request: Req, body: object = None) -> CoworkResponse:
        return self.create(request, {**_object(body), "mode": "request"})

    def activate(self, request: Req, session_id: str, body: object = None) -> CoworkResponse:
        """Body `{route?}`. A requested session goes live, and its starter is told."""

        def after(state: SessionState, config: Config) -> CoworkResponse:
            public = public_session(state, config)
            self._publish(participant_channel(state["starter"]), "cowork.activated", {"session": state["id"]})
            self._publish(f"{_SESSION_CHANNEL}{state['id']}", "cowork.session", public)
            return CoworkResponse(200, {"session": public})

        route = _object(body).get("route")
        return self._on_session(
            request,
            session_id,
            lambda host, state, who, now: evaluate_activate(host, state, **_joining(who, route), now=now),
            after,
        )

    def join(self, request: Req, session_id: str, body: object = None) -> CoworkResponse:
        """Body `{route?}`."""
        route = _object(body).get("route")
        return self._on_session(
            request,
            session_id,
            lambda host, state, who, now: evaluate_join(host, state, **_joining(who, route), now=now),
        )

    def consent(self, request: Req, session_id: str) -> CoworkResponse:
        return self._on_session(
            request,
            session_id,
            lambda host, state, who, now: evaluate_consent(
                host, state, sender=who.ref, acting_for=who.acting_for, now=now
            ),
        )

    def end(self, request: Req, session_id: str) -> CoworkResponse:
        return self._on_session(
            request,
            session_id,
            lambda host, state, who, now: evaluate_end(host, state, sender=who.ref, acting_for=who.acting_for, now=now),
        )

    def leave(self, request: Req, session_id: str) -> CoworkResponse:
        return self._on_session(
            request,
            session_id,
            lambda host, state, who, now: evaluate_leave(state, sender=who.ref, acting_for=who.acting_for, now=now),
            needs_config=False,
        )

    def follow(self, request: Req, session_id: str, body: object = None) -> CoworkResponse:
        """Body `{target: ref | null}`."""
        target = _object(body).get("target")
        return self._on_session(
            request,
            session_id,
            lambda host, state, who, now: evaluate_follow(
                host, state, sender=who.ref, acting_for=who.acting_for, target=target
            ),
        )

    def heartbeat(self, request: Req, session_id: str) -> CoworkResponse:
        """A live participant is still here. 204, with an empty body. Send one every 30 s."""

        def beat(host: EngineHost, state: SessionState, who: Participant, now: int) -> Result:
            if state["state"] == "ended":
                return Result(refuse(Reasons.ENDED, 410), state)
            if host.members is None:
                return Result(refuse(Reasons.UNCONFIGURED_MEMBERS, 403), state)
            if who.ref not in state["participants"] or host.members(who.ref) is not True:
                return Result(refuse(Reasons.MEMBERSHIP, 403), state)
            return Result(identity_gate(state, who.ref, who.acting_for) or allow(), state)

        return self._on_session(
            request, session_id, beat, lambda state, config: CoworkResponse(204, {}), needs_config=False
        )

    def intent(
        self, request: Req, session_id: str, body: object = None, socket_id: str | None = None
    ) -> CoworkResponse:
        """Body `{intent, view?, revision?, to?, id?, socketId?}`. Runs the pipeline, then
        relays to the session's channel. 202 `{id, revision}`.

        The sender is whoever `identify` returned: nothing in the body can set it.
        `socket_id` is the `X-Socket-ID` header, whose connection gets no echo.
        """
        given = _object(body)
        envelope: Envelope = {key: given[key] for key in ("to", "view", "revision") if key in given}
        prepared: PreparedIntent | None = None

        def prepare(who: Participant) -> None:
            """Read the body before the session is locked, so a long one holds nobody up."""
            nonlocal prepared
            state = self._store.read(session_id)
            if state is not None:
                read = is_read(self._stack, state, who.ref)
                prepared = prepare_intent(given.get("intent"), envelope, read=read)

        def run(host: EngineHost, state: SessionState, who: Participant, now: int) -> Result:
            given_id = given.get("id")
            envelope["id"] = given_id if is_session_id(given_id) else self._new_id()
            envelope["session"] = state["id"]
            envelope["from"] = who.ref
            envelope["at"] = now
            return evaluate_intent(
                host,
                state,
                sender=who.ref,
                acting_for=who.acting_for,
                envelope=envelope,
                intent=given.get("intent"),
                now=now,
                prepared=prepared,
            )

        def after(state: SessionState, config: Config) -> CoworkResponse:
            socket = given.get("socketId") if socket_id is None else socket_id
            self._publish(
                f"{_SESSION_CHANNEL}{state['id']}",
                "cowork.intent",
                {**envelope, "intent": given["intent"]},
                socket if is_socket_id(socket) else None,
            )
            return CoworkResponse(202, {"id": envelope["id"], "revision": state["revision"]})

        return self._on_session(request, session_id, run, after, before=prepare)

    def sync(self, request: Req, session_id: str) -> CoworkResponse:
        """The session as it stands, for a client that connects or reconnects."""

        def work() -> CoworkResponse:
            who = self._who(request)
            self._require_config()
            events: list[Event] = []
            with self._store.lock(self._session_id(session_id)):
                stored = self._stored(session_id)
                self._admit(stored, who)
                now = self._now()
                swept = expire(touch(stored, who.ref, who.acting_for, now), now, self._presence)
                config = self._resolved(swept.state)
                if swept.state is not stored:
                    self._store.write(swept.state)
                events = swept.events
            self._emit(events)
            public = public_session(swept.state, config, now, self._presence.idle_ms)
            return CoworkResponse(200, {"session": public})

        return self._guarded(work)

    def authorize_channel(self, request: Req, channel: object) -> CoworkResponse:
        """May this request subscribe to a channel? 200 `{member}` for the session's
        presence channel, 200 `{}` for the participant's own private channel.
        """
        return self._guarded(lambda: self._channel(self._who(request), channel))

    def auth(self, request: Req, body: object = None) -> CoworkResponse:
        """The whole channel-auth endpoint. Body `{socket_id, channel_name}`; answers
        `{auth, channel_data?}` as Echo and Pusher clients expect. Needs `pusher`.
        """

        def work() -> CoworkResponse:
            who = self._who(request)
            given = _object(body)
            socket_id, channel = given.get("socket_id"), given.get("channel_name")
            if not is_socket_id(socket_id) or not isinstance(channel, str):
                return _no(422, Reasons.INVALID_REQUEST)
            answer = self._channel(who, channel)
            if answer.status != 200:
                return answer
            if self._pusher is None or not self._pusher.key or not self._pusher.secret:
                return _no(503, Reasons.UNCONFIGURED_BROADCASTING)
            member = answer.body.get("member")
            data = None if member is None else json.dumps(member, ensure_ascii=False, separators=(",", ":"))
            return CoworkResponse(200, dict(sign_channel(*_key_pair(self._pusher), socket_id, channel, data)))

        return self._guarded(work)

    def prune(self) -> PruneReport:
        """Apply the presence rules to every open session. For a scheduler: a session
        nobody touches is only ended when something looks at it.
        """
        checked = expired = ended = 0
        for session_id in list(self._store.open_ids()):
            with self._store.lock(session_id):
                state = self._store.read(session_id)
                if state is None:
                    continue
                swept = expire(state, self._now(), self._presence)
                if swept.state is not state:
                    self._store.write(swept.state)
            checked += 1
            expired += swept.expired
            ended += swept.ended
            self._emit(swept.events)
        return PruneReport(checked, expired, ended)

    def doctor(self) -> DoctorReport:
        """Which contracts are unbound, and whether `config` is valid for a sample session.
        `ok` only when all four are bound and the config is not wrong.
        """
        contracts = {
            "identify": self._identify,
            "members": self._members,
            "authorize": self._authorize,
            "config": self._config,
        }
        unbound = [name for name, function in contracts.items() if function is None]
        config = self._sample_config()
        ok = not unbound and config in ("ok", "not checked")
        return DoctorReport(ok, unbound, [e if isinstance(e, str) else "host" for e in self._stack], config)

    def _sample_config(self) -> str:
        if self._config is None:
            return "not checked"
        try:
            given = self._config(_session_view(create_session_state("doctor", "live", "doctor", now=self._now())))
        except Exception:  # it may need a real session
            return "not checked"
        try:
            _checked_config(given)
        except Exception as error:
            return str(error)
        return "ok"

    # -- internals ---------------------------------------------------------

    def _guarded(self, work: Callable[[], CoworkResponse]) -> CoworkResponse:
        try:
            return work()
        except _RefusalError as refused:
            return refused.response
        except Exception:
            logger.exception("fancy-cowork: a host contract or the store raised; nothing was changed.")
            return _no(500, Reasons.HOST_ERROR)

    def _who(self, request: Req) -> Participant:
        if self._identify is None:
            raise _RefusalError(403, Reasons.UNCONFIGURED_IDENTITY)
        who = self._identify(request)
        if not isinstance(who, Participant) or not is_ref(who.ref):
            raise _RefusalError(401, Reasons.UNIDENTIFIED)
        return who

    def _require_config(self) -> None:
        if self._config is None:
            raise _RefusalError(403, Reasons.UNCONFIGURED_CONFIG)

    @staticmethod
    def _session_id(session_id: object) -> str:
        if not is_session_id(session_id):
            raise _RefusalError(404, Reasons.UNKNOWN_SESSION)
        return session_id

    def _stored(self, session_id: str) -> SessionState:
        state = self._store.read(session_id)
        if state is None:
            raise _RefusalError(404, Reasons.UNKNOWN_SESSION)
        return state

    def _admit(self, state: SessionState, who: Participant) -> None:
        if self._members is None:
            raise _RefusalError(403, Reasons.UNCONFIGURED_MEMBERS)
        if self._members(_session_view(state), who) is not True:
            raise _RefusalError(403, Reasons.MEMBERSHIP)

    def _resolved(self, state: SessionState) -> Config:
        assert self._config is not None
        return _checked_config(self._config(_session_view(state)))

    def _config_for(self, state: SessionState, needed: bool) -> Config | None:
        if self._config is None:
            return None
        try:
            return self._resolved(state)
        except Exception:
            if needed:
                raise
            logger.exception("fancy-cowork: leave and heartbeat went on without the config, which is not valid.")
            return None

    def _create(self, request: Req, body: Mapping[str, Any]) -> CoworkResponse:
        who = self._who(request)
        self._require_config()
        mode = body.get("mode", "start")
        if mode not in ("start", "request"):
            return _no(422, Reasons.INVALID_REQUEST)
        now = self._now()
        draft = create_session_state(self._new_id(), "live" if mode == "start" else "requested", who.ref, now=now)
        config = self._resolved(draft)
        self._admit(draft, who)
        if self._authorize is None:
            return _no(403, Reasons.UNCONFIGURED_AUTHORIZE)
        decision = read_answer(self._authorize(who, mode, _session_view(draft), None))
        if decision["allow"] is not True:
            return _refusal(decision)
        if not self._store.claim_start(who.ref, now, 60_000, config["rate"]["startsPerMinute"]):
            return _no(429, Reasons.RATE)
        starter = new_participant(
            who.ref,
            now=now,
            acting_for=who.acting_for,
            label=who.label,
            attributes=who.attributes,
            route=body.get("route"),
        )
        state: SessionState = {**draft, "participants": {who.ref: starter}}
        self._store.write(state)
        actor = {} if who.acting_for is None else {"actingFor": who.acting_for}
        kinds = ["PeerJoined"] if mode == "start" else ["SessionRequested", "PeerJoined"]
        self._emit([{"type": kind, "session": state["id"], "ref": who.ref, **actor, "at": now} for kind in kinds])
        return CoworkResponse(201, {"session": public_session(state, config), "channel": participant_channel(who.ref)})

    def _on_session(
        self,
        request: Req,
        session_id: str,
        run: Callable[[EngineHost, SessionState, Participant, int], Result],
        after: Callable[[SessionState, Config], CoworkResponse] | None = None,
        *,
        needs_config: bool = True,
        before: Callable[[Participant], None] | None = None,
    ) -> CoworkResponse:
        """identify, load under the lock, sweep, run, write; then, with the lock given
        back and the change kept, emit and broadcast.
        """

        def work() -> CoworkResponse:
            who = self._who(request)
            if needs_config:
                self._require_config()
            self._session_id(session_id)
            if before is not None:
                before(who)
            with self._store.lock(session_id):
                stored = self._stored(session_id)
                # The caller is here, if this is accepted; then anyone idle is gone.
                now = self._now()
                swept = expire(touch(stored, who.ref, who.acting_for, now), now, self._presence)
                host = self._host(swept.state, who, needs_config)
                config = host.config or resolve_config()
                result = run(host, swept.state, who, now)
                state, events = result.state, [*swept.events, *result.events]
                if result.allowed:
                    closed = end_if_abandoned(touch(state, who.ref, who.acting_for, now), now, self._presence)
                    state = closed.state
                    events += closed.events
                else:
                    # The sweep is kept, but being refused is not being seen.
                    kept = expire(stored, now, self._presence)
                    state, events = kept.state, kept.events
                if state is not stored:
                    self._store.write(state)
            self._emit(events)
            if not result.allowed:
                return _refusal(result.decision)
            if after is not None:
                return after(state, config)
            public = public_session(state, config, now, self._presence.idle_ms)
            if state["revision"] != stored["revision"]:
                self._publish(f"{_SESSION_CHANNEL}{state['id']}", "cowork.session", public)
            return CoworkResponse(200, {"session": public})

        return self._guarded(work)

    def _host(self, state: SessionState, caller: Participant, needs_config: bool) -> EngineHost:
        session = _session_view(state)
        known = {**{p.ref: p for p in session.participants}, caller.ref: caller}
        members, authorize = self._members, self._authorize

        def predicate(name: str, ctx: PipelineContext, intent: Intent) -> bool | None:
            function = self._predicates.get(name)
            return None if function is None else function(ctx, intent) is True

        return EngineHost(
            identity=True,
            config=self._config_for(state, needs_config),
            members=None if members is None else lambda ref: members(session, known.get(ref) or Participant(ref)),
            authorize=None
            if authorize is None
            else lambda ref, ability, intent: authorize(known.get(ref) or Participant(ref), ability, session, intent),
            predicate=predicate,
            middleware=self._stack,
        )

    def _channel(self, who: Participant, channel: object) -> CoworkResponse:
        if not isinstance(channel, str):
            return _no(403, Reasons.CHANNEL)
        own = participant_channel(who.ref)
        if channel == own:
            return CoworkResponse(200, {})
        if channel == f"{_PARTICIPANT_PREFIX}{who.ref}":
            # The ref as it is, unescaped. Not signed; the caller is told its channel's name.
            return CoworkResponse(403, {"reason": Reasons.CHANNEL, "channel": own})
        session_id = channel.removeprefix(_SESSION_CHANNEL)
        if session_id == channel or not is_session_id(session_id):
            return _no(403, Reasons.CHANNEL)
        self._require_config()
        with self._store.lock(session_id):
            stored = self._stored(session_id)
            now = self._now()
            swept = expire(touch(stored, who.ref, who.acting_for, now), now, self._presence)
            answer = self._member(swept.state, who)
            if answer.status != 200:
                swept = expire(stored, now, self._presence)  # being refused is not being seen
            if swept.state is not stored:
                self._store.write(swept.state)
        self._emit(swept.events)
        return answer

    def _member(self, state: SessionState, who: Participant) -> CoworkResponse:
        """What the session's presence channel says about `who`, or why they may not join it."""
        if state["state"] == "ended":
            return _no(410, Reasons.ENDED)
        try:
            self._admit(state, who)
        except _RefusalError as refused:
            return refused.response
        joined = state["participants"].get(who.ref)
        if joined is None:
            return _no(403, Reasons.MEMBERSHIP)
        if refusal := identity_gate(state, who.ref, who.acting_for):
            return _refusal(refusal)
        info = {"ref": joined["ref"]}
        if "label" in joined:
            info["label"] = joined["label"]
        info |= {"view": joined["ref"], "route": joined["route"]}
        return CoworkResponse(200, {"member": {"user_id": joined["ref"], "user_info": info}})

    def _emit(self, events: Sequence[Event]) -> None:
        if self._on_event is None:
            return
        for event in events:
            try:
                self._on_event(event)
            except Exception:
                # The change is kept; a listener cannot undo it.
                logger.exception("fancy-cowork: on_event raised for %s.", event["type"])

    def _publish(self, channel: str, event: str, payload: dict[str, Any], except_socket_id: str | None = None) -> None:
        """Broadcast a change that is already kept. A failure is reported, never raised:
        the caller's request succeeded, and a client that missed this re-syncs.
        """
        if self._broadcast is None:
            return
        try:
            self._broadcast(channel, event, payload, except_socket_id)
        except Exception as error:
            # A PublishError is written to be read. Anything else may hold a URL or a body.
            reason = str(error) if isinstance(error, PublishError) else type(error).__name__
            logger.warning("fancy-cowork: `%s` on %s was not delivered: %s", event, channel, reason)
            session = channel.removeprefix(_SESSION_CHANNEL) if channel.startswith(_SESSION_CHANNEL) else None
            if self._on_broadcast_failed is not None:
                try:
                    self._on_broadcast_failed(BroadcastFailed(channel, event, session, reason))
                except Exception:
                    logger.exception("fancy-cowork: on_broadcast_failed raised.")


def _checked_config(given: object) -> Config:
    if not isinstance(given, Mapping):
        raise TypeError("The cowork config contract must return a mapping.")
    return resolve_config(given)


def _joining(who: Participant, route: object) -> dict[str, Any]:
    return {
        "sender": who.ref,
        "acting_for": who.acting_for,
        "label": who.label,
        "attributes": who.attributes,
        "route": route,
    }


def _key_pair(app: PusherApp) -> tuple[str, str]:
    return app.key, app.secret
