"""The shared `cowork-v1` table: the same bytes the PHP and Node packages run."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import fancy_cowork as cowork
from support import Json, host_for, run_step, state_for, steps_of

TABLE = Path(__file__).resolve().parent.parent / "conformance" / "cowork-v1.json"

# Pinned in every package. A copy that drifts in one repository fails there.
SHA256 = "d036861f36042bf7ef1f0aeced6a137d753b1bf6982c70cca95e4c948adcda35"
CASES = 46

# Read at import, so a missing or unreadable table fails the run instead of skipping it.
RAW = TABLE.read_bytes()
FIXTURES: Json = json.loads(RAW)


def test_is_the_pinned_file_byte_for_byte() -> None:
    assert hashlib.sha256(RAW).hexdigest() == SHA256


def test_no_case_is_missing() -> None:
    assert len(FIXTURES["cases"]) == CASES
    assert all(case["steps"] for case in FIXTURES["cases"])


def test_names_the_contract_this_package_implements() -> None:
    assert FIXTURES["contract"] == "fancy-cowork/v1"


def test_ships_the_defaults_the_table_pins() -> None:
    assert FIXTURES["defaults"]["middleware"] == list(cowork.DEFAULT_MIDDLEWARE)
    assert FIXTURES["defaults"]["config"] == cowork.DEFAULT_CONFIG
    assert FIXTURES["defaults"]["config"] == cowork.resolve_config()


@pytest.mark.parametrize("case", FIXTURES["cases"], ids=lambda case: case["name"])
def test_case(case: Json) -> None:
    host = host_for(case)
    state = state_for(case)
    for index, step in enumerate(steps_of(case)):
        where = f"step {index}: {step}"
        match step["op"]:
            case "expectView":
                view = state["participants"][step["view"]]
                assert (view["route"], view["revision"]) == (step["route"], step["revision"]), where
            case "expectHolder":
                control = cowork.holder_of(state, step["view"])
                assert control["holder"] == step["holder"], where
                if "requests" in step:
                    assert control["requests"] == step["requests"], where
            case "expectRanked":
                assert host.config is not None
                expected = {key: step[key] for key in ("ranks", "scope", "idleMs")}
                assert cowork.ranked_summary(state, host.config) == expected, where
            case _:
                result = run_step(host, state, step)
                assert result.decision == step["expect"], where
                state = result.state
