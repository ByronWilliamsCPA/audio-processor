"""Command construction and error handling of AudioConverter.prepare.

These run without ffmpeg installed: ``subprocess.run`` is replaced by a
stand-in that answers in the shapes ffprobe and ffmpeg use. What the real
programs do with those commands is covered in tests/integration.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pytest
import soundfile as sf

from audio_processor.core.exceptions import AudioProcessorError
from audio_processor.services import audio_converter
from audio_processor.services.audio_converter import AudioConverter

if TYPE_CHECKING:
    from collections.abc import Iterator

# Lines of "ffprobe -hide_banner -decoders", copied from FFmpeg 7.1.
DECODERS = """Decoders:
 V..... = Video
 A..... = Audio
 S..... = Subtitle
 .....D = Supports direct rendering method 1
 ------
 VFS..D h264                 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10
 VF...D png                  PNG (Portable Network Graphics) image
 V....D librsvg              Librsvg rasterizer (codec svg)
 A....D aac                  AAC (Advanced Audio Coding)
 A....D mp3float             MP3 (MPEG audio layer 3) (codec mp3)
 S..... pgssub               HDMV Presentation Graphic Stream subtitles (codec hdmv_pgs_subtitle)
"""


@pytest.fixture(autouse=True)
def _no_cached_decoder_lists() -> Iterator[None]:
    """Keep the stand-in's decoder lists out of other tests, and theirs out."""
    audio_converter._decoder_lists.cache_clear()
    yield
    audio_converter._decoder_lists.cache_clear()


class FakeTools:
    """Stand-in for ffprobe and ffmpeg that records every command."""

    def __init__(self, *, ffmpeg_code: int = 0, stderr: str = "") -> None:
        """Choose how the conversion ends.

        Args:
            ffmpeg_code (int): Exit status of the conversion.
            stderr (str): Error output of the conversion.
        """
        self.commands: list[list[str]] = []
        self.listings = 0
        self.ffmpeg_code = ffmpeg_code
        self.stderr = stderr

    def __call__(
        self, command: list[str], **_options: object
    ) -> subprocess.CompletedProcess[str]:
        """Answer one command.

        Args:
            command (list[str]): Program and arguments.

        Returns:
            subprocess.CompletedProcess[str]: The canned result.
        """
        if command == list(audio_converter.LIST_DECODERS_COMMAND):
            self.listings += 1
            return subprocess.CompletedProcess(command, 0, DECODERS, "")
        self.commands.append(command)
        if command[0] == "ffprobe":
            # The source states no duration; the FLAC written from it does.
            prepared = command[-1].endswith(".flac")
            stream = {
                "codec_type": "audio",
                "codec_name": "flac" if prepared else "opus",
                "sample_rate": "16000" if prepared else "48000",
                "channels": 1,
                "disposition": {"attached_pic": 0},
            }
            duration = {"duration": "3.000000"} if prepared else {}
            report = {"streams": [stream], "format": {"format_name": "x", **duration}}
            return subprocess.CompletedProcess(command, 0, json.dumps(report), "")
        progress = "out_time_us=3000000\nprogress=end\n"
        if command[-1] == "-":  # the duration measurement writes nothing
            return subprocess.CompletedProcess(command, 0, progress, "")
        output = Path(command[-1].removeprefix("file:"))
        sf.write(output, np.zeros(48000), 16000, format="FLAC", subtype="PCM_16")
        return subprocess.CompletedProcess(
            command, self.ffmpeg_code, progress, self.stderr
        )


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """An input file; its contents are never read by the stand-in."""
    path = tmp_path / "input.webm"
    path.write_bytes(b"input")
    return path


def _prepare_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "work"
    directory.mkdir()
    return directory


def test_prepare_describes_the_flac_it_wrote(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = FakeTools()
    monkeypatch.setattr(audio_converter.subprocess, "run", tools)

    prepared = AudioConverter(temp_dir=str(_prepare_dir(tmp_path))).prepare(source)

    assert prepared.sha256 == hashlib.sha256(prepared.path.read_bytes()).hexdigest()
    assert prepared.size_bytes == prepared.path.stat().st_size
    assert prepared.duration_seconds == 3.0
    assert (prepared.sample_rate, prepared.channels) == (16000, 1)


def test_every_command_restricts_what_it_may_read(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = FakeTools()
    monkeypatch.setattr(audio_converter.subprocess, "run", tools)

    AudioConverter(temp_dir=str(_prepare_dir(tmp_path))).prepare(source)

    # Probe, duration measurement, decoding, timeline fill and probe of the
    # result.
    assert [command[0] for command in tools.commands] == [
        "ffprobe",
        "ffmpeg",
        "ffmpeg",
        "ffmpeg",
        "ffprobe",
    ]
    for command in tools.commands:
        before = command[: command.index("-i")] if "-i" in command else command[:-1]
        assert before[before.index("-protocol_whitelist") + 1] == "file"
        demuxers = before[before.index("-format_whitelist") + 1].split(",")
        assert not {"hls", "concat", "dash", "concatf"} & set(demuxers)
        read = command[command.index("-i") + 1] if "-i" in command else command[-1]
        assert read.startswith("file:")


def _values(command: list[str], option: str) -> list[str]:
    return command[command.index(option) + 1].split(",")


def test_every_command_limits_which_decoders_get_data(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = FakeTools()
    monkeypatch.setattr(audio_converter.subprocess, "run", tools)
    converter = AudioConverter(temp_dir=str(_prepare_dir(tmp_path)))

    converter.prepare(source)
    converter.prepare(source)

    assert tools.listings == 1  # once per process, not once per command
    media = ["h264", "png", "aac", "mp3float"]  # no librsvg, no pgssub
    every = ["h264", "png", "librsvg", "aac", "mp3float", "pgssub"]
    for command in tools.commands:
        filling = command[command.index("-format_whitelist") + 1] == "nut"
        expected = ["pcm_s16le"] if filling else media
        assert _values(command, "-codec_whitelist") == expected
        if command[0] == "ffmpeg":
            # ffmpeg never needs a second, wider list.
            assert not [a for a in command if a.startswith("-codec_whitelist:")]
            continue
        # ffprobe opens one decoder per stream and fails if one is refused.
        assert _values(command, "-codec_whitelist:") == every
        # A later list wins, so the strict one has to come first.
        assert command.index("-codec_whitelist") < command.index("-codec_whitelist:")
        # Either of these would decode with the complete list.
        assert not {"-show_frames", "-count_frames"} & set(command)


@pytest.mark.parametrize(
    ("returncode", "listing"),
    [(1, DECODERS), (0, ""), (0, "Decoders:\n ------\n A....D aac  AAC\n")],
    ids=["ffprobe-fails", "no-table", "no-video-decoder"],
)
def test_no_upload_is_read_without_the_decoder_lists(
    source: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    returncode: int,
    listing: str,
) -> None:
    commands: list[list[str]] = []

    def run(command: list[str], **_options: object) -> object:
        commands.append(command)
        return subprocess.CompletedProcess(command, returncode, listing, "")

    monkeypatch.setattr(audio_converter.subprocess, "run", run)
    converter = AudioConverter(temp_dir=str(_prepare_dir(tmp_path)))

    for _ in range(2):  # a failure is not remembered
        with pytest.raises(AudioProcessorError, match="list the decoders"):
            converter.probe(source)

    assert commands == [list(audio_converter.LIST_DECODERS_COMMAND)] * 2


@pytest.mark.parametrize(
    ("tools", "message"),
    [
        (FakeTools(ffmpeg_code=1, stderr="/srv/x: boom"), "Audio conversion failed"),
        (
            FakeTools(stderr="[SWR] Failed to compensate for timestamp delta"),
            "a timestamp gap is too large to fill",
        ),
    ],
)
def test_failed_conversion_leaves_no_file(
    source: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tools: FakeTools,
    message: str,
) -> None:
    monkeypatch.setattr(audio_converter.subprocess, "run", tools)
    work = _prepare_dir(tmp_path)
    converter = AudioConverter(temp_dir=str(work))

    with pytest.raises(AudioProcessorError, match=message) as caught:
        converter.prepare(source)

    assert "/srv/x" not in str(caught.value)
    assert list(work.iterdir()) == []


def test_missing_ffmpeg_is_named(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = FakeTools()

    def run(command: list[str], **options: object) -> object:
        if command[0] == "ffmpeg":
            raise FileNotFoundError
        return tools(command, **options)

    monkeypatch.setattr(audio_converter.subprocess, "run", run)
    converter = AudioConverter(temp_dir=str(_prepare_dir(tmp_path)))

    with pytest.raises(AudioProcessorError, match="FFmpeg not found"):
        converter.prepare(source)
