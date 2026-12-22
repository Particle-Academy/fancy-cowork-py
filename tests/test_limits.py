"""What a visit may carry, how route rules read a route, and which intents a rule covers:
one list of cases in the PHP, Node, browser and Python engines, pinned in each.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from fancy_cowork import EngineHost, create_session_state, evaluate_intent, participant_channel, resolve_config
from fancy_cowork.engine import new_participant
from fancy_cowork.wire import is_same_origin_path

RAW = (Path(__file__).parent.parent / "conformance" / "cowork-limits-v1.json").read_bytes()
CASES: dict[str, list[dict[str, Any]]] = json.loads(RAW)
VISITS = [(case["url"], case["accepted"]) for case in CASES["urls"]]
RULES = [(case["glob"], case["route"], case["matches"]) for case in CASES["rules"]]


def decide(route: str, limits: dict[str, Any], intent: dict[str, Any]) -> dict[str, Any]:
    mode = "baton" if intent["kind"] == "control" else "free"
    host = EngineHost(
        identity=True,
        config=resolve_config({"limits": limits, "control": {"mode": mode}}),
        members=lambda ref: True,
        authorize=lambda ref, ability, intent: True,
    )
    state = create_session_state("s", "live", "a", now=0)
    state["participants"] = {ref: new_participant(ref, now=0, route=route) for ref in ("a", "b")}
    viewless = intent["kind"] in ("app", "cursor", "activity")
    envelope: Any = {} if viewless else {"view": "b", "revision": 0}
    return dict(evaluate_intent(host, state, sender="b", envelope=envelope, intent=intent, now=1).decision)


def test_the_cases_are_the_pinned_file_byte_for_byte() -> None:
    assert hashlib.sha256(RAW).hexdigest() == "81ee61fc2e838de314628113e5d169795b7e932e4984a5c7d117fc8c50675328"


@pytest.mark.parametrize(("url", "accepted"), VISITS)
def test_a_url(url: str, accepted: bool) -> None:
    refused = {"allow": False, "reason": "cowork.denied.origin", "status": 422}
    assert is_same_origin_path(url) is accepted
    assert decide("/", {}, {"kind": "visit", "url": url}) == ({"allow": True} if accepted else refused)


@pytest.mark.parametrize(("glob", "route", "matches"), RULES)
def test_a_route_rule(glob: str, route: str, matches: bool) -> None:
    rule, visit = [{"routes": [glob]}], {"kind": "visit", "url": route}
    assert decide("/", {"deny": rule}, visit)["allow"] is not matches
    assert decide("/", {"allow": rule}, visit)["allow"] is matches
    assert decide(route, {"deny": rule}, {"kind": "scroll", "y": 1})["allow"] is not matches


@pytest.mark.parametrize("case", CASES["limits"], ids=lambda case: case["name"])
def test_which_intents_a_rule_covers(case: dict[str, Any]) -> None:
    refused = {"allow": False, "reason": "cowork.denied.limit", "status": 403}
    assert decide(case["route"], case["limits"], case["intent"]) == ({"allow": True} if case["allowed"] else refused)


def test_every_ref_has_a_channel_name_of_its_own() -> None:
    names = [participant_channel(case["ref"]) for case in CASES["channels"]]
    assert names == [case["channel"] for case in CASES["channels"]]
    assert len(set(names)) == len(names)
    for ref in ("", "a\nb", "__proto__", "\ud800"):
        with pytest.raises(ValueError):
            participant_channel(ref)


def _within(expected: Any, actual: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and _within(v, actual[k]) for k, v in expected.items())
    return bool(expected == actual)


@pytest.mark.parametrize("case", CASES["config"], ids=lambda case: json.dumps(case["config"]))
def test_a_config(case: dict[str, Any]) -> None:
    if "error" in case:
        with pytest.raises((TypeError, ValueError)) as raised:
            resolve_config(case["config"])
        assert str(raised.value) == case["error"]
    else:
        assert _within(case["resolved"], resolve_config(case["config"]))


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "10", 10**400])
def test_a_number_json_cannot_hold_is_no_limit_either(value: object) -> None:
    for config in ({"maxParticipants": value}, {"rate": {"intentsPerSecond": value}}, {"size": {"intentBytes": value}}):
        with pytest.raises(TypeError, match="must be a number, 0 or more"):
            resolve_config(config)
