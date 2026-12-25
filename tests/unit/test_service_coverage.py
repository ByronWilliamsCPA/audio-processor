"""Unit tests targeting coverage gaps in service modules.

Covers:
- QualityAssessor: assess, internal calculation methods
- AudioConverter: probe, detect_format, extract_audio, convert_for_asr, validate_file
"""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from audio_processor.core.exceptions import (
    AudioProcessorError,
    ValidationError,
)

if TYPE_CHECKING:
    from pathlib import Path

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# QualityAssessor
# ---------------------------------------------------------------------------


class TestQualityAssessorDirectMethods:
    """Tests for QualityAssessor internal calculation methods."""

    def setup_method(self) -> None:
        from audio_processor.services.quality_assessor import QualityAssessor

        self.assessor = QualityAssessor()

    def test_calculate_quality_score_perfect(self) -> None:
        """High SNR, no silence, no clipping yields high quality score."""
        score = self.assessor._calculate_quality_score(30.0, 0.0, 0.0)  # type: ignore[attr-defined]
        assert score > 0.9

    def test_calculate_quality_score_poor(self) -> None:
        """Low SNR, high silence, clipping yields low quality score."""
        score = self.assessor._calculate_quality_score(0.0, 0.9, 0.1)  # type: ignore[attr-defined]
        assert score < 0.5

    def test_determine_quality_level_excellent(self) -> None:
        """High SNR + high score = EXCELLENT."""
        from audio_processor.core.models import QualityLevel

        level = self.assessor._determine_quality_level(30.0, 0.9)  # type: ignore[attr-defined]
        assert level == QualityLevel.EXCELLENT

    def test_determine_quality_level_good(self) -> None:
        from audio_processor.core.models import QualityLevel

        level = self.assessor._determine_quality_level(20.0, 0.7)  # type: ignore[attr-defined]
        assert level == QualityLevel.GOOD

    def test_determine_quality_level_fair(self) -> None:
        from audio_processor.core.models import QualityLevel

        level = self.assessor._determine_quality_level(12.0, 0.5)  # type: ignore[attr-defined]
        assert level == QualityLevel.FAIR

    def test_determine_quality_level_poor(self) -> None:
        from audio_processor.core.models import QualityLevel

        level = self.assessor._determine_quality_level(5.0, 0.2)  # type: ignore[attr-defined]
        assert level == QualityLevel.POOR


# ---------------------------------------------------------------------------
# AudioConverter (additional coverage for subprocess-based paths)
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("listed_decoders")
class TestAudioConverterProbeSuccess:
    """Tests for successful ffprobe calls."""

    def _make_probe_output(
        self,
        codec: str = "pcm_s16le",
        sample_rate: str = "16000",
        channels: int = 1,
        duration: float = 5.0,
        has_video: bool = False,
    ) -> str:
        streams = [
            {
                "codec_type": "audio",
                "codec_name": codec,
                "sample_rate": sample_rate,
                "channels": channels,
                "bit_rate": "256000",
            }
        ]
        if has_video:
            streams.append({"codec_type": "video", "codec_name": "h264"})
        return json.dumps(
            {
                "streams": streams,
                "format": {"format_name": "wav", "duration": str(duration)},
            }
        )

    @patch("subprocess.run")
    def test_probe_returns_audio_info(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        from audio_processor.services.audio_converter import AudioConverter

        audio_file = tmp_path / "audio.wav"
        audio_file.write_bytes(b"\x00" * 32)

        mock_run.return_value = MagicMock(
            returncode=0,
            stdout=self._make_probe_output(),
            stderr="",
        )
        converter = AudioConverter()
        info = converter.probe(audio_file)

        assert info.sample_rate == 16000
        assert info.duration_seconds == 5.0
        assert info.is_video is False

    @patch("subprocess.run")
    def test_probe_detects_video(self, mock_run: MagicMock, tmp_path: Path) -> None:
        from audio_processor.services.audio_converter import AudioConverter

        video_file = tmp_path / "video.mp4"
        video_file.write_bytes(b"\x00" * 32)

        mock_run.return_value = MagicMock(
            returncode=0,
            stdout=self._make_probe_output(has_video=True),
            stderr="",
        )
        converter = AudioConverter()
        info = converter.probe(video_file)

        assert info.is_video is True

    @patch("subprocess.run")
    def test_probe_ffprobe_timeout(self, mock_run: MagicMock, tmp_path: Path) -> None:
        from audio_processor.services.audio_converter import AudioConverter

        audio_file = tmp_path / "audio.wav"
        audio_file.write_bytes(b"\x00" * 32)

        mock_run.side_effect = subprocess.TimeoutExpired(cmd="ffprobe", timeout=30)
        converter = AudioConverter()
        with pytest.raises(AudioProcessorError, match="timed out"):
            converter.probe(audio_file)

    @patch("subprocess.run")
    def test_probe_bad_json(self, mock_run: MagicMock, tmp_path: Path) -> None:
        from audio_processor.services.audio_converter import AudioConverter

        audio_file = tmp_path / "audio.wav"
        audio_file.write_bytes(b"\x00" * 32)

        mock_run.return_value = MagicMock(returncode=0, stdout="not json", stderr="")
        converter = AudioConverter()
        with pytest.raises(AudioProcessorError, match="Failed to parse"):
            converter.probe(audio_file)

    @patch("subprocess.run")
    def test_probe_no_audio_stream(self, mock_run: MagicMock, tmp_path: Path) -> None:
        from audio_processor.services.audio_converter import AudioConverter

        audio_file = tmp_path / "video_only.mp4"
        audio_file.write_bytes(b"\x00" * 32)

        mock_run.return_value = MagicMock(
            returncode=0,
            stdout=json.dumps({"streams": [], "format": {}}),
            stderr="",
        )
        converter = AudioConverter()
        with pytest.raises(ValidationError, match="No audio stream"):
            converter.probe(audio_file)


class TestAudioConverterValidateFile:
    """Tests for AudioConverter.validate_file."""

    def _probe_info(
        self,
        duration: float = 5.0,
        sample_rate: int = 16000,
    ) -> MagicMock:
        from audio_processor.services.audio_converter import AudioInfo

        return AudioInfo(
            duration_seconds=duration,
            sample_rate=sample_rate,
            channels=1,
            codec="pcm_s16le",
            bit_rate=None,
            format_name="wav",
            is_video=False,
        )

    def test_validate_file_not_found(self) -> None:
        from audio_processor.services.audio_converter import AudioConverter

        converter = AudioConverter()
        with pytest.raises(ValidationError, match="File not found"):
            converter.validate_file("/no/file.wav")

    def test_validate_file_too_large(self, tmp_path: Path) -> None:
        from audio_processor.services.audio_converter import AudioConverter

        audio_file = tmp_path / "big.wav"
        audio_file.write_bytes(b"\x00" * 32)

        converter = AudioConverter()
        with pytest.raises(ValidationError, match="File size"):
            converter.validate_file(audio_file, max_size_bytes=10)

    def test_validate_file_duration_too_long(self, tmp_path: Path) -> None:
        from audio_processor.services.audio_converter import AudioConverter

        audio_file = tmp_path / "long.wav"
        audio_file.write_bytes(b"\x00" * 32)

        with patch.object(
            AudioConverter,
            "probe",
            return_value=self._probe_info(duration=7200.0),
        ):
            converter = AudioConverter()
            with pytest.raises(ValidationError, match="exceeds maximum"):
                converter.validate_file(audio_file, max_duration_seconds=60.0)

    def test_validate_file_duration_too_short(self, tmp_path: Path) -> None:
        from audio_processor.services.audio_converter import AudioConverter

        audio_file = tmp_path / "short.wav"
        audio_file.write_bytes(b"\x00" * 32)

        with patch.object(
            AudioConverter,
            "probe",
            return_value=self._probe_info(duration=0.5),
        ):
            converter = AudioConverter()
            with pytest.raises(ValidationError, match="too short"):
                converter.validate_file(audio_file)

    def test_validate_file_success(self, tmp_path: Path) -> None:
        from audio_processor.services.audio_converter import AudioConverter

        audio_file = tmp_path / "good.wav"
        audio_file.write_bytes(b"\x00" * 32)

        with patch.object(
            AudioConverter,
            "probe",
            return_value=self._probe_info(duration=5.0),
        ):
            converter = AudioConverter()
            info = converter.validate_file(audio_file)

        assert info.duration_seconds == 5.0
