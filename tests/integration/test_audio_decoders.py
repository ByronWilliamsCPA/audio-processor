"""Uploads must not choose which decoders are handed their packets.

An APE tag at the end of an AAC file adds a "cover picture" in any picture
format, chosen by a file name inside the tag, and a Matroska file can name a
bitmap subtitle codec. ffprobe and ffmpeg decode such streams while they look at
a file. For SVG that meant librsvg and libxml2 parsed the upload.

A picture or subtitle stream has a size only if its decoder was handed data, so
the hostile uploads here state a size of 123x45 and the tests look for it in
what the service's own commands report.

The second half checks that the restriction changes nothing for real
recordings and videos: same verdict, same properties, same prepared bytes.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import struct
import subprocess
import uuid
from typing import TYPE_CHECKING

import pytest

from audio_processor.services import audio_converter
from audio_processor.services.audio_converter import SUPPORTED_SUFFIXES
from tests.integration.test_audio_prepare import _beeps, _onsets

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from audio_processor.services.audio_converter import AudioConverter, AudioInfo

pytestmark = [
    pytest.mark.integration,
    pytest.mark.security,
    pytest.mark.skipif(
        not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
        reason="ffmpeg and ffprobe are not installed",
    ),
]

# Kept from before any test replaces subprocess.run.
_RUN = subprocess.run

TONE = ("-f", "lavfi", "-i", "sine=frequency=440:duration=3")
MOVING = ("-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=3")
STILL = ("-f", "lavfi", "-i", "testsrc=size=32x32", "-frames:v", "1")

# A picture or subtitle of this size, for the decoders to report.
WIDTH, HEIGHT = 123, 45


def _ape_picture(file_name: str, data: bytes) -> bytes:
    """Build an APEv2 tag that holds one picture.

    Args:
        file_name (str): Name stored with the picture. FFmpeg takes the codec
            from its extension.
        data (bytes): The picture.

    Returns:
        bytes: The tag, to be appended to an ADTS file.
    """
    value = file_name.encode() + b"\0" + data
    binary_item = 1 << 1
    item = struct.pack("<II", len(value), binary_item) + b"Cover Art (Front)\0"
    item += value
    footer = struct.pack("<IIII", 2000, len(item) + 32, 1, 0)
    return item + b"APETAGEX" + footer + bytes(8)


def _asf_picture(media: bytes, mime: str, data: bytes) -> bytes:
    """Add a WM/Picture to an ASF file, which ffmpeg cannot write.

    Args:
        media (bytes): A WMA file.
        mime (str): MIME type of the picture.
        data (bytes): The picture.

    Returns:
        bytes: The file with an extended content description object.
    """

    def wide(text: str) -> bytes:
        return (text + "\0").encode("utf-16le")

    picture = struct.pack("<BI", 3, len(data)) + wide(mime) + wide("") + data
    name = wide("WM/Picture")
    item = struct.pack("<H", len(name)) + name
    item += struct.pack("<HH", 1, len(picture)) + picture
    guid = uuid.UUID("D2D0A440-E307-11D2-97F0-00A0C95EA850").bytes_le
    body = struct.pack("<H", 1) + item
    added = guid + struct.pack("<Q", 24 + len(body)) + body
    size, count = struct.unpack("<QI", media[16:28])
    header = media[:16] + struct.pack("<QI", size + len(added), count + 1)
    return header + media[28:size] + added + media[size:]


def _pictures() -> dict[str, bytes]:
    """Return pictures of the telltale size, by file name extension."""
    size = f'width="{WIDTH}" height="{HEIGHT}"'
    xbm_bytes = ",".join(["0x00"] * ((WIDTH + 7) // 8 * HEIGHT))
    return {
        "svg": f'<svg xmlns="http://www.w3.org/2000/svg" {size}/>'.encode(),
        "ppm": f"P6\n{WIDTH} {HEIGHT}\n255\n".encode() + bytes(WIDTH * HEIGHT * 3),
        "xbm": (
            f"#define x_width {WIDTH}\n#define x_height {HEIGHT}\n"
            f"static char x_bits[] = {{{xbm_bytes}}};\n"
        ).encode(),
    }


def _pgs_subtitles(
    make_media: Callable[..., Path],
    tmp_path: Path,
    inputs: tuple[str, ...],
    codecs: tuple[str, ...] = (),
) -> Path:
    """Build a Matroska file with a bitmap (PGS) subtitle track.

    ffmpeg has no PGS encoder, so a text track is written and then renamed, and
    its text replaced by the segment that states the picture size.

    Args:
        make_media (Callable[..., Path]): Media generator.
        tmp_path (Path): Test directory.
        inputs (tuple[str, ...]): ffmpeg inputs for the other tracks.
        codecs (tuple[str, ...]): ffmpeg encoder options for those tracks.

    Returns:
        Path: The file.
    """
    placeholder = "A" * 14
    text = tmp_path / "subtitles.srt"
    text.write_text(f"1\n00:00:00,500 --> 00:00:02,000\n{placeholder}\n")
    path = make_media("pgs.mkv", *inputs, "-i", str(text), *codecs, "-c:s", "srt")
    segment = b"\x16\x00\x0b" + struct.pack(">HH", WIDTH, HEIGHT)
    segment += b"\x10\x00\x01\x80\x00\x00\x00"
    data = path.read_bytes()
    for old, new in (
        (placeholder.encode(), segment),
        (b"S_TEXT/UTF8", b"S_HDMV/PGS\x00"),
    ):
        assert data.count(old) == 1
        data = data.replace(old, new)
    path.write_bytes(data)
    return path


def _vobsub_subtitles(
    make_media: Callable[..., Path],
    tmp_path: Path,
    size: str,
    inputs: tuple[str, ...],
    codecs: tuple[str, ...] = (),
) -> Path:
    """Build a Matroska file with a VobSub track whose header states ``size``.

    A text track is written as ASS, which has a header, then renamed, and that
    header replaced by the one a VobSub track has.

    Args:
        make_media (Callable[..., Path]): Media generator.
        tmp_path (Path): Test directory.
        size (str): Picture size the header states, as ``WIDTHxHEIGHT``.
        inputs (tuple[str, ...]): ffmpeg inputs for the other tracks.
        codecs (tuple[str, ...]): ffmpeg encoder options for those tracks.

    Returns:
        Path: The file.
    """
    text = tmp_path / "subtitles.srt"
    text.write_text("1\n00:00:00,500 --> 00:00:02,000\nhello\n")
    path = make_media("vobsub.mkv", *inputs, "-i", str(text), *codecs, "-c:s", "ass")
    data = path.read_bytes()
    start = data.index(b"[Script Info]")
    end = data.index(b"Effect, Text", start)
    header = f"size: {size}\n".encode().ljust(end - start, b"\n")
    data = data[:start] + header + data[end:]
    assert data.count(b"S_TEXT/ASS") == 1
    path.write_bytes(data.replace(b"S_TEXT/ASS", b"S_VOBSUB\0\0"))
    return path


def _has_decoder(name: str) -> bool:
    if not shutil.which("ffprobe"):
        return False
    listing = _RUN(
        list(audio_converter.LIST_DECODERS_COMMAND),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return f" {name} " in listing


HOSTILE = [
    pytest.param(
        "svg",
        marks=pytest.mark.skipif(
            not _has_decoder("librsvg"), reason="this FFmpeg has no SVG decoder"
        ),
    ),
    "ppm",
    "xbm",
    "pgs",
]


@pytest.fixture
def hostile_upload(
    make_media: Callable[..., Path], tmp_path: Path
) -> Callable[[str], Path]:
    """Return a builder for an upload that names an unneeded decoder."""

    def build(kind: str) -> Path:
        if kind == "pgs":
            return _pgs_subtitles(make_media, tmp_path, TONE)
        path = make_media(f"{kind}.aac", *TONE, "-c:a", "aac")
        with path.open("ab") as handle:
            handle.write(_ape_picture(f"cover.{kind}", _pictures()[kind]))
        return path

    return build


def _without_decoder_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the service's commands as they were before decoders were limited."""
    for name in ("_decode_restrictions", "_probe_restrictions"):
        monkeypatch.setattr(
            audio_converter, name, lambda: audio_converter.INPUT_RESTRICTIONS
        )


def _commands_reading(
    converter: AudioConverter, upload: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[AudioInfo, float, list[list[str]]]:
    """Validate and prepare an upload, recording what was run on it.

    Returns:
        tuple[AudioInfo, float, list[list[str]]]: The properties, the duration
            of the prepared audio, and the commands that read the upload.
    """
    commands: list[list[str]] = []

    def record(command: list[str], **options: object) -> object:
        commands.append(command)
        return _RUN(command, **options)  # type: ignore[call-overload]

    with monkeypatch.context() as patch:
        patch.setattr(audio_converter.subprocess, "run", record)
        info = converter.validate_file(upload)
        prepared = converter.prepare(upload)
        prepared.path.unlink()
    argument = f"file:{upload.resolve()}"
    reading = [command for command in commands if argument in command]
    return info, prepared.duration_seconds, reading


def _reports_the_size(command: list[str]) -> bool:
    """Run a command of the service again and look for the telltale size.

    ffprobe's report is read as it is. An ffmpeg command keeps everything up to
    and including its input, and is made to describe the streams instead of
    writing a file.
    """
    if command[0] == "ffprobe":
        report = json.loads(
            _RUN(command, capture_output=True, text=True, check=True).stdout
        )
        return any(
            (stream.get("width"), stream.get("height")) == (WIDTH, HEIGHT)
            for stream in report["streams"]
        )
    again = command[: command.index("-i") + 2]
    again[again.index("-v") + 1] = "info"
    again += ["-map", "0:a:0", "-f", "null", "-"]
    described = _RUN(again, capture_output=True, text=True, check=True).stderr
    return f"{WIDTH}x{HEIGHT}" in described


class TestUnneededDecoders:
    """Pictures and subtitles that only an attacker would send."""

    @pytest.mark.parametrize("kind", HOSTILE)
    def test_the_upload_reaches_the_decoder_without_the_lists(
        self,
        hostile_upload: Callable[[str], Path],
        converter: AudioConverter,
        monkeypatch: pytest.MonkeyPatch,
        kind: str,
    ) -> None:
        upload = hostile_upload(kind)
        _without_decoder_lists(monkeypatch)

        _, _, commands = _commands_reading(converter, upload, monkeypatch)

        assert {command[0] for command in commands} == {"ffprobe", "ffmpeg"}
        assert all(_reports_the_size(command) for command in commands)

    @pytest.mark.parametrize("kind", HOSTILE)
    def test_no_command_hands_it_to_the_decoder(
        self,
        hostile_upload: Callable[[str], Path],
        converter: AudioConverter,
        monkeypatch: pytest.MonkeyPatch,
        kind: str,
    ) -> None:
        upload = hostile_upload(kind)

        info, seconds, commands = _commands_reading(converter, upload, monkeypatch)

        # Still an audio file, prepared whole. (FFmpeg estimates the stated
        # duration of an ADTS file from its size, tag included.)
        assert not info.is_video
        assert seconds == pytest.approx(3.0, abs=0.1)
        assert {command[0] for command in commands} == {"ffprobe", "ffmpeg"}
        assert [command for command in commands if _reports_the_size(command)] == []


class TestInstalledBuild:
    """The lists made from the FFmpeg that runs these tests."""

    def test_lists_hold_what_audio_preparation_needs_and_no_more(self) -> None:
        lists = audio_converter._decoder_lists()

        decodable = set(lists.decodable.split(","))
        assert {"aac", "flac", "pcm_s16le", "wmav2", "h264", "png", "mjpeg"} <= (
            decodable
        )
        assert not {"librsvg", "ppm", "xbm", "webp", "pgssub", "srt"} & decodable
        assert {"aac", "h264", "ppm", "pgssub"} <= set(lists.every.split(","))

    def test_refused_picture_codecs_are_spelled_as_ffmpeg_spells_them(self) -> None:
        listing = _RUN(
            ["ffprobe", "-hide_banner", "-codecs"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        table = listing.partition("-------")[2].splitlines()
        codecs = {line.split()[1] for line in table if line.strip()}

        assert codecs >= audio_converter.PICTURE_CODECS_BY_NAME_ONLY


# Audio codecs inside each accepted file type: file name, ffmpeg arguments.
AUDIO_ONLY = {
    **{
        f"{codec}.wav": ("-c:a", codec)
        for codec in (
            "pcm_u8",
            "pcm_s16le",
            "pcm_s24le",
            "pcm_s32le",
            "pcm_f32le",
            "pcm_f64le",
            "pcm_alaw",
            "pcm_mulaw",
            "adpcm_ms",
            "adpcm_ima_wav",
        )
    },
    "gsm.wav": ("-ar", "8000", "-c:a", "libgsm_ms"),
    "g722.wav": ("-ar", "16000", "-c:a", "g722"),
    "g726.wav": ("-ar", "8000", "-c:a", "g726", "-b:a", "32k"),
    "mp3.wav": ("-c:a", "libmp3lame"),
    **{
        f"{codec}.mkv": ("-ar", "48000", "-strict", "-2", "-c:a", codec)
        for codec in (
            "aac",
            "ac3",
            "eac3",
            "mp2",
            "libmp3lame",
            "flac",
            "libvorbis",
            "libopus",
            "alac",
            "pcm_s16le",
            "dca",
            "truehd",
            "wavpack",
            "tta",
        )
    },
    "aac.m4a": ("-c:a", "aac"),
    "alac.m4a": ("-c:a", "alac"),
    "ac3.m4a": ("-c:a", "ac3", "-f", "mp4"),
    "vorbis.ogg": ("-c:a", "libvorbis"),
    "opus.ogg": ("-c:a", "libopus"),
    "flac.ogg": ("-c:a", "flac"),
    "speex.ogg": ("-c:a", "libspeex"),
    "opus.opus": ("-c:a", "libopus"),
    "opus.webm": ("-c:a", "libopus"),
    "vorbis.webm": ("-c:a", "libvorbis"),
    "wmav1.wma": ("-c:a", "wmav1"),
    "wmav2.wma": ("-c:a", "wmav2"),
    "aac.mov": ("-c:a", "aac"),
    "pcm.mov": ("-c:a", "pcm_s16le"),
    "mulaw.mov": ("-c:a", "pcm_mulaw"),
    "ima4.mov": ("-c:a", "adpcm_ima_qt"),
    "aac.mp4": ("-c:a", "aac"),
    "mp3.mp4": ("-c:a", "libmp3lame"),
    "opus.mp4": ("-c:a", "libopus"),
    "flac.mp4": ("-c:a", "flac"),
    "mp3.avi": ("-c:a", "libmp3lame"),
    "pcm.avi": ("-c:a", "pcm_s16le"),
    "ac3.avi": ("-c:a", "ac3"),
    "mp3.mp3": ("-c:a", "libmp3lame"),
    "flac.flac": ("-c:a", "flac"),
    "aac.aac": ("-c:a", "aac"),
}

# Videos: file name, video encoder, audio encoder.
VIDEOS = {
    "h264.mp4": ("libx264", "aac"),
    "hevc.mp4": ("libx265", "aac"),
    "mpeg4.mp4": ("mpeg4", "aac"),
    "h264.mov": ("libx264", "aac"),
    "prores.mov": ("prores_ks", "pcm_s16le"),
    "mjpeg.mov": ("mjpeg", "aac"),
    "h264.mkv": ("libx264", "aac"),
    "mpeg2.mkv": ("mpeg2video", "mp2"),
    "theora.mkv": ("libtheora", "libvorbis"),
    "ffv1.mkv": ("ffv1", "flac"),
    "png.mkv": ("png", "aac"),
    "vp8.webm": ("libvpx", "libopus"),
    "vp9.webm": ("libvpx-vp9", "libopus"),
    "mpeg4.avi": ("mpeg4", "libmp3lame"),
    "h264.avi": ("libx264", "libmp3lame"),
    "msmpeg4.avi": ("msmpeg4", "libmp3lame"),
    "theora.ogg": ("libtheora", "libvorbis"),
    "wmv2.wma": ("wmv2", "wmav2"),
}

# Cover art that ffmpeg writes itself: audio file type and picture type.
COVERS = [
    *((".mp3", kind) for kind in ("png", "jpg", "bmp", "gif", "tiff")),
    *((".m4a", kind) for kind in ("png", "jpg", "bmp")),
    *((".flac", kind) for kind in ("png", "jpg")),
    *((".mkv", kind) for kind in ("png", "jpg")),
]
_MIME = {"png": "image/png", "jpg": "image/jpeg"}


def _assert_same_without_the_lists(
    converter: AudioConverter,
    source: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    is_video: bool,
) -> None:
    """Compare the verdict, the properties and the prepared bytes."""

    def take() -> tuple[AudioInfo, str, float]:
        info = converter.validate_file(source)
        prepared = converter.prepare(source)
        digest = hashlib.sha256(prepared.path.read_bytes()).hexdigest()
        prepared.path.unlink()
        return info, digest, prepared.duration_seconds

    limited = take()
    with monkeypatch.context() as patch:
        _without_decoder_lists(patch)
        unlimited = take()

    assert limited == unlimited
    assert limited[0].is_video is is_video


class TestRealFilesAreUnchanged:
    """Every accepted type, with what real tools put in it."""

    def test_every_accepted_extension_is_covered(self) -> None:
        names = [*AUDIO_ONLY, *VIDEOS]
        suffixes = {f".{name.rsplit('.', 1)[1]}" for name in names}
        assert suffixes == SUPPORTED_SUFFIXES

    @pytest.mark.parametrize("name", AUDIO_ONLY)
    def test_audio_codecs(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        monkeypatch: pytest.MonkeyPatch,
        name: str,
    ) -> None:
        source = make_media(name, *TONE, "-ac", "1", *AUDIO_ONLY[name])

        _assert_same_without_the_lists(converter, source, monkeypatch, is_video=False)

        assert converter.probe(source).duration_seconds == pytest.approx(3.0, abs=0.2)

    @pytest.mark.parametrize("name", VIDEOS)
    def test_video_files(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        monkeypatch: pytest.MonkeyPatch,
        name: str,
    ) -> None:
        video, audio = VIDEOS[name]
        container = ("-f", "asf") if name.endswith(".wma") else ()
        source = make_media(
            name, *TONE, *MOVING, "-c:v", video, "-c:a", audio, *container
        )

        _assert_same_without_the_lists(converter, source, monkeypatch, is_video=True)

    @pytest.mark.parametrize(("suffix", "kind"), COVERS)
    def test_cover_art_still_counts_as_audio(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        monkeypatch: pytest.MonkeyPatch,
        suffix: str,
        kind: str,
    ) -> None:
        art = make_media(f"art.{kind}", *STILL)
        if suffix == ".mkv":
            picture = ("-attach", str(art), "-metadata:s:t", f"mimetype={_MIME[kind]}")
            source = make_media("cover.mkv", *TONE, *picture, "-c:a", "flac")
        else:
            picture = ("-i", str(art), "-map", "0:a", "-map", "1:v", "-c:v", "copy")
            source = make_media(
                f"cover{suffix}", *TONE, *picture, "-disposition:v", "attached_pic"
            )

        _assert_same_without_the_lists(converter, source, monkeypatch, is_video=False)

    @pytest.mark.parametrize("suffix", [".ogg", ".opus", ".aac", ".wma"])
    @pytest.mark.parametrize("kind", ["png", "jpg"])
    def test_cover_art_that_ffmpeg_cannot_write(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        monkeypatch: pytest.MonkeyPatch,
        suffix: str,
        kind: str,
    ) -> None:
        picture = make_media(f"art.{kind}", *STILL).read_bytes()
        if suffix == ".aac":
            source = make_media("cover.aac", *TONE, "-c:a", "aac")
            with source.open("ab") as handle:
                handle.write(_ape_picture(f"cover.{kind}", picture))
        elif suffix == ".wma":
            source = make_media("cover.wma", *TONE, "-c:a", "wmav2")
            source.write_bytes(_asf_picture(source.read_bytes(), _MIME[kind], picture))
        else:
            mime = _MIME[kind].encode()
            block = struct.pack(">II", 3, len(mime)) + mime + struct.pack(">I", 0)
            block += struct.pack(">IIIII", 32, 32, 24, 0, len(picture)) + picture
            tag = f"METADATA_BLOCK_PICTURE={base64.b64encode(block).decode()}"
            codec = "libopus" if suffix == ".opus" else "libvorbis"
            source = make_media(
                f"cover{suffix}", *TONE, "-c:a", codec, "-metadata:s:a", tag
            )
        report = _RUN(
            ["ffprobe", "-v", "error", "-of", "json", "-show_streams", str(source)],
            capture_output=True,
            check=True,
        ).stdout
        assert b'"attached_pic": 1' in report  # the picture is really there

        _assert_same_without_the_lists(converter, source, monkeypatch, is_video=False)

    @pytest.mark.parametrize(
        ("suffix", "subtitle", "video"),
        [
            (".mkv", "srt", "libx264"),
            (".mkv", "ass", "libx264"),
            (".mp4", "mov_text", "libx264"),
            (".webm", "webvtt", "libvpx"),
        ],
    )
    def test_video_with_subtitles(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        suffix: str,
        subtitle: str,
        video: str,
    ) -> None:
        text = tmp_path / "subtitles.srt"
        text.write_text("1\n00:00:00,500 --> 00:00:02,000\nhello\n")
        audio = "libopus" if suffix == ".webm" else "aac"
        source = make_media(
            f"subtitled{suffix}",
            *TONE,
            *MOVING,
            "-i",
            str(text),
            "-c:v",
            video,
            "-c:a",
            audio,
            "-c:s",
            subtitle,
        )

        _assert_same_without_the_lists(converter, source, monkeypatch, is_video=True)

    def test_attachments_and_data_tracks(
        self,
        make_media: Callable[..., Path],
        converter: AudioConverter,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        note = tmp_path / "note.txt"
        note.write_text("minutes")
        attached = make_media(
            "attached.mkv",
            *TONE,
            "-attach",
            str(note),
            "-metadata:s:t",
            "mimetype=text/plain",
        )
        timecoded = make_media(
            "timecoded.mov",
            *TONE,
            *MOVING,
            "-c:v",
            "libx264",
            "-timecode",
            "01:00:00:00",
        )

        _assert_same_without_the_lists(converter, attached, monkeypatch, is_video=False)
        _assert_same_without_the_lists(converter, timecoded, monkeypatch, is_video=True)


# The H.264 decoder helps FFmpeg place frames that are stored out of order.
# Without it a Matroska file seems to start where its audio starts, and the
# silence before the first word is lost, so video decoders stay on the list.
# (AVI as written here cannot state that a track starts late.)
@pytest.mark.parametrize("late", ["audio", "video"])
@pytest.mark.parametrize(
    ("suffix", "video", "audio"),
    [
        (".mkv", "libx264", "aac"),
        (".mp4", "libx264", "aac"),
        (".mov", "libx264", "aac"),
        (".mkv", "mpeg2video", "mp2"),
    ],
)
def test_tracks_that_start_apart_keep_their_times(
    make_media: Callable[..., Path],
    converter: AudioConverter,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    video: str,
    audio: str,
    late: str,
) -> None:
    moving = ("-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=4")
    beeping = ("-f", "lavfi", "-i", _beeps(1) + ":d=4")
    delay = ("-itsoffset", "2")
    inputs = (*moving, *delay, *beeping) if late == "audio" else ()
    inputs = inputs or (*delay, *moving, *beeping)
    source = make_media(
        f"apart{suffix}",
        *inputs,
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-c:v",
        video,
        "-bf",
        "3",
        "-c:a",
        audio,
    )

    _assert_same_without_the_lists(converter, source, monkeypatch, is_video=True)

    prepared = converter.prepare(source)
    expected = 3.0 if late == "audio" else 1.0
    assert _onsets(prepared.path) == pytest.approx([expected], abs=0.05)
    prepared.path.unlink()


def test_bitmap_subtitles_next_to_video_change_nothing(
    make_media: Callable[..., Path],
    converter: AudioConverter,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    codecs = ("-c:v", "libx264", "-c:a", "aac")
    source = _pgs_subtitles(make_media, tmp_path, (*TONE, *MOVING), codecs)

    _assert_same_without_the_lists(converter, source, monkeypatch, is_video=True)


# ffprobe cannot describe this file unless the second list lets it start the
# VobSub decoder, so a narrower second list would reject DVD rips.
def test_vobsub_subtitles_next_to_video_change_nothing(
    make_media: Callable[..., Path],
    converter: AudioConverter,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    codecs = ("-c:v", "libx264", "-c:a", "aac")
    source = _vobsub_subtitles(
        make_media, tmp_path, "720x480", (*TONE, *MOVING), codecs
    )

    _assert_same_without_the_lists(converter, source, monkeypatch, is_video=True)


def test_a_subtitle_decoder_still_reads_the_track_header(
    make_media: Callable[..., Path], tmp_path: Path
) -> None:
    """The limit of the restriction, as docs/known-vulnerabilities.md states it.

    ffprobe gives up on a file unless it can start a decoder for every stream,
    and starting a subtitle decoder reads the track's header from the upload.
    No packet follows, but the header does reach the decoder.
    """
    upload = _vobsub_subtitles(make_media, tmp_path, "99999x99999", TONE)
    # Only a VobSub decoder that was handed this header can complain about it.
    complaint = "Picture size 99999x99999 is invalid"

    def errors(restrictions: tuple[str, ...]) -> str:
        command = ["ffprobe", "-v", "error", *restrictions, "-show_streams"]
        return _RUN(
            [*command, f"file:{upload}"], capture_output=True, text=True, check=False
        ).stderr

    assert complaint in errors(audio_converter._probe_restrictions())
    assert complaint not in errors(audio_converter._decode_restrictions())


def test_a_cover_in_a_refused_format_changes_no_audio(
    make_media: Callable[..., Path],
    converter: AudioConverter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the duration estimated for such a file may differ, not its audio."""
    source = make_media("cover.aac", *TONE, "-c:a", "aac")
    with source.open("ab") as handle:
        handle.write(_ape_picture("cover.ppm", _pictures()["ppm"]))

    def take() -> tuple[bool, str]:
        info = converter.validate_file(source)
        prepared = converter.prepare(source)
        digest = hashlib.sha256(prepared.path.read_bytes()).hexdigest()
        prepared.path.unlink()
        return info.is_video, digest

    limited = take()
    with monkeypatch.context() as patch:
        _without_decoder_lists(patch)
        unlimited = take()

    assert limited == unlimited
    assert not limited[0]
