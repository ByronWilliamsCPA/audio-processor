"""Fixtures for unit tests."""

from __future__ import annotations

import pytest

from audio_processor.services import audio_converter


@pytest.fixture
def listed_decoders(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give AudioConverter its decoder lists without running FFmpeg.

    For tests that replace ``subprocess.run`` with one canned answer, which
    would otherwise also answer the listing of decoders.

    Args:
        monkeypatch (pytest.MonkeyPatch): Replaces the listing.
    """
    lists = audio_converter._DecoderLists(decodable="aac,h264", every="aac,h264")
    monkeypatch.setattr(audio_converter, "_decoder_lists", lambda: lists)
