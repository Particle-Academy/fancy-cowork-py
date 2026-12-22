"""What the PHP engine answered, replayed. `scripts/generate_fixtures.php` wrote the
fixture; its header says what is left out and why.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from fancy_cowork import glob_match, is_same_origin_path, json_bytes, valid_intent
from support import Json, host_for, run_step, state_for

REFERENCE: Json = json.loads((Path(__file__).parent / "fixtures" / "php-reference.json").read_bytes())
SCENARIOS = REFERENCE["scenarios"]


def _comparable(state: Json) -> Json:
    """PHP writes an empty map as `[]`, does not track `emptySince`, and keeps the
    spent rate times of people who left; this port drops those once they are old.
    """
    maps = {name: {k: v or {} for k, v in (state[name] or {}).items()} for name in ("control", "last", "rate")}
    maps["rate"] = {ref: times for ref, times in maps["rate"].items() if ref in state["participants"]}
    rest = {k: v for k, v in state.items() if k != "emptySince"}
    return {**rest, **maps, "participants": state["participants"] or {}}


@pytest.mark.parametrize("case", SCENARIOS, ids=lambda case: case["name"])
def test_same_decisions_events_and_state_as_php(case: Json) -> None:
    host, state = host_for(case), state_for(case)
    for index, step in enumerate(case["steps"]):
        before = json.dumps(state)
        result = run_step(host, state, step)
        where = f"step {index}: {step}"
        assert result.decision == step["expect"], where
        assert result.events == step["events"], where
        assert json.dumps(state) == before, f"the state passed in was changed at {where}"
        if not result.allowed:
            assert result.state is state, where
        state = result.state
    assert _comparable(dict(state)) == _comparable(case["state"])
    # Dicts compare without order, and the order people joined in is published.
    assert list(state["participants"]) == list(case["state"]["participants"])


def test_the_scenarios_reach_every_operation_and_most_refusals() -> None:
    steps = [step for case in SCENARIOS for step in case["steps"]]
    assert len(steps) == 2400
    allowed = Counter(step["op"] for step in steps if step["expect"]["allow"])
    assert set(allowed) == {"intent", "join", "activate", "consent", "end", "leave", "follow"}
    reasons = {step["expect"].get("reason") for step in steps}
    assert len(reasons - {None}) >= 18
    assert any("blockedUntil" in step["expect"] for step in steps)


@pytest.mark.parametrize(("url", "expected"), REFERENCE["sameOrigin"])
def test_same_origin_path(url: str, expected: bool) -> None:
    assert is_same_origin_path(url) is expected


def test_globs() -> None:
    assert [[p, v, glob_match(p, v)] for p, v, _ in REFERENCE["globs"]] == REFERENCE["globs"]


@pytest.mark.parametrize(("value", "size"), REFERENCE["jsonBytes"])
def test_json_bytes(value: object, size: int) -> None:
    assert json_bytes(value) == size


@pytest.mark.parametrize(("intent", "envelope", "expected"), REFERENCE["valid"])
def test_valid_intent(intent: object, envelope: object, expected: bool) -> None:
    assert valid_intent(intent, envelope or {}) is expected
