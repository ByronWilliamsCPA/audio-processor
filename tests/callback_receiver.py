"""A callback receiver on localhost, as Ingest would be.

The service talks to it over real HTTP, so no client code is replaced.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import ssl

SECRET = "callback-secret-5d0f8a3c1b9e"  # pragma: allowlist secret


@dataclass(frozen=True)
class Call:
    """One request the receiver got."""

    path: str
    headers: dict[str, str]
    body: dict[str, Any]


class CallbackReceiver:
    """Record callbacks and answer them as a test says.

    Args:
        tls: Server context, to be reached over https instead of http.

    Attributes:
        calls: Every request received, in order.
        statuses: Statuses to answer with first; then 200.
        location: ``Location`` header sent with every answer, for redirects.
        release: While cleared, requests are read but not answered.
        trickle: Answer headers one slow line at a time.
    """

    def __init__(self, tls: ssl.SSLContext | None = None) -> None:
        self._scheme = "http" if tls is None else "https"
        self.calls: list[Call] = []
        self.statuses: list[int] = []
        self.location: str | None = None
        self.release = threading.Event()
        self.release.set()
        self.trickle = False
        self._closing = threading.Event()
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                receiver.answer(self)

            def do_GET(self) -> None:
                receiver.answer(self)

            def log_message(self, *args: object) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
                _ = args

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        if tls is not None:
            # The handshake is left to the handler's thread.
            self._server.socket = tls.wrap_socket(
                self._server.socket, server_side=True, do_handshake_on_connect=False
            )
            # A client that rejects the certificate is what a test wants.
            self._server.handle_error = lambda request, client_address: None
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def host(self) -> str:
        """Entry for ``CALLBACK_ALLOWED_HOSTS``."""
        return f"127.0.0.1:{self._server.server_address[1]}"

    @property
    def url(self) -> str:
        """Origin of the receiver."""
        return f"{self._scheme}://{self.host}"

    def states(self) -> list[str]:
        """The ``state`` of each callback, in the order received."""
        return [call.body["state"] for call in self.calls]

    def from_the_worker(self) -> list[Call]:
        """The worker's callbacks, checking the API's ``queued`` one apart.

        The two processes send on their own, so ``queued`` may arrive after
        the worker's first callbacks (ADR-012).
        """
        queued = [call for call in self.calls if call.body["state"] == "queued"]
        assert [call.body["progress_pct"] for call in queued] == [0]
        return [call for call in self.calls if call.body["state"] != "queued"]

    def answer(self, handler: BaseHTTPRequestHandler) -> None:
        """Read one request and reply to it.

        Args:
            handler: The connection.
        """
        length = int(handler.headers.get("Content-Length") or 0)
        content = handler.rfile.read(length)
        self.calls.append(
            Call(
                path=handler.path,
                headers={key.lower(): value for key, value in handler.headers.items()},
                body=json.loads(content) if content else {},
            )
        )
        _ = self.release.wait(timeout=60)
        status = self.statuses.pop(0) if self.statuses else 200
        try:
            if self.trickle:
                handler.wfile.write(b"HTTP/1.1 200 OK\r\n")
                for number in range(600):
                    if self._closing.wait(0.05):
                        return
                    handler.wfile.write(f"X-Slow-{number}: 1\r\n".encode())
                    handler.wfile.flush()
                return
            handler.send_response(status)
            if self.location is not None:
                handler.send_header("Location", self.location)
            handler.send_header("Content-Length", "0")
            handler.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass  # The sender gave up, as some tests intend.

    def close(self) -> None:
        """Answer anything held and stop listening."""
        self._closing.set()
        self.release.set()
        self._server.shutdown()
        self._server.server_close()
