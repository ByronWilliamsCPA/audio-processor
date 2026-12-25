"""A bad key or an excess size is answered before the body has been sent.

A real uvicorn server, spoken to over a socket so that the test decides how
much of the body ever leaves the client.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest
from pydantic import SecretStr

from audio_processor.api.upload_guard import MULTIPART_OVERHEAD_BYTES
from audio_processor.core.config import settings
from tests.integration.job_env import serve_api

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_LIMIT = 1024 * 1024  # audio_max_file_size_mb = 1
_API_KEY = "upload-guard-test-key"  # pragma: allowlist secret
_BOUNDARY = "boundary7f3a"
_PART_HEAD = (
    f"--{_BOUNDARY}\r\n"
    'Content-Disposition: form-data; name="file"; filename="big.wav"\r\n'
    "Content-Type: audio/wav\r\n\r\n"
).encode()


@pytest.fixture(autouse=True)
def limits(work_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A small size limit and a key; ``work_dir`` receives any upload."""
    _ = work_dir
    for name, value in {
        "audio_max_file_size_mb": 1,
        "job_store_backend": "memory",
        "enqueue_enabled": False,
        "auth_required": True,
        "api_keys": SecretStr(_API_KEY),
    }.items():
        monkeypatch.setattr(settings, name, value)


async def _answer_to(url: str, headers: list[str], chunks: list[bytes]) -> str:
    """Send a request whose body never ends and return the server's answer."""
    address = urlsplit(url)
    reader, writer = await asyncio.open_connection(address.hostname, address.port)
    head = [
        "POST /api/v1/process HTTP/1.1",
        f"Host: {address.netloc}",
        f"Content-Type: multipart/form-data; boundary={_BOUNDARY}",
        *headers,
        "",
        "",
    ]
    try:
        writer.write("\r\n".join(head).encode())
        for chunk in chunks:
            writer.write(chunk)
        await writer.drain()
        async with asyncio.timeout(10):
            status = await reader.readuntil(b"\r\n")
            headers_in = await reader.readuntil(b"\r\n\r\n")
            length = next(
                int(line.split(b":")[1])
                for line in headers_in.lower().split(b"\r\n")
                if line.startswith(b"content-length:")
            )
            body = await reader.readexactly(length)
    finally:
        writer.close()
    return f"{status.decode().split()[1]} {body.decode()}"


def _parse(answer: str) -> tuple[int, str]:
    status, body = answer.split(" ", 1)
    return int(status), json.loads(body)["error_code"]


@pytest.mark.parametrize("key", [None, "wrong"])
async def test_a_bad_key_is_refused_before_the_body(key: str | None) -> None:
    headers = [f"Content-Length: {_LIMIT}"]
    if key:
        headers.append(f"X-API-Key: {key}")

    async with serve_api() as url:
        answer = await _answer_to(url, headers, [])

    assert _parse(answer) == (401, "UNAUTHORIZED")


async def test_a_declared_excess_size_is_refused_before_the_body() -> None:
    declared = _LIMIT + MULTIPART_OVERHEAD_BYTES + 1
    headers = [f"Content-Length: {declared}", f"X-API-Key: {_API_KEY}"]

    async with serve_api() as url:
        answer = await _answer_to(url, headers, [])

    assert _parse(answer) == (413, "FILE_TOO_LARGE")


async def test_an_undeclared_excess_size_is_cut_off() -> None:
    """Chunked requests state no size, so the bytes are counted."""
    piece = b"\0" * 65536
    pieces = [_PART_HEAD] + [piece] * (
        (_LIMIT + MULTIPART_OVERHEAD_BYTES) // len(piece) + 2
    )
    chunks = [b"%x\r\n%s\r\n" % (len(part), part) for part in pieces]
    headers = ["Transfer-Encoding: chunked", f"X-API-Key: {_API_KEY}"]

    async with serve_api() as url:
        # The last, empty chunk that would end the body is never sent.
        answer = await _answer_to(url, headers, chunks)

    assert _parse(answer) == (413, "FILE_TOO_LARGE")
