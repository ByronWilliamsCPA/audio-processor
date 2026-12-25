"""Unit tests for audio processing services."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from audio_processor.core.config import Settings
from audio_processor.core.exceptions import (
    AudioProcessorError,
    ConfigurationError,
    ValidationError,
)
from audio_processor.core.models import QualityLevel

if TYPE_CHECKING:
    from pathlib import Path


class TestSettings:
    """Tests for Settings configuration."""

    def test_default_settings(self) -> None:
        """Test default configuration values."""
        settings = Settings()
        assert settings.log_level == "INFO"
        assert settings.deepgram_model == "nova-2"
        assert settings.audio_target_sample_rate == 16000

    def test_max_file_size_bytes(self) -> None:
        """Test max file size calculation."""
        settings = Settings()
        assert settings.max_file_size_bytes == 500 * 1024 * 1024

    def test_max_duration_seconds(self) -> None:
        """Test max duration calculation."""
        settings = Settings()
        assert settings.max_duration_seconds == 4.0 * 3600


class TestAudioConverterInit:
    """Tests for AudioConverter initialization."""

    def test_default_initialization(self) -> None:
        """Test default initialization."""
        from audio_processor.services.audio_converter import AudioConverter

        converter = AudioConverter()
        assert converter.target_sample_rate == 16000
        assert converter.target_channels == 1

    def test_custom_initialization(self, tmp_path: Path) -> None:
        """Test custom initialization."""
        from audio_processor.services.audio_converter import AudioConverter

        custom_temp = tmp_path / "custom" / "temp"
        converter = AudioConverter(
            temp_dir=str(custom_temp),
            target_sample_rate=44100,
            target_channels=2,
        )
        assert converter.target_sample_rate == 44100
        assert converter.target_channels == 2
        assert converter.temp_dir == custom_temp


class TestAudioConverterProbe:
    """Tests for AudioConverter.probe method."""

    def test_probe_file_not_found(self) -> None:
        """Test probing non-existent file raises error."""
        from audio_processor.services.audio_converter import AudioConverter

        converter = AudioConverter()
        with pytest.raises(ValidationError) as exc_info:
            converter.probe("/nonexistent/file.wav")
        assert "File not found" in str(exc_info.value)

    @patch("subprocess.run")
    def test_probe_ffprobe_not_found(self, mock_run: MagicMock, tmp_path: Path) -> None:
        """Test probe when FFprobe is not installed."""
        from audio_processor.services.audio_converter import AudioConverter

        # Create a dummy file
        test_file = tmp_path / "test.wav"
        test_file.write_bytes(b"RIFF" + b"\x00" * 100)

        mock_run.side_effect = FileNotFoundError()

        converter = AudioConverter()
        with pytest.raises(AudioProcessorError) as exc_info:
            converter.probe(test_file)
        assert "FFprobe not found" in str(exc_info.value)

    @patch("subprocess.run")
    def test_probe_timeout(self, mock_run: MagicMock, tmp_path: Path) -> None:
        """Test probe raises AudioProcessorError on timeout."""
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "test.wav"
        test_file.write_bytes(b"RIFF" + b"\x00" * 100)

        mock_run.side_effect = subprocess.TimeoutExpired(cmd="ffprobe", timeout=30)

        converter = AudioConverter()
        with pytest.raises(AudioProcessorError) as exc_info:
            converter.probe(test_file)
        assert "timed out" in str(exc_info.value).lower()

    @patch("subprocess.run")
    def test_probe_nonzero_returncode(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """A file ffprobe cannot read is the client's error, without its stderr."""
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "test.wav"
        test_file.write_bytes(b"RIFF" + b"\x00" * 100)

        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stderr = f"{test_file}: Invalid data found"
        mock_run.return_value = mock_result

        converter = AudioConverter()
        with pytest.raises(ValidationError) as exc_info:
            converter.probe(test_file)
        assert exc_info.value.error_code == "INVALID_FILE_TYPE"
        assert str(tmp_path) not in str(exc_info.value)
        assert "Invalid data" not in str(exc_info.value)

    @patch("subprocess.run")
    def test_probe_bad_json(self, mock_run: MagicMock, tmp_path: Path) -> None:
        """Test probe raises AudioProcessorError on invalid JSON output."""
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "test.wav"
        test_file.write_bytes(b"RIFF" + b"\x00" * 100)

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "not valid json {"
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter()
        with pytest.raises(AudioProcessorError) as exc_info:
            converter.probe(test_file)
        assert "parse" in str(exc_info.value).lower()

    @patch("subprocess.run")
    def test_probe_no_audio_stream(self, mock_run: MagicMock, tmp_path: Path) -> None:
        """Test probe raises ValidationError when file has no audio stream."""
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "test.mp4"
        test_file.write_bytes(b"\x00" * 100)

        fake_probe = json.dumps({"streams": [], "format": {"format_name": "mp4"}})
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = fake_probe
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter()
        with pytest.raises(ValidationError) as exc_info:
            converter.probe(test_file)
        assert "No audio stream" in str(exc_info.value)

    @patch("subprocess.run")
    def test_probe_success_returns_audio_info(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test probe returns correct AudioInfo on success."""
        from audio_processor.services.audio_converter import AudioConverter, AudioInfo

        test_file = tmp_path / "test.wav"
        test_file.write_bytes(b"RIFF" + b"\x00" * 100)

        fake_probe = json.dumps(
            {
                "streams": [
                    {
                        "codec_type": "audio",
                        "codec_name": "pcm_s16le",
                        "sample_rate": "44100",
                        "channels": 2,
                        "duration": "120.0",
                        "bit_rate": "1411200",
                    }
                ],
                "format": {
                    "format_name": "wav",
                    "duration": "120.0",
                    "bit_rate": "1411200",
                },
            }
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = fake_probe
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter()
        info = converter.probe(test_file)

        assert isinstance(info, AudioInfo)
        assert info.sample_rate == 44100
        assert info.channels == 2
        assert info.codec == "pcm_s16le"
        assert info.duration_seconds == 120.0
        assert info.is_video is False

    @patch("subprocess.run")
    def test_probe_video_file_detects_video_stream(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test probe sets is_video=True when a video stream is present."""
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "test.mp4"
        test_file.write_bytes(b"\x00" * 100)

        fake_probe = json.dumps(
            {
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "h264",
                    },
                    {
                        "codec_type": "audio",
                        "codec_name": "aac",
                        "sample_rate": "48000",
                        "channels": 2,
                        "duration": "60.0",
                    },
                ],
                "format": {"format_name": "mp4", "duration": "60.0"},
            }
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = fake_probe
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter()
        info = converter.probe(test_file)

        assert info.is_video is True
        assert info.codec == "aac"

    @patch("subprocess.run")
    def test_probe_duration_fallback_to_stream(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test probe uses stream duration when format duration is zero."""
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "test.wav"
        test_file.write_bytes(b"RIFF" + b"\x00" * 100)

        fake_probe = json.dumps(
            {
                "streams": [
                    {
                        "codec_type": "audio",
                        "codec_name": "pcm_s16le",
                        "sample_rate": "16000",
                        "channels": 1,
                        "duration": "30.0",
                    }
                ],
                "format": {"format_name": "wav"},
            }
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = fake_probe
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter()
        info = converter.probe(test_file)

        assert info.duration_seconds == 30.0


class TestAudioConverterValidation:
    """Tests for AudioConverter.validate_file method."""

    def test_validate_file_not_found(self) -> None:
        """Test validating non-existent file."""
        from audio_processor.services.audio_converter import AudioConverter

        converter = AudioConverter()
        with pytest.raises(ValidationError) as exc_info:
            converter.validate_file("/nonexistent/file.wav")
        assert "File not found" in str(exc_info.value)

    @patch("subprocess.run")
    def test_validate_file_too_large(self, mock_run: MagicMock, tmp_path: Path) -> None:
        """Test validating oversized file raises ValidationError."""
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "big.wav"
        test_file.write_bytes(b"\x00" * 100)

        converter = AudioConverter()
        with pytest.raises(ValidationError) as exc_info:
            converter.validate_file(test_file, max_size_bytes=10)
        assert "size" in str(exc_info.value).lower()

    @patch("subprocess.run")
    def test_validate_file_exceeds_duration(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test validating file with duration exceeding limit raises ValidationError."""
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "long.wav"
        test_file.write_bytes(b"RIFF" + b"\x00" * 100)

        fake_probe = json.dumps(
            {
                "streams": [
                    {
                        "codec_type": "audio",
                        "codec_name": "pcm_s16le",
                        "sample_rate": "16000",
                        "channels": 1,
                        "duration": "7200.0",
                    }
                ],
                "format": {"format_name": "wav", "duration": "7200.0"},
            }
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = fake_probe
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter()
        with pytest.raises(ValidationError) as exc_info:
            converter.validate_file(test_file, max_duration_seconds=60.0)
        assert "duration" in str(exc_info.value).lower()

    @patch("subprocess.run")
    def test_validate_file_too_short(self, mock_run: MagicMock, tmp_path: Path) -> None:
        """Test validating file shorter than 1 second raises ValidationError."""
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "short.wav"
        test_file.write_bytes(b"RIFF" + b"\x00" * 100)

        fake_probe = json.dumps(
            {
                "streams": [
                    {
                        "codec_type": "audio",
                        "codec_name": "pcm_s16le",
                        "sample_rate": "16000",
                        "channels": 1,
                        "duration": "0.5",
                    }
                ],
                "format": {"format_name": "wav", "duration": "0.5"},
            }
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = fake_probe
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter()
        with pytest.raises(ValidationError) as exc_info:
            converter.validate_file(test_file)
        assert "too short" in str(exc_info.value).lower()

    @patch("subprocess.run")
    def test_validate_file_success(self, mock_run: MagicMock, tmp_path: Path) -> None:
        """Test validating a valid file returns AudioInfo."""
        from audio_processor.services.audio_converter import AudioConverter, AudioInfo

        test_file = tmp_path / "valid.wav"
        test_file.write_bytes(b"RIFF" + b"\x00" * 100)

        fake_probe = json.dumps(
            {
                "streams": [
                    {
                        "codec_type": "audio",
                        "codec_name": "pcm_s16le",
                        "sample_rate": "16000",
                        "channels": 1,
                        "duration": "10.0",
                    }
                ],
                "format": {"format_name": "wav", "duration": "10.0"},
            }
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = fake_probe
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter()
        info = converter.validate_file(test_file)

        assert isinstance(info, AudioInfo)
        assert info.duration_seconds == 10.0


class TestQualityAssessorInit:
    """Tests for QualityAssessor initialization."""

    def test_default_initialization(self) -> None:
        """Test default initialization."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()
        assert assessor.snr_excellent_db == 25.0
        assert assessor.snr_good_db == 15.0
        assert assessor.snr_fair_db == 10.0

    def test_custom_initialization(self) -> None:
        """Test custom threshold initialization."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor(
            snr_excellent_db=30.0,
            snr_good_db=20.0,
            snr_fair_db=15.0,
        )
        assert assessor.snr_excellent_db == 30.0
        assert assessor.snr_good_db == 20.0
        assert assessor.snr_fair_db == 15.0


class TestQualityAssessorMetrics:
    """Tests for QualityAssessor metric calculations."""

    def test_quality_level_determination(self) -> None:
        """Test quality level determination logic."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()

        # Test excellent quality
        level = assessor._determine_quality_level(30.0, 0.9)
        assert level == QualityLevel.EXCELLENT

        # Test good quality
        level = assessor._determine_quality_level(20.0, 0.7)
        assert level == QualityLevel.GOOD

        # Test fair quality
        level = assessor._determine_quality_level(12.0, 0.5)
        assert level == QualityLevel.FAIR

        # Test poor quality
        level = assessor._determine_quality_level(5.0, 0.2)
        assert level == QualityLevel.POOR

    def test_calculate_quality_score_bounds(self) -> None:
        """Test quality score is always in [0.0, 1.0]."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()

        perfect = assessor._calculate_quality_score(
            snr_db=60.0, silence_ratio=0.0, clipping_ratio=0.0
        )
        assert perfect == 1.0

        worst = assessor._calculate_quality_score(
            snr_db=0.0, silence_ratio=1.0, clipping_ratio=1.0
        )
        assert worst == 0.0


class TestDeepgramClientInit:
    """Tests for DeepgramTranscriptionClient initialization."""

    def test_init_without_api_key(self) -> None:
        """Test initialization without API key raises error."""
        from audio_processor.services.deepgram_client import DeepgramTranscriptionClient

        # Temporarily clear the settings
        with patch(
            "audio_processor.services.deepgram_client.settings"
        ) as mock_settings:
            mock_settings.deepgram_api_key = None

            with pytest.raises(ConfigurationError) as exc_info:
                DeepgramTranscriptionClient()
            assert "API key not configured" in str(exc_info.value)

    def test_init_with_api_key(self) -> None:
        """Test initialization with API key."""
        from audio_processor.services.deepgram_client import DeepgramTranscriptionClient

        # This should not raise
        client = DeepgramTranscriptionClient(
            api_key="test-api-key",  # pragma: allowlist secret
        )
        assert client.api_key == "test-api-key"  # pragma: allowlist secret
        assert client.model == "nova-2"

    def test_custom_model(self) -> None:
        """Test initialization with custom model."""
        from audio_processor.services.deepgram_client import DeepgramTranscriptionClient

        client = DeepgramTranscriptionClient(
            api_key="test-api-key",  # pragma: allowlist secret
            model="nova",
            language="es",
        )
        assert client.model == "nova"
        assert client.language == "es"


class TestDeepgramClientCostEstimate:
    """Tests for DeepgramTranscriptionClient cost estimation."""

    def test_cost_estimate_base(self) -> None:
        """Test base cost estimation."""
        from decimal import Decimal

        from audio_processor.services.deepgram_client import DeepgramTranscriptionClient

        client = DeepgramTranscriptionClient(
            api_key="test-key",  # pragma: allowlist secret
        )

        # 1 hour = 60 minutes
        cost = client.estimate_cost(
            3600,
            enable_diarization=False,
            enable_summarization=False,
        )
        # Base rate: $0.0043/min * 60 = $0.258
        assert cost > Decimal("0.25")
        assert cost < Decimal("0.30")

    def test_cost_estimate_with_features(self) -> None:
        """Test cost estimation with all features."""
        from decimal import Decimal

        from audio_processor.services.deepgram_client import DeepgramTranscriptionClient

        client = DeepgramTranscriptionClient(
            api_key="test-key",  # pragma: allowlist secret
        )

        # 1 hour with all features
        cost = client.estimate_cost(
            3600,
            enable_diarization=True,
            enable_summarization=True,
        )
        # Should be higher than base
        assert cost > Decimal("0.30")
