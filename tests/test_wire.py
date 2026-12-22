"""Untrusted input: its sizes, its shapes, and how long it may take to read."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

import fancy_cowork as cowork
from fancy_cowork import glob_match, is_same_origin_path, json_bytes, read_body, resolve_config, valid_intent


def nested(levels: int) -> Any:
    value: Any = 1
    for _ in range(levels):
        value = [value]
    return value


def app(payload: Any) -> dict[str, Any]:
    return {"kind": "app", "topic": "note", "payload": payload}


def test_an_intent_nests_at_most_62_levels() -> None:
    # The intent is the first level.
    assert valid_intent(app(nested(61)), {})
    assert not valid_intent(app(nested(62)), {})
    assert not valid_intent(app(nested(50_000)), {})


@pytest.mark.parametrize(
    "value",
    [float("nan"), float("inf"), 10**400, "\ud800", {"\udfff": 1}, {1: 2}, (1, 2), b"x", {1, 2}],
    ids=repr,
)
def test_what_json_cannot_carry_is_refused(value: Any) -> None:
    assert not valid_intent(app(value), {})
    assert not valid_intent({"kind": "field", "handle": "h", "value": [value]}, {"view": "a", "revision": 0})


@pytest.mark.parametrize(
    ("value", "size"),
    [
        (1.0, 1),
        (-0.0, 1),
        (100.0, 3),
        (1e25, 5),
        (1e21, 5),
        (1e20, 21),
        (1e-7, 4),
        (1.5e-7, 6),
        (0.000001, 8),
        (-1.25, 5),
    ],
)
def test_a_number_is_measured_as_javascript_writes_it(value: float, size: int) -> None:
    assert json_bytes(value) == size


def test_measuring_stops_at_the_limit() -> None:
    assert json_bytes([["x" * 100]] * 150, 500) < 1000
    assert json_bytes({"a": [1, 2]}) == len('{"a":[1,2]}')
    with pytest.raises(TypeError):
        json_bytes(object())


def test_a_glob_takes_linear_time_and_never_gives_up() -> None:
    started = time.perf_counter()
    assert not glob_match("/" + "*a" * 40 + "*b", "/" + "a" * 2000)
    # A backtracking regular expression either hangs on these or gives up and says "no match".
    assert glob_match("/*/admin/*/users/*/edit*", "/t" + "/admin/x/users/7" * 120 + "/edit")
    assert time.perf_counter() - started < 1


def test_a_padded_url_does_not_slip_past_a_deny_rule() -> None:
    deny = {"deny": [{"routes": ["/*/admin/*/users/*/edit*"]}]}
    host = cowork.EngineHost(
        identity=True, config=resolve_config({"limits": deny}), members=lambda _: True, authorize=lambda *_: True
    )
    state = cowork.create_session_state("s", "live", "a", [cowork.new_participant("a", now=0)])
    for url in ("/t/admin/x/users/7/edit", "/t/admin/x/users/7/edit" + "/admin/users" * 168):
        assert len(url) <= 2048
        intent = {"kind": "visit", "url": url}
        envelope = {"view": "a", "revision": 0}
        result = cowork.evaluate_intent(host, state, sender="a", envelope=envelope, intent=intent, now=0)
        assert result.decision["reason"] == "cowork.denied.limit"


def test_a_lone_surrogate_is_not_a_path() -> None:
    assert not is_same_origin_path("/\ud800")


@pytest.mark.parametrize(
    "raw",
    [b"", b"[1]", b"5", b"{", b'{"a": NaN}', b'{"a": Infinity}', b"\xff\xfe", b"[" * 200_000, b'{"a":' * 20_000],
    ids=range(9),
)
def test_a_body_that_is_not_a_json_object_is_empty(raw: bytes) -> None:
    assert read_body(raw, max_bytes=10**6) == {}


def test_a_body_is_read_up_to_its_limit() -> None:
    raw = json.dumps({"a": "é"}).encode()
    assert read_body(raw) == {"a": "é"}
    assert read_body(raw, max_bytes=len(raw)) == {"a": "é"}
    assert read_body(raw, max_bytes=len(raw) - 1) == {}


# -- the config ------------------------------------------------------------


@pytest.mark.parametrize(
    "config",
    [
        {"control": {"mode": "Baton"}},
        {"control": {"mode": "ranked", "scope": "sesion"}},
        {"control": {"mode": "ranked", "ranks": {"a": 1}}},
        {"consent": "acept"},
        {"routing": "p2p"},
        {"limit": {"mask": ["x"]}},
        {"limits": {"masks": ["x"]}},
        {"limits": {"deny": [{"route": ["/admin"]}]}},
        {"rate": {"intentsPerMinute": 1}},
    ],
    ids=str,
)
def test_a_config_typo_raises_instead_of_weakening_a_rule(config: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="cowork config"):
        resolve_config(config)


@pytest.mark.parametrize(
    "config",
    [
        {"limits": {"mask": "card.*"}},
        {"limits": {"deny": {"kinds": ["visit"]}}},
        {"limits": {"deny": [{"kinds": "visit"}]}},
        {"limits": {"deny": [{"when": 5}]}},
        {"limits": []},
        {"rate": {"appPerMinute": "3"}},
        {"size": {"appBytes": True}},
        {"subject": 5},
        {"control": {"mode": "ranked", "rank": [1]}},
        {"control": {"mode": "ranked", "idleMs": "5"}},
    ],
    ids=str,
)
def test_a_config_value_of_the_wrong_type_raises(config: dict[str, Any]) -> None:
    with pytest.raises(TypeError, match="cowork config"):
        resolve_config(config)


def test_a_partial_config_takes_the_rest_from_the_defaults() -> None:
    resolved = resolve_config({"rate": {"appPerMinute": 1}, "control": {}})
    assert resolved["rate"] == {**cowork.DEFAULT_CONFIG["rate"], "appPerMinute": 1}
    assert resolved["control"] == {"mode": "baton"}
    resolved["limits"]["mask"].append("x")
    assert cowork.DEFAULT_CONFIG["limits"]["mask"] == []


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, "abc"])
def test_a_body_limit_that_is_no_number_raises(value: Any) -> None:
    with pytest.raises((TypeError, ValueError), match="`max_bytes` must be a number, 0 or more"):
        read_body(b"{}", value)
