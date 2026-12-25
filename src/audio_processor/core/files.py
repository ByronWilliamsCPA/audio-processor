"""Write files so that a reader never sees half of one."""

from __future__ import annotations

import os
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Final

_PARTIAL_PREFIX: Final = ".tmp-"
_PARTIAL_SUFFIX: Final = ".part"
# What a write cut off by a kill leaves behind.
PARTIAL_FILES: Final = f"{_PARTIAL_PREFIX}*{_PARTIAL_SUFFIX}"


def write_atomic(path: Path, data: bytes) -> None:
    """Write a file so that it is either complete or absent.

    The content goes to a temporary file in the same directory, is flushed to
    disk and then renamed over the destination. The file is readable by its
    owner only, because transcripts and vendor responses are written this way.

    Args:
        path (Path): Destination. Its directory must exist.
        data (bytes): Content.
    """
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent, prefix=_PARTIAL_PREFIX, suffix=_PARTIAL_SUFFIX
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            _ = handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _ = temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    sync_directory(path.parent)


def sync_directory(directory: Path) -> None:
    """Flush a directory entry to disk, where the platform allows it.

    Args:
        directory (Path): Directory whose entries changed.
    """
    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        with suppress(OSError):
            os.fsync(descriptor)
    finally:
        os.close(descriptor)
