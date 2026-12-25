"""Audio preparation with FFmpeg.

This module wraps ffprobe and ffmpeg to:

- probe an uploaded recording,
- check it against the size and duration limits, and
- prepare the one FLAC file that is sent to a speech-to-text vendor.

Every command that reads a media file limits ffmpeg to local files and to a
fixed list of container demuxers. Without that, a text upload such as an HLS
playlist or an ffconcat list makes ffmpeg read other files on the server.

The same commands limit which decoders are handed a stream's packets. A small
tag on an AAC upload can otherwise name almost any picture decoder, SVG
included, and ffprobe decodes the picture while it looks at the file.
"""

from __future__ import annotations

import functools
import hashlib
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError

from audio_processor.core.config import settings
from audio_processor.core.exceptions import AudioProcessorError, ValidationError
from audio_processor.core.models import PreparedAudio
from audio_processor.utils.logging import get_logger

logger = get_logger(__name__)

# Demuxers ffmpeg may use. Playlist and list formats (hls, concat, dash) are
# left out on purpose because they name further files to read.
ALLOWED_DEMUXERS: Final = "aac,asf,avi,flac,matroska,mov,mp3,ogg,wav"

# Placed in front of every input file.
# #CRITICAL: Security: an upload is attacker-controlled and ffmpeg follows file
# names found inside some formats.
# #VERIFY: tests/integration/test_audio_security.py uploads playlists;
# tests/unit/test_audio_commands.py checks every command carries these options.
INPUT_RESTRICTIONS: Final = (
    "-protocol_whitelist",
    "file",
    "-format_whitelist",
    ALLOWED_DEMUXERS,
)

# Picture codecs that only a file name can select. An APE tag stores a picture
# with a file name, and the AAC demuxer takes the codec from the extension, so
# a few bytes at the end of an ADTS upload can name any of these. No allowed
# container has a codec tag or MIME type for them, so no real recording, video
# or usual cover art needs them. SVG matters most: librsvg parses it with
# libxml2. The names are FFmpeg codec names, taken from the image2 table of
# FFmpeg 7.1 minus the codecs that the allowed demuxers can name themselves.
PICTURE_CODECS_BY_NAME_ONLY: Final = frozenset(
    {
        "alias_pix",
        "cri",
        "dds",
        "gem",
        "hdr",
        "jpegxl",
        "pam",
        "pbm",
        "pcx",
        "pfm",
        "pgm",
        "pgmyuv",
        "phm",
        "photocd",
        "pictor",
        "ppm",
        "ptx",
        "qoi",
        "sunrast",
        "svg",
        "v210x",
        "vbn",
        "wbmp",
        "webp",
        "xbm",
        "xface",
        "xpm",
        "xwd",
    }
)

# Lists the decoders of the installed FFmpeg. It reads no media file.
LIST_DECODERS_COMMAND: Final = ("ffprobe", "-hide_banner", "-decoders")
LIST_DECODERS_TIMEOUT_SECONDS: Final = 10
# A decoder whose name differs from its codec is listed with "(codec NAME)".
_CODEC_OF_DECODER: Final = re.compile(r"\(codec (\S+)\)$")

# File extensions that may be kept on a stored upload.
SUPPORTED_SUFFIXES: Final = frozenset(
    {
        ".aac",
        ".avi",
        ".flac",
        ".m4a",
        ".mkv",
        ".mov",
        ".mp3",
        ".mp4",
        ".ogg",
        ".opus",
        ".wav",
        ".webm",
        ".wma",
    }
)

MIN_DURATION_SECONDS: Final = 1.0
PROBE_TIMEOUT_SECONDS: Final = 30
# Reading through a file without decoding it, to find its duration.
MEASURE_TIMEOUT_SECONDS: Final = 120

# Largest single memory allocation ffmpeg may make. Filling a gap in the audio
# timestamps allocates the whole gap at once, so a tiny file with a ten hour
# gap would otherwise take several gigabytes. 512 MiB is room for a gap of
# more than four hours at 16 kHz mono.
MAX_ALLOC_BYTES: Final = 512 * 1024 * 1024

# ffmpeg logs this, and still exits 0, when it could not fill such a gap.
_GAP_NOT_FILLED: Final = "Failed to compensate"

# The decoded intermediate file is 16-bit PCM in a NUT container. It may take
# this much more than the longest accepted recording before ffmpeg stops
# writing it. The margin covers the container's own overhead.
_PCM_BYTES_PER_SAMPLE: Final = 2
_DECODED_SIZE_MARGIN: Final = 1.25
_DECODED_SIZE_ALLOWANCE: Final = 64 * 1024

_STDERR_LOG_CHARS: Final = 500
_UNREADABLE_FILE: Final = (
    "The file could not be read as a supported audio or video file"
)
# Difference between source and prepared duration that is worth a warning.
_DURATION_WARNING_SECONDS: Final = 0.5
# The first audio stream of the input: the one that is decoded, placed on the
# timeline and measured.
_FIRST_AUDIO_STREAM: Final = "0:a:0"


@dataclass(frozen=True)
class AudioInfo:
    """Information about an audio file.

    Attributes:
        duration_seconds (float): Duration of the audio in seconds.
        sample_rate (int): Sample rate in Hz.
        channels (int): Number of audio channels.
        codec (str): Audio codec name.
        bit_rate (int | None): Bit rate in bits per second.
        format_name (str): Container format name.
        is_video (bool): Whether the file has a video track (cover art in an
            audio file does not count).
    """

    duration_seconds: float
    sample_rate: int
    channels: int
    codec: str
    bit_rate: int | None
    format_name: str
    is_video: bool


class _ProbeStream(BaseModel):
    """The fields read from one stream in ffprobe's JSON report."""

    codec_type: str = ""
    codec_name: str = "unknown"
    sample_rate: int = 0
    channels: int = 0
    bit_rate: int | None = None
    duration: float | None = None
    disposition: dict[str, int] = Field(default_factory=dict)


class _ProbeFormat(BaseModel):
    """The fields read from the container section of ffprobe's JSON report."""

    format_name: str = "unknown"
    duration: float | None = None
    bit_rate: int | None = None


class _ProbeReport(BaseModel):
    """ffprobe's JSON report, reduced to what is used here."""

    streams: list[_ProbeStream] = Field(default_factory=list[_ProbeStream])
    format: _ProbeFormat = Field(default_factory=_ProbeFormat)


def _reached_seconds(progress: str) -> float:
    """Read how far ffmpeg got from its ``-progress`` report.

    Args:
        progress (str): The key=value lines ffmpeg wrote.

    Returns:
        float: Last output position in seconds, 0.0 when nothing was written.
    """
    positions = [
        int(value)
        for key, _, value in (line.partition("=") for line in progress.splitlines())
        if key == "out_time_us" and value.isdigit()
    ]
    return max(positions, default=0) / 1_000_000


@dataclass(frozen=True)
class _DecoderLists:
    """Values for ``-codec_whitelist``, made from the installed FFmpeg.

    Attributes:
        decodable (str): Decoders that may be handed packets: every audio
            decoder, and every video decoder except those of
            ``PICTURE_CODECS_BY_NAME_ONLY``.
        every (str): Every decoder, for ffprobe to describe streams with.
    """

    decodable: str
    every: str


def _run_tool(
    command: list[str],
    *,
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    """Run ffmpeg or ffprobe and capture its output.

    Args:
        command (list[str]): Program name and arguments.
        timeout (float): Seconds before the program is stopped.

    Returns:
        subprocess.CompletedProcess[str]: The finished process, whatever its
            exit code.

    Raises:
        AudioProcessorError: If the program is missing or times out.
    """
    tool = "FFprobe" if command[0] == "ffprobe" else "FFmpeg"
    try:
        return subprocess.run(  # noqa: S603
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        msg = f"{tool} timed out"
        raise AudioProcessorError(msg, operation=command[0]) from e
    except FileNotFoundError as e:
        msg = f"{tool} not found. Please install FFmpeg."
        raise AudioProcessorError(msg, operation=command[0]) from e


@functools.cache
def _decoder_lists() -> _DecoderLists:
    """Ask the installed FFmpeg for its decoders, once per process.

    FFmpeg can only be given a list of allowed decoders, not a list of refused
    ones, and the names differ between builds, so the lists are made from what
    is installed.

    Returns:
        _DecoderLists: The lists for this build.

    Raises:
        AudioProcessorError: If the decoders cannot be listed. No upload is
            read without the lists.
    """
    # #ASSUME: external-resource: the table after "------" has one decoder per
    # line, "flags name description", the first flag being A, V or S.
    # #VERIFY: tests/integration/test_audio_decoders.py reads the lists of the
    # installed build.
    result = _run_tool(
        list(LIST_DECODERS_COMMAND), timeout=LIST_DECODERS_TIMEOUT_SECONDS
    )
    every: list[str] = []
    decodable: list[str] = []
    kinds: set[str] = set()
    for line in result.stdout.partition("------")[2].splitlines():
        fields = line.split()
        if len(fields) < 2:
            continue
        kind, name = fields[0][0], fields[1]
        renamed = _CODEC_OF_DECODER.search(line)
        codec = renamed[1] if renamed else name
        every.append(name)
        kinds.add(kind)
        if kind == "A" or (kind == "V" and codec not in PICTURE_CODECS_BY_NAME_ONLY):
            decodable.append(name)
    if result.returncode != 0 or not {"A", "V"} <= kinds:
        msg = "Could not list the decoders of FFmpeg"
        raise AudioProcessorError(msg, operation=LIST_DECODERS_COMMAND[0])
    return _DecoderLists(decodable=",".join(decodable), every=",".join(every))


def _decode_restrictions() -> tuple[str, ...]:
    """Return the options that go in front of an upload that ffmpeg reads.

    Returns:
        tuple[str, ...]: ``INPUT_RESTRICTIONS`` and the decoders that may be
            handed packets.
    """
    # #CRITICAL: security: an upload chooses its codecs, and so which decoder
    # parses its bytes.
    # #VERIFY: tests/integration/test_audio_decoders.py builds uploads that
    # name picture and subtitle decoders.
    return (*INPUT_RESTRICTIONS, "-codec_whitelist", _decoder_lists().decodable)


def _probe_restrictions() -> tuple[str, ...]:
    """Return the options that go in front of an upload that ffprobe reads.

    ffprobe opens a decoder for every stream to describe it, and gives up on
    the whole file if one is refused, so a video or cover art needs a second,
    complete list. FFmpeg puts the first, stricter list back while it reads
    stream data (``avformat_find_stream_info``), so a decoder that is only on
    the second list is started but handed no packet. Starting it does read the
    stream's header (codec private data), so a subtitle track's header reaches
    its decoder.

    Returns:
        tuple[str, ...]: The options. Their order matters: the second list
            replaces the first for ffprobe's decoders only if it comes later.
    """
    # #ASSUME: security: ffprobe only describes streams. With -show_frames or
    # -count_frames it would decode with the second list.
    # #VERIFY: tests/unit/test_audio_commands.py rejects those options.
    # #EDGE: security: a decoder's start-up parses bytes of the upload even when
    # no packet follows.
    # #VERIFY: tests/integration/test_audio_decoders.py shows it for VobSub.
    every = _decoder_lists().every
    # The colon with nothing after it is a stream specifier for every stream.
    return (*_decode_restrictions(), "-codec_whitelist:", every)


def _file_argument(path: Path) -> str:
    """Spell a path so that ffmpeg can only treat it as a local file.

    Args:
        path (Path): Path to read or write.

    Returns:
        str: The absolute path with the ``file:`` protocol prefix.
    """
    return f"file:{path.resolve()}"


class AudioConverter:
    """FFmpeg wrapper that probes uploads and prepares them for transcription.

    Args:
        temp_dir (str | None): Directory for temporary files. Defaults to the
            settings value.
        target_sample_rate (int | None): Sample rate of prepared audio.
            Defaults to 16000.
        target_channels (int | None): Channels of prepared audio. Defaults to 1
            (mono).

    Example:
        >>> converter = AudioConverter()
        >>> prepared = converter.prepare("/path/to/video.mp4")
        >>> print(prepared.path, prepared.duration_seconds)
    """

    def __init__(
        self,
        temp_dir: str | None = None,
        target_sample_rate: int | None = None,
        target_channels: int | None = None,
    ) -> None:
        self.temp_dir = Path(temp_dir or settings.audio_temp_dir)
        self.target_sample_rate = (
            target_sample_rate or settings.audio_target_sample_rate
        )
        self.target_channels = target_channels or settings.audio_target_channels

        # Ensure temp directory exists
        self.temp_dir.mkdir(parents=True, exist_ok=True)

    def probe(self, file_path: str | Path) -> AudioInfo:
        """Probe an audio/video file to get its properties.

        A file whose header states no duration (common for WebM recorded in a
        browser) is measured by reading through its audio packets.

        Args:
            file_path (str | Path): Path to the audio or video file.

        Returns:
            AudioInfo: AudioInfo containing file properties.

        Raises:
            ValidationError: If the file is missing, is not a supported media
                file, or has no audio track.
            AudioProcessorError: If FFprobe cannot be run or its report cannot
                be read.
        """
        file_path = Path(file_path)

        if not file_path.exists():
            msg = "File not found"
            raise ValidationError(msg, field="file_path")

        # #CRITICAL: ExternalResources: ffprobe reads an uploaded file; it must
        # be installed, answer in time and open nothing but that file.
        # #VERIFY: _run_tool handles a missing binary and a timeout, and
        # _probe_restrictions limits what can be opened and decoded.
        result = _run_tool(
            [
                "ffprobe",
                "-v",
                "error",
                *_probe_restrictions(),
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                _file_argument(file_path),
            ],
            timeout=PROBE_TIMEOUT_SECONDS,
        )
        if result.returncode != 0:
            self._log_failure("probe", result)
            raise ValidationError(
                _UNREADABLE_FILE, field="file", error_code="INVALID_FILE_TYPE"
            )

        try:
            report = _ProbeReport.model_validate_json(result.stdout)
        except PydanticValidationError as e:
            msg = "Failed to parse FFprobe output"
            raise AudioProcessorError(msg, operation="probe") from e

        audio = next((s for s in report.streams if s.codec_type == "audio"), None)
        if audio is None:
            msg = "No audio stream found in the file"
            raise ValidationError(msg, field="file", error_code="INVALID_FILE_TYPE")
        is_video = any(
            s.codec_type == "video" and not s.disposition.get("attached_pic")
            for s in report.streams
        )

        duration = report.format.duration or audio.duration
        if not duration:
            duration = self._measure_duration(file_path)

        return AudioInfo(
            duration_seconds=duration,
            sample_rate=audio.sample_rate,
            channels=audio.channels,
            codec=audio.codec_name,
            bit_rate=audio.bit_rate or report.format.bit_rate,
            format_name=report.format.format_name,
            is_video=is_video,
        )

    def validate_file(
        self,
        file_path: str | Path,
        max_size_bytes: int | None = None,
        max_duration_seconds: float | None = None,
    ) -> AudioInfo:
        """Validate an audio file against size and duration limits.

        Args:
            file_path (str | Path): Path to the audio file.
            max_size_bytes (int | None): Maximum file size in bytes. Defaults
                to the settings value.
            max_duration_seconds (float | None): Maximum duration in seconds.
                Defaults to the settings value.

        Returns:
            AudioInfo: AudioInfo if validation passes.

        Raises:
            ValidationError: If validation fails.
        """
        file_path = Path(file_path)
        max_size = max_size_bytes or settings.max_file_size_bytes

        # Check file exists
        if not file_path.exists():
            msg = "File not found"
            raise ValidationError(msg, field="file_path")

        # Check file size
        file_size = file_path.stat().st_size
        if file_size > max_size:
            msg = f"File size {file_size} exceeds maximum {max_size} bytes"
            raise ValidationError(
                msg,
                field="file_size",
                value=file_size,
                error_code="FILE_TOO_LARGE",
            )

        # Probe file for format and duration
        info = self.probe(file_path)
        self._check_duration(
            info.duration_seconds,
            max_duration_seconds or settings.max_duration_seconds,
        )

        logger.info(
            "file_validated",
            file_path=str(file_path),
            duration=info.duration_seconds,
            format=info.format_name,
        )

        return info

    def prepare(
        self,
        input_path: str | Path,
        output_path: str | Path | None = None,
        *,
        timeout_seconds: float | None = None,
    ) -> PreparedAudio:
        """Write the FLAC file that is sent to a speech-to-text vendor.

        The output is 16 kHz mono 16-bit FLAC of the first audio track. It
        covers the whole source timeline: a track that starts late or has gaps
        is padded with silence, so a time in the output is the same time in the
        source. Loudness is not changed. With one FFmpeg build the same source
        always gives the same bytes, which lets a stored vendor response be
        matched to its audio. An FFmpeg failure raises AudioProcessorError, and
        no output file is left behind.

        Args:
            input_path (str | Path): Path to the source audio or video file.
            output_path (str | Path | None): Where to write the FLAC. A new file
                in the temporary directory is used when not given.
            timeout_seconds (float | None): Longest the conversion may run.
                Defaults to the job time budget from settings.

        Returns:
            PreparedAudio: The prepared file with its digest, duration and size.
                The caller owns the file and deletes it.

        Raises:
            ValidationError: If the source is not a supported media file, has no
                audio, is shorter than one second or longer than the limit.
        """
        input_path = Path(input_path)
        max_duration = settings.max_duration_seconds

        source = self.probe(input_path)
        # Refuse an over-long recording before spending time converting it.
        if source.duration_seconds > max_duration:
            self._check_duration(source.duration_seconds, max_duration)

        if output_path is None:
            handle, name = tempfile.mkstemp(suffix=".flac", dir=self.temp_dir)
            os.close(handle)
            target = Path(name)
        else:
            target = Path(output_path)
            if target.resolve() == input_path.resolve():
                msg = "The output path must differ from the input path"
                raise ValidationError(msg, field="output_path")

        logger.info(
            "preparing_audio",
            input_path=str(input_path),
            output_path=str(target),
        )

        finished = False
        try:
            # One second past the limit is enough to show that it was exceeded.
            self._write_flac(
                input_path,
                target,
                limit_seconds=max_duration + 1,
                timeout_seconds=timeout_seconds or settings.job_timeout_seconds,
            )
            written = self.probe(target)
            self._check_duration(written.duration_seconds, max_duration)
            with target.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            prepared = PreparedAudio(
                path=target,
                sha256=digest,
                duration_seconds=written.duration_seconds,
                sample_rate=written.sample_rate,
                channels=written.channels,
                size_bytes=target.stat().st_size,
            )
            finished = True
        finally:
            if not finished:
                target.unlink(missing_ok=True)

        difference = prepared.duration_seconds - source.duration_seconds
        if abs(difference) > _DURATION_WARNING_SECONDS:
            logger.warning(
                "prepared_audio_duration_differs",
                source_seconds=source.duration_seconds,
                prepared_seconds=prepared.duration_seconds,
            )
        logger.info(
            "audio_prepared",
            output_path=str(target),
            duration_seconds=prepared.duration_seconds,
            size_bytes=prepared.size_bytes,
        )
        return prepared

    def _write_flac(
        self,
        source: Path,
        target: Path,
        *,
        limit_seconds: float,
        timeout_seconds: float,
    ) -> None:
        """Convert the source in two passes: decode, then fill the timeline.

        The passes are separate because ffmpeg rebuilds its filters when the
        channel count or sample rate changes part way through a file. A filter
        that pads from time 0 would then pad the whole elapsed time again, and
        every later time would move. The first pass evens out the format and
        keeps the source timestamps; the second pads a stream that never
        changes. A pass that fails raises; see ``_decode`` and
        ``_fill_timeline``.

        Args:
            source (Path): Source media file.
            target (Path): FLAC file to write.
            limit_seconds (float): Longest output to write.
            timeout_seconds (float): Seconds before ffmpeg is stopped, shared
                by both passes.
        """
        deadline = time.monotonic() + timeout_seconds
        handle, name = tempfile.mkstemp(suffix=".nut", dir=self.temp_dir)
        os.close(handle)
        decoded = Path(name)
        try:
            self._decode(
                source,
                decoded,
                limit_seconds=limit_seconds,
                timeout_seconds=timeout_seconds,
            )
            self._fill_timeline(
                decoded,
                target,
                limit_seconds=limit_seconds,
                timeout_seconds=max(deadline - time.monotonic(), 0.001),
            )
        finally:
            decoded.unlink(missing_ok=True)

    def _decode(
        self,
        source: Path,
        decoded: Path,
        *,
        limit_seconds: float,
        timeout_seconds: float,
    ) -> None:
        """Decode the first audio track to one format, keeping its timestamps.

        Args:
            source (Path): Source media file.
            decoded (Path): NUT file of 16-bit PCM to write.
            limit_seconds (float): Longest audio to decode.
            timeout_seconds (float): Seconds before ffmpeg is stopped.

        Raises:
            ValidationError: If the source holds no audio data, or decodes to
                far more audio than the limit.
            AudioProcessorError: If FFmpeg fails.
        """
        filters = ",".join(
            (
                f"aresample={self.target_sample_rate}",
                f"aformat=sample_fmts=s16:channel_layouts={self.target_channels}c",
            )
        )
        # This pass is bounded by size, not with -t: -t would drop everything
        # after a jump in the timestamps, and a crafted file can repeat
        # timestamps so that -t never triggers.
        max_bytes = _DECODED_SIZE_ALLOWANCE + int(
            limit_seconds
            * self.target_sample_rate
            * self.target_channels
            * _PCM_BYTES_PER_SAMPLE
            * _DECODED_SIZE_MARGIN
        )
        # #CRITICAL: ExternalResources: ffmpeg reads an uploaded file; it must
        # be installed, finish in time and open nothing but that file.
        # #VERIFY: _run_tool handles a missing binary and a timeout, and
        # _decode_restrictions limits what can be opened and decoded.
        result = _run_tool(
            [
                "ffmpeg",
                "-hide_banner",
                "-nostdin",
                "-v",
                "error",
                "-nostats",
                "-progress",
                "pipe:1",
                "-max_alloc",
                str(MAX_ALLOC_BYTES),
                "-y",
                *_decode_restrictions(),
                "-i",
                _file_argument(source),
                "-map",
                _FIRST_AUDIO_STREAM,
                "-vn",
                "-sn",
                "-dn",
                "-af",
                filters,
                "-c:a",
                "pcm_s16le",
                "-map_metadata",
                "-1",
                "-fs",
                str(max_bytes),
                "-f",
                "nut",
                _file_argument(decoded),
            ],
            timeout=timeout_seconds,
        )
        if result.returncode != 0:
            self._log_failure("decode", result)
            msg = "Audio conversion failed"
            raise AudioProcessorError(msg, operation="prepare")
        # ffmpeg stops at -fs without an error; the file would be cut short.
        if decoded.stat().st_size >= max_bytes:
            msg = "The recording holds more audio than the maximum duration"
            raise ValidationError(msg, field="duration", error_code="FILE_TOO_LARGE")
        # A file with no samples cannot be opened by the next pass.
        if _reached_seconds(result.stdout) <= 0:
            msg = "Duration 0.0s is too short (minimum 1s)"
            raise ValidationError(
                msg, field="duration", value=0.0, error_code="FILE_TOO_SHORT"
            )

    def _fill_timeline(
        self,
        decoded: Path,
        target: Path,
        *,
        limit_seconds: float,
        timeout_seconds: float,
    ) -> None:
        """Write the FLAC, with silence for a late start and for gaps.

        Args:
            decoded (Path): NUT file written by the decoding pass.
            target (Path): FLAC file to write.
            limit_seconds (float): Longest output to write.
            timeout_seconds (float): Seconds before ffmpeg is stopped.

        Raises:
            AudioProcessorError: If FFmpeg fails or cannot keep the timeline.
        """
        # #ASSUME: DataIntegrity: aresample pads from time 0 of the source
        # container, which is where players and vendors count from. -copyts
        # keeps the timestamps the decoding pass wrote.
        # #VERIFY: late-audio, gap and format-change tests,
        # tests/integration/test_audio_prepare.py.
        result = _run_tool(
            [
                "ffmpeg",
                "-hide_banner",
                "-nostdin",
                "-v",
                "error",
                "-max_alloc",
                str(MAX_ALLOC_BYTES),
                "-y",
                "-copyts",
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                "nut",
                "-codec_whitelist",
                "pcm_s16le",
                "-i",
                _file_argument(decoded),
                "-map",
                _FIRST_AUDIO_STREAM,
                "-af",
                "aresample=async=1:first_pts=0",
                "-c:a",
                "flac",
                "-sample_fmt",
                "s16",
                "-map_metadata",
                "-1",
                "-t",
                f"{limit_seconds:.3f}",
                "-f",
                "flac",
                _file_argument(target),
            ],
            timeout=timeout_seconds,
        )
        if result.returncode != 0:
            self._log_failure("prepare", result)
            msg = "Audio conversion failed"
            raise AudioProcessorError(msg, operation="prepare")
        if _GAP_NOT_FILLED in result.stderr:
            self._log_failure("prepare", result)
            msg = "Audio conversion failed: a timestamp gap is too large to fill"
            raise AudioProcessorError(msg, operation="prepare")

    def _measure_duration(self, file_path: Path) -> float:
        """Find where the first audio track ends by reading its packets.

        Nothing is decoded, so this is fast even for long recordings.

        Args:
            file_path (Path): Media file whose header states no duration.

        Returns:
            float: End of the audio in seconds, 0.0 if there is no audio data.

        Raises:
            ValidationError: If the file cannot be read through.
        """
        # #CRITICAL: ExternalResources: ffmpeg reads an uploaded file here too.
        # #VERIFY: same restrictions as the decoding pass, and a timeout.
        result = _run_tool(
            [
                "ffmpeg",
                "-hide_banner",
                "-nostdin",
                "-v",
                "error",
                "-nostats",
                *_decode_restrictions(),
                "-i",
                _file_argument(file_path),
                "-map",
                _FIRST_AUDIO_STREAM,
                "-c",
                "copy",
                "-f",
                "null",
                "-progress",
                "pipe:1",
                "-",
            ],
            timeout=MEASURE_TIMEOUT_SECONDS,
        )
        if result.returncode != 0:
            self._log_failure("measure_duration", result)
            raise ValidationError(
                _UNREADABLE_FILE, field="file", error_code="INVALID_FILE_TYPE"
            )
        return _reached_seconds(result.stdout)

    def _check_duration(self, duration: float, max_duration: float) -> None:
        """Reject audio that is too short or too long.

        Args:
            duration (float): Duration in seconds.
            max_duration (float): Longest accepted duration in seconds.

        Raises:
            ValidationError: If the duration is out of range.
        """
        if duration > max_duration:
            msg = f"Duration {duration:.1f}s exceeds maximum {max_duration:.1f}s"
            raise ValidationError(
                msg, field="duration", value=duration, error_code="FILE_TOO_LARGE"
            )
        if duration < MIN_DURATION_SECONDS:
            msg = f"Duration {duration:.1f}s is too short (minimum 1s)"
            raise ValidationError(
                msg, field="duration", value=duration, error_code="FILE_TOO_SHORT"
            )

    def _log_failure(
        self,
        operation: str,
        result: subprocess.CompletedProcess[str],
    ) -> None:
        """Log the end of the program's error output for operators.

        The output holds server paths, so it is logged and never put into an
        error message that a client can read.

        Args:
            operation (str): Step that failed.
            result (subprocess.CompletedProcess[str]): The finished process.
        """
        logger.warning(
            "media_tool_failed",
            operation=operation,
            returncode=result.returncode,
            stderr_tail=result.stderr[-_STDERR_LOG_CHARS:],
        )
