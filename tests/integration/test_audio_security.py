"""Uploaded playlists must not make ffmpeg read other files on the server.

A playlist names other files. If ffmpeg follows it, a caller can have any
media file the service can read transcribed and returned to them. These tests
build such uploads against a second tone file that stands in for someone
else's recording.
"""

from __future__ import annotations

import shutil
import socket
import subprocess
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from audio_processor.api import app
from audio_processor.core.exceptions import AudioProcessorError, ValidationError
from audio_processor.services import audio_converter

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from audio_processor.services.audio_converter import AudioConverter

pytestmark = [
    pytest.mark.integration,
    pytest.mark.security,
    pytest.mark.skipif(
        not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
        reason="ffmpeg and ffprobe are not installed",
    ),
]

ATTACKS = [
    "hls_to_ts.m3u8",
    "hls_to_mp3.m3u8",
    "hls_named.mp3",
    "concat_absolute.mp3",
    "concat_relative.mp3",
    "concat_parent.wav",
]


def _hls(target: Path) -> str:
    return f"#EXTM3U\n#EXT-X-TARGETDURATION:3\n#EXTINF:3.0,\n{target}\n#EXT-X-ENDLIST\n"


def _concat(target: str) -> str:
    return f"ffconcat version 1.0\nfile '{target}'\nduration 3\n"


@pytest.fixture
def attacks(make_media: Callable[..., Path], tmp_path: Path) -> dict[str, Path]:
    """Build each hostile upload next to the file it tries to read.

    Args:
        make_media (Callable[..., Path]): Media generator.
        tmp_path (Path): Test directory.

    Returns:
        dict[str, Path]: Attack name to file.
    """
    tone = ("-f", "lavfi", "-i", "sine=duration=3")
    secret_ts = make_media("secret.ts", *tone, "-c:a", "aac")
    secret_mp3 = make_media("secret.mp3", *tone)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    shutil.copy(secret_mp3, uploads / "sibling.mp3")
    contents = {
        "hls_to_ts.m3u8": _hls(secret_ts),
        "hls_to_mp3.m3u8": _hls(secret_mp3),
        "hls_named.mp3": _hls(secret_ts),
        "concat_absolute.mp3": _concat(str(secret_mp3)),
        "concat_relative.mp3": _concat("sibling.mp3"),
        "concat_parent.wav": _concat("../media/secret.mp3"),
    }
    assert sorted(contents) == sorted(ATTACKS)
    for name, text in contents.items():
        (uploads / name).write_text(text)
    return {name: uploads / name for name in contents}


# ffmpeg itself refuses absolute paths in a concat list, but not relative ones.
@pytest.mark.parametrize("name", ["hls_to_ts.m3u8", "concat_relative.mp3"])
def test_the_attack_is_real_without_the_restrictions(
    attacks: dict[str, Path], ffmpeg: Callable[..., bytes], name: str
) -> None:
    """Plain ffmpeg follows the playlist and returns the other file's audio."""
    samples = ffmpeg("-i", str(attacks[name]), "-f", "s16le", "-ac", "1", "pipe:1")

    assert len(samples) > 2 * 44100  # seconds of audio from a text file


@pytest.mark.parametrize("name", ATTACKS)
def test_services_refuse_the_upload(
    attacks: dict[str, Path], converter: AudioConverter, tmp_path: Path, name: str
) -> None:
    for attempt in (converter.probe, converter.validate_file, converter.prepare):
        with pytest.raises(ValidationError) as caught:
            attempt(attacks[name])
        assert caught.value.error_code == "INVALID_FILE_TYPE"
        assert str(tmp_path) not in str(caught.value)


@pytest.mark.parametrize("name", ATTACKS)
def test_conversion_refuses_even_without_the_probe(
    attacks: dict[str, Path], converter: AudioConverter, tmp_path: Path, name: str
) -> None:
    """The ffmpeg command is restricted itself, not only guarded by ffprobe."""
    with pytest.raises(AudioProcessorError):
        converter._write_flac(
            attacks[name],
            tmp_path / "out.flac",
            limit_seconds=60,
            timeout_seconds=30,
        )

    assert not (tmp_path / "out.flac").exists()


@pytest.mark.parametrize("name", ATTACKS)
def test_api_refuses_the_upload(
    attacks: dict[str, Path], work_dir: Path, name: str
) -> None:
    client = TestClient(app)
    with attacks[name].open("rb") as handle:
        response = client.post("/api/v1/process", files={"file": (name, handle)})

    assert response.status_code == 400, response.text
    assert str(work_dir) not in response.text


def test_a_playlist_cannot_make_the_server_open_a_connection(
    converter: AudioConverter, tmp_path: Path
) -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.settimeout(0)
        upload = tmp_path / "remote.m3u8"
        upload.write_text(_hls(f"http://127.0.0.1:{server.getsockname()[1]}/x.ts"))

        with pytest.raises(ValidationError):
            converter.prepare(upload)

        with pytest.raises(BlockingIOError):
            server.accept()  # nothing ever connected


def test_every_media_command_restricts_its_input(
    ffmpeg: Callable[..., bytes],
    converter: AudioConverter,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Probe, duration measurement, conversion and output probe all do."""
    # WebM from a pipe states no duration, so the measuring pass runs too.
    source = tmp_path / "browser.webm"
    source.write_bytes(
        ffmpeg("-f", "lavfi", "-i", "sine=duration=3", "-f", "webm", "pipe:1")
    )
    commands: list[list[str]] = []
    run = subprocess.run

    def record(command: list[str], **options: object) -> object:
        commands.append(command)
        return run(command, **options)  # type: ignore[call-overload]

    monkeypatch.setattr(audio_converter.subprocess, "run", record)

    converter.validate_file(source)
    converter.prepare(source).path.unlink()

    # The listing of decoders reads no file.
    listing = list(audio_converter.LIST_DECODERS_COMMAND)
    commands = [command for command in commands if command != listing]
    assert {command[0] for command in commands} == {"ffmpeg", "ffprobe"}
    assert len(commands) >= 6
    for command in commands:
        options = command[: command.index("-i")] if "-i" in command else command[:-1]
        protocols = options[options.index("-protocol_whitelist") + 1]
        demuxers = options[options.index("-format_whitelist") + 1].split(",")
        assert protocols == "file"
        assert not {"hls", "concat", "dash", "concatf"} & set(demuxers)
        decoders = options[options.index("-codec_whitelist") + 1].split(",")
        assert not {"librsvg", "pgssub", "xbm"} & set(decoders)
        source_argument = (
            command[command.index("-i") + 1] if "-i" in command else command[-1]
        )
        assert source_argument.startswith("file:")
