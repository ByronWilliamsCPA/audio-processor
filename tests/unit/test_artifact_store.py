"""The on-disk store of job output files."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from audio_processor.core.artifact_store import ARTIFACT_CONTENT_TYPES, ArtifactStore

if TYPE_CHECKING:
    from pathlib import Path


def test_written_files_are_found_and_owner_only(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "artifacts")

    names = store.write("job-1", {"transcript.txt": "Héllo\n", "review.json": "{}"})

    assert names == ("transcript.txt", "review.json")
    path = store.path("job-1", "transcript.txt")
    assert path == tmp_path / "artifacts" / "job-1" / "transcript.txt"
    assert path.read_text(encoding="utf-8") == "Héllo\n"
    if os.name == "posix":  # Windows has no file modes to check.
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert store.raw_dir("job-1") == path.parent / "raw"
    assert sorted(p.name for p in path.parent.iterdir()) == [
        "review.json",
        "transcript.txt",
    ]


def test_only_artifact_names_are_written_or_served(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path)
    (tmp_path / "job-1").mkdir()
    (tmp_path / "job-1" / "notes.txt").write_text("not an artifact")

    with pytest.raises(ValueError, match="Not artifact names"):
        store.write("job-1", {"../escape.txt": "x"})

    assert store.path("job-1", "notes.txt") is None
    assert store.path("job-1", "transcript.txt") is None
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.parametrize("job_id", ["..", "../x", "a/b", "", ".hidden", "a\x00b"])
def test_job_id_cannot_leave_the_root(tmp_path: Path, job_id: str) -> None:
    store = ArtifactStore(tmp_path)

    with pytest.raises(ValueError, match="Invalid job identifier"):
        store.job_dir(job_id)


def test_a_rerun_replaces_the_file(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path)
    store.write("job-1", {"transcript.txt": "first"})
    store.write("job-1", {"transcript.txt": "second"})

    path = store.path("job-1", "transcript.txt")
    assert path is not None
    assert path.read_text() == "second"


def test_the_names_load_without_the_document_libraries() -> None:
    # The API needs the names; loading Docling costs 50 MB and seconds.
    code = (
        "import sys\n"
        "import audio_processor.core.artifact_store\n"
        "import audio_processor.services.quality_assessor\n"
        "print(sorted(m for m in sys.modules if m.startswith(('docling', 'pandas'))))"
    )
    result = subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    )

    assert result.stdout.strip() == "[]"
    assert len(ARTIFACT_CONTENT_TYPES) == 8
