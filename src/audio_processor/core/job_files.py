"""The temporary files of one job: where they are and when they are deleted.

The API writes the upload, the worker prepares audio beside it, and both
delete: the worker when a job ends, either one when it declares a job lost, and
a sweep the worker runs from time to time for what a crash left behind. Every name starts with the
job id, so nothing else in the directory is ever touched::

    {temp}/{job_id}.input{suffix}   the upload, kept until the job ends
    {temp}/{job_id}.work/           prepared audio and FFmpeg intermediates,
                                    removed at the end of every attempt
"""

from __future__ import annotations

import re
import shutil
import time
from typing import TYPE_CHECKING, Final

import anyio.to_thread

from audio_processor.core.models import NON_TERMINAL_STATUSES, TERMINAL_STATUSES
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from pathlib import Path

    from audio_processor.core.job_store import JobStore

logger = get_logger(__name__)

_JOB_ENTRY: Final = re.compile(
    r"""(?P<job_id>[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})
    \.(?:input(?:\.[A-Za-z0-9]{1,16})?|work)""",
    re.VERBOSE,
)


def upload_path(temp_dir: Path, job_id: str, suffix: str) -> Path:
    """Name the file a job's upload is stored in.

    Args:
        temp_dir (Path): Directory shared by the API and the worker.
        job_id (str): Job identifier.
        suffix (str): File suffix, with its dot.

    Returns:
        Path: The upload's path.
    """
    return temp_dir / f"{job_id}.input{suffix}"


def work_dir(temp_dir: Path, job_id: str) -> Path:
    """Name the directory a job's prepared audio is written in.

    Args:
        temp_dir (Path): Directory shared by the API and the worker.
        job_id (str): Job identifier.

    Returns:
        Path: The job's working directory.
    """
    return temp_dir / f"{job_id}.work"


def _remove(path: Path) -> None:
    """Delete a file or directory tree, logging what cannot be deleted.

    Args:
        path (Path): What to delete; it need not exist.
    """
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("job_file_not_removed", name=path.name, error=type(exc).__name__)


def remove_work_dir(temp_dir: Path, job_id: str) -> None:
    """Delete the prepared audio and intermediates of a job.

    Args:
        temp_dir (Path): Directory shared by the API and the worker.
        job_id (str): Job identifier.
    """
    _remove(work_dir(temp_dir, job_id))


def remove_job_files(temp_dir: Path, job_id: str, upload: str | None = None) -> None:
    """Delete everything temporary a finished job has.

    Args:
        temp_dir (Path): Directory shared by the API and the worker.
        job_id (str): Job identifier.
        upload (str | None): Upload path from the job record. It is deleted only
            if its name starts with the job id, so a wrong record cannot make
            this delete something else.
    """
    remove_work_dir(temp_dir, job_id)
    if upload is not None:
        recorded = temp_dir / upload  # An absolute path replaces temp_dir.
        if recorded.name.startswith(f"{job_id}."):
            _remove(recorded)
    if temp_dir.is_dir():
        for entry in temp_dir.iterdir():
            match = _JOB_ENTRY.fullmatch(entry.name)
            if match and match["job_id"] == job_id:
                _remove(entry)


def _job_entries(temp_dir: Path) -> list[tuple[str, Path, float]]:
    """List the job files of a directory.

    Args:
        temp_dir (Path): Directory shared by the API and the worker.

    Returns:
        list[tuple[str, Path, float]]: Job id, path and modification time.
    """
    if not temp_dir.is_dir():
        return []
    found: list[tuple[str, Path, float]] = []
    for entry in sorted(temp_dir.iterdir()):
        match = _JOB_ENTRY.fullmatch(entry.name)
        if match is None:
            continue
        try:
            modified = entry.lstat().st_mtime
        except FileNotFoundError:
            continue
        found.append((match["job_id"], entry, modified))
    return found


def job_ids_with_files(temp_dir: Path) -> list[str]:
    """List the jobs that have temporary files.

    Args:
        temp_dir (Path): Directory shared by the API and the worker.

    Returns:
        list[str]: Job identifiers, each once.
    """
    return list(dict.fromkeys(job_id for job_id, _, _ in _job_entries(temp_dir)))


async def sweep_orphans(
    temp_dir: Path, store: JobStore, *, older_than_seconds: float
) -> int:
    """Delete job files that no job will ever use again.

    Files of a finished job are deleted at once. Files whose job has no record
    are deleted only when old, because an upload is written before its record
    exists. Files of an unfinished job are left alone.

    Args:
        temp_dir (Path): Directory shared by the API and the worker.
        store (JobStore): Job records.
        older_than_seconds (float): Age a file without a record must have.

    Returns:
        int: Files and directories deleted.
    """
    cutoff = time.time() - older_than_seconds
    removed = 0
    for job_id, entry, modified in await anyio.to_thread.run_sync(
        _job_entries, temp_dir
    ):
        record = await store.get(job_id)
        status = None if record is None else record.get("status")
        if status in NON_TERMINAL_STATUSES:
            continue
        if status not in TERMINAL_STATUSES and modified > cutoff:
            continue
        await anyio.to_thread.run_sync(_remove, entry)
        removed += 1
    if removed:
        logger.info("orphaned_job_files_removed", count=removed)
    return removed
