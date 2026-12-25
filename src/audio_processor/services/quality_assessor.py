"""Audio quality assessment service.

This module measures a recording before it is sent for transcription:

- signal-to-noise ratio,
- share of silence,
- share of clipped samples,
- peak and RMS level, and
- a composite score with warnings.

The file is read in blocks, so memory does not grow with the raw audio: only
one small energy value per few milliseconds is kept. The audio is measured and
never altered.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import numpy as np
import soundfile as sf
from numpy.lib.stride_tricks import sliding_window_view
from numpy.typing import NDArray

from audio_processor.core.config import settings
from audio_processor.core.exceptions import AudioProcessorError, ValidationError
from audio_processor.core.models import AudioQualityMetrics, QualityLevel
from audio_processor.utils.logging import get_logger

logger = get_logger(__name__)

# A recording whose peak (in the mono mix, full scale 1.0) is below this holds
# nothing to transcribe and must not be sent to a vendor.
SILENT_PEAK: Final = 0.001

# Samples at or above this share of full scale count as clipped.
CLIPPING_LEVEL: Final = 0.99

# Frames read from the file at a time.
BLOCK_FRAMES: Final = 1 << 18

# Signal-to-noise frames are 2048 samples long and start every 512 samples.
_SNR_HOP_SAMPLES: Final = 512
_SNR_HOPS_PER_FRAME: Final = 4
_SNR_LIMITS_DB: Final = (-10.0, 60.0)

# Silence is judged on 25 ms frames that overlap by half. A frame is silent
# when it is 40 dB or more below the loud level of the recording or below
# -80 dBFS. The loud level is one that is held for 5 frames in a row (75 ms,
# so clicks do not count, however many there are), reached in 16 such places
# or more (so one short loud thump does not count either). It does not depend
# on how much of the recording is speech.
#
# A recording with under about a quarter of a second of sound has no 16 such
# places: the 16th loudest is then the background itself, within 3 dB of the
# level that nearly every frame reaches (the 5th percentile). The loudest held
# level is used instead. The percentile runs from the first frame that is not
# digital silence to the last: padding at either end is not background, but
# digital silence in the pauses (as noise suppression leaves it) is. The margin
# is that small because quiet speech over noise is only a few dB above the
# noise: at 6 dB, one thump made such a recording read as silent. Steady white
# or pink noise and hum stay within 3 dB of themselves.
#
# #EDGE: DataIntegrity: level alone cannot tell background noise from speech
# that hardly rises above it, so in a very noisy recording one short loud thump
# can still make the speech read as silent, and a very short sound over a
# background that wanders (a low rumble) is not reported as mostly silent.
# #VERIFY: check real noisy recordings before changing the 3 dB.
_SILENCE_FRAME_SECONDS: Final = 0.025
_SILENCE_SUSTAIN_FRAMES: Final = 5
_SILENCE_REFERENCE_RANK: Final = 16
_SILENCE_BELOW_REFERENCE_DB: Final = 40.0
_SILENCE_FLOOR_RMS: Final = 1e-4
_BACKGROUND_PERCENTILE: Final = 5
_ABOVE_BACKGROUND_DB: Final = 3.0

_RMS_FLOOR_DB: Final = -96.0
_LOW_LEVEL_PEAK: Final = 0.1
_MIN_RELIABLE_SECONDS: Final = 1.0

# One value per frame of audio. float32, because a 4 hour recording has over a
# million frames and these arrays are what grows with its length.
FrameValues = NDArray[np.float32]


def is_silent(metrics: AudioQualityMetrics) -> bool:
    """Say whether a recording is too quiet to be worth transcribing.

    Args:
        metrics (AudioQualityMetrics): Measurements of the audio that would be
            sent.

    Returns:
        bool: True when it must not be sent to a speech-to-text vendor.
    """
    return metrics.peak_amplitude < SILENT_PEAK


def _loud_level(frame_rms: FrameValues) -> float:
    """Find the level of the loud parts of a recording.

    Args:
        frame_rms (FrameValues): RMS level of each frame, at least one.

    Returns:
        float: The level described at ``_SILENCE_SUSTAIN_FRAMES``.
    """
    if frame_rms.size < _SILENCE_SUSTAIN_FRAMES:
        return float(np.max(frame_rms))
    windows: FrameValues = sliding_window_view(frame_rms, _SILENCE_SUSTAIN_FRAMES)
    held: FrameValues = np.min(windows, axis=1)
    loudest = float(np.max(held))
    position = max(0, held.size - _SILENCE_REFERENCE_RANK)
    held.partition(position)  # In place: a second copy would be megabytes.
    ranked = float(np.min(held[position:]))

    present: NDArray[np.bool_] = frame_rms > 0
    if present.any():
        first = int(np.argmax(present))
        end = present.size - int(np.argmax(present[::-1]))
        background = float(np.percentile(frame_rms[first:end], _BACKGROUND_PERCENTILE))
        if ranked <= background * 10 ** (_ABOVE_BACKGROUND_DB / 20):
            return loudest
    return ranked


class _HopSums:
    """Sum squared samples over consecutive hops of a stream of blocks."""

    def __init__(self, hop: int) -> None:
        self._hop = hop
        self._rest: NDArray[np.float32] = np.empty(0, dtype=np.float32)
        self._parts: list[FrameValues] = [np.empty(0, dtype=np.float32)]

    def add(self, squared: NDArray[np.float32]) -> None:
        """Add the next block, keeping what does not fill a hop for later.

        Args:
            squared (NDArray[np.float32]): Squared mono samples.
        """
        data = np.concatenate((self._rest, squared))
        whole = data.size // self._hop * self._hop
        self._parts.append(
            data[:whole]
            .reshape(-1, self._hop)
            .sum(axis=1, dtype=np.float64)
            .astype(np.float32)
        )
        self._rest = data[whole:].copy()

    def values(self) -> FrameValues:
        """Return the energy of every complete hop so far.

        Returns:
            FrameValues: One sum per hop.
        """
        joined = np.concatenate(self._parts)
        self._parts = [joined]  # Do not keep every hop twice.
        return joined


@dataclass(frozen=True)
class _Signal:
    """What one pass over a file collects."""

    sample_rate: int
    channels: int
    frames: int
    peak: float
    rms: float
    clipping_ratio: float
    snr_energy: FrameValues
    silence_rms: FrameValues


def _measure(file_path: Path) -> _Signal:
    """Read a file once, block by block.

    Level, silence and noise are measured on the mono mix, which is what gets
    transcribed. Clipping is counted on every channel, because mixing hides it.

    Args:
        file_path (Path): Audio file that libsndfile can read.

    Returns:
        _Signal: Totals and per-frame values.
    """
    # #CRITICAL: ExternalResources: the file is read through libsndfile and may
    # be hours long.
    # #VERIFY: it is read in blocks; the memory test in test_audio_quality.py.
    with sf.SoundFile(file_path) as audio:
        sample_rate: int = audio.samplerate  # pyright: ignore[reportAny]
        channels: int = audio.channels  # pyright: ignore[reportAny]
        silence_hop = max(1, int(sample_rate * _SILENCE_FRAME_SECONDS) // 2)
        snr_hops = _HopSums(_SNR_HOP_SAMPLES)
        silence_hops = _HopSums(silence_hop)
        frames = 0
        clipped = 0
        peak = 0.0
        energy = 0.0
        while True:
            block = np.asarray(
                audio.read(BLOCK_FRAMES, dtype="float32", always_2d=True),
                dtype=np.float32,
            )
            if block.shape[0] == 0:
                break
            np.nan_to_num(block, copy=False, posinf=1.0, neginf=-1.0)
            clipped += int(np.count_nonzero(np.abs(block) >= CLIPPING_LEVEL))
            mono: NDArray[np.float32] = block.mean(axis=1, dtype=np.float32)
            squared = np.square(mono)
            frames += mono.size
            magnitude: NDArray[np.float32] = np.abs(mono)
            peak = max(peak, float(np.max(magnitude)))
            energy += float(np.sum(squared, dtype=np.float64))
            snr_hops.add(squared)
            silence_hops.add(squared)

    rms = math.sqrt(energy / frames) if frames else 0.0

    hop_energy = snr_hops.values()
    # Digital silence at either end says nothing about the noise floor, and
    # preparation adds it in front of an audio track that starts late.
    sounding = np.flatnonzero(hop_energy)
    if sounding.size:
        hop_energy = hop_energy[sounding[0] : sounding[-1] + 1]
    snr_energy = (
        np.convolve(
            hop_energy, np.ones(_SNR_HOPS_PER_FRAME, dtype=np.float32), mode="valid"
        )
        if hop_energy.size >= _SNR_HOPS_PER_FRAME
        else np.empty(0, dtype=np.float32)
    )

    half = silence_hops.values()
    if half.size >= 2:
        silence_rms = half[:-1] + half[1:]
        silence_rms /= 2 * silence_hop
        np.sqrt(silence_rms, out=silence_rms)
    else:
        # Shorter than one frame: treat the whole recording as one.
        silence_rms = np.full(1 if frames else 0, rms, dtype=np.float32)

    return _Signal(
        sample_rate=sample_rate,
        channels=channels,
        frames=frames,
        peak=peak,
        rms=rms,
        clipping_ratio=clipped / (frames * channels) if frames else 0.0,
        snr_energy=snr_energy,
        silence_rms=silence_rms,
    )


class QualityAssessor:
    """Audio quality assessment service.

    Analyzes audio files to assess quality metrics that may impact
    transcription accuracy. Provides SNR, silence ratio, clipping
    detection, and composite quality scoring.

    Args:
        snr_excellent_db (float | None): SNR threshold for excellent quality.
        snr_good_db (float | None): SNR threshold for good quality.
        snr_fair_db (float | None): SNR threshold for fair quality.
        max_silence_ratio (float | None): Maximum acceptable silence ratio.
        max_clipping_ratio (float | None): Maximum acceptable clipping ratio.

    Example:
        >>> assessor = QualityAssessor()
        >>> metrics = assessor.assess("/path/to/audio.flac")
        >>> print(f"Quality: {metrics.quality_level}")
        >>> if metrics.warnings:
        ...     print(f"Warnings: {metrics.warnings}")
    """

    def __init__(
        self,
        snr_excellent_db: float | None = None,
        snr_good_db: float | None = None,
        snr_fair_db: float | None = None,
        max_silence_ratio: float | None = None,
        max_clipping_ratio: float | None = None,
    ) -> None:
        self.snr_excellent_db = snr_excellent_db or settings.quality_snr_excellent_db
        self.snr_good_db = snr_good_db or settings.quality_snr_good_db
        self.snr_fair_db = snr_fair_db or settings.quality_snr_fair_db
        self.max_silence_ratio = max_silence_ratio or settings.quality_max_silence_ratio
        self.max_clipping_ratio = (
            max_clipping_ratio or settings.quality_max_clipping_ratio
        )

    def assess(self, file_path: str | Path) -> AudioQualityMetrics:
        """Assess audio quality of a file.

        A silent recording scores 0 and is rated poor. Where the signal-to-noise
        ratio cannot be measured (silence, or less than 2048 samples) it is
        reported as 0 dB with a warning.

        Args:
            file_path (str | Path): Path to a WAV, FLAC or other file that
                libsndfile can read.

        Returns:
            AudioQualityMetrics: AudioQualityMetrics with quality assessment results.

        Raises:
            ValidationError: If the file doesn't exist.
            AudioProcessorError: If the file can't be read.
        """
        file_path = Path(file_path)

        if not file_path.exists():
            msg = "File not found"
            raise ValidationError(msg, field="file_path")

        logger.info("assessing_audio_quality", file_path=str(file_path))

        try:
            signal = _measure(file_path)
        except (OSError, RuntimeError) as e:
            logger.warning("audio_unreadable", file_path=str(file_path), error=str(e))
            msg = "Failed to assess audio quality"
            raise AudioProcessorError(msg, operation="quality_assessment") from e

        silent = signal.peak < SILENT_PEAK
        duration = signal.frames / signal.sample_rate
        snr = self._calculate_snr(signal.snr_energy, signal.peak)
        silence_ratio = self._calculate_silence_ratio(signal.silence_rms, signal.peak)
        snr_db = snr if snr is not None else 0.0
        rms_level_db = 20 * math.log10(signal.rms) if signal.rms > 0 else _RMS_FLOOR_DB

        if silent:
            quality_score = 0.0
            quality_level = QualityLevel.POOR
        else:
            quality_score = self._calculate_quality_score(
                snr_db=snr_db,
                silence_ratio=silence_ratio,
                clipping_ratio=signal.clipping_ratio,
            )
            quality_level = self._determine_quality_level(snr_db, quality_score)
        # A clean but clipped recording is not a good one.
        if signal.clipping_ratio > self.max_clipping_ratio and quality_level in {
            QualityLevel.EXCELLENT,
            QualityLevel.GOOD,
        }:
            quality_level = QualityLevel.FAIR

        metrics = AudioQualityMetrics(
            snr_db=snr_db,
            silence_ratio=silence_ratio,
            clipping_ratio=signal.clipping_ratio,
            peak_amplitude=signal.peak,
            rms_level_db=rms_level_db,
            duration_seconds=duration,
            sample_rate=signal.sample_rate,
            channels=signal.channels,
            quality_score=quality_score,
            quality_level=quality_level,
            warnings=tuple(
                self._generate_warnings(
                    snr_db=snr,
                    silence_ratio=silence_ratio,
                    clipping_ratio=signal.clipping_ratio,
                    peak_amplitude=signal.peak,
                    duration_seconds=duration,
                )
            ),
        )

        logger.info(
            "audio_quality_assessed",
            file_path=str(file_path),
            quality_level=quality_level.value,
            quality_score=round(quality_score, 3),
            snr_db=round(snr_db, 1),
        )
        return metrics

    def _calculate_snr(self, frame_energy: FrameValues, peak: float) -> float | None:
        """Estimate the signal-to-noise ratio from frame energies.

        Noise is taken from the quietest tenth of the frames and signal from the
        louder half, so the result depends on there being pauses. Digital
        silence at the start and end of the recording is not counted.

        Args:
            frame_energy (FrameValues): Energy of each 2048-sample frame.
            peak (float): Peak level of the recording.

        Returns:
            float | None: SNR in decibels, or None when it cannot be measured.
        """
        if peak < SILENT_PEAK or frame_energy.size == 0:
            return None

        ordered = np.sort(frame_energy)
        noise = float(np.mean(ordered[: max(1, ordered.size // 10)], dtype=np.float64))
        signal = float(np.mean(ordered[ordered.size // 2 :], dtype=np.float64))
        if signal <= 0:
            return None
        lowest, highest = _SNR_LIMITS_DB
        if noise <= 0:
            return highest  # Pauses are digital silence.
        return min(max(10 * math.log10(signal / noise), lowest), highest)

    def _calculate_silence_ratio(self, frame_rms: FrameValues, peak: float) -> float:
        """Calculate the share of silent frames.

        Args:
            frame_rms (FrameValues): RMS level of each 25 ms frame.
            peak (float): Peak level of the recording.

        Returns:
            float: Ratio of silent frames (0.0 to 1.0).
        """
        if peak < SILENT_PEAK or frame_rms.size == 0:
            return 1.0

        threshold = max(
            _loud_level(frame_rms) * 10 ** (-_SILENCE_BELOW_REFERENCE_DB / 20),
            _SILENCE_FLOOR_RMS,
        )
        return float(np.mean(frame_rms < threshold))

    def _calculate_quality_score(
        self,
        snr_db: float,
        silence_ratio: float,
        clipping_ratio: float,
    ) -> float:
        """Calculate composite quality score.

        Combines multiple metrics into a single 0.0-1.0 score.

        Args:
            snr_db (float): Signal-to-noise ratio in dB.
            silence_ratio (float): Ratio of silence (0.0-1.0).
            clipping_ratio (float): Ratio of clipped samples (0.0-1.0).

        Returns:
            float: Quality score from 0.0 (worst) to 1.0 (best).
        """
        # SNR score (0-1): Maps 0-30dB to 0-1
        snr_score = min(max(snr_db / 30.0, 0.0), 1.0)

        # Silence penalty: High silence reduces score
        silence_penalty = 1.0 - min(max(silence_ratio / 0.8, 0.0), 1.0)

        # Clipping penalty: Any clipping is bad
        clipping_penalty = 1.0 - min(max(clipping_ratio / 0.05, 0.0), 1.0)

        # Weighted combination
        # SNR is most important for transcription quality
        score = 0.5 * snr_score + 0.3 * silence_penalty + 0.2 * clipping_penalty

        return min(max(score, 0.0), 1.0)

    def _determine_quality_level(
        self,
        snr_db: float,
        quality_score: float,
    ) -> QualityLevel:
        """Determine qualitative quality level.

        Args:
            snr_db (float): Signal-to-noise ratio in dB.
            quality_score (float): Composite quality score.

        Returns:
            QualityLevel: QualityLevel enum value.
        """
        if snr_db >= self.snr_excellent_db and quality_score >= 0.8:
            return QualityLevel.EXCELLENT
        if snr_db >= self.snr_good_db and quality_score >= 0.6:
            return QualityLevel.GOOD
        if snr_db >= self.snr_fair_db and quality_score >= 0.4:
            return QualityLevel.FAIR
        return QualityLevel.POOR

    def _generate_warnings(
        self,
        snr_db: float | None,
        silence_ratio: float,
        clipping_ratio: float,
        peak_amplitude: float,
        duration_seconds: float,
    ) -> list[str]:
        """Generate quality warnings for the audio.

        Args:
            snr_db (float | None): Signal-to-noise ratio in dB, None if unmeasured.
            silence_ratio (float): Ratio of silence.
            clipping_ratio (float): Ratio of clipped samples.
            peak_amplitude (float): Maximum amplitude.
            duration_seconds (float): Length of the recording.

        Returns:
            list[str]: List of warning messages.
        """
        if peak_amplitude < SILENT_PEAK:
            return ["The recording is silent: there is nothing to transcribe."]

        warnings: list[str] = []

        if duration_seconds < _MIN_RELIABLE_SECONDS:
            warnings.append("Shorter than 1 second: measurements are not reliable.")

        if snr_db is None:
            warnings.append("SNR could not be measured and is reported as 0.")
        elif snr_db < self.snr_fair_db:
            warnings.append(f"Low signal-to-noise ratio ({snr_db:.1f} dB).")

        if silence_ratio > self.max_silence_ratio:
            warnings.append(f"High silence ratio ({silence_ratio:.1%}).")

        if clipping_ratio > self.max_clipping_ratio:
            warnings.append(
                f"Audio clipping detected ({clipping_ratio:.2%} of samples)."
            )

        if peak_amplitude < _LOW_LEVEL_PEAK:
            warnings.append("Very low audio level. Consider increasing the gain.")

        return warnings
