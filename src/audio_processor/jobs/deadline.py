"""The time budget of one job attempt."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Final

from audio_processor.core.exceptions import JobTimeoutError

if TYPE_CHECKING:
    from collections.abc import Callable

# How much longer the queue waits than the job's own budget, so that the job
# records the failure itself before the queue cancels it.
JOB_TIMEOUT_GRACE_SECONDS: Final = 60


class StageDeadline:
    """One budget shared by every stage of a job attempt.

    A stage takes its own timeout from what is left, so no chain of stages can
    run past the budget.

    Args:
        total_seconds (float): Time the attempt may take.
        clock (Callable[[], float]): Monotonic clock in seconds.
    """

    def __init__(
        self, total_seconds: float, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._clock: Callable[[], float] = clock
        self._ends_at: float = clock() + total_seconds

    @property
    def expired(self) -> bool:
        """Whether the budget is used up.

        Returns:
            bool: True when nothing is left.
        """
        return self._clock() >= self._ends_at

    def remaining(self) -> float:
        """Say how long is left.

        Returns:
            float: Seconds left, more than zero.

        Raises:
            JobTimeoutError: When nothing is left.
        """
        left = self._ends_at - self._clock()
        if left <= 0:
            raise JobTimeoutError
        return left
