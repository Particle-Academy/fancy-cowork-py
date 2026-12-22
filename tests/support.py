"""Builds an engine host and a session from the shared table's vocabulary, and runs
its steps. The PHP reference scenarios speak the same vocabulary.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fancy_cowork import (
    EngineHost,
    Result,
    SessionState,
    create_session_state,
    evaluate_activate,
    evaluate_consent,
    evaluate_end,
    evaluate_follow,
    evaluate_intent,
    evaluate_join,
    evaluate_leave,
    glob_match,
    new_participant,
    resolve_config,
)

Json = dict[str, Any]


def expand(value: Any) -> Any:
    """`{"$repeat": s, "count": n}` anywhere in a value is s repeated n times."""
    if isinstance(value, list):
        return [expand(item) for item in value]
    if isinstance(value, dict):
        if isinstance(value.get("$repeat"), str):
            return value["$repeat"] * value["count"]
        return {key: expand(item) for key, item in value.items()}
    return value


def steps_of(case: Json) -> list[Json]:
    """Steps with `repeat` become that many steps, `every` ms apart."""
    return [
        {**step, "at": step.get("at", 0) + i * step.get("every", 0)}
        for step in case["steps"]
        for i in range(step.get("repeat", 1))
    ]


def _middleware(entry: str | Json) -> str | Callable[..., Json]:
    if isinstance(entry, str):
        return entry
    refusal = {"allow": False, "reason": entry["reason"], "status": entry["status"]}
    if entry["host"] == "refuse":
        return lambda ctx, intent, next_: refusal
    assert entry["host"] == "refuseKind"
    return lambda ctx, intent, next_: refusal if intent["kind"] == entry["kind"] else next_()


def host_for(case: Json) -> EngineHost:
    spec = case["host"]
    members, abilities = spec["members"], spec["authorize"]
    stack = case.get("middleware")
    return EngineHost(
        identity=spec["identify"],
        config=resolve_config(case.get("config")) if spec["config"] else None,
        members=None if members is None else lambda ref: ref in members,
        authorize=None
        if abilities is None
        else lambda ref, ability, intent: any(glob_match(glob, ability) for glob in abilities.get(ref, [])),
        predicate=lambda name, ctx, intent: spec.get("predicates", {}).get(name),
        middleware=None if stack is None else [_middleware(entry) for entry in stack],
    )


def state_for(case: Json) -> SessionState:
    session = case["session"]
    joined = [
        new_participant(p["ref"], now=0, route=p["route"], acting_for=p.get("actingFor"))
        for p in session["participants"]
    ]
    return create_session_state("s1", session["state"], session["starter"], joined)


def run_step(host: EngineHost, state: SessionState, step: Json) -> Result:
    who: Json = {"sender": step.get("from", ""), "acting_for": step.get("actingFor")}
    now = step.get("at", 0)
    match step["op"]:
        case "intent":
            envelope = dict(step.get("envelope", {}))
            return evaluate_intent(host, state, **who, envelope=envelope, intent=expand(step["intent"]), now=now)
        case "join":
            return evaluate_join(host, state, **who, route=step.get("route"), now=now)
        case "activate":
            return evaluate_activate(host, state, **who, route=step.get("route"), now=now)
        case "consent":
            return evaluate_consent(host, state, **who, now=now)
        case "end":
            return evaluate_end(host, state, **who, now=now)
        case "leave":
            return evaluate_leave(state, **who, now=now)
        case "follow":
            return evaluate_follow(host, state, **who, target=step["target"])
        case op:
            raise AssertionError(f"The table has an operation this runner does not know: {op}")
