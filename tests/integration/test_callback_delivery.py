"""Callbacks sent over real HTTP to receivers that behave well and badly."""

from __future__ import annotations

import asyncio
import logging
import shutil
import ssl
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest
import structlog.testing
from pydantic import SecretStr

from audio_processor.core.config import settings
from audio_processor.core.models import JobStatus
from audio_processor.services.callbacks import CallbackSender
from tests.callback_receiver import SECRET, CallbackReceiver
from tests.integration.loop_guard import event_loop_stays_free  # noqa: F401

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_TOKEN = "path-token-7f3a"


@pytest.fixture
def receiver() -> Iterator[CallbackReceiver]:
    """Run a receiver on localhost."""
    server = CallbackReceiver()
    yield server
    server.close()


@pytest.fixture
def allow(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Configure callbacks to the given receivers over http."""

    def configure(*receivers: CallbackReceiver, **changes: object) -> None:
        values = {
            "callback_allowed_hosts": ",".join(r.host for r in receivers),
            "callback_secret": SecretStr(SECRET),
            "callback_allow_http": True,
            "callback_timeout_seconds": 5.0,
            "callback_max_attempts": 3,
            **changes,
        }
        for name, value in values.items():
            monkeypatch.setattr(settings, name, value)

    return configure


def _input(receiver: CallbackReceiver) -> dict[str, object]:
    return {
        "callback_url": f"{receiver.url}/jobs/{_TOKEN}?sig={_TOKEN}",
        "provider": "deepgram",
    }


def _assert_private(events: list[dict[str, object]], caplog_text: str) -> None:
    """Nothing logged holds the secret or the URL beyond its host."""
    text = f"{events} {caplog_text}"
    assert SECRET not in text
    assert _TOKEN not in text


async def _send(
    receiver: CallbackReceiver, *states: JobStatus, sender: CallbackSender | None = None
) -> None:
    sender = sender or CallbackSender(backoff_seconds=0.01)
    for state in states:
        sender.notify("job-1", _input(receiver), state, percent=10)
    await sender.drain(30)


async def test_a_callback_arrives_with_the_secret_and_the_body(
    receiver: CallbackReceiver, allow: Callable[..., None]
) -> None:
    allow(receiver)

    with structlog.testing.capture_logs() as events:
        await _send(receiver, JobStatus.TRANSCRIBING)

    (call,) = receiver.calls
    assert call.headers["x-callback-secret"] == SECRET
    assert call.headers["content-type"] == "application/json"
    assert call.path == f"/jobs/{_TOKEN}?sig={_TOKEN}"
    assert call.body["state"] == "transcribing"
    assert call.body["trace_id"] == "job-1"
    assert [event["event"] for event in events] == ["callback_sent"]
    _assert_private(events, "")


async def test_a_job_callbacks_arrive_in_order_after_a_failed_attempt(
    receiver: CallbackReceiver, allow: Callable[..., None]
) -> None:
    allow(receiver)
    receiver.statuses = [503, 429]

    await _send(receiver, JobStatus.QUEUED, JobStatus.TRANSCRIBING)

    assert receiver.states() == ["queued", "queued", "queued", "transcribing"]


@pytest.mark.parametrize(("status", "attempts"), [(404, 1), (500, 3)])
async def test_only_failures_that_may_pass_are_sent_again(
    receiver: CallbackReceiver,
    allow: Callable[..., None],
    status: int,
    attempts: int,
) -> None:
    allow(receiver)
    receiver.statuses = [status] * 5

    with structlog.testing.capture_logs() as events:
        await _send(receiver, JobStatus.COMPLETED)

    assert len(receiver.calls) == attempts
    (failed,) = events
    assert failed["event"] == "callback_failed"
    assert failed["outcome"] == f"status {status}"
    assert failed["attempts"] == attempts
    _assert_private(events, "")


@pytest.mark.security
async def test_a_redirect_is_not_followed(
    receiver: CallbackReceiver, allow: Callable[..., None]
) -> None:
    elsewhere = CallbackReceiver()
    try:
        allow(receiver, elsewhere)
        receiver.statuses = [302]
        receiver.location = f"{elsewhere.url}/stolen"

        await _send(receiver, JobStatus.COMPLETED)

        assert len(receiver.calls) == 1
        assert elsewhere.calls == []
    finally:
        elsewhere.close()


async def test_a_silent_receiver_delays_nobody_but_itself(
    receiver: CallbackReceiver,
    allow: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    allow(receiver, callback_timeout_seconds=0.2, callback_max_attempts=2)
    receiver.release.clear()
    caplog.set_level(logging.WARNING)
    sender = CallbackSender(backoff_seconds=0.01)
    loop = asyncio.get_running_loop()

    with structlog.testing.capture_logs() as events:
        began = loop.time()
        sender.notify("job-1", _input(receiver), JobStatus.QUEUED, percent=0)
        queued_in = loop.time() - began
        await sender.drain(30)

    assert queued_in < 0.1
    assert loop.time() - began < 5
    assert len(receiver.calls) == 2
    (failed,) = events
    assert failed["outcome"] in {"ReadTimeout", "TimeoutError"}
    _assert_private(events, caplog.text)


async def test_a_receiver_that_trickles_its_answer_is_cut_off(
    receiver: CallbackReceiver, allow: Callable[..., None]
) -> None:
    allow(receiver, callback_timeout_seconds=0.3, callback_max_attempts=1)
    receiver.trickle = True
    loop = asyncio.get_running_loop()
    began = loop.time()

    with structlog.testing.capture_logs() as events:
        await _send(receiver, JobStatus.QUEUED)

    assert loop.time() - began < 5
    assert [e["outcome"] for e in events] == ["TimeoutError"]


async def test_the_host_is_checked_again_when_sending(
    receiver: CallbackReceiver, allow: Callable[..., None]
) -> None:
    allow(receiver, callback_allowed_hosts="ingest.example")

    with structlog.testing.capture_logs() as events:
        await _send(receiver, JobStatus.QUEUED)

    assert receiver.calls == []
    (dropped,) = events
    assert dropped["event"] == "callback_dropped"
    assert dropped["reason"] == "CALLBACK_URL_NOT_ALLOWED"
    _assert_private(events, "")


async def test_a_job_without_a_callback_url_sends_nothing(
    receiver: CallbackReceiver, allow: Callable[..., None]
) -> None:
    allow(receiver)
    sender = CallbackSender()

    with structlog.testing.capture_logs() as events:
        sender.notify("job-1", {}, JobStatus.QUEUED, percent=0)
        sender.notify("job-1", {"callback_url": None}, JobStatus.QUEUED, percent=0)
        await sender.drain()

    assert receiver.calls == []
    assert events == []


async def test_a_record_that_cannot_be_described_never_raises(
    receiver: CallbackReceiver, allow: Callable[..., None]
) -> None:
    allow(receiver)
    sender = CallbackSender()
    broken = {**_input(receiver), "document_id": object()}

    with structlog.testing.capture_logs() as events:
        sender.notify("job-1", broken, JobStatus.QUEUED, percent=0)
        await sender.drain()

    assert receiver.calls == []
    (event,) = events
    assert event["event"] == "callback_not_queued"
    _assert_private(events, "")


async def test_shutting_down_gives_up_on_a_receiver_that_never_answers(
    receiver: CallbackReceiver, allow: Callable[..., None]
) -> None:
    allow(receiver, callback_timeout_seconds=60.0)
    receiver.release.clear()
    sender = CallbackSender()
    loop = asyncio.get_running_loop()
    sender.notify("job-1", _input(receiver), JobStatus.QUEUED, percent=0)
    sender.notify("job-1", _input(receiver), JobStatus.COMPLETED, percent=100)
    began = loop.time()

    with structlog.testing.capture_logs() as events:
        await sender.drain(0.2)

    assert loop.time() - began < 5
    assert [(e["event"], e["count"]) for e in events] == [("callbacks_abandoned", 2)]


async def test_a_receiver_is_given_the_whole_configured_time(
    receiver: CallbackReceiver, allow: Callable[..., None]
) -> None:
    # httpx alone would give up after its default of five seconds.
    allow(receiver, callback_timeout_seconds=8.0, callback_max_attempts=1)
    receiver.release.clear()
    sender = CallbackSender()
    loop = asyncio.get_running_loop()
    sender.notify("job-1", _input(receiver), JobStatus.QUEUED, percent=0)

    with structlog.testing.capture_logs() as events:
        _ = loop.call_later(5.5, receiver.release.set)
        await sender.drain(30)

    assert [e["event"] for e in events] == ["callback_sent"]


# Set up logging as a service process does, at its most talkative, and send one
# callback. A new interpreter, because logging set-up is process wide.
_SEND_WITH_SERVICE_LOGGING = """
import asyncio, sys
from audio_processor.core.config import settings
from audio_processor.core.models import JobStatus
from audio_processor.services.callbacks import CallbackSender
from audio_processor.utils.logging import setup_logging
from pydantic import SecretStr

setup_logging(level="DEBUG", json_logs=True)
settings.callback_allowed_hosts = sys.argv[1]
settings.callback_secret = SecretStr(sys.argv[2])
settings.callback_allow_http = True

async def main() -> None:
    sender = CallbackSender()
    job = {"callback_url": sys.argv[3], "provider": "deepgram"}
    sender.notify("job-1", job, JobStatus.QUEUED, percent=0)
    await sender.drain(30)

asyncio.run(main())
"""


async def test_a_service_at_debug_level_logs_neither_the_url_nor_the_secret(
    receiver: CallbackReceiver,
) -> None:
    url = str(_input(receiver)["callback_url"])

    # In a thread, so that this loop is not held while the process runs.
    ran = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", _SEND_WITH_SERVICE_LOGGING, receiver.host, SECRET, url],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )

    logged = ran.stdout + ran.stderr
    assert ran.returncode == 0, logged
    assert len(receiver.calls) == 1
    assert "callback_sent" in logged
    assert SECRET not in logged
    assert _TOKEN not in logged


async def test_a_proxy_named_in_the_environment_is_not_used(
    receiver: CallbackReceiver,
    allow: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Over http a proxy would be handed the secret and the URL, and its answer
    # would be logged as the receiver's.
    proxy = CallbackReceiver()
    for name in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.setenv(name, proxy.url)
    allow(receiver)
    try:
        await _send(receiver, JobStatus.COMPLETED)
    finally:
        proxy.close()

    assert proxy.calls == []
    assert receiver.states() == ["completed"]


@pytest.fixture
def tls(tmp_path: Path) -> tuple[Path, ssl.SSLContext]:
    """Make a certificate of our own for 127.0.0.1, as a private network would."""
    certificate, key = tmp_path / "receiver.crt", tmp_path / "receiver.key"
    subprocess.run(  # noqa: S603 - arguments are written here
        [
            shutil.which("openssl") or "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=receiver",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(certificate),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)
    return certificate, context


@pytest.mark.parametrize("trusted", [True, False])
async def test_https_callbacks_need_a_certificate_that_is_trusted(
    tls: tuple[Path, ssl.SSLContext],
    allow: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    trusted: bool,
) -> None:
    certificate, context = tls
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    if trusted:
        monkeypatch.setenv("SSL_CERT_FILE", str(certificate))
    receiver = CallbackReceiver(tls=context)
    allow(receiver, callback_allow_http=False, callback_max_attempts=1)
    try:
        with structlog.testing.capture_logs() as events:
            await _send(receiver, JobStatus.COMPLETED)
    finally:
        receiver.close()

    assert receiver.url.startswith("https://")
    assert receiver.states() == (["completed"] if trusted else [])
    assert [event["event"] for event in events] == [
        "callback_sent" if trusted else "callback_failed"
    ]
    _assert_private(events, "")
