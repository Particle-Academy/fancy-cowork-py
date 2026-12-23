"""An optional `broadcast` for `Cowork`: publishes to any Pusher-protocol server's HTTP
API (`POST /apps/{app_id}/events`) with nothing but the standard library.
"""

from __future__ import annotations

import http.client
import json
import re
import ssl
import time
from collections.abc import Callable, Mapping, Sequence
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, urlencode

from .pusher import event_query
from .wire import is_socket_id, number_setting

#: The protocol's limits: bytes of data in one event, and channels in one request.
MAX_DATA_BYTES = 10_240
MAX_CHANNELS = 100

#: Answers worth another attempt: rate-limited, or the service briefly unwell.
_RETRYABLE = (429, 500, 502, 503, 504)


class PublishError(RuntimeError):
    """A publish that was not delivered, or may not have been. The message never holds
    the secret or the payload.
    """


class PusherPublisher:
    """`Cowork(broadcast=PusherPublisher(...).broadcast)`.

    A 429, a 5xx or a connection that could not be opened is retried after the
    service's `Retry-After`, or after `backoff_ms` doubled each time: at most
    `retries` times, and never waiting more than `retry_budget_ms` in all. A request
    that may already have arrived is never sent again, because the protocol has no way
    to tell a repeat from a second event.

    Blocking: a request can take `timeout` seconds per attempt plus the budget.
    """

    def __init__(
        self,
        *,
        app_id: str,
        key: str,
        secret: str,
        host: str,
        port: int | None = None,
        scheme: str = "https",
        timeout: float = 5.0,
        retries: int = 2,
        retry_budget_ms: int = 3000,
        backoff_ms: int = 250,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        connect: Callable[[], http.client.HTTPConnection] | None = None,
    ) -> None:
        for name, value in {"app_id": app_id, "key": key, "secret": secret, "host": host}.items():
            if not isinstance(value, str) or not value:
                # Name the setting, never its value: this ends up in logs.
                raise ValueError(f"PusherPublisher: `{name}` is missing.")
        if scheme not in ("http", "https"):
            raise ValueError("PusherPublisher: `scheme` must be http or https.")
        numbers = {"timeout": timeout, "retries": retries, "retry_budget_ms": retry_budget_ms, "backoff_ms": backoff_ms}
        for name, number in numbers.items():
            number_setting(name, number)
        self._key = key
        self._secret = secret
        self._path = f"/apps/{quote(app_id, safe='')}/events"
        self._retries = int(retries)
        self._budget_ms = retry_budget_ms
        self._backoff_ms = backoff_ms
        self._clock = clock
        self._sleep = sleep
        connection = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        self._connect = connect or (lambda: connection(host, port, timeout=timeout))

    def broadcast(
        self, channel: str, event: str, payload: Mapping[str, Any], except_socket_id: str | None = None
    ) -> None:
        self.trigger([channel], event, payload, except_socket_id)

    def trigger(
        self, channels: Sequence[str], event: str, payload: Mapping[str, Any], except_socket_id: str | None = None
    ) -> None:
        """Publish one event to several channels, 100 per request. Raises `PublishError`."""
        try:
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            size = len(data.encode("utf-8"))
        except (TypeError, ValueError) as error:
            raise PublishError(f"The payload for `{event}` cannot be written as JSON.") from error
        if size > MAX_DATA_BYTES:
            raise PublishError(f"The payload for `{event}` is {size} bytes; the protocol's limit is {MAX_DATA_BYTES}.")
        for start in range(0, len(channels), MAX_CHANNELS):
            message = {"name": event, "channels": list(channels[start : start + MAX_CHANNELS]), "data": data}
            if is_socket_id(except_socket_id):
                message["socket_id"] = except_socket_id
            # ASCII only: some servers read the body as Latin-1.
            self._post(event, json.dumps(message, separators=(",", ":")).encode("ascii"))

    def _post(self, event: str, body: bytes) -> None:
        waited = 0
        for attempt in range(self._retries + 1):
            now = self._clock()
            status, retry_after = self._send(event, body, int(now))
            if status is not None and 200 <= status < 300:
                return
            failure = "could not connect" if status is None else f"was refused with HTTP {status}"
            wait = _retry_after_ms(retry_after, now)
            if wait is None:
                wait = self._backoff_ms * 2**attempt
            retryable = status is None or status in _RETRYABLE
            if not retryable or attempt == self._retries or waited + wait > self._budget_ms:
                raise PublishError(
                    f"Publishing `{event}` {failure} (after {attempt + 1} attempt(s), {waited} ms waiting)."
                )
            self._sleep(wait / 1000)
            waited += wait

    def _send(self, event: str, body: bytes, timestamp: int) -> tuple[int | None, str | None]:
        """One signed attempt: the status and Retry-After, or `(None, None)` when no
        connection was made. Each attempt is signed afresh, so its time is current.
        """
        query = urlencode(event_query(self._key, self._secret, self._path, body, timestamp))
        connection = self._connect()
        try:
            try:
                connection.connect()
            except ssl.SSLCertVerificationError as error:
                raise PublishError(
                    f"Publishing `{event}` failed: the server's certificate could not be verified "
                    f"({getattr(error, 'verify_message', '') or error.strerror}); nothing was sent."
                ) from None
            except OSError:
                return None, None
            headers = {"Content-Type": "application/json", "Accept": "application/json"}
            try:
                connection.request("POST", f"{self._path}?{query}", body, headers)
                response = connection.getresponse()
            except (OSError, http.client.HTTPException) as error:
                raise PublishError(
                    f"Publishing `{event}` may have been delivered: {type(error).__name__} "
                    "after the request was sent; not sent again."
                ) from None
            return response.status, response.getheader("Retry-After")
        finally:
            connection.close()


def _retry_after_ms(header: str | None, now: float) -> int | None:
    """Retry-After, as seconds or an HTTP date; `None` when absent or unreadable."""
    value = (header or "").strip()
    if re.fullmatch(r"[0-9]{1,9}", value):
        return int(value) * 1000
    try:
        return max(0, int((parsedate_to_datetime(value).timestamp() - now) * 1000))
    except (ValueError, OverflowError):
        return None
