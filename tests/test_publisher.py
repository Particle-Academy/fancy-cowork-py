"""The Pusher protocol: signatures against ones OpenSSL made, and publishing."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import socket
import ssl
import threading
from collections.abc import Iterator
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

from fancy_cowork import PublishError, PusherPublisher, event_query, sign_channel

KEY, SECRET = "example-key", "example-secret"


def test_signs_a_private_channel_as_openssl_does() -> None:
    assert sign_channel(KEY, SECRET, "1234.1234", "private-foobar") == {
        "auth": f"{KEY}:8289d991bd112a02c41e2b9ac7efa04db74ee0a2071432fa0d9bdcb659555050"
    }


def test_signs_the_exact_channel_data_it_returns() -> None:
    data = '{"user_id":"é"}'
    expected = hmac.new(b"s", f"1.2:presence-x:{data}".encode(), hashlib.sha256).hexdigest()
    assert sign_channel("k", "s", "1.2", "presence-x", data) == {"auth": f"k:{expected}", "channel_data": data}


@pytest.mark.parametrize(
    "arguments",
    [
        ("k", "s", "1.2:evil", "private-x"),
        ("k", "s", "1.2\n", "private-x"),
        ("k", "s", "١.٢", "private-x"),
        ("k", "s", "1.2", "private-x:y"),
        ("k", "s", "1.2", "private-x\n"),
        ("k", "s", "1.2", ""),
        ("k", "s", "1.2", "presence-cowork.session.x:y", "{}"),
        ("k", "s", "1.2", "private-cowork.participant.x:y", "{}"),
        ("k", "s", "1.2", "private-cowork.participant.x:y"),
        ("k", "s", "1.2", "private-" + "x" * 200),
        ("", "s", "1.2", "private-x"),
        ("k", "", "1.2", "private-x"),
    ],
)
def test_refuses_to_sign_what_a_caller_could_bend(arguments: tuple[str, ...]) -> None:
    with pytest.raises(ValueError):
        sign_channel(*arguments)


def test_signs_an_event_as_openssl_does() -> None:
    body = b'{"name":"foo","channels":["project-3"],"data":"{\\"some\\":\\"data\\"}"}'
    assert event_query(KEY, SECRET, "/apps/3/events", body, 1353088179) == {
        "auth_key": KEY,
        "auth_timestamp": "1353088179",
        "auth_version": "1.0",
        "body_md5": "ec365a775a4cd0599faeb73354201b6f",
        "auth_signature": "2c5a79ba332d7c2ab74edf2e201420eaa392cc66ca24251700182007651b9cf8",
    }


class Service:
    """A Pusher-protocol server that answers from a script and keeps what it was sent."""

    def __init__(self) -> None:
        self.script: list[Any] = []
        self.received: list[tuple[str, bytes]] = []
        self.waits: list[float] = []
        self.clock = 1_000_000.0
        service = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                service.received.append((self.path, body))
                answer = service.script.pop(0) if service.script else 200
                if answer == "hang up":
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                status, headers = answer if isinstance(answer, tuple) else (answer, {})
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.http = HTTPServer(("127.0.0.1", 0), Handler)

    def publisher(self, **overrides: Any) -> PusherPublisher:
        def sleep(seconds: float) -> None:
            self.waits.append(seconds)
            self.clock += seconds

        settings = {"app_id": "app 1", "key": "k", "secret": "s3cret", "host": "127.0.0.1", "scheme": "http"}
        settings |= {"port": self.http.server_port, "clock": lambda: self.clock, "sleep": sleep}
        return PusherPublisher(**{**settings, **overrides})


@pytest.fixture
def service() -> Iterator[Service]:
    service = Service()
    thread = threading.Thread(target=service.http.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    yield service
    service.http.shutdown()
    thread.join()
    service.http.server_close()


def test_publishes_one_signed_ascii_post(service: Service) -> None:
    service.publisher().broadcast("presence-x", "cowork.intent", {"v": "é"}, "1.2")
    [(target, body)] = service.received
    path, query = urlsplit(target).path, dict(parse_qsl(urlsplit(target).query))
    assert path == "/apps/app%201/events"
    assert query == event_query("k", "s3cret", path, body, 1_000_000)
    assert body.isascii()
    assert json.loads(body) == {
        "name": "cowork.intent",
        "channels": ["presence-x"],
        "data": '{"v":"é"}',
        "socket_id": "1.2",
    }


def test_drops_a_malformed_socket_id(service: Service) -> None:
    service.publisher().broadcast("x", "e", {}, "1.2:evil")
    assert "socket_id" not in json.loads(service.received[0][1])


def test_an_event_over_10_kb_is_refused_without_a_request(service: Service) -> None:
    fits = {"v": "é" * ((10_240 - len('{"v":""}')) // 2)}
    service.publisher().broadcast("x", "e", fits)
    with pytest.raises(PublishError, match="10242 bytes"):
        service.publisher().broadcast("x", "e", {"v": fits["v"] + "é"})
    with pytest.raises(PublishError, match="JSON"):
        service.publisher().broadcast("x", "e", {"v": float("nan")})
    assert len(service.received) == 1


def test_sends_at_most_100_channels_at_once(service: Service) -> None:
    service.publisher().trigger([f"c{i}" for i in range(250)], "e", {})
    assert [len(json.loads(body)["channels"]) for _, body in service.received] == [100, 100, 50]


def test_retries_a_busy_service_with_a_fresh_signature(service: Service) -> None:
    service.script = [429, 503]
    service.publisher().broadcast("x", "e", {})
    assert service.waits == [0.25, 0.5]
    timestamps = [dict(parse_qsl(urlsplit(target).query))["auth_timestamp"] for target, _ in service.received]
    assert timestamps == ["1000000", "1000000", "1000000"]
    service.waits.clear()
    service.script = [(429, {"Retry-After": "2"})]
    service.publisher().broadcast("x", "e", {})
    assert service.waits == [2.0]
    assert "auth_timestamp=1000002" in service.received[-1][0]


def test_reads_retry_after_as_a_date(service: Service) -> None:
    service.script = [(503, {"Retry-After": formatdate(1_000_002, usegmt=True)})]
    service.publisher().broadcast("x", "e", {})
    assert service.waits == [2.0]


def test_gives_up_after_its_retries_and_its_budget(service: Service) -> None:
    service.script = [500] * 9
    with pytest.raises(PublishError, match="HTTP 500"):
        service.publisher().broadcast("x", "e", {})
    assert len(service.received) == 3
    service.waits.clear()
    service.script = [(429, {"Retry-After": "2"})] * 2
    with pytest.raises(PublishError, match="HTTP 429"):
        service.publisher().broadcast("x", "e", {})
    assert service.waits == [2.0]


def test_any_other_refusal_is_final_and_holds_no_secret(service: Service) -> None:
    service.script = [401]
    with pytest.raises(PublishError, match="HTTP 401") as caught:
        service.publisher().broadcast("x", "e", {"v": "payload"})
    assert len(service.received) == 1
    assert "s3cret" not in str(caught.value)
    assert "payload" not in str(caught.value)


def test_what_may_have_arrived_is_never_sent_again(service: Service) -> None:
    service.script = ["hang up"]
    with pytest.raises(PublishError, match="may have been delivered"):
        service.publisher().broadcast("x", "e", {})
    assert len(service.received) == 1


def test_a_connection_that_never_opened_is_tried_again(service: Service) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed = probe.getsockname()[1]
    with pytest.raises(PublishError, match="could not connect"):
        service.publisher(port=closed, timeout=1).broadcast("x", "e", {})
    assert service.waits == [0.25, 0.5]


def test_a_certificate_that_fails_is_named_and_not_tried_again(service: Service) -> None:
    class Untrusted(http.client.HTTPConnection):
        def connect(self) -> None:
            raise ssl.SSLCertVerificationError(1, "certificate verify failed")

    with pytest.raises(PublishError, match="certificate could not be verified"):
        service.publisher(connect=lambda: Untrusted("127.0.0.1")).broadcast("x", "e", {})
    assert service.waits == []


@pytest.mark.parametrize("missing", ["app_id", "key", "secret", "host"])
def test_a_missing_setting_is_named_without_any_value(missing: str) -> None:
    settings = {"app_id": "app", "key": "k", "secret": "s3cret", "host": "h", missing: ""}
    with pytest.raises(ValueError, match=f"`{missing}` is missing") as caught:
        PusherPublisher(**settings)
    assert "s3cret" not in str(caught.value)
    with pytest.raises(ValueError, match="scheme"):
        PusherPublisher(app_id="1", key="k", secret="s", host="h", scheme="ftp")


@pytest.mark.parametrize("name", ["timeout", "retries", "retry_budget_ms", "backoff_ms"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, "abc"])
def test_takes_only_numbers_for_its_limits(name: str, value: Any) -> None:
    settings: Any = {"app_id": "1", "key": "k", "secret": "s", "host": "localhost", name: value}
    with pytest.raises((TypeError, ValueError), match=f"`{name}` must be a number, 0 or more"):
        PusherPublisher(**settings)
