"""Every named refusal, letter for letter as in the PHP and Node packages."""

from __future__ import annotations

from .types import Decision


class Reasons:
    UNCONFIGURED_IDENTITY = "cowork.unconfigured.identity"
    UNCONFIGURED_CONFIG = "cowork.unconfigured.config"
    UNCONFIGURED_MEMBERS = "cowork.unconfigured.members"
    UNCONFIGURED_AUTHORIZE = "cowork.unconfigured.authorize"
    UNCONFIGURED_BROADCASTING = "cowork.unconfigured.broadcasting"
    INVALID = "cowork.invalid.intent"
    INVALID_REQUEST = "cowork.invalid.request"
    UNIDENTIFIED = "cowork.unidentified"
    UNKNOWN_SESSION = "cowork.session.unknown"
    ENDED = "cowork.session.ended"
    NOT_LIVE = "cowork.session.not-live"
    NOT_REQUESTED = "cowork.session.not-requested"
    MEMBERSHIP = "cowork.denied.membership"
    REF_IN_USE = "cowork.denied.ref-in-use"
    AUTHORIZE = "cowork.denied.authorize"
    SIZE = "cowork.denied.size"
    ORIGIN = "cowork.denied.origin"
    MASKED = "cowork.denied.masked"
    VIEW_ONLY = "cowork.denied.view-only"
    LIMIT = "cowork.denied.limit"
    STALE = "cowork.denied.stale"
    CONTROL = "cowork.denied.control"
    CONTROL_MODE = "cowork.denied.control-mode"
    RATE = "cowork.denied.rate"
    FULL = "cowork.denied.full"
    MIDDLEWARE = "cowork.denied.middleware"
    CHANNEL = "cowork.denied.channel"
    CONSENT_PENDING = "cowork.consent.pending"
    NOT_SUBJECT = "cowork.consent.not-subject"
    HOST_ERROR = "cowork.host.error"


def allow() -> Decision:
    return {"allow": True}


def refuse(reason: str, status: int, blocked_until: int | None = None) -> Decision:
    decision: Decision = {"allow": False, "reason": reason, "status": status}
    if blocked_until is not None:
        decision["blockedUntil"] = blocked_until
    return decision
