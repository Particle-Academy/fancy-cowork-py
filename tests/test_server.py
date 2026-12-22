"""The handlers, end to end over the in-memory store."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

import fancy_cowork as cowork
from fancy_cowork import Cowork, CoworkResponse, MemoryStore, Participant, Presence, PublishError, PusherApp

Request = dict[str, str]

A: Request = {"who": "a"}
B: Request = {"who": "b"}
C: Request = {"who": "c"}
SCROLL = {"kind": "scroll", "y": 1}
MEMBERSHIP = CoworkResponse(403, {"reason": "cowork.denied.membership"})
REF_IN_USE = CoworkResponse(409, {"reason": "cowork.denied.ref-in-use"})
ENDED = CoworkResponse(410, {"reason": "cowork.session.ended"})


def identify(request: Request) -> Participant | None:
    who = request.get("who")
    if who is None:
        return None
    return Participant(who, label=who.upper(), attributes={"team": 7}, acting_for=request.get("as"))


class App:
    """A host app with a clock you move and everything it was told, written down."""

    def __init__(self, config: dict[str, Any] | None = None, **overrides: Any) -> None:
        self.now = 1_000_000
        self.events: list[dict[str, Any]] = []
        self.sent: list[tuple[str, str, dict[str, Any], str | None]] = []
        self.store = MemoryStore()
        bound: dict[str, Any] = {
            "identify": identify,
            "members": lambda session, who: who.ref in ("a", "b", "c"),
            "authorize": lambda who, ability, session, intent: True,
            "config": lambda session: {"consent": "none", "control": {"mode": "free"}, **(config or {})},
            "store": self.store,
            "on_event": self.events.append,
            "broadcast": lambda *message: self.sent.append(message),
            "clock": lambda: self.now,
        }
        self.cowork: Cowork[Request] = Cowork(**{**bound, **overrides})

    def begin(self, *joining: Request, starter: Request = A) -> str:
        started = self.cowork.start(starter, {"route": "/"})
        assert started.status == 201
        id_: str = started.body["session"]["id"]
        for who in joining:
            assert self.cowork.join(who, id_, {"route": "/"}).status == 200
        self.sent.clear()
        self.events.clear()
        return id_

    def intent(self, who: Request, id_: str, intent: Any = SCROLL, **body: Any) -> CoworkResponse:
        if isinstance(intent, dict) and intent.get("kind") in ("scroll", "visit", "field"):
            body = {"view": who["who"], "revision": 0, **body}
        return self.cowork.intent(who, id_, {"intent": intent, **body})

    def session(self, id_: str, who: Request = A) -> dict[str, Any]:
        synced = self.cowork.sync(who, id_)
        assert synced.status == 200, synced
        return synced.body["session"]

    def types(self) -> list[str]:
        return [event["type"] for event in self.events]


def every_handler(app: Cowork[Request], who: Request, id_: str) -> list[CoworkResponse]:
    return [
        app.start(who),
        app.request(who),
        app.activate(who, id_),
        app.join(who, id_),
        app.consent(who, id_),
        app.leave(who, id_),
        app.end(who, id_),
        app.follow(who, id_, {"target": None}),
        app.heartbeat(who, id_),
        app.intent(who, id_, {"intent": SCROLL, "view": "a", "revision": 0}),
        app.sync(who, id_),
        app.authorize_channel(who, f"presence-cowork.session.{id_}"),
        app.auth(who, {"socket_id": "1.2", "channel_name": f"presence-cowork.session.{id_}"}),
    ]


# -- default deny ----------------------------------------------------------


def test_nothing_works_until_it_is_bound() -> None:
    refusal = CoworkResponse(403, {"reason": "cowork.unconfigured.identity"})
    assert every_handler(Cowork(), A, "s") == [refusal] * 13


def test_each_unbound_contract_is_named_in_turn() -> None:
    bound: dict[str, Any] = {"identify": identify}
    for name, value in {
        "config": lambda session: {},
        "members": lambda session, who: True,
        "authorize": lambda who, ability, session, intent: True,
    }.items():
        assert Cowork(**bound).start(A) == CoworkResponse(403, {"reason": f"cowork.unconfigured.{name}"})
        bound[name] = value
    assert Cowork(**bound).start(A).status == 201


def test_a_session_kept_from_before_still_needs_every_contract() -> None:
    app = App()
    id_ = app.begin(B)
    unbound = Cowork(identify=identify, config=lambda session: {}, store=app.store, clock=lambda: app.now)
    refused = {"reason": "cowork.unconfigured.members"}
    for answer in (
        unbound.heartbeat(B, id_),
        unbound.sync(B, id_),
        unbound.join(B, id_),
        unbound.follow(B, id_, {"target": "a"}),
        unbound.authorize_channel(B, f"presence-cowork.session.{id_}"),
    ):
        assert answer == CoworkResponse(403, refused)


def test_doctor_lists_what_is_unbound() -> None:
    report = Cowork().doctor()
    assert (report.ok, report.unbound) == (False, ["identify", "members", "authorize", "config"])
    assert report.middleware == list(cowork.DEFAULT_MIDDLEWARE)
    assert App(middleware=lambda defaults: [*defaults, lambda ctx, intent, next_: next_()]).cowork.doctor() == (
        cowork.DoctorReport(True, [], [*cowork.DEFAULT_MIDDLEWARE, "host"], "ok")
    )


@pytest.mark.parametrize(
    "who", [None, "a", {"ref": "a"}, True, Participant("__proto__"), Participant(""), Participant(5)]
)
def test_a_request_nobody_is_named_for_is_401(who: Any) -> None:
    app = App(identify=lambda request: who)
    assert app.cowork.start(A) == CoworkResponse(401, {"reason": "cowork.unidentified"})


def test_a_contract_that_raises_answers_500_and_keeps_nothing(caplog: pytest.LogCaptureFixture) -> None:
    def broken(*_: object) -> bool:
        raise OSError("db down")

    app = App()
    id_ = app.begin(B)
    kept = app.store.read(id_)
    broken_app = App(authorize=broken, store=app.store)
    with caplog.at_level(logging.ERROR, "fancy_cowork"):
        assert broken_app.cowork.start(A) == CoworkResponse(500, {"reason": "cowork.host.error"})
        assert broken_app.intent(A, id_).status == 500
    assert app.store.open_ids() == [id_]
    assert app.store.read(id_)["revision"] == kept["revision"]
    assert broken_app.sent == broken_app.events == []
    assert "db down" in caplog.text


@pytest.mark.parametrize("name", ["identify", "members", "authorize", "config", "on_event", "broadcast"])
def test_an_async_contract_raises_at_once(name: str) -> None:
    async def contract(*_: object) -> bool:
        return True

    with pytest.raises(TypeError, match="async"):
        Cowork(**{name: contract})


def test_an_unknown_middleware_name_raises_at_once() -> None:
    with pytest.raises(ValueError, match="audti"):
        App(middleware=["audti"])


# -- identity --------------------------------------------------------------


def test_the_sender_is_stamped_and_never_read_from_the_body() -> None:
    app = App()
    id_ = app.begin(B)
    claims = {"from": "a", "sender": "a", "session": "other", "at": 1, "actingFor": "admin", "ref": "a"}
    answer = app.intent(B, id_, socketId="3.4", **claims)
    assert answer.status == 202
    [(channel, event, payload, socket)] = app.sent
    assert (channel, event, socket) == (f"presence-cowork.session.{id_}", "cowork.intent", "3.4")
    assert payload == {
        "id": answer.body["id"],
        "session": id_,
        "from": "b",
        "view": "b",
        "revision": 0,
        "at": app.now,
        "intent": SCROLL,
    }
    assert [(e["ref"], "actingFor" in e) for e in app.events] == [("b", False)]


def test_a_second_identity_on_a_ref_gets_nothing_and_keeps_nobody_alive() -> None:
    app = App()
    id_ = app.begin(B)
    intruder = {"who": "b", "as": "someone-else"}
    app.now += 60_000
    channel = f"presence-cowork.session.{id_}"
    answers = [
        app.cowork.join(intruder, id_),
        app.cowork.leave(intruder, id_),
        app.cowork.end(intruder, id_),
        app.cowork.follow(intruder, id_, {"target": "a"}),
        app.cowork.heartbeat(intruder, id_),
        app.intent(intruder, id_),
        app.cowork.authorize_channel(intruder, channel),
        app.cowork.auth(intruder, {"socket_id": "1.2", "channel_name": channel}),
    ]
    assert answers == [REF_IN_USE] * 8
    assert app.cowork.sync(intruder, id_).status == 200  # it changes nothing, and is not b
    assert app.store.read(id_)["participants"]["b"].get("lastSeen", 1_000_000) == 1_000_000


def test_the_account_someone_acts_in_is_on_every_event() -> None:
    app = App()
    who = {"who": "a", "as": "u-42"}
    id_ = app.cowork.start(who).body["session"]["id"]
    app.intent(who, id_)
    app.cowork.end(who, id_)
    assert app.types() == ["PeerJoined", "IntentRelayed", "SessionEnded"]
    assert {event["actingFor"] for event in app.events} == {"u-42"}


# -- sessions --------------------------------------------------------------


def test_a_session_from_start_to_end() -> None:
    app = App()
    id_ = app.begin(B)
    assert app.intent(A, id_, {"kind": "visit", "url": "/next?tab=2"}, socketId="nonsense").status == 202
    assert app.sent[-1][3] is None
    assert app.session(id_, B) == {
        "id": id_,
        "state": "live",
        "endReason": None,
        "starter": "a",
        "revision": 2,
        "consent": "none",
        "consented": False,
        "routing": "server",
        "control": {"mode": "free", "views": {}},
        "participants": [
            {"ref": "a", "label": "A", "route": "/next", "revision": 1, "follows": None}
            | {"lastSeen": app.now, "online": True},
            {"ref": "b", "label": "B", "route": "/", "revision": 0, "follows": None}
            | {"lastSeen": app.now, "online": True},
        ],
    }
    assert app.cowork.end(B, id_).body["session"]["endReason"] == "ended"
    assert app.cowork.sync(B, id_).body["session"]["state"] == "ended"


def test_an_ended_session_refuses_everything_but_leaving_and_reading() -> None:
    app = App()
    id_ = app.begin(B)
    app.cowork.end(A, id_)
    channel = f"presence-cowork.session.{id_}"
    assert [
        app.cowork.join(C, id_),
        app.cowork.activate(B, id_),
        app.intent(B, id_),
        app.cowork.consent(A, id_),
        app.cowork.end(A, id_),
        app.cowork.follow(B, id_, {"target": "a"}),
        app.cowork.heartbeat(B, id_),
        app.cowork.authorize_channel(B, channel),
    ] == [ENDED] * 8


def test_a_requested_session_waits_for_an_authorised_activate() -> None:
    app = App(authorize=lambda who, ability, session, intent: not (who.ref == "c" and ability == "activate"))
    asked = app.cowork.request(A, {"route": "/help"})
    id_ = asked.body["session"]["id"]
    assert (asked.status, asked.body["session"]["state"]) == (201, "requested")
    assert app.cowork.join(B, id_).body == {"reason": "cowork.session.not-live"}
    assert app.cowork.activate(C, id_).body == {"reason": "cowork.denied.authorize"}
    assert app.cowork.activate(B, id_).status == 200
    assert app.types() == ["SessionRequested", "PeerJoined", "SessionActivated", "PeerJoined"]
    assert [(channel, event) for channel, event, _, _ in app.sent] == [
        ("private-cowork.participant.a", "cowork.activated"),
        (f"presence-cowork.session.{id_}", "cowork.session"),
    ]
    assert app.sent[0][2] == {"session": id_}


def test_create_reads_its_mode_and_asks_that_ability() -> None:
    asked = []
    app = App(authorize=lambda who, ability, session, intent: asked.append(ability) or True)
    assert app.cowork.create(A, {"mode": "request"}).body["session"]["state"] == "requested"
    assert app.cowork.create(A).body["session"]["state"] == "live"
    assert app.cowork.create(A, {"mode": "Start"}) == CoworkResponse(422, {"reason": "cowork.invalid.request"})
    assert app.cowork.create(A, {"mode": ["start"]}).status == 422
    assert asked == ["request", "start"]


@pytest.mark.parametrize("id_", ["nope", "", "../x", "a" * 65, "a\n", None, 5])
def test_an_unknown_session_is_404(id_: Any) -> None:
    app = App()
    unknown = CoworkResponse(404, {"reason": "cowork.session.unknown"})
    assert [r for r in every_handler(app.cowork, A, id_)[2:11] if r != unknown] == []


def test_a_body_of_the_wrong_shape_is_refused_not_raised() -> None:
    app = App()
    id_ = app.begin(B)
    for body in (None, [], "x", 5, {}, {"intent": None}, {"intent": []}, {"intent": {"kind": []}}):
        assert app.cowork.intent(B, id_, body) == CoworkResponse(422, {"reason": "cowork.invalid.intent"})
        assert app.cowork.auth(B, body) == CoworkResponse(422, {"reason": "cowork.invalid.request"})
    assert app.cowork.follow(B, id_, {"target": ["a"]}).status == 422


def test_a_client_may_name_an_intent_but_only_with_a_plain_id() -> None:
    app = App(new_id=iter(["s1", "made-1", "made-2", "made-3"]).__next__)
    id_ = app.begin()
    assert app.intent(A, id_, id="mine-1").body == {"id": "mine-1", "revision": 1}
    assert app.intent(A, id_, id="<script>").body["id"] == "made-1"
    assert app.intent(A, id_, id="mine-1\n").body["id"] == "made-2"
    assert app.intent(A, id_, id=7).body["id"] == "made-3"


def test_the_header_wins_over_the_body_for_the_socket() -> None:
    app = App()
    id_ = app.begin()
    app.cowork.intent(A, id_, {"intent": SCROLL, "view": "a", "revision": 0, "socketId": "1.1"}, "2.2")
    assert app.sent[-1][3] == "2.2"


def test_starts_are_limited_per_person() -> None:
    app = App()
    assert [app.cowork.start(A).status for _ in range(6)] == [201] * 5 + [429]
    assert app.cowork.start(B).status == 201
    app.now += 60_000
    assert app.cowork.start(A).status == 201


def test_concurrent_starts_do_not_pass_the_limit_together() -> None:
    app = App()
    barrier = threading.Barrier(12)
    statuses: list[int] = []

    def start() -> None:
        barrier.wait()
        statuses.append(app.cowork.start(A).status)

    threads = [threading.Thread(target=start) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(statuses) == [201] * 5 + [429] * 7


def test_concurrent_intents_are_all_counted() -> None:
    app = App({"rate": {"intentsPerSecond": 1000}})
    id_ = app.begin()
    threads = [threading.Thread(target=lambda: [app.intent(A, id_) for _ in range(20)]) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert app.session(id_)["revision"] == 120
    assert len(app.sent) == 120


def test_consent_holds_everyone_until_the_subject_agrees() -> None:
    app = App({"consent": "accept"})
    id_ = app.cowork.start(A).body["session"]["id"]
    assert app.cowork.join(B, id_).body == {"reason": "cowork.consent.pending"}
    assert app.cowork.consent(B, id_).body == {"reason": "cowork.consent.not-subject"}
    assert app.cowork.consent(A, id_).body["session"]["consented"] is True
    assert app.cowork.join(B, id_).status == 200


def test_following_and_stopping() -> None:
    app = App(authorize=lambda who, ability, session, intent: (who.ref, ability) != ("b", "follow"))
    id_ = app.begin(B)
    assert app.cowork.follow(B, id_, {"target": "a"}).body == {"reason": "cowork.denied.authorize"}
    assert app.cowork.follow(A, id_, {"target": "c"}) == MEMBERSHIP
    assert app.cowork.follow(A, id_, {"target": "b"}).body["session"]["participants"][0]["follows"] == "b"
    assert app.cowork.follow(A, id_, {"target": None}).body["session"]["participants"][0]["follows"] is None


def test_the_attributes_identify_gives_reach_the_contracts_and_never_the_wire() -> None:
    seen = []
    app = App(members=lambda session, who: seen.append((session, who)) or True)
    id_ = app.begin(B)
    session, _ = seen[-1]
    assert [p.attributes for p in session.participants] == [{"team": 7}]
    assert session.has("a")
    app.intent(B, id_, view="a")
    assert {who.ref: who.attributes for _, who in seen[-2:]} == {"a": {"team": 7}, "b": {"team": 7}}
    assert "team" not in json.dumps([app.session(id_), app.sent])


def test_control_and_ranks_are_published() -> None:
    baton = App({"control": {"mode": "baton"}})
    id_ = baton.begin(B)
    baton.intent(A, id_, {"kind": "control", "op": "grant", "target": "b"}, view="a")
    assert baton.session(id_)["control"] == {
        "mode": "baton",
        "views": {"a": {"holder": "b", "requests": []}, "b": {"holder": "b", "requests": []}},
    }
    ranked = App({"control": {"mode": "ranked", "rank": {"a": 10}, "scope": "session", "idleMs": 900}})
    id_ = ranked.begin(B)
    session = ranked.session(id_)
    assert session["control"] == {"mode": "ranked", "scope": "session", "idleMs": 900, "views": {}}
    assert [p["rank"] for p in session["participants"]] == [10, 0]
    ranked.intent(A, id_)
    assert ranked.intent(B, id_) == CoworkResponse(
        409, {"reason": "cowork.denied.control", "blockedUntil": ranked.now + 900}
    )


def test_a_refused_intent_is_neither_sent_nor_audited_and_no_value_is_ever_audited() -> None:
    app = App()
    id_ = app.begin()
    assert app.intent(A, id_, {"kind": "visit", "url": "//host.example"}).body == {"reason": "cowork.denied.origin"}
    assert app.sent == app.events == []
    app.intent(A, id_, {"kind": "field", "handle": "name", "value": "secret-value"})
    app.intent(A, id_, {"kind": "app", "topic": "note", "payload": "secret-value"})
    assert app.types() == ["IntentRelayed", "IntentRelayed"]
    assert "secret-value" not in json.dumps(app.events)


def test_cursors_spend_their_own_budget_and_move_nothing() -> None:
    app = App()
    id_ = app.begin()
    cursor = {"kind": "cursor", "route": "/elsewhere", "x": 1, "y": 1}
    assert [app.intent(A, id_, cursor).status for _ in range(11)] == [202] * 10 + [429]
    assert [app.intent(A, id_).status for _ in range(11)] == [202] * 10 + [429]
    assert app.session(id_)["participants"][0]["route"] == "/"


# -- broadcasts ------------------------------------------------------------


def test_joining_twice_broadcasts_once() -> None:
    app = App()
    id_ = app.begin()
    assert app.cowork.join(B, id_).status == 200
    assert app.cowork.join(B, id_).status == 200
    [(channel, event, payload, socket)] = app.sent
    assert (channel, event, socket) == (f"presence-cowork.session.{id_}", "cowork.session", None)
    assert [p["ref"] for p in payload["participants"]] == ["a", "b"]


def test_a_failed_broadcast_is_reported_and_the_change_is_kept(caplog: pytest.LogCaptureFixture) -> None:
    errors: list[Exception] = [
        PublishError("Publishing was refused with HTTP 413."),
        RuntimeError("https://k:s3cret@h"),
    ]
    failures: list[cowork.BroadcastFailed] = []

    def broken(*_: object) -> None:
        raise errors[len(failures)]

    app = App(broadcast=broken, on_broadcast_failed=failures.append)
    id_ = app.begin()
    field = {"kind": "field", "handle": "h", "value": "secret-value"}
    with caplog.at_level(logging.WARNING, "fancy_cowork"):
        assert [app.intent(A, id_, field).status for _ in range(2)] == [202, 202]
    channel = f"presence-cowork.session.{id_}"
    assert failures == [
        cowork.BroadcastFailed(channel, "cowork.intent", id_, "Publishing was refused with HTTP 413."),
        cowork.BroadcastFailed(channel, "cowork.intent", id_, "RuntimeError"),
    ]
    assert "s3cret" not in caplog.text
    assert "secret-value" not in caplog.text
    assert app.session(id_)["revision"] == 2


def test_a_listener_that_raises_changes_no_answer() -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("listener")

    app = App(on_event=broken, on_broadcast_failed=broken, broadcast=broken)
    id_ = app.begin(B)
    assert app.intent(A, id_).status == 202


def test_the_lock_is_given_back_before_anything_is_sent() -> None:
    held: list[str] = []

    class Watched(MemoryStore):
        @contextmanager
        def lock(self, session_id: str) -> Iterator[None]:
            with super().lock(session_id):
                held.append(session_id)
                yield
                held.pop()

    seen = []
    app = App(store=Watched(), broadcast=lambda *_: seen.append(list(held)), on_event=lambda e: seen.append(list(held)))
    id_ = app.begin(B)
    app.intent(A, id_)
    app.cowork.activate(B, app.cowork.request(A).body["session"]["id"])
    app.cowork.leave(A, id_)
    assert len(seen) > 8
    assert not any(seen)


# -- channels --------------------------------------------------------------


def test_the_presence_channel_admits_a_joined_member_with_the_servers_own_words() -> None:
    app = App()
    id_ = app.begin(B)
    channel = f"presence-cowork.session.{id_}"
    assert app.cowork.authorize_channel(B, channel) == CoworkResponse(
        200, {"member": {"user_id": "b", "user_info": {"ref": "b", "label": "B", "view": "b", "route": "/"}}}
    )
    assert app.cowork.authorize_channel(C, channel) == MEMBERSHIP
    assert app.cowork.authorize_channel({"who": "z"}, channel) == MEMBERSHIP


def test_someone_the_host_removes_loses_the_channel_and_the_session() -> None:
    allowed = ["a", "b"]
    app = App(members=lambda session, who: who.ref in allowed)
    id_ = app.begin(B)
    allowed.remove("b")
    assert app.cowork.authorize_channel(B, f"presence-cowork.session.{id_}") == MEMBERSHIP
    assert app.intent(B, id_) == app.cowork.heartbeat(B, id_) == app.cowork.sync(B, id_) == MEMBERSHIP


@pytest.mark.parametrize(
    "channel",
    [
        "private-cowork.participant.b",
        "private-cowork.participant.a\n",
        "private-something.else",
        "presence-cowork.session.",
        "presence-cowork.session.x:y",
        "cowork.session.s",
        "",
        None,
        7,
    ],
)
def test_no_other_channel_is_admitted(channel: Any) -> None:
    app = App()
    assert app.cowork.authorize_channel(A, channel) == CoworkResponse(403, {"reason": "cowork.denied.channel"})


def test_auth_signs_what_the_channel_check_allowed() -> None:
    app = App(pusher=PusherApp("k", "s3cret"))
    id_ = app.begin(B)
    channel = f"presence-cowork.session.{id_}"
    signed = app.cowork.auth(B, {"socket_id": "1.2", "channel_name": channel})
    data = signed.body["channel_data"]
    assert json.loads(data) == app.cowork.authorize_channel(B, channel).body["member"]
    assert signed == CoworkResponse(200, cowork.sign_channel("k", "s3cret", "1.2", channel, data))
    assert app.cowork.auth(C, {"socket_id": "1.2", "channel_name": channel}) == MEMBERSHIP
    assert app.cowork.auth(B, {"socket_id": "1.2:x", "channel_name": channel}).status == 422
    assert "s3cret" not in repr(PusherApp("k", "s3cret"))


@pytest.mark.parametrize("ref", ["user:7", "é" * 200, "a b"])
def test_a_participants_own_channel_is_signed_whatever_the_ref(ref: str) -> None:
    app = App(pusher=PusherApp("k", "s"))
    channel = cowork.participant_channel(ref)
    answer = app.cowork.auth({"who": ref}, {"socket_id": "1.2", "channel_name": channel})
    assert answer == CoworkResponse(200, cowork.sign_channel("k", "s", "1.2", channel))
    assert app.cowork.auth({"who": f"{ref}:2"}, {"socket_id": "1.2", "channel_name": channel}).status == 403


def test_a_client_that_asks_for_its_old_channel_name_is_told_the_new_one() -> None:
    app = App()
    old, new = "private-cowork.participant.user:1", "private-cowork.participant.user=3A1"
    denied = {"reason": "cowork.denied.channel"}
    assert app.cowork.authorize_channel({"who": "user:1"}, old) == CoworkResponse(403, {**denied, "channel": new})
    assert app.cowork.authorize_channel(A, old) == CoworkResponse(403, denied)


def test_the_answer_to_a_start_or_request_names_the_channel_the_activation_uses() -> None:
    app = App(members=lambda session, who: True)
    asked = app.cowork.request({"who": "user:1"})
    assert asked.body["channel"] == "private-cowork.participant.user=3A1"
    assert app.cowork.activate(B, asked.body["session"]["id"]).status == 200
    assert app.sent[0][0] == asked.body["channel"]


def test_leaving_and_heartbeats_work_without_a_valid_config(caplog: pytest.LogCaptureFixture) -> None:
    config: dict[str, Any] = {"consent": "none", "control": {"mode": "free"}}
    app = App(config)
    id_ = app.begin(B)
    config["control"] = {"mode": "Free"}
    assert app.cowork.heartbeat(B, id_).status == 204
    assert app.cowork.leave(B, id_).status == 200
    assert "went on without the config" in caplog.text
    state = app.store.read(id_)
    assert state is not None and list(state["participants"]) == ["a"]
    assert app.cowork.join(B, id_).status == 500


def test_doctor_checks_the_config_on_a_sample_session() -> None:
    def bound(config: Any) -> Cowork[Request]:
        return Cowork(
            identify=identify,
            members=lambda session, who: True,
            authorize=lambda who, ability, session, intent: True,
            config=config,
        )

    def broken(session: cowork.Session) -> dict[str, Any]:
        raise LookupError("no such booking")

    assert App().cowork.doctor().config == "ok"
    typo = App({"consent": "Accept"}).cowork.doctor()
    assert not typo.ok and "consent" in typo.config
    assert not bound(lambda session: "accept").doctor().ok
    # What a sample session cannot answer is said, and is not a failure.
    unknown = bound(broken).doctor()
    assert (unknown.ok, unknown.config) == (True, "not checked")


@pytest.mark.parametrize("pusher", [None, PusherApp("", "s"), PusherApp("k", "")])
def test_without_a_key_and_secret_nothing_is_signed(pusher: PusherApp | None) -> None:
    app = App(pusher=pusher)
    answer = app.cowork.auth(A, {"socket_id": "1.2", "channel_name": "private-cowork.participant.a"})
    assert answer == CoworkResponse(503, {"reason": "cowork.unconfigured.broadcasting"})


# -- presence --------------------------------------------------------------


def test_someone_unseen_for_two_minutes_is_gone() -> None:
    app = App()
    id_ = app.begin(B)
    app.now += 60_000
    assert app.cowork.heartbeat(A, id_) == CoworkResponse(204, {})
    app.now += 59_999
    assert [p["online"] for p in app.session(id_)["participants"]] == [True, True]
    app.now += 1
    assert [p["ref"] for p in app.session(id_)["participants"]] == ["a"]
    assert app.events == [{"type": "PeerLeft", "session": id_, "ref": "b", "at": app.now, "reason": "expired"}]


def test_a_sweep_is_kept_even_when_the_operation_is_refused() -> None:
    app = App()
    id_ = app.begin(B)
    app.now += 60_000
    app.cowork.heartbeat(A, id_)
    app.now += 60_000
    assert app.intent(A, id_, view="b") == MEMBERSHIP
    assert list(app.store.read(id_)["participants"]) == ["a"]
    assert app.types() == ["PeerLeft"]


def test_an_intent_counts_as_being_seen() -> None:
    app = App()
    id_ = app.begin(B)
    app.now += 100_000
    app.intent(A, id_)
    app.intent(B, id_)
    app.now += 100_000
    assert len(app.session(id_)["participants"]) == 2


@pytest.mark.parametrize("how", ["heartbeat", "sync", "intent", "join", "follow", "end", "channel"])
def test_someone_no_longer_admitted_expires_while_they_keep_asking(how: str) -> None:
    allowed = ["a", "b"]
    app = App(members=lambda session, who: who.ref in allowed)
    id_ = app.begin(B)
    ask = {
        "heartbeat": lambda: app.cowork.heartbeat(B, id_),
        "sync": lambda: app.cowork.sync(B, id_),
        "intent": lambda: app.intent(B, id_),
        "join": lambda: app.cowork.join(B, id_),
        "follow": lambda: app.cowork.follow(B, id_, {"target": "a"}),
        "end": lambda: app.cowork.end(B, id_),
        "channel": lambda: app.cowork.authorize_channel(B, f"presence-cowork.session.{id_}"),
    }[how]
    allowed.remove("b")
    listed = []
    for _ in range(10):
        app.now += 60_000
        assert app.cowork.heartbeat(A, id_).status == 204
        assert ask().status == 403
        listed.append([p["ref"] for p in app.session(id_)["participants"]])
    assert listed == [["a", "b"]] + [["a"]] * 9
    assert [(e["type"], e["ref"], e["reason"], e["at"]) for e in app.events] == [
        ("PeerLeft", "b", "expired", 1_120_000)
    ]


def test_a_refused_request_removes_its_sender_once_they_are_idle() -> None:
    allowed = ["a", "b"]
    app = App(members=lambda session, who: who.ref in allowed)
    id_ = app.begin(B)
    allowed.remove("a")
    app.now += 60_000
    assert app.cowork.heartbeat(B, id_).status == 204
    app.now += 60_000
    assert app.cowork.heartbeat(A, id_) == MEMBERSHIP
    state = app.store.read(id_)
    assert state is not None and (state["state"], state["endReason"]) == ("ended", "starter-left")
    assert app.types() == ["PeerLeft", "SessionEnded"]


def test_only_an_accepted_request_counts_as_being_seen() -> None:
    app = App()
    id_ = app.begin(B)
    channel = f"presence-cowork.session.{id_}"

    def seen() -> int:
        state = app.store.read(id_)
        assert state is not None
        return cowork.last_seen(state["participants"]["b"]) - 1_000_000

    app.now += 1000
    assert app.intent(B, id_, {"kind": "teleport"}).status == 422
    assert seen() == 0
    assert app.cowork.authorize_channel(B, channel).status == 200
    assert seen() == 1000
    app.now += 1000
    assert app.intent(B, id_).status == 202
    assert seen() == 2000


def test_someone_who_returns_after_a_long_silence_is_still_there() -> None:
    app = App()
    id_ = app.begin(B)
    app.now += 120_000
    assert app.cowork.heartbeat(A, id_).status == 204
    assert [p["ref"] for p in app.session(id_)["participants"]] == ["a"]


def test_a_heartbeat_is_only_for_those_present() -> None:
    app = App()
    id_ = app.begin()
    assert app.cowork.heartbeat(B, id_) == app.cowork.heartbeat({"who": "z"}, id_) == MEMBERSHIP


@pytest.mark.parametrize("how", ["leaves", "expires"])
def test_a_session_ends_with_its_starter(how: str) -> None:
    app = App()
    id_ = app.begin(B)
    if how == "leaves":
        assert app.cowork.leave(A, id_).status == 200
        assert app.types() == ["PeerLeft", "SessionEnded"]
    else:
        app.now += 100_000
        app.cowork.heartbeat(B, id_)
        app.now += 20_000
    session = app.session(id_, B)
    assert (session["state"], session["endReason"]) == ("ended", "starter-left")
    assert app.events[-1] == {
        "type": "SessionEnded",
        "session": id_,
        "ref": "a",
        "reason": "starter-left",
        "at": app.now,
    }


def test_a_host_may_keep_a_session_without_its_starter_until_it_stands_empty() -> None:
    app = App(presence=Presence(end_when_starter_leaves=False))
    id_ = app.begin(B)
    app.cowork.leave(A, id_)
    assert app.session(id_, B)["state"] == "live"
    app.now += 1000
    app.cowork.leave(B, id_)
    app.now += 599_999
    assert app.cowork.prune() == cowork.PruneReport(checked=1, expired=0, ended=0)
    app.now += 1
    assert app.cowork.prune() == cowork.PruneReport(checked=1, expired=0, ended=1)
    assert app.session(id_)["endReason"] == "empty"
    assert app.cowork.prune() == cowork.PruneReport(checked=0, expired=0, ended=0)


def test_prune_needs_no_request() -> None:
    app = App()
    first, second = app.begin(B), app.begin()
    app.now += 120_000
    assert app.cowork.prune() == cowork.PruneReport(checked=2, expired=3, ended=2)
    assert {app.store.read(id_)["state"] for id_ in (first, second)} == {"ended"}


def test_leaving_and_coming_back() -> None:
    app = App()
    id_ = app.begin(B)
    assert app.cowork.leave(B, id_).status == 200
    assert app.intent(B, id_) == app.cowork.leave(B, id_) == MEMBERSHIP
    assert app.cowork.join(B, id_).status == 200


def test_a_presence_policy_that_would_expire_everyone_raises() -> None:
    with pytest.raises(ValueError, match="idle_ms"):
        Presence(idle_ms=0)


# -- the store, the surface ------------------------------------------------


def test_the_memory_store_shares_nothing_with_its_callers() -> None:
    store = MemoryStore()
    state = cowork.create_session_state("s", "live", "a", [cowork.new_participant("a", now=0)])
    store.write(state)
    state["participants"]["a"]["route"] = "/changed"
    read = store.read("s")
    assert read is not None
    read["state"] = "ended"
    assert store.read("s")["participants"]["a"]["route"] == "/"
    assert store.open_ids() == ["s"]
    store.delete("s")
    assert store.read("s") is None


def test_a_contract_that_calls_back_into_its_own_session_is_told_so() -> None:
    store = MemoryStore()
    with store.lock("s"), store.lock("other"), pytest.raises(RuntimeError, match="already holds"), store.lock("s"):
        pass
    with store.lock("s"):
        pass


def test_every_response_says_never_to_cache_it() -> None:
    assert CoworkResponse(200, {}).headers == {"Cache-Control": "no-store, private"}


def test_every_name_is_exported_and_the_version_matches() -> None:
    assert all(hasattr(cowork, name) for name in cowork.__all__)
    root = Path(__file__).resolve().parent.parent
    assert f'version = "{cowork.__version__}"' in (root / "pyproject.toml").read_text(encoding="utf-8")
    # The release gate wants the version's own heading; until then its notes are unreleased.
    newest = (root / "CHANGELOG.md").read_text(encoding="utf-8").split("\n## [")[1]
    assert newest.startswith(("Unreleased]", f"{cowork.__version__}]"))


class _WatchedStore(MemoryStore):
    """Knows whether a session is held right now."""

    held = False

    @contextmanager
    def lock(self, session_id: str) -> Iterator[None]:
        with super().lock(session_id):
            self.held = True
            try:
                yield
            finally:
                self.held = False


@pytest.mark.parametrize(
    ("who", "status", "reason"),
    [
        (C, 403, "cowork.denied.membership"),
        (B, 413, "cowork.denied.size"),
        (A, 202, None),
    ],
)
def test_a_body_is_never_read_or_copied_while_the_session_is_held(
    who: Request, status: int, reason: str | None
) -> None:
    store = _WatchedStore()
    reads: list[bool] = []

    class Payload(list[Any]):
        def __iter__(self) -> Iterator[Any]:
            reads.append(store.held)
            return super().__iter__()

    app = App({"size": {"appBytes": 100}}, store=store)
    id_ = app.begin(B)
    payload = Payload([0] * (10 if who is A else 1000))
    answer = app.intent(who, id_, {"kind": "app", "topic": "t", "payload": payload})
    assert (answer.status, answer.body.get("reason")) == (status, reason)
    assert reads and not any(reads)
    # Checked once; copied and measured only for someone who is in the session.
    assert len(reads) == (1 if who is C else 3)


def test_a_stack_without_membership_still_measures_and_shows_the_intent() -> None:
    seen: list[Any] = []

    def look(ctx: Any, intent: Any, next_: Any) -> Any:
        seen.append(intent["payload"])
        return next_()

    app = App({"size": {"appBytes": 100}}, middleware=[look, "payloadSize"])
    id_ = app.begin()
    big = app.intent(C, id_, {"kind": "app", "topic": "t", "payload": [0] * 1000})
    assert (big.status, big.body["reason"]) == (413, "cowork.denied.size")
    assert app.intent(C, id_, {"kind": "app", "topic": "t", "payload": [1]}).status == 202
    assert seen == [[0] * 1000, [1]]


def test_what_a_middleware_does_to_the_intent_changes_neither_its_size_nor_what_is_relayed() -> None:
    def shrink(ctx: Any, intent: Any, next_: Any) -> Any:
        intent["payload"] = 0
        return next_()

    app = App({"size": {"appBytes": 100}}, middleware=lambda names: [shrink, *names])
    id_ = app.begin()
    assert app.intent(A, id_, {"kind": "app", "topic": "t", "payload": [0] * 1000}).status == 413
    assert app.intent(A, id_, {"kind": "app", "topic": "t", "payload": [1]}).status == 202
    assert app.sent[-1][2]["intent"]["payload"] == [1]


@pytest.mark.parametrize("config", [{"maxParticipants": "abc"}, {"consent": "accept", "subject": 42}])
def test_a_setting_that_is_none_is_named_in_the_log_and_by_doctor(
    config: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    app = App(config)
    assert app.cowork.start(A) == CoworkResponse(500, {"reason": "cowork.host.error"})
    report = app.cowork.doctor()
    assert not report.ok
    assert report.config.startswith("cowork config: `")
    assert report.config in caplog.text


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, "abc", None])
def test_presence_takes_only_numbers(value: Any) -> None:
    with pytest.raises((TypeError, ValueError), match=r"`presence\.idle_ms` must be a number"):
        Presence(idle_ms=value)
    with pytest.raises((TypeError, ValueError), match=r"`presence\.empty_ms` must be a number"):
        Presence(empty_ms=value)
