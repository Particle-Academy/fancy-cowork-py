"""Co-working sessions: people and agents share one live UI, decided on your server.

The Python twin of `particle-academy/fancy-cowork` (PHP) and
`@particle-academy/fancy-cowork` (Node).
"""

from __future__ import annotations

from .config import DEFAULT_CONFIG, resolve_config
from .engine import (
    create_session_state,
    evaluate_activate,
    evaluate_consent,
    evaluate_end,
    evaluate_follow,
    evaluate_intent,
    evaluate_join,
    evaluate_leave,
    new_participant,
)
from .pipeline import (
    DEFAULT_MIDDLEWARE,
    EngineHost,
    Middleware,
    PipelineContext,
    RankedSummary,
    holder_of,
    ranked_summary,
    resolve_stack,
)
from .presence import Presence, Swept, expire, last_seen, touch
from .publisher import PublishError, PusherPublisher
from .pusher import event_query, participant_channel, sign_channel
from .reasons import Reasons, allow, refuse
from .server import (
    BroadcastFailed,
    Cowork,
    CoworkResponse,
    DoctorReport,
    PruneReport,
    PusherApp,
    public_session,
)
from .store import CoworkStore, MemoryStore
from .types import Decision, Envelope, Event, Intent, Participant, Result, Session, SessionState
from .wire import glob_match, is_ref, is_same_origin_path, json_bytes, read_body, valid_intent

__version__ = "0.1.0"

__all__ = [
    "DEFAULT_CONFIG",
    "DEFAULT_MIDDLEWARE",
    "BroadcastFailed",
    "Cowork",
    "CoworkResponse",
    "CoworkStore",
    "Decision",
    "DoctorReport",
    "EngineHost",
    "Envelope",
    "Event",
    "Intent",
    "MemoryStore",
    "Middleware",
    "Participant",
    "PipelineContext",
    "Presence",
    "PruneReport",
    "PublishError",
    "PusherApp",
    "PusherPublisher",
    "RankedSummary",
    "Reasons",
    "Result",
    "Session",
    "SessionState",
    "Swept",
    "allow",
    "create_session_state",
    "evaluate_activate",
    "evaluate_consent",
    "evaluate_end",
    "evaluate_follow",
    "evaluate_intent",
    "evaluate_join",
    "evaluate_leave",
    "event_query",
    "expire",
    "glob_match",
    "holder_of",
    "is_ref",
    "is_same_origin_path",
    "json_bytes",
    "last_seen",
    "new_participant",
    "participant_channel",
    "public_session",
    "ranked_summary",
    "read_body",
    "refuse",
    "resolve_config",
    "resolve_stack",
    "sign_channel",
    "touch",
    "valid_intent",
]
