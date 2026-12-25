"""Serve the fake vendor to a compose stack and log what it receives.

``compose.fake-vendor.yml`` runs this inside the application image with
``tests/`` mounted. It answers with the recorded vendor responses of
``tests/fake_vendor.py`` and writes one JSON line per request, which
``scripts/compose_e2e.py`` reads from the container log. The key is never
written, only whether the expected one arrived.
"""

from __future__ import annotations

import json
import signal
import sys
import threading
from typing import TYPE_CHECKING

from tests.fake_vendor import KEY, FakeVendor

if TYPE_CHECKING:
    from http.server import BaseHTTPRequestHandler

PORT = 9000
# Starts each request line, so the reader can tell it from anything else.
MARKER = "fake-vendor-request "

_AUTH = {
    "deepgram": ("authorization", f"Token {KEY}"),
    "elevenlabs": ("xi-api-key", KEY),
}


class LoggingVendor(FakeVendor):
    """A fake vendor that reports every request on standard output."""

    def __init__(self, host: str, port: int) -> None:
        self._one_at_a_time = threading.Lock()
        super().__init__(host, port)

    def answer(self, handler: BaseHTTPRequestHandler) -> None:
        """Answer one request, then report it.

        Args:
            handler: The connection.
        """
        with self._one_at_a_time:
            super().answer(handler)
            request = self.requests[-1]
        header, expected = _AUTH[request.vendor]
        line = json.dumps(
            {
                "vendor": request.vendor,
                "query": request.query,
                "key_ok": request.headers.get(header) == expected,
                # The prepared audio is FLAC, sent raw or as a multipart file.
                "flac": b"fLaC" in request.body,
                "bytes": len(request.body),
            }
        )
        _ = sys.stdout.write(f"{MARKER}{line}\n")
        _ = sys.stdout.flush()


def main() -> None:
    """Listen on every interface of the container until told to stop."""
    stop = threading.Event()
    _ = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    # #ASSUME: security: reachable only inside the test stack's own network;
    # compose.fake-vendor.yml publishes no port.
    # #VERIFY: that file has no "ports" entry for this service.
    vendor = LoggingVendor("0.0.0.0", PORT)  # noqa: S104
    _ = stop.wait()
    vendor.close()


if __name__ == "__main__":
    main()
