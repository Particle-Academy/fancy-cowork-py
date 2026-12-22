"""A session's configuration: consent, control, routing and limits.

The keys are the ones the PHP and Node packages read. Whatever you leave out takes
the default. A key or a value nobody knows raises, because the quiet reading of a
typo here is a weaker rule: `{"mode": "Baton"}` would be free control.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any

from .types import INTENT_KINDS, Config
from .wire import number_setting

DEFAULT_CONFIG: Config = {
    "consent": "notify",
    "control": {"mode": "baton"},
    "routing": "server",
    "limits": {"allow": [], "deny": [], "mask": [], "viewOnly": []},
    "rate": {
        "intentsPerSecond": 10,
        "visitsPerSecond": 1,
        "appPerMinute": 30,
        "startsPerMinute": 5,
        "cursorsPerSecond": 10,
    },
    "size": {"intentBytes": 8192, "appBytes": 16384},
    "maxParticipants": 16,
}

_CONTROL_KEYS = ("mode", "rank", "idleMs", "scope")
_RULE_KEYS = ("kinds", "handles", "routes", "when")


def _known(value: object, name: str, keys: Sequence[str]) -> dict[str, Any]:
    """The named settings in `value`. One nobody knows raises: it is a limit that would not apply."""
    if not isinstance(value, Mapping):
        raise TypeError(f"cowork config: `{name}` must hold named settings.")
    for key in value:
        if key not in keys:
            raise ValueError(f"cowork config: `{name}` has no setting `{key}`; it takes {', '.join(keys)}.")
    return dict(value)


def _given(value: object, name: str, keys: Sequence[str]) -> dict[str, Any]:
    """As `_known`, without what is `None`: that is the default, as in PHP and Node."""
    return {key: item for key, item in _known(value, name, keys).items() if item is not None}


def _one_of(value: object, name: str, choices: Sequence[str]) -> None:
    if value not in choices:
        raise ValueError(f"cowork config: `{name}` is {value!r}; it must be one of {list(choices)}.")


def _texts(value: object, name: str) -> list[str]:
    if not isinstance(value, (list, tuple)) or not all(isinstance(item, str) for item in value):
        raise TypeError(f"cowork config: `{name}` must be a list of text.")
    return list(value)


def _rule(value: object, name: str) -> dict[str, Any]:
    rule = _known(value, name, _RULE_KEYS)
    for key in ("kinds", "handles", "routes"):
        if key in rule:
            rule[key] = _texts(rule[key], f"{name}.{key}")
    for kind in rule.get("kinds", ()):
        if kind not in INTENT_KINDS:
            kinds = ", ".join(INTENT_KINDS)
            raise ValueError(f"cowork config: `{name}.kinds` has no kind `{kind}`; the kinds are {kinds}.")
    if "when" in rule and not isinstance(rule["when"], str):
        raise TypeError(f"cowork config: `{name}.when` must be the name of a predicate.")
    return rule


def _control(value: object) -> dict[str, Any]:
    control = {"mode": "baton", **_given(value, "control", _CONTROL_KEYS)}
    _one_of(control["mode"], "control.mode", ("free", "ranked", "baton"))
    _one_of(control.get("scope", "view"), "control.scope", ("view", "session"))
    if "idleMs" in control:
        number_setting("control.idleMs", control["idleMs"])
    rank = control.get("rank")
    if rank is not None and not callable(rank) and not isinstance(rank, Mapping):
        raise TypeError("cowork config: `control.rank` must be a mapping of ref to number, or a function of the ref.")
    return control


def resolve_config(given: Mapping[str, Any] | None = None) -> Config:
    """Fill a partial config from the defaults; `None` is the default too. Raises on a key or
    value nobody knows.
    """
    config = copy.deepcopy(DEFAULT_CONFIG)
    known = _given({} if given is None else given, "config", (*DEFAULT_CONFIG, "subject"))
    for group in ("rate", "size", "limits"):
        if group in known:
            config[group].update(_given(known.pop(group), group, tuple(DEFAULT_CONFIG[group])))
    if "control" in known:
        config["control"] = _control(known.pop("control"))
    config.update(known)

    _one_of(config["consent"], "consent", ("none", "notify", "accept"))
    _one_of(config["routing"], "routing", ("server", "direct"))
    subject = config.get("subject")
    if subject is not None and (not isinstance(subject, str) or not subject):
        raise TypeError("cowork config: `subject` must be a ref: text that is not empty.")
    for group in ("rate", "size"):
        for name, value in config[group].items():
            number_setting(f"{group}.{name}", value)
    number_setting("maxParticipants", config["maxParticipants"])
    limits = config["limits"]
    for name in ("mask", "viewOnly"):
        limits[name] = _texts(limits[name], f"limits.{name}")
    for name in ("allow", "deny"):
        if not isinstance(limits[name], (list, tuple)):
            raise TypeError(f"cowork config: `limits.{name}` must be a list of rules.")
        limits[name] = [_rule(rule, f"limits.{name}[{index}]") for index, rule in enumerate(limits[name])]
    return config
