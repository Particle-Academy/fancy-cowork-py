"""The engine's behaviour the shared table does not cover."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

import fancy_cowork as cowork
from fancy_cowork import EngineHost, Result, SessionState
from fancy_cowork.engine import prepare_intent

INVALID = {"allow": False, "reason": "cowork.invalid.intent", "status": 422}
REF_IN_USE = {"allow": False, "reason": "cowork.denied.ref-in-use", "status": 409}


def make_host(config: dict[str, Any] | None = None, **overrides: Any) -> EngineHost:
    given: dict[str, Any] = {
        "identity": True,
        "config": cowork.resolve_config({"control": {"mode": "free"}, **(config or {})}),
        "members": lambda ref: True,
        "authorize": lambda ref, ability, intent: True,
    }
    return EngineHost(**{**given, **overrides})


def make_state(*refs: str, acting_for: str | None = None) -> SessionState:
    people = [cowork.new_participant(ref, now=0, acting_for=acting_for) for ref in refs or ("a", "b")]
    return cowork.create_session_state("s", "live", "a", people)


def send(
    host: EngineHost, state: SessionState, intent: Any, sender: str = "a", now: int = 0, **envelope: Any
) -> Result:
    if isinstance(intent, dict) and intent.get("kind") not in ("app", "cursor", "activity", "control"):
        envelope = {"view": sender, "revision": 0, **envelope}
    return cowork.evaluate_intent(host, state, sender=sender, envelope=envelope, intent=intent, now=now)


SCROLL = {"kind": "scroll", "y": 1}
APP = {"kind": "app", "topic": "note", "payload": 1}


# -- only an explicit yes allows -------------------------------------------


@pytest.mark.parametrize("answer", ["yes", 1, None, {"allow": "true"}, {"allow": 1}, [True], object()])
def test_an_authorize_answer_that_is_not_true_refuses(answer: object) -> None:
    host = make_host(authorize=lambda ref, ability, intent: answer)
    refusal = {"allow": False, "reason": "cowork.denied.authorize", "status": 403}
    assert send(host, make_state(), SCROLL).decision == refusal
    assert cowork.evaluate_join(host, make_state(), sender="c", now=0).decision == refusal


def test_an_authorize_answer_may_allow_as_a_dict_or_name_its_own_reason() -> None:
    assert send(make_host(authorize=lambda *_: {"allow": True}), make_state(), SCROLL).allowed
    named = make_host(authorize=lambda *_: {"allow": False, "reason": "host.not-today"})
    assert send(named, make_state(), SCROLL).decision["reason"] == "host.not-today"


@pytest.mark.parametrize("answer", [1, "yes", None])
def test_members_admits_only_on_true(answer: object) -> None:
    host = make_host(members=lambda ref: answer)
    membership = "cowork.denied.membership"
    assert send(host, make_state(), SCROLL).decision["reason"] == membership
    assert cowork.evaluate_join(host, make_state(), sender="c", now=0).decision["reason"] == membership
    assert cowork.evaluate_end(host, make_state(), sender="a", now=0).decision["reason"] == membership
    assert cowork.evaluate_follow(host, make_state(), sender="a", target="b").decision["reason"] == membership


def test_every_ability_is_asked_with_the_intent() -> None:
    asked: list[tuple[str, str, object]] = []
    host = make_host(authorize=lambda ref, ability, intent: asked.append((ref, ability, intent)) or True)
    assert send(host, make_state(), SCROLL, "b", view="a").allowed
    assert asked == [("b", "intent:scroll", SCROLL), ("b", "view:a", SCROLL), ("b", "drive", SCROLL)]
    asked.clear()
    send(host, make_state(), SCROLL)
    assert [ability for _, ability, _ in asked] == ["intent:scroll", "view:a"]


# -- middleware ------------------------------------------------------------


@pytest.mark.parametrize(
    "answer", [None, True, {"allow": "yes"}, {"allow": False}, {"allow": False, "reason": "x", "status": "403"}]
)
def test_a_middleware_that_answers_nonsense_refuses(answer: object) -> None:
    host = make_host(middleware=[lambda ctx, intent, next_: answer])
    expected = {"allow": False, "reason": "cowork.denied.middleware", "status": 403}
    assert send(host, make_state(), SCROLL).decision == expected


def test_an_unknown_middleware_name_raises() -> None:
    with pytest.raises(ValueError, match="membrship"):
        cowork.resolve_stack(["membrship"])
    with pytest.raises(TypeError):
        cowork.resolve_stack([5])  # type: ignore[list-item]


def test_a_refusal_after_audit_records_and_commits_nothing() -> None:
    stack = [
        *cowork.DEFAULT_MIDDLEWARE,
        lambda ctx, intent, next_: {"allow": False, "reason": "host.no", "status": 403, "blockedUntil": 9},
    ]
    state = make_state()
    result = send(make_host(middleware=stack), state, SCROLL)
    assert result.decision == {"allow": False, "reason": "host.no", "status": 403, "blockedUntil": 9}
    assert result.events == []
    assert result.state is state


def _move(ctx: cowork.PipelineContext, intent: cowork.Intent, next_: Any) -> Any:
    intent["y"] = 99
    return next_()


def test_a_stack_without_membership_is_shown_a_copy_for_someone_not_in_the_session() -> None:
    intent = {"kind": "scroll", "y": 1}
    send(make_host(middleware=[_move]), make_state(), intent, sender="stranger")
    assert intent == {"kind": "scroll", "y": 1}


def test_someone_who_joined_after_their_intent_was_prepared_gets_a_copy_shown() -> None:
    intent = {"kind": "scroll", "y": 1}
    envelope = {"view": "a", "revision": 0}
    prepared = prepare_intent(intent, envelope, read=False)
    host = make_host(middleware=["membership", _move])
    result = cowork.evaluate_intent(
        host, make_state(), sender="a", envelope=envelope, intent=intent, now=0, prepared=prepared
    )
    assert result.allowed
    assert intent == {"kind": "scroll", "y": 1}


def test_nothing_the_host_is_shown_can_change_what_is_kept() -> None:
    def meddle(ctx: cowork.PipelineContext, intent: cowork.Intent, next_: Any) -> Any:
        ctx.session["participants"]["a"]["route"] = "/changed"
        ctx.envelope["revision"] = 99
        intent["url"] = "/changed"
        return next_()

    state = make_state()
    intent = {"kind": "visit", "url": "/next"}
    result = send(make_host(middleware=[meddle, *cowork.DEFAULT_MIDDLEWARE]), state, intent)
    assert result.state["participants"]["a"]["route"] == "/next"
    assert intent == {"kind": "visit", "url": "/next"}


def test_an_audit_event_names_the_sender_the_account_and_the_target_and_no_value() -> None:
    state = make_state(acting_for="u-42")
    result = cowork.evaluate_intent(
        make_host(),
        state,
        sender="b",
        acting_for="u-42",
        envelope={"id": "i1", "view": "a", "revision": 0, "to": ["a"]},
        intent={"kind": "field", "handle": "name", "value": "secret-value"},
        now=7,
    )
    assert result.events == [
        {
            "type": "IntentRelayed",
            "session": "s",
            "ref": "b",
            "actingFor": "u-42",
            "id": "i1",
            "kind": "field",
            "view": "a",
            "to": ["a"],
            "at": 7,
        }
    ]


@pytest.mark.parametrize(
    "rules", [{"deny": [{"when": "nobody-defined-this"}]}, {"allow": [{"when": "nobody-defined-this"}]}]
)
def test_a_rule_that_names_an_undefined_predicate_refuses(rules: dict[str, Any]) -> None:
    refusal = {"allow": False, "reason": "cowork.denied.limit", "status": 403}
    for predicate in (None, lambda name, ctx, intent: None):
        host = make_host({"limits": rules}, predicate=predicate)
        assert send(host, make_state(), SCROLL).decision == refusal


# -- hostile input ---------------------------------------------------------


@pytest.mark.parametrize("ref", ["__proto__", "constructor", "prototype", "", "a\n", "x" * 257, None, 5, "\ud800"])
def test_a_bad_ref_is_refused_wherever_a_ref_goes(ref: Any) -> None:
    host, state = make_host({"control": {"mode": "baton"}}), make_state()
    unidentified = {"allow": False, "reason": "cowork.unidentified", "status": 401}
    assert send(host, state, SCROLL, sender=ref, view="a").decision == unidentified
    assert cowork.evaluate_join(host, state, sender=ref, now=0).decision == unidentified
    assert cowork.evaluate_leave(state, sender=ref, now=0).decision == unidentified
    assert send(host, state, SCROLL, view=ref).decision == INVALID
    assert send(host, state, APP, to=[ref]).decision == INVALID
    assert send(host, state, {"kind": "control", "op": "grant", "target": ref}, view="a").decision == INVALID
    if ref is not None:
        assert cowork.evaluate_follow(host, state, sender="a", target=ref).decision == INVALID


def test_a_proto_key_in_an_app_payload_is_only_data() -> None:
    payload = json.loads('{"__proto__": {"admin": true}}')
    assert send(make_host(), make_state(), {**APP, "payload": payload}).allowed


def test_what_sits_beside_an_app_payload_counts_against_the_intent_size() -> None:
    small = {**APP, "note": "x" * 100}
    assert send(make_host(), make_state(), small).allowed
    refusal = {"allow": False, "reason": "cowork.denied.size", "status": 413}
    assert send(make_host(), make_state(), {**APP, "junk": "x" * 1_000_000}).decision == refusal


@pytest.mark.parametrize("revision", ["x" * 1_000_000, {"a": 1}, 1.5, -1, True, float("nan")])
@pytest.mark.parametrize(
    "intent",
    [
        APP,
        {"kind": "cursor", "route": "/", "x": 1, "y": 1},
        {"kind": "activity", "handle": "h", "active": True},
        {"kind": "control", "op": "request"},
    ],
    ids=lambda intent: intent["kind"],
)
def test_a_revision_is_a_whole_number_even_where_it_is_not_needed(intent: dict[str, Any], revision: Any) -> None:
    host = make_host({"control": {"mode": "baton"}})
    assert send(host, make_state(), intent, view="a", revision=revision).decision == INVALID
    assert send(host, make_state(), intent, view="a", revision=0).allowed


def test_a_second_identity_on_a_ref_can_do_nothing_at_all() -> None:
    state = cowork.create_session_state("s", "live", "a", [cowork.new_participant(r, now=0) for r in ("a", "b")])
    requested = {**state, "state": "requested"}
    host = make_host()
    other: dict[str, Any] = {"sender": "a", "acting_for": "intruder"}
    results = [
        cowork.evaluate_intent(host, state, **other, envelope={"view": "a", "revision": 0}, intent=SCROLL, now=0),
        cowork.evaluate_join(host, state, **other, now=0),
        cowork.evaluate_activate(host, requested, **other, now=0),  # type: ignore[arg-type]
        cowork.evaluate_consent(host, state, **other, now=0),
        cowork.evaluate_end(host, state, **other, now=0),
        cowork.evaluate_leave(state, **other, now=0),
        cowork.evaluate_follow(host, state, **other, target="b"),
    ]
    assert [result.decision for result in results] == [REF_IN_USE] * 7


def test_a_route_longer_than_an_allowed_url_is_not_stored() -> None:
    def joined(route: object) -> str:
        after = cowork.evaluate_join(make_host(), make_state(), sender="c", route=route, now=0).state
        return after["participants"]["c"]["route"]

    longest = "/" + "x" * 2047
    assert joined(longest) == longest
    assert joined(longest + "x") == "/"
    assert joined("/a?token=1#top") == "/a"
    assert [joined(bad) for bad in ("//host.example", "a", 7, None, ["/a"])] == ["/"] * 5


# -- control ---------------------------------------------------------------


def test_a_lower_rank_waits_for_a_higher_one_and_never_the_other_way() -> None:
    host = make_host({"control": {"mode": "ranked", "rank": {"a": 10, "b": 1}, "idleMs": 500}})
    state = send(host, make_state(), SCROLL, "a", view="a", now=1000).state
    refused = send(host, state, SCROLL, "b", view="a", now=1499)
    assert refused.decision == {
        "allow": False,
        "reason": "cowork.denied.control",
        "status": 409,
        "blockedUntil": 1500,
    }
    lower = send(host, state, SCROLL, "b", view="a", now=1500)
    assert lower.allowed
    assert send(host, lower.state, SCROLL, "a", view="a", now=1501).allowed


def test_nothing_on_the_wire_changes_a_rank() -> None:
    host = make_host({"control": {"mode": "ranked", "rank": {"a": 10}}})
    state = send(host, make_state(), SCROLL, "a", now=0).state
    claim = {**SCROLL, "rank": 99, "from": "a", "control": {"rank": {"b": 99}}}
    result = cowork.evaluate_intent(
        host, state, sender="b", envelope={"view": "a", "revision": 0, "rank": 99, "from": "a"}, intent=claim, now=1
    )
    assert result.decision["reason"] == "cowork.denied.control"


def test_a_rank_may_be_a_function_and_anything_but_a_number_is_zero() -> None:
    ranks = {"a": 3.0, "b": "9", "c": float("inf"), "d": True, "e": 10**400}
    config = cowork.resolve_config({"control": {"mode": "ranked", "rank": ranks.get}})
    summary = cowork.ranked_summary(make_state(*ranks), config)
    assert summary == {"ranks": {"a": 3, "b": 0, "c": 0, "d": 0, "e": 0}, "scope": "view", "idleMs": 3000}
    assert cowork.ranked_summary(make_state(), cowork.resolve_config()) is None


def test_the_baton_goes_home_when_its_holder_leaves() -> None:
    host = make_host({"control": {"mode": "baton"}})
    granted = send(host, make_state("a", "b", "c"), {"kind": "control", "op": "grant", "target": "b"}, view="a")
    asked = send(host, granted.state, {"kind": "control", "op": "request"}, "c", view="a").state
    left = cowork.evaluate_leave(asked, sender="b", now=9)
    assert cowork.holder_of(left.state, "a") == {"holder": "a", "requests": ["c"]}
    assert left.events[1:] == [
        {"type": "ControlChanged", "session": "s", "ref": "b", "at": 9, "view": "a", "holder": "a", "op": "leave"}
    ]


# -- rates -----------------------------------------------------------------


def test_leaving_and_joining_again_does_not_reset_the_rate() -> None:
    host, state = make_host({"rate": {"appPerMinute": 1}}), make_state()
    state = send(host, state, APP, "b", now=0).state
    state = cowork.evaluate_leave(state, sender="b", now=1).state
    state = cowork.evaluate_join(host, state, sender="b", now=2).state
    assert send(host, state, APP, "b", now=3).decision["reason"] == "cowork.denied.rate"


def test_the_rate_times_of_people_long_gone_are_dropped() -> None:
    host, state = make_host(), make_state()
    state = send(host, state, APP, "b", now=0).state
    state = cowork.evaluate_leave(state, sender="b", now=1).state
    assert "b" in send(host, state, SCROLL, now=59_999).state["rate"]
    assert "b" not in send(host, state, SCROLL, now=60_000).state["rate"]


# -- purity ----------------------------------------------------------------


def test_a_state_survives_json_and_every_operation_leaves_its_input_alone() -> None:
    host = make_host({"control": {"mode": "baton"}})
    state = make_state("a", "b", "c")
    before = copy.deepcopy(state)
    results = [
        send(host, state, {"kind": "visit", "url": "/x"}),
        send(host, state, {"kind": "control", "op": "grant", "target": "b"}, view="a"),
        cowork.evaluate_join(host, state, sender="d", attributes={"team": 7}, now=1),
        cowork.evaluate_leave(state, sender="b", now=1),
        cowork.evaluate_follow(host, state, sender="a", target="b"),
        cowork.evaluate_consent(host, state, sender="a", now=1),
        cowork.evaluate_end(host, state, sender="a", now=1),
    ]
    assert state == before
    for result in results:
        assert result.allowed
        assert json.loads(json.dumps(result.state)) == result.state
