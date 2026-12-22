"""The Pusher protocol's signatures: channel subscriptions and HTTP API requests.
Pusher, Reverb, Sockudo and Laravel Echo all use them.
"""

from __future__ import annotations

import hashlib
import hmac
import re

from .wire import is_ref, is_socket_id

_PARTICIPANT_PREFIX = "private-cowork.participant."
# A participant's own channel holds a whole ref, so it may be longer than hosted Pusher takes.
_CHANNEL = re.compile(r"private-cowork\.participant\.[A-Za-z0-9_=@,.;-]+|[A-Za-z0-9_=@,.;-]{1,164}")
_ESCAPED = re.compile(rb"[^A-Za-z0-9_@,.;-]")


def participant_channel(ref: str) -> str:
    """The private channel of one participant, where the server says a requested session
    went live. Letters, digits and `_@,.;-` stand as they are; every other character of
    the ref is `=` and two hex digits per UTF-8 byte, so `user:1` is `user=3A1`. Two refs
    never share a name, and a name never holds a colon.
    """
    if not is_ref(ref):
        raise ValueError("Invalid ref.")
    name = _ESCAPED.sub(lambda byte: b"=%02X" % byte[0][0], ref.encode("utf-8"))
    return _PARTICIPANT_PREFIX + name.decode("ascii")


def _hmac(secret: str, subject: str) -> str:
    return hmac.new(secret.encode("utf-8"), subject.encode("utf-8"), hashlib.sha256).hexdigest()


def sign_channel(
    key: str, secret: str, socket_id: str, channel: str, channel_data: str | None = None
) -> dict[str, str]:
    """Sign one private or presence channel subscription: HMAC-SHA256 of
    `socket_id:channel[:channel_data]`, prefixed with the key.

    A malformed socket id or channel raises instead of being signed. A colon separates
    the signed parts, and a client may send `channel_data` for a private channel too, so
    a name with a colon would let it choose what the signature covers.
    """
    if not key or not secret:
        raise ValueError("A key and a secret are required.")
    if not is_socket_id(socket_id):
        raise ValueError("Invalid socket id.")
    if _CHANNEL.fullmatch(channel) is None:
        raise ValueError("Invalid channel name.")
    if channel_data is None:
        return {"auth": f"{key}:{_hmac(secret, f'{socket_id}:{channel}')}"}
    signature = _hmac(secret, f"{socket_id}:{channel}:{channel_data}")
    return {"auth": f"{key}:{signature}", "channel_data": channel_data}


def event_query(key: str, secret: str, path: str, body: bytes, timestamp: int) -> dict[str, str]:
    """The query for `POST {path}` carrying `body`, signature included."""
    params = {
        "auth_key": key,
        "auth_timestamp": str(timestamp),
        "auth_version": "1.0",
        "body_md5": hashlib.md5(body, usedforsecurity=False).hexdigest(),
    }
    query = "&".join(f"{name}={params[name]}" for name in sorted(params))
    return {**params, "auth_signature": _hmac(secret, f"POST\n{path}\n{query}")}
