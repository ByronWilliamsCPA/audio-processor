"""Fail a test in which the API or a worker blocks the event loop.

Import both names into a test module to apply them to every test in it
(tests/CLAUDE.md, resource invariants).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import pytest
import pytest_asyncio

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

# Far above scheduling noise, far below the seconds a blocked loop would show.
MAX_STALL_SECONDS = 0.75


class _SlowCallbacks(logging.Handler):
    """Collect what asyncio reports as having held the loop too long."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.seen: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if message.startswith("Executing ") and " took " in message:
            self.seen.append(message)


@pytest_asyncio.fixture(autouse=True)
async def event_loop_stays_free() -> AsyncIterator[None]:
    """Fail a test in which the API or the worker blocks the event loop.

    Autouse (tests/CLAUDE.md, resource invariants). asyncio's debug mode
    times every step the loop runs, so the server, the worker and the jobs
    are all covered.
    """
    loop = asyncio.get_running_loop()
    loop.set_debug(True)
    loop.slow_callback_duration = MAX_STALL_SECONDS
    handler = _SlowCallbacks()
    logger = logging.getLogger("asyncio")
    logger.addHandler(handler)
    yield
    logger.removeHandler(handler)
    assert handler.seen == []


@pytest.fixture(scope="module", autouse=True)
def heavy_imports() -> None:
    """Load the libraries a running worker already has loaded."""
    import docling_core.types.doc  # noqa: F401
