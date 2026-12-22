"""What a valid intent looks like, how its size is measured, and what a same-origin
path is. Pure functions over untrusted input: every pattern here is linear, every
length is bounded, and nothing recurses past `MAX_DEPTH`.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any, TypeGuard

from .types import CONTROL_OPS, INTENT_KINDS, VIEW_KINDS, Intent

#: The PHP package reads a request body of up to 63 nested arrays and objects. The
#: body itself is one of them, so an intent may nest 62.
MAX_DEPTH = 62

#: A visit url, a cursor route and a participant's route.
MAX_ROUTE = 2048

#: How many refs an envelope's `to` may name.
MAX_RECIPIENTS = 64

#: Never a ref. Python dicts have no prototype, so nothing here could be polluted;
#: they are refused so that every package gives the same answer.
RESERVED_REFS = ("__proto__", "constructor", "prototype")

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

# What PHP's `\s` covers: JavaScript's `\s` plus U+0085 and U+180E. Python's own differs.
_UNSAFE_IN_PATH = re.compile(r"[\x00-\x20\x7f\x85\xa0\u1680\u180e\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]")

_TOPIC = re.compile(r"[a-z0-9][a-z0-9._:-]{0,63}")

_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

_SOCKET_ID = re.compile(r"[0-9]{1,32}\.[0-9]{1,32}")


def is_view_kind(kind: str) -> bool:
    return kind in VIEW_KINDS


def _encodable(value: str) -> bool:
    """False for a lone surrogate, which has no UTF-8 form."""
    if value.isascii():
        return True
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def is_handle(value: object) -> TypeGuard[str]:
    """1 to 256 characters, none of them a control character. Refs share the rule."""
    return (
        isinstance(value, str) and 1 <= len(value) <= 256 and _CONTROL_CHARS.search(value) is None and _encodable(value)
    )


def is_ref(value: object) -> TypeGuard[str]:
    """True when `value` may name a participant."""
    return is_handle(value) and value not in RESERVED_REFS


def is_session_id(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and _SESSION_ID.fullmatch(value) is not None


def is_socket_id(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and _SOCKET_ID.fullmatch(value) is not None


def is_number(value: object) -> TypeGuard[int | float]:
    """A finite number. True and False are not numbers, though Python says they are."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an integer no double can hold: infinity to the other packages
        return False


def number_setting(name: str, value: object) -> int | float:
    """One numeric setting, checked. A comparison with something that is not a number is
    false or raises, so a limit made of it would be off or an error nobody can place.
    """
    if not is_number(value) or value < 0:
        raise TypeError(f"cowork config: `{name}` must be a number, 0 or more.")
    return value


def is_revision(value: object) -> TypeGuard[int | float]:
    """A whole number, zero or more. JSON has one number type, so 2.0 counts."""
    return is_number(value) and value >= 0 and (isinstance(value, int) or value.is_integer())


def is_plain_json(value: object, depth: int = MAX_DEPTH) -> bool:
    """Whether `value` is JSON every receiver can read back, at most `depth` levels deep.

    Python's own reader lets NaN, Infinity and lone surrogates through; the
    receivers' readers do not.
    """
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, str):
        return _encodable(value)
    if isinstance(value, (int, float)):
        return is_number(value)
    if depth <= 0:
        return False
    if isinstance(value, list):
        return all(is_plain_json(item, depth - 1) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and _encodable(key) and is_plain_json(item, depth - 1) for key, item in value.items()
        )
    return False


def _number_length(value: float) -> int:
    """How many characters JavaScript writes for `value`: 1.0 is `1`, 1e25 is `1e+25`."""
    if value == 0:
        return 1
    sign, digits, exponent = Decimal(repr(value)).normalize().as_tuple()
    assert isinstance(exponent, int)
    count = len(digits)
    point = count + exponent
    if count <= point <= 21:
        length = point
    elif 0 < point <= 21:
        length = count + 1
    elif -6 < point <= 0:
        length = 2 - point + count
    else:
        length = count + (count > 1) + 2 + len(str(abs(point - 1)))
    return sign + length


def json_bytes(value: object, limit: int | None = None) -> int:
    """UTF-8 bytes of the JSON encoding: keys in the order received, no whitespace,
    nothing escaped that JSON does not require. With `limit`, counting stops once it
    is passed, so an oversized value costs no more than an allowed one.
    """
    total = 0
    stack: list[object] = [value]
    while stack:
        item = stack.pop()
        if item is None or item is True:
            total += 4
        elif item is False:
            total += 5
        elif isinstance(item, str):
            if limit is not None and len(item) > limit:
                return total + len(item)
            total += len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
        elif isinstance(item, int):
            total += len(str(item))
        elif isinstance(item, float):
            total += _number_length(item)
        elif isinstance(item, list):
            total += 2 + max(0, len(item) - 1)
            stack.extend(item)
        elif isinstance(item, dict):
            total += 2 + max(0, len(item) - 1) + len(item)
            stack.extend(item.keys())
            stack.extend(item.values())
        else:
            raise TypeError(f"{type(item).__name__} is not JSON.")
        if limit is not None and total > limit:
            return total
    return total


def glob_match(pattern: str, value: str) -> bool:
    """`*` is any run of characters; everything else is literal, and the whole value must match.

    Not a regular expression: a pattern with several stars would backtrack, and the
    value comes from a client.
    """
    first, *middle = pattern.split("*")
    if not middle:
        return pattern == value
    last = middle.pop()
    if len(first) + len(last) > len(value) or not value.startswith(first) or not value.endswith(last):
        return False
    position, end = len(first), len(value) - len(last)
    for part in middle:
        found = value.find(part, position, end)
        if found == -1:
            return False
        position = found + len(part)
    return True


def any_glob(patterns: Iterable[str], value: str) -> bool:
    return any(glob_match(pattern, value) for pattern in patterns)


def route_of(url: str) -> str:
    """The path of a relative url: everything before `?` or `#`."""
    return re.split(r"[?#]", url, maxsplit=1)[0]


def has_dot_segment(url: str) -> bool:
    """A path with a `.` or `..` part, plain or encoded. A browser resolves those before it
    opens the address, so the path a rule read would not be the page that opens. An encoded
    slash or backslash separates parts too: some servers decode one before they route.
    """
    path = re.sub("%2e", ".", route_of(url), flags=re.IGNORECASE)
    parts = re.split(r"[/\\]|%2f|%5c", path, flags=re.IGNORECASE)
    return any(part.split(";", 1)[0] in (".", "..") for part in parts)


_NOT_PLAIN = re.compile(rb"%([0-9A-Fa-f]{2})|[^A-Za-z0-9._~/-]")
_PLAIN = re.compile(rb"[A-Za-z0-9._~/-]")


def canonical_route(route: str, *, rule: bool = False) -> str:
    """One spelling per path, for comparing a route with a rule: a character and its escape
    are the same, `%2f` is `/`, `//` is `/`, and hex digits are upper case. The case of
    letters is kept, because paths are case-sensitive. In a rule, `*` stays the wildcard.
    """

    def spell(match: re.Match[bytes]) -> bytes:
        if match[1] is None:
            return b"*" if rule and match[0] == b"*" else b"%%%02X" % match[0][0]
        char = bytes([int(match[1], 16)])
        return char if _PLAIN.fullmatch(char) else match[0].upper()

    return re.sub(rb"/{2,}", b"/", _NOT_PLAIN.sub(spell, route.encode("utf-8", "replace"))).decode("ascii")


def is_same_origin_path(url: str) -> bool:
    """A relative path on this origin: starts with `/`, not `//`, and has no backslash,
    whitespace, control character or `.`/`..` part.
    """
    if not url.startswith("/") or url.startswith("//") or "\\" in url or has_dot_segment(url):
        return False
    return _UNSAFE_IN_PATH.search(url) is None and _encodable(url)


def handle_of(intent: Mapping[str, Any]) -> str | None:
    kind = intent["kind"]
    if kind in ("field", "focus", "click", "submit", "activity"):
        handle: str = intent["handle"]
        return handle
    return intent.get("anchor") if kind in ("scroll", "cursor") else None


def _is_route(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= MAX_ROUTE
        and value.startswith("/")
        and _CONTROL_CHARS.search(value) is None
    )


def _valid_cursor(intent: Mapping[str, Any]) -> bool:
    if not _is_route(intent.get("route")):
        return False
    if "anchor" in intent:
        fractions = (intent.get("fx"), intent.get("fy"))
        return is_handle(intent["anchor"]) and all(is_number(v) and 0 <= v <= 1 for v in fractions)
    return all(is_number(v) and v >= 0 for v in (intent.get("x"), intent.get("y")))


def _valid_envelope(kind: str, envelope: Mapping[str, Any]) -> bool:
    if "to" in envelope:
        to = envelope["to"]
        if not isinstance(to, list) or len(to) > MAX_RECIPIENTS or not all(is_ref(ref) for ref in to):
            return False
    if "view" in envelope and not is_ref(envelope["view"]):
        return False
    if (is_view_kind(kind) or kind == "control") and "view" not in envelope:
        return False
    revision = envelope.get("revision")
    if is_view_kind(kind):
        return is_revision(revision)
    # Not needed here, but it is relayed, so it may not carry anything else.
    return revision is None or is_revision(revision)


def valid_intent(intent: object, envelope: Mapping[str, Any]) -> TypeGuard[Intent]:
    """The structure of one intent and its envelope. Checked before anything else is asked."""
    if not isinstance(intent, dict):
        return False
    kind = intent.get("kind")
    if not isinstance(kind, str) or kind not in INTENT_KINDS or not _valid_envelope(kind, envelope):
        return False
    if not is_plain_json(intent):
        return False
    match kind:
        case "visit":
            url = intent.get("url")
            return isinstance(url, str) and 1 <= len(url) <= MAX_ROUTE
        case "scroll":
            y = intent.get("y")
            return is_number(y) and y >= 0 and ("anchor" not in intent or is_handle(intent["anchor"]))
        case "field":
            return is_handle(intent.get("handle")) and "value" in intent
        case "focus" | "click" | "submit":
            return is_handle(intent.get("handle"))
        case "control":
            op = intent.get("op")
            if not isinstance(op, str) or op not in CONTROL_OPS:
                return False
            if "target" in intent:
                return is_ref(intent["target"])
            return op != "grant"
        case "app":
            topic = intent.get("topic")
            return isinstance(topic, str) and _TOPIC.fullmatch(topic) is not None and "payload" in intent
        case "cursor":
            return _valid_cursor(intent)
        case _:
            return is_handle(intent.get("handle")) and isinstance(intent.get("active"), bool)


def _no_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON.")


def read_body(raw: bytes, max_bytes: int = 131_072) -> dict[str, Any]:
    """Read a request body safely. Anything that is not a JSON object of at most
    `max_bytes` is `{}`, which every handler refuses or treats as an empty request.
    """
    number_setting("max_bytes", max_bytes)
    if len(raw) > max_bytes:
        return {}
    try:
        body = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return {}
    return body if isinstance(body, dict) else {}
