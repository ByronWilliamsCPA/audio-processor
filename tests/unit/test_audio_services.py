"""Unit tests for audio processing services."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import numpy as np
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


class TestAudioConverterMIMETypes:
    """Tests for MIME type handling."""

    def test_mime_type_mapping(self) -> None:
        """Test MIME type to format mapping."""
        from audio_processor.core.models import AudioFormat
        from audio_processor.services.audio_converter import MIME_TYPE_MAP

        assert MIME_TYPE_MAP["audio/mpeg"] == AudioFormat.MP3
        assert MIME_TYPE_MAP["audio/wav"] == AudioFormat.WAV
        assert MIME_TYPE_MAP["video/mp4"] == AudioFormat.MP4

    def test_extension_mapping(self) -> None:
        """Test file extension to format mapping."""
        from audio_processor.core.models import AudioFormat
        from audio_processor.services.audio_converter import EXTENSION_MAP

        assert EXTENSION_MAP[".mp3"] == AudioFormat.MP3
        assert EXTENSION_MAP[".wav"] == AudioFormat.WAV
        assert EXTENSION_MAP[".mp4"] == AudioFormat.MP4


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
        """Test probe raises AudioProcessorError when ffprobe returns non-zero."""
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "test.wav"
        test_file.write_bytes(b"RIFF" + b"\x00" * 100)

        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stderr = "Invalid data found"
        mock_run.return_value = mock_result

        converter = AudioConverter()
        with pytest.raises(AudioProcessorError) as exc_info:
            converter.probe(test_file)
        assert "FFprobe failed" in str(exc_info.value)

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


class TestAudioConverterDetectFormat:
    """Tests for AudioConverter.detect_format method."""

    def test_detect_format_from_mime_type(self) -> None:
        """Test format detection from MIME type takes precedence."""
        from audio_processor.core.models import AudioFormat
        from audio_processor.services.audio_converter import AudioConverter

        converter = AudioConverter()
        fmt = converter.detect_format("/some/file.wav", content_type="audio/mpeg")

        assert fmt == AudioFormat.MP3

    def test_detect_format_from_extension(self) -> None:
        """Test format detection falls back to file extension."""
        from audio_processor.core.models import AudioFormat
        from audio_processor.services.audio_converter import AudioConverter

        converter = AudioConverter()
        fmt = converter.detect_format("/some/file.flac")

        assert fmt == AudioFormat.FLAC

    @patch("subprocess.run")
    def test_detect_format_from_probe_mp3(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test format detection falls through to probe for unknown extension."""
        from audio_processor.core.models import AudioFormat
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "audio.unknown"
        test_file.write_bytes(b"\x00" * 100)

        fake_probe = json.dumps(
            {
                "streams": [
                    {
                        "codec_type": "audio",
                        "codec_name": "mp3",
                        "sample_rate": "44100",
                        "channels": 2,
                        "duration": "60.0",
                    }
                ],
                "format": {"format_name": "mp3", "duration": "60.0"},
            }
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = fake_probe
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter()
        fmt = converter.detect_format(test_file)

        assert fmt == AudioFormat.MP3

    @patch("subprocess.run")
    def test_detect_format_unsupported_raises(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test detect_format raises ValidationError for unsupported format."""
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "audio.xyz"
        test_file.write_bytes(b"\x00" * 100)

        mock_run.side_effect = FileNotFoundError()

        converter = AudioConverter()
        with pytest.raises(ValidationError) as exc_info:
            converter.detect_format(test_file)
        assert "unsupported" in str(exc_info.value).lower()

    @patch("subprocess.run")
    def test_detect_format_from_probe_wav(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test format detection from probe identifies WAV via pcm codec."""
        from audio_processor.core.models import AudioFormat
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "audio.bin"
        test_file.write_bytes(b"\x00" * 100)

        fake_probe = json.dumps(
            {
                "streams": [
                    {
                        "codec_type": "audio",
                        "codec_name": "pcm_s16le",
                        "sample_rate": "44100",
                        "channels": 1,
                        "duration": "5.0",
                    }
                ],
                "format": {"format_name": "wav", "duration": "5.0"},
            }
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = fake_probe
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter()
        fmt = converter.detect_format(test_file)

        assert fmt == AudioFormat.WAV

    @patch("subprocess.run")
    def test_detect_format_from_probe_video_mp4(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test format detection from probe identifies MP4 video format via is_video path."""
        from audio_processor.core.models import AudioFormat
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "video.bin"
        test_file.write_bytes(b"\x00" * 100)

        # Use opus codec so the earlier codec checks (mp3/pcm/aac/flac/vorbis) don't match,
        # allowing the is_video branch to fire and return MP4 based on format_name.
        fake_probe = json.dumps(
            {
                "streams": [
                    {"codec_type": "video", "codec_name": "h264"},
                    {
                        "codec_type": "audio",
                        "codec_name": "opus",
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
        fmt = converter.detect_format(test_file)

        assert fmt == AudioFormat.MP4


class TestAudioConverterIsVideo:
    """Tests for AudioConverter.is_video method."""

    @patch("subprocess.run")
    def test_is_video_returns_true_for_video(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test is_video returns True for video files."""
        from audio_processor.services.audio_converter import AudioConverter

        test_file = tmp_path / "test.mp4"
        test_file.write_bytes(b"\x00" * 100)

        fake_probe = json.dumps(
            {
                "streams": [
                    {"codec_type": "video", "codec_name": "h264"},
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
        assert converter.is_video(test_file) is True

    def test_is_video_returns_false_on_error(self) -> None:
        """Test is_video returns False when probe fails."""
        from audio_processor.services.audio_converter import AudioConverter

        converter = AudioConverter()
        assert converter.is_video("/nonexistent/file.mp4") is False


class TestAudioConverterExtractAudio:
    """Tests for AudioConverter.extract_audio method."""

    @patch("subprocess.run")
    def test_extract_audio_success(self, mock_run: MagicMock, tmp_path: Path) -> None:
        """Test successful audio extraction returns output path."""
        from audio_processor.services.audio_converter import AudioConverter

        input_file = tmp_path / "video.mp4"
        input_file.write_bytes(b"\x00" * 100)
        output_file = tmp_path / "audio.wav"

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter(temp_dir=str(tmp_path))
        result = converter.extract_audio(input_file, output_path=output_file)

        assert result == output_file
        mock_run.assert_called_once()

    @patch("subprocess.run")
    def test_extract_audio_nonzero_returncode(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test extract_audio raises AudioProcessorError on failure."""
        from audio_processor.services.audio_converter import AudioConverter

        input_file = tmp_path / "video.mp4"
        input_file.write_bytes(b"\x00" * 100)

        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stderr = "Conversion error"
        mock_run.return_value = mock_result

        converter = AudioConverter(temp_dir=str(tmp_path))
        with pytest.raises(AudioProcessorError) as exc_info:
            converter.extract_audio(input_file)
        assert "extraction failed" in str(exc_info.value).lower()

    @patch("subprocess.run")
    def test_extract_audio_timeout(self, mock_run: MagicMock, tmp_path: Path) -> None:
        """Test extract_audio raises AudioProcessorError on timeout."""
        from audio_processor.services.audio_converter import AudioConverter

        input_file = tmp_path / "video.mp4"
        input_file.write_bytes(b"\x00" * 100)

        mock_run.side_effect = subprocess.TimeoutExpired(cmd="ffmpeg", timeout=300)

        converter = AudioConverter(temp_dir=str(tmp_path))
        with pytest.raises(AudioProcessorError) as exc_info:
            converter.extract_audio(input_file)
        assert "timed out" in str(exc_info.value).lower()

    @patch("subprocess.run")
    def test_extract_audio_ffmpeg_not_found(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test extract_audio raises AudioProcessorError when FFmpeg is missing."""
        from audio_processor.services.audio_converter import AudioConverter

        input_file = tmp_path / "video.mp4"
        input_file.write_bytes(b"\x00" * 100)

        mock_run.side_effect = FileNotFoundError()

        converter = AudioConverter(temp_dir=str(tmp_path))
        with pytest.raises(AudioProcessorError) as exc_info:
            converter.extract_audio(input_file)
        assert "FFmpeg not found" in str(exc_info.value)

    @patch("subprocess.run")
    def test_extract_audio_creates_temp_file_when_no_output(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test extract_audio auto-creates temp output path when none given."""
        from audio_processor.services.audio_converter import AudioConverter

        input_file = tmp_path / "video.mp4"
        input_file.write_bytes(b"\x00" * 100)

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter(temp_dir=str(tmp_path))
        result = converter.extract_audio(input_file)

        assert result.suffix == ".wav"
        assert result.parent == tmp_path


class TestAudioConverterConvertForAsr:
    """Tests for AudioConverter.convert_for_asr method."""

    @patch("subprocess.run")
    def test_convert_for_asr_success(self, mock_run: MagicMock, tmp_path: Path) -> None:
        """Test successful conversion returns output path."""
        from audio_processor.services.audio_converter import AudioConverter

        input_file = tmp_path / "audio.mp3"
        input_file.write_bytes(b"\x00" * 100)
        output_file = tmp_path / "converted.wav"

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter(temp_dir=str(tmp_path))
        result = converter.convert_for_asr(input_file, output_path=output_file)

        assert result == output_file

    @patch("subprocess.run")
    def test_convert_for_asr_nonzero_returncode(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test convert_for_asr raises AudioProcessorError on failure."""
        from audio_processor.services.audio_converter import AudioConverter

        input_file = tmp_path / "audio.mp3"
        input_file.write_bytes(b"\x00" * 100)

        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stderr = "conversion failed"
        mock_run.return_value = mock_result

        converter = AudioConverter(temp_dir=str(tmp_path))
        with pytest.raises(AudioProcessorError) as exc_info:
            converter.convert_for_asr(input_file)
        assert "conversion failed" in str(exc_info.value).lower()

    @patch("subprocess.run")
    def test_convert_for_asr_timeout(self, mock_run: MagicMock, tmp_path: Path) -> None:
        """Test convert_for_asr raises AudioProcessorError on timeout."""
        from audio_processor.services.audio_converter import AudioConverter

        input_file = tmp_path / "audio.mp3"
        input_file.write_bytes(b"\x00" * 100)

        mock_run.side_effect = subprocess.TimeoutExpired(cmd="ffmpeg", timeout=300)

        converter = AudioConverter(temp_dir=str(tmp_path))
        with pytest.raises(AudioProcessorError) as exc_info:
            converter.convert_for_asr(input_file)
        assert "timed out" in str(exc_info.value).lower()

    @patch("subprocess.run")
    def test_convert_for_asr_ffmpeg_not_found(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test convert_for_asr raises AudioProcessorError when FFmpeg missing."""
        from audio_processor.services.audio_converter import AudioConverter

        input_file = tmp_path / "audio.mp3"
        input_file.write_bytes(b"\x00" * 100)

        mock_run.side_effect = FileNotFoundError()

        converter = AudioConverter(temp_dir=str(tmp_path))
        with pytest.raises(AudioProcessorError) as exc_info:
            converter.convert_for_asr(input_file)
        assert "FFmpeg not found" in str(exc_info.value)

    @patch("subprocess.run")
    def test_convert_for_asr_auto_temp_path(
        self, mock_run: MagicMock, tmp_path: Path
    ) -> None:
        """Test convert_for_asr creates temp WAV output when none is provided."""
        from audio_processor.services.audio_converter import AudioConverter

        input_file = tmp_path / "audio.mp3"
        input_file.write_bytes(b"\x00" * 100)

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        converter = AudioConverter(temp_dir=str(tmp_path))
        result = converter.convert_for_asr(input_file)

        assert result.suffix == ".wav"
        assert result.parent == tmp_path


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


class TestQualityAssessorAssess:
    """Tests for QualityAssessor.assess method."""

    def test_assess_file_not_found(self) -> None:
        """Test assessing non-existent file."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()
        with pytest.raises(ValidationError) as exc_info:
            assessor.assess("/nonexistent/file.wav")
        assert "File not found" in str(exc_info.value)

    @patch("soundfile.read")
    def test_assess_returns_metrics_for_clean_signal(
        self, mock_sf_read: MagicMock, tmp_path: Path
    ) -> None:
        """Test assess returns AudioQualityMetrics for a clean audio signal."""
        from audio_processor.core.models import AudioQualityMetrics
        from audio_processor.services.quality_assessor import QualityAssessor

        test_file = tmp_path / "clean.wav"
        test_file.write_bytes(b"RIFF" + b"\x00" * 100)

        t = np.linspace(0, 2, 32000, dtype=np.float64)
        fake_audio = 0.3 * np.sin(2 * np.pi * 440 * t)
        mock_sf_read.return_value = (fake_audio, 16000)

        assessor = QualityAssessor()
        metrics = assessor.assess(test_file)

        assert isinstance(metrics, AudioQualityMetrics)
        assert metrics.sample_rate == 16000
        assert metrics.channels == 1
        assert metrics.duration_seconds > 0
        assert 0.0 <= metrics.quality_score <= 1.0

    @patch("soundfile.read")
    def test_assess_stereo_audio_converted_to_mono(
        self, mock_sf_read: MagicMock, tmp_path: Path
    ) -> None:
        """Test assess handles stereo audio by converting to mono."""
        from audio_processor.services.quality_assessor import QualityAssessor

        test_file = tmp_path / "stereo.wav"
        test_file.write_bytes(b"RIFF" + b"\x00" * 100)

        stereo = np.zeros((32000, 2), dtype=np.float64)
        stereo[:, 0] = 0.3
        stereo[:, 1] = -0.3
        mock_sf_read.return_value = (stereo, 16000)

        assessor = QualityAssessor()
        metrics = assessor.assess(test_file)

        assert metrics.channels == 2

    @patch("soundfile.read")
    def test_assess_raises_audio_processor_error_on_oserror(
        self, mock_sf_read: MagicMock, tmp_path: Path
    ) -> None:
        """Test assess raises AudioProcessorError when soundfile raises OSError."""
        from audio_processor.services.quality_assessor import QualityAssessor

        test_file = tmp_path / "bad.wav"
        test_file.write_bytes(b"\x00" * 100)

        mock_sf_read.side_effect = OSError("file is corrupt")

        assessor = QualityAssessor()
        with pytest.raises(AudioProcessorError) as exc_info:
            assessor.assess(test_file)
        assert "quality" in str(exc_info.value).lower()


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

    def test_warning_generation(self) -> None:
        """Test warning message generation."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()

        # Test low SNR warning
        warnings = assessor._generate_warnings(
            snr_db=5.0,
            silence_ratio=0.1,
            clipping_ratio=0.0,
            peak_amplitude=0.5,
        )
        assert any("signal-to-noise" in w.lower() for w in warnings)

        # Test high silence warning
        warnings = assessor._generate_warnings(
            snr_db=30.0,
            silence_ratio=0.7,
            clipping_ratio=0.0,
            peak_amplitude=0.5,
        )
        assert any("silence" in w.lower() for w in warnings)

        # Test clipping warning
        warnings = assessor._generate_warnings(
            snr_db=30.0,
            silence_ratio=0.1,
            clipping_ratio=0.1,
            peak_amplitude=0.99,
        )
        assert any("clipping" in w.lower() for w in warnings)

        # Test low level warning
        warnings = assessor._generate_warnings(
            snr_db=30.0,
            silence_ratio=0.1,
            clipping_ratio=0.0,
            peak_amplitude=0.05,
        )
        assert any("low audio level" in w.lower() for w in warnings)

    def test_calculate_snr_returns_float(self) -> None:
        """Test SNR calculation returns a valid float for a sine wave."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()
        t = np.linspace(0, 2, 32000, dtype=np.float64)
        audio = 0.3 * np.sin(2 * np.pi * 440 * t)

        snr = assessor._calculate_snr(audio)

        assert isinstance(snr, float)
        assert -10.0 <= snr <= 60.0

    def test_calculate_snr_silent_audio_returns_max(self) -> None:
        """Test SNR calculation returns 60.0 for all-silent audio (noise energy is zero)."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()
        # Must be at least frame_length=2048 samples for librosa to frame successfully
        audio = np.zeros(4096, dtype=np.float64)

        snr = assessor._calculate_snr(audio)

        assert snr == pytest.approx(60.0)

    def test_calculate_silence_ratio_all_silent(self) -> None:
        """Test silence ratio is 1.0 for all-silent audio."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()
        silence = np.zeros(16000, dtype=np.float64)

        ratio = assessor._calculate_silence_ratio(silence, 16000)

        assert ratio == 1.0

    def test_calculate_silence_ratio_loud_signal(self) -> None:
        """Test silence ratio is near zero for a loud sustained signal."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()
        t = np.linspace(0, 2, 32000, dtype=np.float64)
        audio = 0.8 * np.sin(2 * np.pi * 440 * t)

        ratio = assessor._calculate_silence_ratio(audio, 16000)

        assert ratio < 0.1

    def test_calculate_clipping_ratio_no_clipping(self) -> None:
        """Test clipping ratio is 0.0 for a well-within-range signal."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()
        audio = np.full(1000, 0.5, dtype=np.float64)

        ratio = assessor._calculate_clipping_ratio(audio)

        assert ratio == 0.0

    def test_calculate_clipping_ratio_fully_clipped(self) -> None:
        """Test clipping ratio is 1.0 when all samples are at full scale."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()
        audio = np.ones(1000, dtype=np.float64)

        ratio = assessor._calculate_clipping_ratio(audio)

        assert ratio == 1.0

    def test_calculate_clipping_ratio_empty(self) -> None:
        """Test clipping ratio returns 0.0 for empty audio."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()
        audio = np.array([], dtype=np.float64)

        ratio = assessor._calculate_clipping_ratio(audio)

        assert ratio == 0.0

    def test_calculate_rms_db_silence(self) -> None:
        """Test RMS dB returns silence floor for all-zero audio."""
        from audio_processor.services.quality_assessor import QualityAssessor

        assessor = QualityAssessor()
        audio = np.zeros(1000, dtype=np.float64)

        rms_db = assessor._calculate_rms_db(audio)

        assert rms_db == -96.0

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

    @patch("soundfile.read")
    def test_load_audio_falls_back_to_librosa(
        self, mock_sf_read: MagicMock, tmp_path: Path
    ) -> None:
        """Test _load_audio falls back to librosa when soundfile raises RuntimeError."""
        from audio_processor.services.quality_assessor import QualityAssessor

        test_file = tmp_path / "audio.mp3"
        test_file.write_bytes(b"\x00" * 100)

        mock_sf_read.side_effect = RuntimeError("unsupported format")
        fake_audio = np.zeros(16000, dtype=np.float32)

        with patch(
            "audio_processor.services.quality_assessor.librosa.load",
            return_value=(fake_audio, 16000),
        ):
            assessor = QualityAssessor()
            audio, sr = assessor._load_audio(test_file)

        assert sr == 16000
        assert len(audio) == 16000

    @patch("soundfile.read")
    def test_load_audio_librosa_transpose_stereo(
        self, mock_sf_read: MagicMock, tmp_path: Path
    ) -> None:
        """Test _load_audio transposes librosa stereo output from [ch, samples] to [samples, ch]."""
        from audio_processor.services.quality_assessor import QualityAssessor

        test_file = tmp_path / "stereo.mp3"
        test_file.write_bytes(b"\x00" * 100)

        mock_sf_read.side_effect = RuntimeError("unsupported")
        # librosa returns shape [channels, samples] for stereo
        fake_audio = np.zeros((2, 16000), dtype=np.float32)

        with patch(
            "audio_processor.services.quality_assessor.librosa.load",
            return_value=(fake_audio, 16000),
        ):
            assessor = QualityAssessor()
            audio, _sr = assessor._load_audio(test_file)

        # After transpose, shape should be [samples, channels]
        assert audio.shape == (16000, 2)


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


