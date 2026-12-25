"""Output files and saved vendor responses of jobs, kept on disk.

Each job has a folder ``<root>/<job id>/``. The output files sit in it and the
saved vendor responses in its ``raw/`` folder. Redis holds only the job status
and a small summary, so it never holds a transcript.

The folders hold the full transcript, so they are readable by their owner only.
"""

from __future__ import annotations

import re
from contextlib import suppress
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from audio_processor.core.files import PARTIAL_FILES, write_atomic

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

_TEXT: Final = "text/plain; charset=utf-8"
_JSON: Final = "application/json"

# Every output file of a finished job, and the content type it is served with.
# This module stays light on purpose: the API needs these names, and must not
# load the libraries that build the files.
ARTIFACT_CONTENT_TYPES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "transcript.txt": _TEXT,
        "transcript_simple.txt": _TEXT,
        "transcript.srt": "application/x-subrip; charset=utf-8",
        "transcript.vtt": "text/vtt; charset=utf-8",
        "transcript.html": "text/html; charset=utf-8",
        "docling_dom.json": _JSON,
        "review.json": _JSON,
        "TranscriptMetadata.json": _JSON,
    }
)

_JOB_ID: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


def _require_artifact_names(artifacts: Mapping[str, str]) -> None:
    """Refuse any file name that is not an artifact's.

    Args:
        artifacts (Mapping[str, str]): File name to content.

    Raises:
        ValueError: If a name is not an artifact name.
    """
    unknown = sorted(set(artifacts) - set(ARTIFACT_CONTENT_TYPES))
    if unknown:
        msg = f"Not artifact names: {', '.join(unknown)}"
        raise ValueError(msg)


def write_artifacts(directory: Path, artifacts: Mapping[str, str]) -> tuple[str, ...]:
    """Write output files into a folder, each one whole or not at all.

    A name that is not an artifact name is refused with ``ValueError`` before
    anything is written.

    Args:
        directory (Path): Existing folder.
        artifacts (Mapping[str, str]): File name to content. Only names in
            ``ARTIFACT_CONTENT_TYPES`` are accepted.

    Returns:
        tuple[str, ...]: The names written.
    """
    _require_artifact_names(artifacts)
    for name, content in artifacts.items():
        write_atomic(directory / name, content.encode("utf-8"))
    return tuple(artifacts)


class ArtifactStore:
    """Files of jobs under one root folder.

    Args:
        root (Path): Folder holding one folder per job. It is created when the
            first file is written.
    """

    def __init__(self, root: Path) -> None:
        self._root = root

    def job_dir(self, job_id: str) -> Path:
        """Return the folder of a job.

        Args:
            job_id (str): Job identifier.

        Returns:
            Path: The folder, which may not exist yet.

        Raises:
            ValueError: If the identifier could name anything but one folder
                directly under the root.
        """
        # #CRITICAL: security: the identifier becomes part of a path, and the
        # API takes it from the URL.
        # #VERIFY: tests/unit/test_artifact_store.py tries traversal names.
        if not _JOB_ID.fullmatch(job_id):
            msg = "Invalid job identifier"
            raise ValueError(msg)
        return self._root / job_id

    def raw_dir(self, job_id: str) -> Path:
        """Return the folder for the saved vendor responses of a job.

        Args:
            job_id (str): Job identifier.

        Returns:
            Path: The folder, which may not exist yet.
        """
        return self.job_dir(job_id) / "raw"

    def make_job_dir(self, job_id: str) -> Path:
        """Create the folder of a job, for its owner only.

        Call this before anything is saved below it: a folder made on the way to
        a file further down gets the default permissions.

        Args:
            job_id (str): Job identifier.

        Returns:
            Path: The folder.
        """
        directory = self.job_dir(job_id)
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.mkdir(mode=0o700, exist_ok=True)
        return directory

    def write(self, job_id: str, artifacts: Mapping[str, str]) -> tuple[str, ...]:
        """Write the output files of a job, each one whole or not at all.

        A name that is not an artifact name is refused with ``ValueError``
        before the job's folder is made.

        Args:
            job_id (str): Job identifier.
            artifacts (Mapping[str, str]): File name to content. Only names in
                ``ARTIFACT_CONTENT_TYPES`` are accepted.

        Returns:
            tuple[str, ...]: The names written.
        """
        _require_artifact_names(artifacts)
        return write_artifacts(self.make_job_dir(job_id), artifacts)

    def remove_partial_files(self, job_id: str) -> None:
        """Delete the output files of a job that a kill left half written.

        Only the job's own folder is cleared. A half written vendor response in
        ``raw/`` may be the one copy of work that was paid for, so it stays.

        Args:
            job_id (str): Job identifier.
        """
        for path in self.job_dir(job_id).glob(PARTIAL_FILES):
            with suppress(OSError):
                path.unlink()

    def path(self, job_id: str, name: str) -> Path | None:
        """Find one output file of a job.

        Args:
            job_id (str): Job identifier.
            name (str): Artifact name.

        Returns:
            Path | None: The file, or None if the name is not an artifact name
                or the file does not exist.
        """
        if name not in ARTIFACT_CONTENT_TYPES:
            return None
        path = self.job_dir(job_id) / name
        return path if path.is_file() else None
