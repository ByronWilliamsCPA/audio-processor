"""Logging is configured, and no credential reaches its output."""

from __future__ import annotations

import importlib
import json
import logging
import os
import pkgutil
import subprocess
import sys

import pytest

import audio_processor

# Run in a fresh interpreter: the output must be what a real process prints,
# without the test runner's capture handlers or earlier configuration.
_SCRIPT = """
import logging, sys
from audio_processor.utils.logging import get_logger, setup_logging

setup_logging(level="INFO", json_logs=(sys.argv[1] == "json"))
log = get_logger("audio_processor.example")
dg, el = "dg-secret-1234567890", "el-secret-abcdefghij"

def boom(api_key):
    client_key = el
    raise RuntimeError(f"cannot connect with {api_key}")

log.info("plain_event", key=dg, header="xi-api-key: " + el, other="ak-99999999")
try:
    boom(dg)
except RuntimeError:
    log.exception("structlog_failure")
try:
    boom(dg)
except RuntimeError:
    logging.getLogger("arq.worker").exception("stdlib failure %s", el)
logging.getLogger("uvicorn.error").error("Authorization: Token %s", "zzzzzzzzzzzz")
logging.getLogger("arq.worker").info("redis at %s", "redis://user:pw-hidden@host:1/0")  # pragma: allowlist secret
logging.getLogger("third.party").info("POST /x?api_key=%s done", dg)
"""


# Python cannot start on Windows without SYSTEMROOT.
_SYSTEM = {name: os.environ[name] for name in ("SYSTEMROOT",) if name in os.environ}


def _run(mode: str) -> subprocess.CompletedProcess[str]:
    """Run the script and collect what it printed.

    Args:
        mode (str): ``console`` or ``json``.

    Returns:
        subprocess.CompletedProcess[str]: The finished process.
    """
    environment = {
        **_SYSTEM,
        "PATH": "",
        "DEEPGRAM_API_KEY": "dg-secret-1234567890",  # pragma: allowlist secret
        "ELEVENLABS_API_KEY": "el-secret-abcdefghij",  # pragma: allowlist secret
        "API_KEYS": "ak-99999999",  # pragma: allowlist secret
        "COLUMNS": "400",
    }

    return subprocess.run(  # noqa: S603 - the script above, fixed arguments
        [sys.executable, "-c", _SCRIPT, mode],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )


_PATHS = """
import logging
from audio_processor.utils.logging import get_logger, setup_logging

setup_logging(level="INFO", json_logs=True)
log = get_logger("audio_processor.example")
log.info("a_file", file_path="/srv/data/temp/x.input.wav")
logging.getLogger("third.party").warning("cannot read file:/srv/data/artifacts/j/raw")
try:
    open("/srv/data/temp/missing")
except OSError:
    log.exception("open_failed")
log.info("elsewhere", path="/srv/data/temporary/kept")
"""


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="uses server paths, which Windows does not treat as absolute",
)
def test_data_directories_are_named_without_their_path() -> None:
    result = subprocess.run(  # noqa: S603 - the script above, no arguments
        [sys.executable, "-c", _PATHS],
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": "",
            "AUDIO_TEMP_DIR": "/srv/data/temp/",
            "ARTIFACT_DIR": "/srv/data/artifacts",
        },
    )

    output = result.stdout + result.stderr
    assert "[temp]/x.input.wav" in output
    assert "file:[artifacts]/j/raw" in output
    assert "[temp]/missing" in output
    assert "/srv/data/temp/" not in output
    assert "/srv/data/artifacts" not in output
    # Another folder whose name only starts the same way is left alone.
    assert "/srv/data/temporary/kept" in output


def test_json_logs_hold_only_json() -> None:
    lines = [json.loads(line) for line in _run("json").stdout.splitlines()]

    by_event = {line["event"]: line for line in lines}
    assert {"plain_event", "structlog_failure"} <= set(by_event)
    queue_line = by_event["redis at redis://[REDACTED]@host:1/0"]
    assert queue_line["level"] == "info"
    assert queue_line["logger"] == "arq.worker"
    assert queue_line["timestamp"].endswith("Z")
    failure = by_event["stdlib failure [REDACTED]"]
    assert failure["level"] == "error"
    assert "RuntimeError: cannot connect with [REDACTED]" in failure["exception"]


@pytest.mark.parametrize("mode", ["console", "json"])
def test_no_secret_reaches_the_output(mode: str) -> None:
    result = _run(mode)

    output = result.stdout + result.stderr
    for secret in (
        "dg-secret-1234567890",
        "el-secret-abcdefghij",
        "ak-99999999",
        "pw-hidden",
        "zzzzzzzzzzzz",
    ):
        assert secret not in output
    # The lines themselves were written, with the secrets replaced.
    for event in ("plain_event", "structlog_failure", "stdlib failure", "redis at"):
        assert event in output
    assert "RuntimeError" in output
    assert "[REDACTED]" in output
    assert "Logging error" not in output


def test_calling_twice_leaves_one_handler_and_keeps_others() -> None:
    from audio_processor.utils.logging import setup_logging

    root = logging.getLogger()
    other = logging.NullHandler()
    root.addHandler(other)
    try:
        before = len(root.handlers)
        setup_logging(level="INFO")
        setup_logging(level="INFO")

        assert len(root.handlers) == before
        assert other in root.handlers
        assert logging.getLogger("httpx").level == logging.WARNING
    finally:
        root.removeHandler(other)


def test_every_module_logger_accepts_event_fields() -> None:
    """A standard library logger raises on ``logger.info("event", key=value)``."""
    modules = [
        importlib.import_module(info.name)
        for info in pkgutil.walk_packages(audio_processor.__path__, "audio_processor.")
    ]

    standard = [
        module.__name__
        for module in modules
        if isinstance(getattr(module, "logger", None), logging.Logger)
    ]

    assert len(modules) > 30
    assert standard == []
