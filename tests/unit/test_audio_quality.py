"""Behaviour tests for quality assessment on real audio files.

Every test writes a small file with soundfile and measures it. Nothing is
mocked.
"""

from __future__ import annotations

import tracemalloc
from typing import TYPE_CHECKING

import numpy as np
import pytest
import soundfile as sf

from audio_processor.core.exceptions import AudioProcessorError, ValidationError
from audio_processor.core.models import QualityLevel
from audio_processor.services import quality_assessor
from audio_processor.services.quality_assessor import (
    SILENT_PEAK,
    QualityAssessor,
    is_silent,
)

if TYPE_CHECKING:
    from pathlib import Path

    from numpy.typing import NDArray

RATE = 16000


def _write(path: Path, samples: NDArray[np.float64], subtype: str = "PCM_16") -> Path:
    """Write samples to a 16 kHz audio file.

    Args:
        path (Path): Destination, its suffix picks the container.
        samples (NDArray[np.float64]): Mono or (frames, channels) samples.
        subtype (str): libsndfile sample format.

    Returns:
        Path: The written file.
    """
    sf.write(path, samples, RATE, subtype=subtype)
    return path


def _tone(
    seconds: float, amplitude: float, hertz: float = 220.0
) -> NDArray[np.float64]:
    time = np.arange(int(seconds * RATE)) / RATE
    return amplitude * np.sin(2 * np.pi * hertz * time)


def _speech_like(
    seconds: int,
    amplitude: float,
    noise: float = 0.0005,
    speaking_share: float = 0.6,
) -> NDArray[np.float64]:
    """Build bursts of tone separated by pauses with a little noise.

    Args:
        seconds (int): Length of the signal.
        amplitude (float): Amplitude of the bursts.
        noise (float): Standard deviation of the background noise.
        speaking_share (float): Share of each second that holds a burst.

    Returns:
        NDArray[np.float64]: Mono samples.
    """
    rng = np.random.default_rng(7)
    signal = rng.normal(0.0, noise, seconds * RATE)
    burst = int(speaking_share * RATE)
    for start in range(0, seconds * RATE, RATE):
        signal[start : start + burst] += _tone(burst / RATE, amplitude)
    return signal


class TestSilence:
    """Silent recordings are reported as silent, not as clean audio."""

    def test_digital_silence_is_poor_and_blocked(self, tmp_path: Path) -> None:
        path = _write(tmp_path / "silence.wav", np.zeros(5 * RATE))

        metrics = QualityAssessor().assess(path)

        assert is_silent(metrics)
        assert metrics.snr_db == 0.0
        assert metrics.silence_ratio == 1.0
        assert metrics.quality_score == 0.0
        assert metrics.quality_level == QualityLevel.POOR
        assert metrics.rms_level_db == -96.0
        assert metrics.duration_seconds == pytest.approx(5.0)
        assert metrics.warnings == (
            "The recording is silent: there is nothing to transcribe.",
        )

    def test_opposite_phase_stereo_cancels_to_silence(self, tmp_path: Path) -> None:
        tone = _tone(3, 0.5)
        path = _write(tmp_path / "antiphase.wav", np.stack((tone, -tone), axis=1))

        metrics = QualityAssessor().assess(path)

        assert metrics.channels == 2
        assert is_silent(metrics)

    @pytest.mark.parametrize(
        ("peak", "silent"),
        [(SILENT_PEAK * 0.8, True), (SILENT_PEAK * 2, False)],
    )
    def test_threshold(self, tmp_path: Path, peak: float, silent: bool) -> None:
        path = _write(tmp_path / "level.wav", _tone(2, peak), subtype="FLOAT")

        assert is_silent(QualityAssessor().assess(path)) is silent

    def test_one_click_does_not_turn_quiet_speech_into_silence(
        self, tmp_path: Path
    ) -> None:
        signal = _speech_like(60, amplitude=0.008, noise=0.00002)
        signal[100_000 : 100_000 + RATE // 40] = 0.9  # 25 ms click

        metrics = QualityAssessor().assess(_write(tmp_path / "click.wav", signal))

        assert metrics.silence_ratio == pytest.approx(0.4, abs=0.05)

    # No noise at all is what noise suppression leaves in the pauses.
    @pytest.mark.parametrize("noise", [0.00002, 0.0])
    def test_one_short_loud_thump_does_not_turn_quiet_speech_into_silence(
        self, tmp_path: Path, noise: float
    ) -> None:
        signal = _speech_like(60, amplitude=0.008, noise=noise)
        signal[100_000 : 100_000 + RATE // 5] = 0.9  # A 200 ms door slam.

        metrics = QualityAssessor().assess(_write(tmp_path / "thump.wav", signal))

        assert metrics.silence_ratio == pytest.approx(0.4, abs=0.05)

    @pytest.mark.parametrize("noise", [0.002, 0.004], ids=["10dB", "5dB"])
    def test_a_thump_over_noisy_quiet_speech_silences_nothing(
        self, tmp_path: Path, noise: float
    ) -> None:
        # The pauses are only 10 dB, or 5 dB, below the speech.
        signal = _speech_like(60, amplitude=0.008, noise=noise)
        signal[100_000 : 100_000 + RATE // 5] = 0.9

        metrics = QualityAssessor().assess(_write(tmp_path / "noisy.wav", signal))

        assert metrics.silence_ratio < 0.02

    @pytest.mark.parametrize("background", ["digital_silence", "noise", "pink", "hum"])
    @pytest.mark.parametrize("seconds", [0.1, 0.15, 0.2])
    def test_a_very_short_sound_leaves_the_rest_silent(
        self, tmp_path: Path, background: str, seconds: float
    ) -> None:
        length = 20 * RATE
        if background == "noise":
            signal = np.random.default_rng(3).normal(0.0, 0.00035, length)
        elif background == "pink":
            # Room noise is louder low down, so its level wanders more.
            white = np.fft.rfft(np.random.default_rng(3).normal(0.0, 1.0, length))
            white[1:] /= np.sqrt(np.arange(1, white.size))
            white[: 20 * 20] = 0  # Nothing under 20 Hz, as from a microphone.
            signal = np.fft.irfft(white, length)
            signal *= 0.0005 / signal.std()
        elif background == "hum":
            signal = _tone(20, 0.0005, hertz=440.0)
        else:
            signal = np.zeros(length)
        burst = _tone(seconds, 0.3)
        signal[5 * RATE : 5 * RATE + burst.size] = burst

        metrics = QualityAssessor().assess(_write(tmp_path / "blip.wav", signal))

        assert metrics.silence_ratio == pytest.approx(1 - seconds / 20, abs=0.005)
        assert any("silence" in warning for warning in metrics.warnings)
        assert metrics.quality_level != QualityLevel.EXCELLENT
        assert not is_silent(metrics)

    @pytest.mark.parametrize("where", ["start", "end"])
    def test_padding_does_not_hide_that_a_sound_was_very_short(
        self, tmp_path: Path, where: str
    ) -> None:
        # Padding is digital silence too, but it is not the background.
        noisy = np.random.default_rng(3).normal(0.0, 0.00035, 20 * RATE)
        burst = _tone(0.15, 0.3)
        noisy[5 * RATE : 5 * RATE + burst.size] = burst
        pad = np.zeros(5 * RATE)
        signal = np.concatenate((pad, noisy) if where == "start" else (noisy, pad))

        metrics = QualityAssessor().assess(_write(tmp_path / "padded.wav", signal))

        assert metrics.silence_ratio == pytest.approx(1 - 0.15 / 25, abs=0.005)

    def test_sparse_speech_is_mostly_silent(self, tmp_path: Path) -> None:
        signal = _speech_like(20, amplitude=0.3, speaking_share=0.05)

        metrics = QualityAssessor().assess(_write(tmp_path / "sparse.wav", signal))

        assert metrics.silence_ratio == pytest.approx(0.95, abs=0.02)
        assert any("silence" in warning for warning in metrics.warnings)

    def test_a_little_speech_in_a_long_quiet_recording(self, tmp_path: Path) -> None:
        # Half a second of sound in 200 s: under 1 percent of the frames.
        rng = np.random.default_rng(11)
        signal = rng.normal(0.0, 0.0005, 200 * RATE)
        signal[RATE : RATE + RATE // 2] += _tone(0.5, 0.3)

        metrics = QualityAssessor().assess(_write(tmp_path / "idle.wav", signal))

        assert metrics.silence_ratio > 0.99
        assert any("silence" in warning for warning in metrics.warnings)
        assert metrics.quality_level != QualityLevel.EXCELLENT

    def test_many_clicks_do_not_set_the_level(self, tmp_path: Path) -> None:
        signal = _speech_like(60, amplitude=0.008, noise=0.00002)
        for start in range(RATE * 3 // 4, signal.size, RATE):
            signal[start : start + RATE // 100] = 0.9  # 10 ms, once a second

        metrics = QualityAssessor().assess(_write(tmp_path / "typing.wav", signal))

        assert metrics.silence_ratio == pytest.approx(0.4, abs=0.05)


class TestPadding:
    """Silence added to keep the timeline is not the recording's noise floor."""

    @pytest.mark.parametrize("where", ["start", "end"])
    def test_snr_ignores_digital_silence_at_the_edges(
        self, tmp_path: Path, where: str
    ) -> None:
        noisy = _speech_like(60, amplitude=0.2, noise=0.05)
        pad = np.zeros(noisy.size // 4)
        padded = np.concatenate((pad, noisy) if where == "start" else (noisy, pad))
        assessor = QualityAssessor()

        plain = assessor.assess(_write(tmp_path / "plain.wav", noisy))
        metrics = assessor.assess(_write(tmp_path / "padded.wav", padded))

        assert plain.snr_db < 12
        assert metrics.snr_db == pytest.approx(plain.snr_db, abs=0.5)
        assert metrics.quality_level == plain.quality_level


class TestClipping:
    """Clipping is counted on every channel and lowers the rating."""

    def test_clipped_speech_is_not_rated_good(self, tmp_path: Path) -> None:
        signal = np.clip(_speech_like(10, amplitude=2.0), -1.0, 1.0)
        expected = float(np.mean(np.abs(signal) >= 0.99))

        metrics = QualityAssessor().assess(_write(tmp_path / "clip.wav", signal))

        assert metrics.clipping_ratio == pytest.approx(expected, abs=0.001)
        assert metrics.clipping_ratio > 0.3
        assert metrics.snr_db > 25
        assert metrics.quality_level in {QualityLevel.FAIR, QualityLevel.POOR}
        assert any("clipping" in warning for warning in metrics.warnings)

    def test_one_clipped_channel_is_not_hidden_by_the_mix(self, tmp_path: Path) -> None:
        clipped = np.clip(_tone(2, 2.0), -1.0, 1.0)
        quiet = _tone(2, 0.1)
        path = _write(tmp_path / "half.wav", np.stack((clipped, quiet), axis=1))

        metrics = QualityAssessor().assess(path)

        assert metrics.clipping_ratio == pytest.approx(
            np.mean(np.abs(clipped) >= 0.99) / 2, abs=0.001
        )


class TestVeryShortAudio:
    """Too little audio is reported as unmeasured rather than as clean."""

    def test_shorter_than_one_snr_frame(self, tmp_path: Path) -> None:
        path = _write(tmp_path / "blip.wav", _tone(0.05, 0.5))

        metrics = QualityAssessor().assess(path)

        assert metrics.duration_seconds == pytest.approx(0.05)
        assert metrics.snr_db == 0.0
        assert metrics.quality_level == QualityLevel.POOR
        assert metrics.silence_ratio == 0.0
        assert any("Shorter than 1 second" in w for w in metrics.warnings)
        assert any("could not be measured" in w for w in metrics.warnings)

    def test_shorter_than_one_silence_frame(self, tmp_path: Path) -> None:
        path = _write(tmp_path / "tiny.wav", _tone(0.005, 0.5))

        metrics = QualityAssessor().assess(path)

        assert metrics.silence_ratio == 0.0
        assert not is_silent(metrics)

    def test_no_samples_at_all(self, tmp_path: Path) -> None:
        path = _write(tmp_path / "empty.wav", np.zeros(0))

        metrics = QualityAssessor().assess(path)

        assert metrics.duration_seconds == 0.0
        assert is_silent(metrics)
        assert metrics.clipping_ratio == 0.0


class TestStreaming:
    """Reading in blocks gives the whole-file numbers in bounded memory."""

    def test_matches_a_whole_file_calculation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        signal = _speech_like(5, amplitude=0.4, noise=0.01)
        path = _write(tmp_path / "noisy.wav", signal, subtype="FLOAT")
        # An awkward block size puts block edges inside frames.
        monkeypatch.setattr(quality_assessor, "BLOCK_FRAMES", 997)

        metrics = QualityAssessor().assess(path)

        mono = signal.astype(np.float32).astype(np.float64)
        energy = np.sort(
            [np.sum(mono[i : i + 2048] ** 2) for i in range(0, mono.size - 2047, 512)]
        )
        snr = 10 * np.log10(
            energy[energy.size // 2 :].mean() / energy[: energy.size // 10].mean()
        )
        assert metrics.snr_db == pytest.approx(snr, abs=1e-3)
        assert metrics.rms_level_db == pytest.approx(
            10 * np.log10(np.mean(mono**2)), abs=1e-3
        )
        assert metrics.peak_amplitude == pytest.approx(np.abs(mono).max())

    def test_memory_does_not_grow_with_the_audio(self, tmp_path: Path) -> None:
        path = tmp_path / "ten_minutes.flac"
        minute = (_speech_like(60, amplitude=0.3) * 32767).astype(np.int16)
        with sf.SoundFile(path, "w", RATE, 1, subtype="PCM_16") as audio:
            for _ in range(10):
                audio.write(minute)

        tracemalloc.start()
        try:
            metrics = QualityAssessor().assess(path)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert metrics.duration_seconds == pytest.approx(600.0)
        # Holding the 10 minutes as float64 would alone take 77 MB.
        assert peak < 20 * 1024 * 1024


class TestBadInput:
    """Unreadable input fails without telling the client server paths."""

    def test_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(ValidationError) as caught:
            QualityAssessor().assess(tmp_path / "missing.wav")

        assert str(tmp_path) not in str(caught.value)

    def test_not_an_audio_file(self, tmp_path: Path) -> None:
        path = tmp_path / "text.wav"
        path.write_text("not audio")

        with pytest.raises(AudioProcessorError) as caught:
            QualityAssessor().assess(path)

        assert str(tmp_path) not in str(caught.value)

    def test_non_finite_samples(self, tmp_path: Path) -> None:
        signal = _tone(2, 0.5)
        signal[10] = np.nan
        signal[20] = np.inf

        metrics = QualityAssessor().assess(
            _write(tmp_path / "nan.wav", signal, subtype="FLOAT")
        )

        assert np.isfinite(metrics.snr_db)
        assert np.isfinite(metrics.rms_level_db)
        assert metrics.peak_amplitude == 1.0
