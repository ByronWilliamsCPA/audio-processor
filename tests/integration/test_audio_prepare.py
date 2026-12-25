"""Audio preparation run against the real ffmpeg and ffprobe."""

from __future__ import annotations

import hashlib
import shutil
from typing import TYPE_CHECKING

import numpy as np
import pytest
import soundfile as sf

from audio_processor.core.config import settings
from audio_processor.core.exceptions import AudioProcessorError, ValidationError
from audio_processor.services import audio_converter
from audio_processor.services.audio_converter import SUPPORTED_SUFFIXES

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from audio_processor.services.audio_converter import AudioConverter

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
        reason="ffmpeg and ffprobe are not installed",
    ),
]

# One encoder per accepted extension.
ENCODERS = {
    ".aac": "aac",
    ".avi": "libmp3lame",
    ".flac": "flac",
    ".m4a": "aac",
    ".mkv": "aac",
    ".mov": "aac",
    ".mp3": "libmp3lame",
    ".mp4": "aac",
    ".ogg": "libvorbis",
    ".opus": "libopus",
    ".wav": "pcm_s16le",
    ".webm": "libopus",
    ".wma": "wmav2",
}
TONE = ("-f", "lavfi", "-i", "sine=frequency=440:duration=3")
BLACK = ("-f", "lavfi", "-i", "color=c=black:s=64x64:r=10:d=20")


def _onsets(path: Path) -> list[float]:
    """Return the times at which loud sound starts in an audio file."""
    samples, rate = sf.read(path)
    loud = np.flatnonzero(np.abs(samples) > 0.2)
    starts = loud[np.r_[True, np.diff(loud) > rate // 2]]
    return [float(start / rate) for start in starts]


def _beeps(*starts: int) -> str:
    """Build a lavfi source that is silent except for 0.2 s beeps."""
    windows = "+".join(rf"between(t\,{s}\,{s}.2)" for s in starts)
    return rf"aevalsrc=if({windows}\,0.8*sin(2*PI*1000*t)\,0):s=48000"


class TestPreparedFile:
    """The file that goes to the vendor."""

    def test_is_16k_mono_s16_flac_with_digest_and_duration(
        self, make_media: Callable[..., Path], converter: AudioConverter, work_dir: Path
    ) -> None:
        source = make_media("in.mp3", *TONE, "-ac", "2", "-ar", "44100")

        prepared = converter.prepare(source)

        info = sf.info(prepared.path)
        assert (info.format, info.subtype) == ("FLAC", "PCM_16")
        assert (info.samplerate, info.channels) == (16000, 1)
        assert (prepared.sample_rate, prepared.channels) == (16000, 1)
        assert prepared.path.parent == work_dir
        assert prepared.duration_seconds == pytest.approx(3.0, abs=0.1)
        assert prepared.size_bytes == prepared.path.stat().st_size
        assert prepared.sha256 == hashlib.sha256(prepared.path.read_bytes()).hexdigest()
        prepared.path.unlink()

    def test_same_source_gives_the_same_bytes(
        self, make_media: Callable[..., Path], converter: AudioConverter
    ) -> None:
        source = make_media("in.m4a", *TONE, "-metadata", "title=Board meeting")

        first = converter.prepare(source)
        second = converter.prepare(source)

        assert first.sha256 == second.sha256
        assert b"Board meeting" not in first.path.read_bytes()
        first.path.unlink()
        second.path.unlink()

    def test_every_accepted_extension_has_an_encoder_here(self) -> None:
        assert set(ENCODERS) == SUPPORTED_SUFFIXES

    @pytest.mark.parametrize("suffix", sorted(ENCODERS))
    def test_accepted_containers_still_work(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        suffix: str,
    ) -> None:
        source = make_media(f"in{suffix}", *TONE, "-c:a", ENCODERS[suffix])

        converter.validate_file(source)
        prepared = converter.prepare(source)

        assert prepared.duration_seconds == pytest.approx(3.0, abs=0.1)
        prepared.path.unlink()

    def test_explicit_output_path(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        tmp_path: Path,
    ) -> None:
        source = make_media("in.wav", *TONE)

        prepared = converter.prepare(source, tmp_path / "out.flac")

        assert prepared.path == tmp_path / "out.flac"

    def test_output_may_not_overwrite_the_source(
        self, make_media: Callable[..., Path], converter: AudioConverter
    ) -> None:
        source = make_media("in.flac", *TONE)
        before = source.read_bytes()

        with pytest.raises(ValidationError):
            converter.prepare(source, source)

        assert source.read_bytes() == before


class TestTimeline:
    """Times in the prepared audio are times in the source."""

    @pytest.mark.parametrize(
        ("suffix", "codecs"),
        [
            (".mp4", ("mpeg4", "aac")),
            (".mov", ("mpeg4", "aac")),
            (".mkv", ("mpeg4", "aac")),
            (".webm", ("libvpx", "libopus")),
        ],
    )
    def test_late_audio_track_keeps_its_position(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        suffix: str,
        codecs: tuple[str, str],
    ) -> None:
        # The audio track starts at 5 s; its beep is at 1 s into the track.
        source = make_media(
            f"late{suffix}",
            *BLACK,
            "-itsoffset",
            "5",
            "-f",
            "lavfi",
            "-i",
            _beeps(1) + ":d=10",
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-c:v",
            codecs[0],
            "-c:a",
            codecs[1],
        )

        prepared = converter.prepare(source)

        assert _onsets(prepared.path) == pytest.approx([6.0], abs=0.05)
        assert prepared.duration_seconds == pytest.approx(15.0, abs=0.1)
        prepared.path.unlink()

    def test_gap_in_the_track_is_filled(
        self, make_media: Callable[..., Path], converter: AudioConverter
    ) -> None:
        # Beeps at 1 s and 3 s, then 4 s are added to every time after 2 s.
        source = make_media(
            "gap.mka",
            "-f",
            "lavfi",
            "-i",
            _beeps(1, 3) + ":d=4",
            "-af",
            r"asetpts=PTS+gte(T\,2)*4/TB",
            "-c:a",
            "pcm_s16le",
        )

        prepared = converter.prepare(source)

        assert _onsets(prepared.path) == pytest.approx([1.0, 7.0], abs=0.05)
        prepared.path.unlink()

    def test_gap_too_large_to_fill_fails_instead_of_shifting_times(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        source = make_media(
            "gap.mka",
            *TONE,
            "-af",
            r"asetpts=PTS+gte(T\,2)*600/TB",
            "-c:a",
            "pcm_s16le",
        )
        ordinary = make_media("ok.wav", *TONE)
        monkeypatch.setattr(audio_converter, "MAX_ALLOC_BYTES", 8 * 1024 * 1024)
        converter.prepare(ordinary).path.unlink()  # The cap alone breaks nothing.

        with pytest.raises(AudioProcessorError, match="gap"):
            converter.prepare(source)


def _joined(
    make_media: Callable[..., Path],
    target: Path,
    parts: list[tuple[int, int]],
    copies: int = 1,
) -> Path:
    """Join one-format MP3 pieces so that the format changes part way through.

    Args:
        make_media (Callable[..., Path]): Media generator.
        target (Path): File to write.
        parts (list[tuple[int, int]]): Sample rate and channels of each piece.
        copies (int): How many times to repeat the whole sequence.

    Returns:
        Path: The joined file.
    """
    pieces = [
        make_media(
            f"part{index}.mp3",
            *TONE,
            "-ar",
            str(rate),
            "-ac",
            str(channels),
            "-write_xing",
            "0",
            "-id3v2_version",
            "0",
        ).read_bytes()
        for index, (rate, channels) in enumerate(parts)
    ]
    target.write_bytes(b"".join(pieces) * copies)
    return target


class TestFormatChangeMidStream:
    """A channel or sample rate change must not move later times."""

    @pytest.mark.parametrize(
        "parts",
        [
            [(44100, 1), (44100, 2)],
            [(44100, 1), (22050, 1)],
            [(44100, 2), (44100, 1), (44100, 2)],
        ],
        ids=["channels", "rate", "back-and-forth"],
    )
    def test_adds_no_silence(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        tmp_path: Path,
        parts: list[tuple[int, int]],
    ) -> None:
        source = _joined(make_media, tmp_path / "joined.mp3", parts)

        prepared = converter.prepare(source)

        assert prepared.duration_seconds == pytest.approx(3.0 * len(parts), abs=0.3)
        samples, rate = sf.read(prepared.path)
        tenth = rate // 10
        levels = [
            np.abs(samples[start : start + tenth]).max()
            for start in range(0, len(samples) - tenth, tenth)
        ]
        assert min(levels) > 0.02  # the tone never stops
        prepared.path.unlink()

    def test_repeated_timestamps_cannot_fill_the_disk(
        self,
        ffmpeg: Callable[..., bytes],
        converter: AudioConverter,
        tmp_path: Path,
    ) -> None:
        # Every packet claims time 0, so a limit on duration never triggers.
        source = tmp_path / "stuck.mka"
        ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "sine=duration=60",
            "-c:a",
            "libopus",
            "-bsf:a",
            "setts=pts=0:dts=0",
            str(source),
        )

        with pytest.raises(ValidationError) as caught:
            converter._write_flac(
                source, tmp_path / "out.flac", limit_seconds=2, timeout_seconds=30
            )

        assert caught.value.error_code == "FILE_TOO_LARGE"

    def test_jump_past_the_limit_is_not_silently_cut_off(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        tmp_path: Path,
    ) -> None:
        # Two seconds of audio, then timestamps jump ten seconds ahead.
        source = make_media(
            "jump.mka",
            *TONE,
            "-af",
            r"asetpts=PTS+gte(T\,2)*10/TB",
            "-c:a",
            "pcm_s16le",
        )
        output = tmp_path / "out.flac"

        converter._write_flac(source, output, limit_seconds=5, timeout_seconds=30)

        # Filled up to the limit, so the caller's duration check refuses it.
        assert sf.info(output).duration == pytest.approx(5.0, abs=0.1)


class TestMissingDuration:
    """WebM written to a pipe, as browsers record it, states no duration."""

    def test_is_measured_and_accepted(
        self,
        ffmpeg: Callable[..., bytes],
        converter: AudioConverter,
        tmp_path: Path,
    ) -> None:
        source = tmp_path / "browser.webm"
        source.write_bytes(
            ffmpeg(
                "-f",
                "lavfi",
                "-i",
                "sine=duration=20",
                "-c:a",
                "libopus",
                "-f",
                "webm",
                "pipe:1",
            )
        )

        info = converter.validate_file(source)
        prepared = converter.prepare(source)

        assert info.duration_seconds == pytest.approx(20.0, abs=0.1)
        assert prepared.duration_seconds == pytest.approx(20.0, abs=0.1)
        prepared.path.unlink()


class TestVideoDetection:
    """Cover art is not a video track."""

    def test_cover_art_is_not_video(
        self, make_media: Callable[..., Path], converter: AudioConverter
    ) -> None:
        cover = make_media(
            "cover.png", "-f", "lavfi", "-i", "color=c=red:s=64x64", "-frames:v", "1"
        )
        tagged = make_media(
            "tagged.mp3",
            *TONE,
            "-i",
            str(cover),
            "-map",
            "0",
            "-map",
            "1",
            "-c:v",
            "copy",
            "-disposition:v",
            "attached_pic",
        )

        assert converter.probe(tagged).is_video is False

    def test_video_with_sound_is_video(
        self, make_media: Callable[..., Path], converter: AudioConverter
    ) -> None:
        source = make_media("v.mp4", *BLACK, *TONE, "-c:v", "mpeg4", "-c:a", "aac")

        assert converter.probe(source).is_video is True


def _assert_rejected(
    converter: AudioConverter, source: Path, code: str, tmp_path: Path
) -> None:
    """Check that both entry points refuse a file without naming server paths."""
    for attempt in (converter.validate_file, converter.prepare):
        with pytest.raises(ValidationError) as caught:
            attempt(source)
        assert caught.value.error_code == code
        assert str(tmp_path) not in str(caught.value)


class TestRejectedInput:
    """Bad uploads are the client's error, with a code and no server details."""

    @pytest.mark.parametrize("name", ["text.mp3", "noise.wav", "truncated.mp4"])
    def test_unreadable_file(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        tmp_path: Path,
        name: str,
    ) -> None:
        source = tmp_path / name
        if name == "text.mp3":
            source.write_text("this is not audio\n" * 20)
        elif name == "noise.wav":
            source.write_bytes(np.random.default_rng(0).bytes(5000))
        else:
            whole = make_media("whole.mp4", *TONE, "-c:a", "aac")
            source.write_bytes(whole.read_bytes()[:2000])

        _assert_rejected(converter, source, "INVALID_FILE_TYPE", tmp_path)

    def test_video_without_audio(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        tmp_path: Path,
    ) -> None:
        source = make_media("mute.mp4", *BLACK, "-c:v", "mpeg4")

        _assert_rejected(converter, source, "INVALID_FILE_TYPE", tmp_path)

    @pytest.mark.parametrize("seconds", ["0", "0.5"])
    def test_too_short(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        tmp_path: Path,
        seconds: str,
    ) -> None:
        source = make_media(
            "short.wav", "-f", "lavfi", "-i", "sine=duration=1", "-t", seconds
        )

        _assert_rejected(converter, source, "FILE_TOO_SHORT", tmp_path)

    def test_too_long(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "audio_max_duration_hours", 2 / 3600)
        source = make_media("long.wav", *TONE)

        _assert_rejected(converter, source, "FILE_TOO_LARGE", tmp_path)

    def test_too_many_bytes(
        self, make_media: Callable[..., Path], converter: AudioConverter
    ) -> None:
        source = make_media("in.wav", *TONE)

        with pytest.raises(ValidationError) as caught:
            converter.validate_file(source, max_size_bytes=10)

        assert caught.value.error_code == "FILE_TOO_LARGE"


class TestFailedConversion:
    """A failed or stopped conversion leaves no file and leaks nothing."""

    def test_ffmpeg_error(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        tmp_path: Path,
    ) -> None:
        source = make_media("in.wav", *TONE)
        converter.target_channels = 99  # ffmpeg has no such layout

        with pytest.raises(AudioProcessorError) as caught:
            converter.prepare(source)

        assert str(caught.value) == "Audio conversion failed"
        assert str(tmp_path) not in str(caught.value)

    def test_timeout(
        self, make_media: Callable[..., Path], converter: AudioConverter
    ) -> None:
        source = make_media("in.wav", *TONE)

        with pytest.raises(AudioProcessorError, match="timed out"):
            converter.prepare(source, timeout_seconds=0.001)
