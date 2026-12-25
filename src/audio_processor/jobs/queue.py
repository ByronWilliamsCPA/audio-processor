"""What the API and the worker share about the queue.

Kept free of audio and transcript imports, so the API stays light.

Jobs and results travel as JSON rather than arq's default pickle: whoever can
write to Redis must not be able to run code in the worker or the API.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast

from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from arq import ArqRedis

logger = get_logger(__name__)


def serialize_job(data: dict[str, object]) -> bytes:
    """Encode a job or its result for the queue.

    Args:
        data (dict[str, object]): What arq stores. A failed job's result is an
            exception object, which is stored as its text.

    Returns:
        bytes: JSON.
    """
    return json.dumps(data, default=str).encode()


def deserialize_job(data: bytes) -> dict[str, object]:
    """Decode a job or result read from the queue.

    Args:
        data (bytes): JSON.

    Returns:
        dict[str, object]: What arq stored.
    """
    return cast("dict[str, object]", json.loads(data))


async def enqueue_task(
    redis: ArqRedis, task_name: str, *args: object, **kwargs: object
) -> str:
    """Add a job to the queue.

    Args:
        redis (ArqRedis): Queue connection.
        task_name (str): Name of the job function.
        *args (object): Arguments, JSON values only.
        **kwargs (object): Keyword arguments; ``_job_id`` sets the queue's id.

    Returns:
        str: The queue's id of the job.

    Raises:
        RuntimeError: If the queue refused it, for example because a job with
            the same id exists.
    """
    job = await redis.enqueue_job(task_name, *args, **kwargs)  # pyright: ignore[reportArgumentType]
    if job is None:
        msg = f"Failed to enqueue task: {task_name}"
        raise RuntimeError(msg)
    logger.info("task_enqueued", task=task_name, job_id=job.job_id)
    return job.job_id
