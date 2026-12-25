"""Background job processing with ARQ.

Import what you need from the submodules. This package imports none of them, so
that the API can use the queue helpers without loading the audio libraries.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from audio_processor.jobs.audio_tasks import process_audio_job

__all__ = ["process_audio_job"]


def __getattr__(name: str) -> object:
    """Load the job function when it is first asked for.

    Args:
        name (str): Attribute requested.

    Returns:
        object: The job function.

    Raises:
        AttributeError: For any other name.
    """
    if name == "process_audio_job":
        from audio_processor.jobs.audio_tasks import (  # noqa: PLC0415
            process_audio_job,
        )

        return process_audio_job
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)
