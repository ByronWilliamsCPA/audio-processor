"""Both speech-to-text APIs on localhost, answering with recorded responses.

The application talks to it over real HTTP through ``deepgram_base_url`` and
``elevenlabs_base_url``, so no client code is replaced.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

FIXTURES = Path(__file__).parent / "fixtures" / "asr"
KEY = "fake-vendor-key-7c1e9a4b2d"  # pragma: allowlist secret

_PATHS = {"/v1/listen": "deepgram", "/v1/speech-to-text": "elevenlabs"}
_BODIES = {
    "deepgram": "deepgram_nova3.json",
    "elevenlabs": "elevenlabs_scribe_v3.json",
}


@dataclass(frozen=True)
class Received:
    """One request the vendor got."""

    vendor: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: bytes


class FakeVendor:
    """Answer transcription requests and remember them.

    Args:
        host: Address to listen on. Tests use loopback; the compose stacks
            reach it from other containers.
        port: Port, or 0 for any free one.

    Attributes:
        requests: Every request received, in order.
        statuses: Statuses to answer with first; then 200.
        error_headers: Extra headers of the answers that are not 200.
        body: Overrides the recorded response body.
        received: Set once a request has arrived.
        release: While cleared, requests are read but not answered.
        held: Vendors ``release`` holds back; empty means both.
        trickle_seconds: Spread each answer's body over this long, in pieces, so
            that no single read is slow but the whole answer is.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.requests: list[Received] = []
        self.statuses: list[int] = []
        self.error_headers: dict[str, str] = {}
        self.body: bytes | None = None
        self.received = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.held: set[str] = set()
        self.trickle_seconds = 0.0
        vendor = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                vendor.answer(self)

            def log_message(self, *args: object) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
                _ = args

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        """Origin to configure as a vendor's base URL."""
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def answer(self, handler: BaseHTTPRequestHandler) -> None:
        """Read one request and reply to it.

        Args:
            handler: The connection.
        """
        url = urlsplit(handler.path)
        name = _PATHS[url.path]
        length = int(handler.headers["Content-Length"])
        self.requests.append(
            Received(
                vendor=name,
                query=parse_qs(url.query),
                headers={key.lower(): value for key, value in handler.headers.items()},
                body=handler.rfile.read(length),
            )
        )
        self.received.set()
        if not self.held or name in self.held:
            _ = self.release.wait(timeout=60)
        status = self.statuses.pop(0) if self.statuses else 200
        headers: dict[str, str] = {}
        if status != 200:
            headers = self.error_headers
            body = json.dumps({"err_msg": "simulated failure"}).encode()
        elif self.body is not None:
            body = self.body
        else:
            body = (FIXTURES / _BODIES[name]).read_bytes()
            if name == "elevenlabs":
                recorded = FIXTURES / "elevenlabs_scribe_v3.headers.json"
                headers = json.loads(recorded.read_bytes())
        try:
            handler.send_response(status)
            for key, value in headers.items():
                if key.lower() not in {"content-length", "content-type"}:
                    handler.send_header(key, value)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            self._send(handler, body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # The caller gave up, as some tests intend.

    def _send(self, handler: BaseHTTPRequestHandler, body: bytes) -> None:
        """Write a response body, at once or in pieces.

        Args:
            handler: The connection.
            body: What to send.
        """
        if not self.trickle_seconds:
            _ = handler.wfile.write(body)
            return
        pieces = 16
        size = len(body) // pieces + 1
        for start in range(0, len(body), size):
            _ = handler.wfile.write(body[start : start + size])
            handler.wfile.flush()
            time.sleep(self.trickle_seconds / pieces)

    def close(self) -> None:
        """Answer anything held and stop listening."""
        self.release.set()
        self._server.shutdown()
        self._server.server_close()
