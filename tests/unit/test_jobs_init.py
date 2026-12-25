"""Tests for jobs package initialization."""

from __future__ import annotations

import subprocess
import sys

import pytest

import audio_processor.jobs


class TestJobsPackage:
    """Tests for jobs package."""

    def test_jobs_package_exports_the_job_on_demand(self) -> None:
        """The job function is still available from the package."""
        from audio_processor.jobs.audio_tasks import process_audio_job

        assert "process_audio_job" in audio_processor.jobs.__all__
        assert audio_processor.jobs.process_audio_job is process_audio_job

    def test_unknown_attribute(self) -> None:
        """Other names are still errors."""
        with pytest.raises(AttributeError, match="no_such_thing"):
            _ = audio_processor.jobs.no_such_thing  # pyright: ignore[reportAttributeAccessIssue]

    def test_the_api_does_not_load_the_audio_libraries(self) -> None:
        """Model and audio libraries take seconds and much memory to import."""
        script = (
            "import sys, audio_processor.api; "
            "print([m for m in ('torch', 'docling', 'soundfile', "
            "'audio_processor.jobs.audio_tasks') if m in sys.modules])"
        )

        result = subprocess.run(  # noqa: S603 - fixed arguments
            [sys.executable, "-c", script],
            check=True,
            capture_output=True,
            text=True,
        )

        assert result.stdout.strip().splitlines()[-1] == "[]"
