"""The intent middleware: one contract, `(ctx, intent, next) -> decision`, and the
ten shipped defaults in their pinned order. A default is removed by leaving its name
out of the stack; your own go anywhere in it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeAlias, TypedDict

from .reasons import Reasons, allow, refuse
from .types import Config, Decision, Envelope, Event, Intent, RateTimes, SessionState, ViewControl
from .wire import (
    any_glob,
    canonical_route,
    handle_of,
    has_dot_segment,
    is_number,
    is_same_origin_path,
    is_view_kind,
    json_bytes,
    route_of,
)

DEFAULT_MIDDLEWARE = (
    "membership",
    "authorize",
    "payloadSize",
    "sameOrigin",
    "masking",
    "limits",
    "revision",
    "control",
    "rateLimit",
    "audit",
)

Next: TypeAlias = Callable[[], Decision]
Middleware: TypeAlias = Callable[["PipelineContext", Intent, Next], Decision]


@dataclass(frozen=True)
class EngineHost:
    """What the engine asks the host. `None` means unbound, and an unbound contract
    denies: nothing in here is allowed by default.
    """

    identity: bool
    #: From `resolve_config`.
    config: Config | None
    #: `(ref)`. Only exactly `True` admits.
    members: Callable[[str], object] | None
    #: `(ref, ability, intent or None)`. Only `True` or `{"allow": True}` allows.
    authorize: Callable[[str, str, Intent | None], object] | None
    #: `(name, ctx, intent)`. `None` means nobody defined it, which fails closed.
    predicate: Callable[[str, PipelineContext, Intent], bool | None] | None = None
    #: Default names and your own functions; `None` is the default stack.
    middleware: Sequence[str | Middleware] | None = None


@dataclass(frozen=True)
class PipelineContext:
    """What every middleware sees. Read it; changing it changes nothing that is kept."""

    session: SessionState
    #: The sender, as `identify` named it. Never taken from the request.
    sender: str
    acting_for: str | None
    envelope: Envelope
    #: The target view, named by its owner's ref, when the intent has one.
    view: str | None
    config: Config
    now: int
    host: EngineHost
    #: Kept only if the whole stack allows.
    events: list[Event] = field(default_factory=list)
    #: `intent_sizes` of what is relayed, when it was measured before the session was locked.
    sizes: tuple[int, int] | None = None


class RankedSummary(TypedDict):
    ranks: dict[str, int | float]
    scope: str
    idleMs: int


def same_identity(joined: str | None, presented: str | None) -> bool:
    """A ref is the person and `actingFor` the account they act in. The same ref with
    a different `actingFor` (none is a value of its own) is someone else, not a
    second tab.
    """
    return joined == presented


def holder_of(state: SessionState, view: str) -> ViewControl:
    """Who holds a view's baton: its owner, until something says otherwise."""
    return state["control"].get(view, {"holder": view, "requests": []})


def rank_of(config: Config, ref: str) -> int | float:
    """A ref's rank under ranked control. Anything that is not a finite number is 0."""
    control = config["control"]
    if control["mode"] != "ranked":
        return 0
    rank = control.get("rank")
    value = rank(ref) if callable(rank) else rank.get(ref) if rank is not None else None
    if not is_number(value):
        return 0
    return int(value) if isinstance(value, float) and value.is_integer() else value


def ranked_summary(state: SessionState, config: Config) -> RankedSummary | None:
    """Ranked control as the server publishes it on the re-sync: every participant's
    rank, the scope and the idle window. `None` in any other mode.
    """
    control = config["control"]
    if control["mode"] != "ranked":
        return None
    return {
        "ranks": {ref: rank_of(config, ref) for ref in state["participants"]},
        "scope": control.get("scope", "view"),
        "idleMs": int(control.get("idleMs", 3000)),
    }


def ask_authorize(host: EngineHost, ref: str, ability: str, intent: Intent | None = None) -> Decision:
    assert host.authorize is not None
    return read_answer(host.authorize(ref, ability, intent))


def read_answer(answer: object) -> Decision:
    """Only `True` or `{"allow": True}` allows. A truthy 1 or "yes" refuses."""
    if answer is True:
        return allow()
    reason = Reasons.AUTHORIZE
    if isinstance(answer, Mapping):
        if answer.get("allow") is True:
            return allow()
        given = answer.get("reason")
        if isinstance(given, str) and given:
            reason = given
    return refuse(reason, 403)


# -- the defaults ----------------------------------------------------------


def _membership(ctx: PipelineContext, intent: Intent, next_: Next) -> Decision:
    members = ctx.host.members
    if members is None:
        return refuse(Reasons.UNCONFIGURED_MEMBERS, 403)
    refs = [ctx.sender]
    if ctx.view is not None:
        refs.append(ctx.view)
    refs.extend(ctx.envelope.get("to", ()))
    if intent["kind"] == "control" and "target" in intent:
        refs.append(intent["target"])
    participants = ctx.session["participants"]
    for ref in dict.fromkeys(refs):
        if ref not in participants or members(ref) is not True:
            return refuse(Reasons.MEMBERSHIP, 403)
    if not same_identity(participants[ctx.sender].get("actingFor"), ctx.acting_for):
        return refuse(Reasons.REF_IN_USE, 409)
    return next_()


def _authorize(ctx: PipelineContext, intent: Intent, next_: Next) -> Decision:
    if ctx.host.authorize is None:
        return refuse(Reasons.UNCONFIGURED_AUTHORIZE, 403)
    abilities = [f"intent:{intent['kind']}"]
    if ctx.view is not None:
        abilities.append(f"view:{ctx.view}")
        if ctx.view != ctx.sender:
            abilities.append("drive")
    for ability in abilities:
        decision = ask_authorize(ctx.host, ctx.sender, ability, intent)
        if decision["allow"] is not True:
            return decision
    return next_()


def intent_sizes(intent: Intent) -> tuple[int, int]:
    """Bytes of an `app` payload, and of everything else: the whole intent is relayed, so
    what sits beside the payload counts too.
    """
    if intent["kind"] != "app":
        return 0, json_bytes(intent)
    return json_bytes(intent["payload"]), json_bytes({k: v for k, v in intent.items() if k != "payload"})


def _payload_size(ctx: PipelineContext, intent: Intent, next_: Next) -> Decision:
    size = ctx.config["size"]
    payload, rest = ctx.sizes or intent_sizes(intent)
    return refuse(Reasons.SIZE, 413) if payload > size["appBytes"] or rest > size["intentBytes"] else next_()


def _same_origin(ctx: PipelineContext, intent: Intent, next_: Next) -> Decision:
    if intent["kind"] == "visit" and not is_same_origin_path(intent["url"]):
        return refuse(Reasons.ORIGIN, 422)
    return next_()


def _masking(ctx: PipelineContext, intent: Intent, next_: Next) -> Decision:
    limits = ctx.config["limits"]
    kind = intent["kind"]
    if kind == "field" and any_glob(limits["mask"], intent["handle"]):
        return refuse(Reasons.MASKED, 403)
    if kind in ("field", "click", "submit") and any_glob(limits["viewOnly"], intent["handle"]):
        return refuse(Reasons.VIEW_ONLY, 403)
    return next_()


def _rule_route(ctx: PipelineContext, intent: Intent) -> str:
    """The route a rule reads: where a visit goes, where a cursor is, else where the view
    (or, without one, the sender) is.
    """
    if intent["kind"] == "visit":
        return route_of(intent["url"])
    if intent["kind"] == "cursor":
        return route_of(intent["route"])
    owner = ctx.session["participants"].get(ctx.view or ctx.sender)
    return owner["route"] if owner is not None else ""


def _rule_matches(rule: Mapping[str, Any], ctx: PipelineContext, intent: Intent, is_deny: bool) -> bool | None:
    """One limits rule against one intent. `None` means it does not apply: it names
    handles and the intent has none. An undefined predicate fails closed, so it
    matches a deny rule and misses an allow rule.
    """
    handle = handle_of(intent)
    if "handles" in rule and handle is None:
        return None
    if "kinds" in rule and intent["kind"] not in rule["kinds"]:
        return False
    if "handles" in rule and handle is not None and not any_glob(rule["handles"], handle):
        return False
    if "routes" in rule:
        route = _rule_route(ctx, intent)
        # Nobody can say which page a path with `..` means: it matches a deny rule and
        # misses an allow rule.
        if has_dot_segment(route):
            if not is_deny:
                return False
        elif not any_glob([canonical_route(glob, rule=True) for glob in rule["routes"]], canonical_route(route)):
            return False
    if "when" in rule:
        predicate = ctx.host.predicate
        answer = predicate(rule["when"], ctx, intent) if predicate is not None else None
        if answer is None:
            return is_deny
        if answer is not True:
            return False
    return True


def _limits(ctx: PipelineContext, intent: Intent, next_: Next) -> Decision:
    kind, limits = intent["kind"], ctx.config["limits"]

    def covering(rules: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        """A rule covers the kinds that act on a view. `app`, `cursor`, `activity` and
        `control` are covered only by a rule that names them.
        """
        return [rule for rule in rules if is_view_kind(kind) or kind in rule.get("kinds", ())]

    if any(_rule_matches(rule, ctx, intent, True) is True for rule in covering(limits["deny"])):
        return refuse(Reasons.LIMIT, 403)
    applicable = False
    for rule in covering(limits["allow"]):
        matched = _rule_matches(rule, ctx, intent, False)
        if matched is True:
            return next_()
        applicable = applicable or matched is not None
    return refuse(Reasons.LIMIT, 403) if applicable else next_()


def _revision(ctx: PipelineContext, intent: Intent, next_: Next) -> Decision:
    if is_view_kind(intent["kind"]):
        owner = ctx.session["participants"].get(ctx.view or "")
        if owner is not None and ctx.envelope["revision"] < owner["revision"]:
            return refuse(Reasons.STALE, 409)
    return next_()


def _control(ctx: PipelineContext, intent: Intent, next_: Next) -> Decision:
    control = ctx.config["control"]
    mode = control["mode"]
    sender, view = ctx.sender, ctx.view
    if intent["kind"] == "control":
        if mode != "baton":
            return refuse(Reasons.CONTROL_MODE, 409)
        assert view is not None
        op = intent["op"]
        if op in ("grant", "release") and sender != holder_of(ctx.session, view)["holder"]:
            return refuse(Reasons.CONTROL, 409)
        if op == "revoke" and sender != view:
            return refuse(Reasons.CONTROL, 409)
        return next_()
    if not is_view_kind(intent["kind"]):
        return next_()
    assert view is not None
    if mode == "baton" and holder_of(ctx.session, view)["holder"] != sender:
        return refuse(Reasons.CONTROL, 409)
    if mode == "ranked":
        idle_ms = int(control.get("idleMs", 3000))
        mine = rank_of(ctx.config, sender)
        last = ctx.session["last"]
        # Scope "session": a higher rank's intent on ANY view counts. Else this view only.
        views = list(last.values()) if control.get("scope") == "session" else [last.get(view, {})]
        blocked = [
            at + idle_ms
            for times in views
            for ref, at in times.items()
            if ref != sender and ctx.now - at < idle_ms and rank_of(ctx.config, ref) > mine
        ]
        if blocked:
            return refuse(Reasons.CONTROL, 409, max(blocked))
    return next_()


def _within(times: Sequence[int], now: int, window: int) -> int:
    return sum(1 for at in times if at > now - window)


def no_times() -> RateTimes:
    return {"all": [], "visit": [], "app": [], "cursor": []}


def _rate_limit(ctx: PipelineContext, intent: Intent, next_: Next) -> Decision:
    rate = ctx.config["rate"]
    mine = ctx.session["rate"].get(ctx.sender) or no_times()
    kind = intent["kind"]
    # A cursor spends only its own bucket, so cursors never starve the intents.
    if kind == "cursor":
        spent = _within(mine["cursor"], ctx.now, 1000) >= rate["cursorsPerSecond"]
    else:
        spent = (
            _within(mine["all"], ctx.now, 1000) >= rate["intentsPerSecond"]
            or (kind == "visit" and _within(mine["visit"], ctx.now, 1000) >= rate["visitsPerSecond"])
            or (kind == "app" and _within(mine["app"], ctx.now, 60_000) >= rate["appPerMinute"])
        )
    return refuse(Reasons.RATE, 429) if spent else next_()


def _audit(ctx: PipelineContext, intent: Intent, next_: Next) -> Decision:
    """Never refuses. Records the kind and the target, never a value or a payload."""
    decision = next_()
    if decision["allow"] is True:
        event: Event = {"type": "IntentRelayed", "session": ctx.session["id"], "ref": ctx.sender}
        if ctx.acting_for is not None:
            event["actingFor"] = ctx.acting_for
        if ctx.envelope.get("id") is not None:
            event["id"] = ctx.envelope["id"]
        event["kind"] = intent["kind"]
        if ctx.view is not None:
            event["view"] = ctx.view
        if "to" in ctx.envelope:
            event["to"] = list(ctx.envelope["to"])
        event["at"] = ctx.now
        ctx.events.append(event)
    return decision


_DEFAULTS: dict[str, Middleware] = {
    "membership": _membership,
    "authorize": _authorize,
    "payloadSize": _payload_size,
    "sameOrigin": _same_origin,
    "masking": _masking,
    "limits": _limits,
    "revision": _revision,
    "control": _control,
    "rateLimit": _rate_limit,
    "audit": _audit,
}


def resolve_stack(entries: Sequence[str | Middleware] | None = None) -> list[Middleware]:
    """Turn default names into their middleware. An unknown name raises, so a typo
    cannot silently remove a check.
    """
    stack: list[Middleware] = []
    for entry in DEFAULT_MIDDLEWARE if entries is None else entries:
        if isinstance(entry, str):
            if entry not in _DEFAULTS:
                raise ValueError(f"Unknown cowork middleware {entry!r}; the defaults are {list(DEFAULT_MIDDLEWARE)}.")
            stack.append(_DEFAULTS[entry])
        elif callable(entry):
            stack.append(entry)
        else:
            raise TypeError(f"A cowork middleware is a default's name or a function, not {type(entry).__name__}.")
    return stack


def _read_decision(decision: object) -> Decision:
    """A middleware that returns anything but a well-formed decision refuses."""
    if isinstance(decision, Mapping):
        if decision.get("allow") is True:
            return allow()
        reason, status = decision.get("reason"), decision.get("status")
        if decision.get("allow") is False and isinstance(reason, str) and type(status) is int:
            until = decision.get("blockedUntil")
            return refuse(reason, status, until if type(until) is int else None)
    return refuse(Reasons.MIDDLEWARE, 403)


def run_stack(stack: Sequence[Middleware], ctx: PipelineContext, intent: Intent) -> Decision:
    def dispatch(index: int) -> Decision:
        if index >= len(stack):
            return allow()
        return _read_decision(stack[index](ctx, intent, lambda: dispatch(index + 1)))

    return dispatch(0)
