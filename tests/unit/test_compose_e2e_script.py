"""The compose end-to-end script must report the check that failed."""

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "compose_e2e.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("compose_e2e", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _BrokenStack:
    """A stack whose every compose command fails, as with Docker stopped."""

    name = project = "broken"
    port = 0

    def __init__(self, failing: set[str]) -> None:
        self.failing = failing
        self.ran: list[str] = []

    def compose(self, *arguments: str, **_: object) -> str:
        self.ran.append(arguments[0])
        if arguments[0] in self.failing:
            msg = f"FAILED: docker compose {arguments[0]}"
            raise SystemExit(msg)
        return ""

    def volumes(self) -> str:
        return ""


def test_cleanup_failures_do_not_replace_the_failed_check(
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = _load()
    stack = _BrokenStack({"up", "logs", "down"})

    with pytest.raises(SystemExit, match="docker compose up"):
        script.run(stack, argparse.Namespace(no_build=True))

    # Teardown is still tried after the logs could not be collected.
    assert stack.ran[-2:] == ["logs", "down"]
    assert "could not run compose down" in capsys.readouterr().err
