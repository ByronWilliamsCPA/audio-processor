"""Tests for the saved responses and call markers on disk."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import textwrap
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from audio_processor.asr import raw_store
from audio_processor.asr.base import RawTranscription
from audio_processor.asr.raw_store import (
    DamagedResponseError,
    RawStore,
    keyterms_digest,
    request_fingerprint,
)

RAW = RawTranscription(
    provider="elevenlabs",
    model="scribe_v3",
    body=b'{"text": "\xc3\xa9"}\n',
    request_params={"model_id": "scribe_v3", "keyterms": ["b", "a"]},
    audio_sha256="a" * 64,
    received_at=datetime(2026, 12, 25, 6, 30, 1, 250000, tzinfo=UTC),
    elapsed_seconds=12.5,
    vendor_cost_usd=Decimal("0.0035"),
    request_id="t-1",
)


def fingerprint(raw):
    return request_fingerprint(
        provider=raw.provider,
        model=raw.model,
        audio_sha256=raw.audio_sha256,
        request_params=raw.request_params,
    )


KEY = fingerprint(RAW)


@pytest.fixture
def store(tmp_path):
    return RawStore(tmp_path / "jobs" / "job-1")


def sidecar_of(store):
    (path,) = store.directory.glob("*.meta.json")
    return path


def test_round_trip(store):
    path = store.save(RAW)

    assert path == store.response_path("elevenlabs", KEY)
    assert path.read_bytes() == RAW.body
    assert store.load("elevenlabs", KEY) == RAW


def test_round_trip_without_optional_values(store):
    raw = replace(RAW, vendor_cost_usd=None, request_id=None)
    store.save(raw)

    assert store.load("elevenlabs", KEY) == raw


def test_sidecar_records_what_was_sent(store):
    store.save(RAW)

    fields = json.loads(sidecar_of(store).read_text())

    assert fields["audio_sha256"] == "a" * 64
    assert fields["provider"] == "elevenlabs"
    assert fields["model"] == "scribe_v3"
    assert fields["request_params"] == RAW.request_params
    assert fields["keyterms_sha256"] == hashlib.sha256(b"a\nb").hexdigest()
    assert fields["response_sha256"] == hashlib.sha256(RAW.body).hexdigest()


def test_files_are_private_and_no_temporary_file_remains(store):
    store.save(RAW)
    store.begin_call("elevenlabs", KEY)

    files = list(store.directory.iterdir())

    assert len(files) == 3
    if os.name == "posix":  # Windows has no file modes to check.
        assert {stat.S_IMODE(path.stat().st_mode) for path in files} == {0o600}
        assert stat.S_IMODE(store.directory.stat().st_mode) == 0o700


def test_nothing_saved(store):
    assert store.load("elevenlabs", KEY) is None
    assert store.pending_call("elevenlabs") is None
    assert not store.directory.exists()


def test_a_save_interrupted_between_the_two_writes(store, monkeypatch):
    write = raw_store._write_atomic

    def write_response_only(path, data):
        if path.name.endswith(".meta.json"):
            raise KeyboardInterrupt
        write(path, data)

    monkeypatch.setattr(raw_store, "_write_atomic", write_response_only)

    with pytest.raises(KeyboardInterrupt):
        store.save(RAW)

    assert store.response_path("elevenlabs", KEY).read_bytes() == RAW.body
    assert store.load("elevenlabs", KEY) is None


@pytest.mark.parametrize(
    "damage",
    [
        lambda store: store.response_path("elevenlabs", KEY).write_bytes(b"{}"),
        lambda store: store.response_path("elevenlabs", KEY).unlink(),
        lambda store: sidecar_of(store).write_bytes(b"{"),
        lambda store: sidecar_of(store).write_bytes(b"[]"),
        lambda store: sidecar_of(store).write_bytes(b"{}"),
    ],
    ids=["changed", "missing", "half-written", "not-object", "empty"],
)
def test_damaged_files_are_reported(store, damage):
    store.save(RAW)
    damage(store)

    with pytest.raises(DamagedResponseError):
        store.load("elevenlabs", KEY)


def test_the_newest_response_of_a_vendor_is_found_by_its_sidecar(store):
    assert store.load_latest("elevenlabs") is None
    later = replace(
        RAW, audio_sha256="b" * 64, received_at=datetime(2026, 12, 26, tzinfo=UTC)
    )
    store.save(later)
    store.save(RAW)

    assert store.load_latest("elevenlabs") == later
    assert store.load_latest("deepgram") is None


@pytest.mark.parametrize(
    "damage",
    [
        lambda store: sidecar_of(store).write_bytes(b"{"),
        lambda store: sidecar_of(store).write_bytes(b"{}"),
        lambda store: sidecar_of(store).write_bytes(b'{"fingerprint": "elsewhere"}'),
    ],
    ids=["half-written", "empty", "wrong-name"],
)
def test_the_newest_response_is_not_guessed_from_damaged_files(store, damage):
    store.save(RAW)
    damage(store)

    with pytest.raises(DamagedResponseError):
        store.load_latest("elevenlabs")


def test_a_call_can_be_claimed_once(store):
    assert store.begin_call("deepgram", "first") is True
    assert store.begin_call("deepgram", "second") is False
    assert store.pending_call("deepgram") == "first"
    assert store.begin_call("elevenlabs", "other") is True

    store.clear_call("deepgram")
    store.clear_call("deepgram")

    assert store.pending_call("deepgram") is None
    assert store.begin_call("deepgram", "third") is True


@pytest.mark.skipif(
    sys.platform == "win32", reason="needs RLIMIT_FSIZE to make the write fail"
)
def test_a_marker_that_cannot_be_written_is_not_left_behind(store):
    """On a full disk nothing is sent, so nothing may block a later attempt."""
    script = textwrap.dedent(
        """
        import resource, sys
        from pathlib import Path
        from audio_processor.asr.raw_store import RawStore

        _, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, hard))  # no byte fits
        try:
            RawStore(Path(sys.argv[1])).begin_call("deepgram", "first")
        except OSError:
            sys.exit(3)
        """
    )

    # A separate process, so the limit cannot reach the test run itself.
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script, str(store.directory)], check=False
    )

    assert done.returncode == 3
    assert store.pending_call("deepgram") is None
    assert store.begin_call("deepgram", "first") is True


def test_an_unreadable_marker_still_counts(store):
    store.begin_call("deepgram", "first")
    (store.directory / "deepgram.call-started.json").write_bytes(b"")

    assert store.pending_call("deepgram") == ""
    assert store.begin_call("deepgram", "first") is False


def test_fingerprint_ignores_the_order_of_repeated_parameters():
    reordered = replace(
        RAW, request_params={"keyterms": ["a", "b"], "model_id": "scribe_v3"}
    )

    assert fingerprint(reordered) == KEY


@pytest.mark.parametrize(
    "change",
    [
        {"provider": "deepgram"},
        {"model": "scribe_v2"},
        {"audio_sha256": "b" * 64},
        {"request_params": {"model_id": "scribe_v3", "keyterms": ["a"]}},
        {"request_params": {"model_id": "scribe_v3"}},
    ],
)
def test_fingerprint_changes_with_anything_billed(change):
    assert fingerprint(replace(RAW, **change)) != KEY


def test_keyterms_digest_for_both_parameter_names():
    assert keyterms_digest({"keyterm": ["b", "a"]}) == keyterms_digest(
        {"keyterms": ["a", "b"]}
    )
    assert keyterms_digest({}) == hashlib.sha256(b"").hexdigest()
