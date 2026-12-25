"""The queued job: every way it can end.

FFmpeg is replaced by a stand-in with the converter's signature that writes a
small FLAC. Everything else is real: the quality check, the vendor client over
HTTP to a localhost server, the output files and the job store.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import stat
import sys
import threading
import uuid
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import create_autospec

import anyio
import anyio.to_thread
import numpy as np
import pytest
import pytest_asyncio
import soundfile as sf
from arq.worker import Retry
from pydantic import SecretStr

from audio_processor.asr.base import ASRRequest
from audio_processor.core.config import settings
from audio_processor.core.exceptions import TranscriptionError, ValidationError
from audio_processor.core.job_files import sweep_orphans, upload_path, work_dir
from audio_processor.core.job_store import InMemoryJobStore
from audio_processor.core.models import AudioJobInput, PreparedAudio
from audio_processor.jobs import pipeline
from audio_processor.jobs.audio_tasks import process_audio_job
from audio_processor.jobs.deadline import StageDeadline
from audio_processor.services.audio_converter import AudioConverter
from audio_processor.services.callbacks import CallbackSender
from tests.callback_receiver import SECRET, CallbackReceiver
from tests.fake_vendor import FIXTURES, KEY, FakeVendor

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Iterator

pytestmark = pytest.mark.asyncio


class Converter:
    """What the stand-in for FFmpeg does, and what it wrote."""

    def __init__(self) -> None:
        self.written: list[Path] = []
        self.level = 0.5
        self.error: Exception | None = None
        # While set, ``prepare`` waits for it before writing.
        self.gate: threading.Event | None = None
        self.entered = threading.Event()
        self.finished = threading.Event()

    def prepare(
        self,
        input_path: str | Path,
        output_path: str | Path | None = None,
        *,
        timeout_seconds: float | None = None,
    ) -> PreparedAudio:
        _ = input_path, timeout_seconds
        self.entered.set()
        if self.gate is not None:
            assert self.gate.wait(timeout=10)
        if self.error is not None:
            raise self.error
        assert output_path is not None
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        seconds = np.arange(32_000) / 16_000
        sf.write(target, self.level * np.sin(2 * np.pi * 440 * seconds), 16_000)
        self.written.append(target)
        self.finished.set()
        return PreparedAudio(
            path=target,
            sha256=hashlib.sha256(target.read_bytes()).hexdigest(),
            duration_seconds=2.0,
            sample_rate=16_000,
            channels=1,
            size_bytes=target.stat().st_size,
        )


@pytest.fixture
def converter(monkeypatch: pytest.MonkeyPatch) -> Converter:
    """Replace FFmpeg conversion."""
    fake = Converter()
    double = create_autospec(AudioConverter, instance=True)
    double.prepare.side_effect = fake.prepare
    monkeypatch.setattr(pipeline, "AudioConverter", lambda temp_dir=None: double)
    return fake


@pytest_asyncio.fixture(autouse=True)
async def prepared_files_are_removed(converter: Converter) -> AsyncIterator[None]:
    """Fail any test that leaves a prepared file behind.

    Autouse, so that every test gets the check without asking for it
    (tests/CLAUDE.md, resource invariants). A conversion a test held back is
    released first, because the job's thread writes its file after the job.
    """
    yield
    if converter.gate is not None:
        converter.gate.set()
        assert await anyio.to_thread.run_sync(converter.finished.wait, 5)
    with anyio.move_on_after(5):
        while any(path.exists() for path in converter.written):  # noqa: ASYNC110
            await anyio.sleep(0.01)
    assert [path for path in converter.written if path.exists()] == []


@pytest.fixture
def vendor() -> Iterator[FakeVendor]:
    """Run the fake vendor APIs."""
    server = FakeVendor()
    yield server
    server.close()


@pytest.fixture(autouse=True)
def directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vendor: FakeVendor
) -> Path:
    """Point the settings at this test's directories and the fake vendor."""
    temp = tmp_path / "temp"
    temp.mkdir()
    for name, value in {
        "audio_temp_dir": str(temp),
        "artifact_dir": str(tmp_path / "artifacts"),
        "asr_provider": "deepgram",
        "asr_max_attempts": 3,
        "job_max_retries": 3,
        "job_timeout_seconds": 60,
        "deepgram_api_key": SecretStr(KEY),
        "deepgram_base_url": vendor.url,
    }.items():
        monkeypatch.setattr(settings, name, value)
    return temp


@pytest.fixture
def store() -> InMemoryJobStore:
    """An empty job store."""
    return InMemoryJobStore()


class Job:
    """One submitted job."""

    def __init__(self, store: InMemoryJobStore, temp: Path) -> None:
        self.store = store
        self.temp = temp
        self.id = str(uuid.uuid4())
        self.upload = upload_path(temp, self.id, ".wav")

    async def submit(self, **options: Any) -> Job:
        await anyio.Path(self.upload).write_bytes(b"RIFF0000WAVE")
        values = AudioJobInput(
            file_path=str(self.upload),
            original_filename="meeting.wav",
            file_size_bytes=12,
            content_type="audio/wav",
            **options,
        )
        await self.store.create(
            self.id,
            {
                "status": "queued",
                "input": values.model_dump(mode="json"),
                "created_at": datetime.now(UTC).isoformat(),
            },
        )
        return self

    async def run(self, attempt: int = 1, **extra: object) -> dict[str, str]:
        context: dict[str, object] = {"job_store": self.store, "job_try": attempt}
        return await process_audio_job({**context, **extra}, self.id)

    async def record(self) -> dict[str, Any]:
        record = await self.store.get(self.id)
        assert record is not None
        return record

    async def is_preparing(self) -> bool:
        return (await self.record())["status"] == "preprocessing"

    def artifacts(self) -> Path:
        return Path(settings.artifact_dir) / self.id

    def left_over(self) -> list[str]:
        return sorted(path.name for path in self.temp.iterdir())


@pytest.fixture
def job(store: InMemoryJobStore, directories: Path) -> Job:
    """A job that has not been submitted yet."""
    return Job(store, directories)


async def _wait_for(event: threading.Event) -> None:
    assert await anyio.to_thread.run_sync(event.wait, 10)


async def _until(condition: Callable[[], Awaitable[bool]]) -> None:
    """Poll for something that has no event to wait on."""
    with anyio.fail_after(5):
        while not await condition():  # noqa: ASYNC110
            await anyio.sleep(0.01)


async def _assert_nothing_left(job: Job, vendor: FakeVendor) -> None:
    """Assert that a job abandoned during a vendor call leaves no file.

    Windows cannot delete a file that the abandoned call still has open, so
    there the sweep has to remove it once the call has let go.
    """
    if sys.platform == "win32":
        vendor.release.set()
        with anyio.fail_after(10):
            while job.left_over():
                await sweep_orphans(job.temp, job.store, older_than_seconds=3600)
                await anyio.sleep(0.05)
    assert job.left_over() == []


async def test_a_job_completes_with_real_facts_and_files(
    job: Job, converter: Converter, vendor: FakeVendor
) -> None:
    await job.submit(keyterms=("Hortense",))

    outcome = await job.run()

    record = await job.record()
    transcription = record["result"]["transcription"]
    assert outcome == {"job_id": job.id, "status": "completed"}
    assert record["status"] == "completed"
    assert record["completed_at"]
    assert record["attempt"] == 1
    assert record["max_attempts"] == 3
    assert transcription["word_count"] > 100
    assert transcription["speaker_count"] == 2  # what the recorded response holds
    assert transcription["duration_seconds"] > 60
    assert float(transcription["cost_usd"]) > 0
    assert transcription["vendor_requests"] == 1
    assert record["result"]["quality"]["quality_level"]
    names = record["result"]["artifacts"]
    assert {"transcript.txt", "docling_dom.json", "review.json"} <= set(names)
    assert all((job.artifacts() / name).stat().st_size for name in names)
    assert vendor.requests[0].query["keyterm"] == ["Hortense"]
    assert job.left_over() == []
    # Transcripts live on disk, so the record stays small.
    assert len(json.dumps(record)) < 10_000


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no file modes")
async def test_the_transcript_folders_are_for_their_owner_only(
    job: Job, converter: Converter
) -> None:
    await job.submit()

    await job.run()

    folder = job.artifacts()
    modes = {
        path.name: stat.S_IMODE(path.stat().st_mode)
        for path in (folder.parent, folder, folder / "raw")
    }
    assert modes == {"artifacts": 0o700, job.id: 0o700, "raw": 0o700}


async def test_silent_audio_is_never_sent_to_the_vendor(
    job: Job, converter: Converter, vendor: FakeVendor
) -> None:
    converter.level = 0.0005
    await job.submit()

    await job.run()

    record = await job.record()
    assert record["status"] == "failed"
    assert record["error_code"] == "QUALITY_TOO_LOW"
    assert "silent" in record["error"]
    assert vendor.requests == []
    assert job.left_over() == []


async def test_a_missing_key_fails_the_job_before_any_work(
    job: Job,
    converter: Converter,
    vendor: FakeVendor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "deepgram_api_key", None)
    await job.submit()

    await job.run()

    record = await job.record()
    assert record["status"] == "failed"
    assert record["error_code"] == "ASR_NOT_CONFIGURED"
    assert record.get("result") is None
    assert converter.written == []
    assert vendor.requests == []
    assert job.left_over() == []


async def test_a_recording_without_speech_is_not_completed(
    job: Job, converter: Converter, vendor: FakeVendor
) -> None:
    response = json.loads((FIXTURES / "deepgram_nova3.json").read_bytes())
    alternative = response["results"]["channels"][0]["alternatives"][0]
    alternative.update(transcript="", words=[])
    alternative.pop("paragraphs", None)
    response["results"]["utterances"] = []
    vendor.body = json.dumps(response).encode()
    await job.submit()

    await job.run()

    record = await job.record()
    assert record["status"] == "failed"
    assert record["error_code"] == "NO_SPEECH"
    assert record.get("result") is None
    assert not (job.artifacts() / "transcript.txt").exists()
    assert job.left_over() == []


async def test_a_rejected_key_fails_once_and_is_not_repeated(
    job: Job, converter: Converter, vendor: FakeVendor
) -> None:
    vendor.statuses = [401]
    await job.submit()

    await job.run()

    record = await job.record()
    assert record["error_code"] == "ASR_AUTH_ERROR"
    assert KEY not in json.dumps(record)
    assert len(vendor.requests) == 1


async def test_an_error_that_cannot_be_billed_is_retried_by_the_queue(
    job: Job,
    converter: Converter,
    vendor: FakeVendor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "asr_max_attempts", 1)
    vendor.statuses = [429]
    await job.submit()

    with pytest.raises(Retry) as retry:
        await job.run(attempt=1)

    waiting = await job.record()
    assert retry.value.defer_score == 10_000  # milliseconds
    assert waiting["status"] == "queued"
    assert job.upload.exists()
    assert not work_dir(job.temp, job.id).exists()

    await job.run(attempt=2)

    record = await job.record()
    assert record["status"] == "completed"
    assert record["attempt"] == 2
    assert len(vendor.requests) == 2
    assert job.left_over() == []


@pytest.mark.parametrize(
    ("attempt", "retry_after"), [(3, None), (1, "3600")], ids=["last", "too-long"]
)
async def test_a_retry_that_cannot_happen_fails_the_job(
    job: Job,
    converter: Converter,
    vendor: FakeVendor,
    monkeypatch: pytest.MonkeyPatch,
    attempt: int,
    retry_after: str | None,
) -> None:
    monkeypatch.setattr(settings, "asr_max_attempts", 1)
    vendor.statuses = [429]
    if retry_after:
        vendor.error_headers = {"Retry-After": retry_after}
    await job.submit()

    await job.run(attempt=attempt)

    record = await job.record()
    assert record["status"] == "failed"
    assert record["error_code"] == "ASR_ERROR"
    assert job.left_over() == []


async def test_a_vendor_that_does_not_answer_times_the_job_out(
    job: Job,
    converter: Converter,
    vendor: FakeVendor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "job_timeout_seconds", 1)
    vendor.release.clear()
    await job.submit()

    await job.run()

    record = await job.record()
    assert record["status"] == "failed"
    assert record["error_code"] == "ASR_TIMEOUT"
    await _assert_nothing_left(job, vendor)


async def test_a_retry_the_budget_cannot_reach_is_not_waited_for(
    job: Job,
    converter: Converter,
    vendor: FakeVendor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "job_timeout_seconds", 20)
    vendor.statuses = [429]
    vendor.error_headers = {"Retry-After": "30"}
    await job.submit()

    with anyio.fail_after(10):
        await job.run()

    assert (await job.record())["status"] == "failed"
    assert len(vendor.requests) == 1


async def test_the_wait_for_the_vendor_ends_with_the_job_budget(
    converter: Converter, vendor: FakeVendor, tmp_path: Path
) -> None:
    # The configured wait is 900 seconds, so only the budget can end this one.
    assert settings.asr_timeout_seconds > 60
    vendor.release.clear()
    audio = converter.prepare(tmp_path / "in.wav", tmp_path / "prepared.flac")
    call = partial(
        pipeline.transcribe,
        audio,
        ASRRequest(),
        None,
        tmp_path / "raw",
        deadline=StageDeadline(1),
        stop=threading.Event(),
    )

    with anyio.fail_after(10), pytest.raises(TranscriptionError):
        _ = await anyio.to_thread.run_sync(call, abandon_on_cancel=True)

    audio.path.unlink()


async def test_a_stage_over_time_fails_and_its_thread_leaves_no_file(
    job: Job, converter: Converter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "job_timeout_seconds", 0.2)
    converter.gate = threading.Event()
    await job.submit()

    await job.run()

    record = await job.record()
    assert record["status"] == "failed"
    assert record["error_code"] == "INTERNAL_ERROR"
    assert "time limit" in record["error"]
    assert job.left_over() == []

    # The abandoned thread now writes its file, and must remove it again.
    converter.gate.set()
    await _wait_for(converter.finished)

    async def cleaned() -> bool:
        return job.left_over() == []

    await _until(cleaned)


async def test_a_job_run_again_uses_the_saved_response(
    job: Job,
    converter: Converter,
    vendor: FakeVendor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rendering, proceed = threading.Event(), threading.Event()
    render = pipeline.render_artifacts

    def held(*args: Any) -> dict[str, str]:
        rendering.set()
        assert proceed.wait(timeout=10)
        return render(*args)

    monkeypatch.setattr(pipeline, "render_artifacts", held)
    await job.submit()
    first = asyncio.create_task(job.run(attempt=1))
    await _wait_for(rendering)

    first.cancel()  # What the queue does to a job when its worker stops.
    with pytest.raises(asyncio.CancelledError):
        await first
    proceed.set()

    interrupted = await job.record()
    assert interrupted["status"] == "postprocessing"
    assert job.upload.exists()
    assert not work_dir(job.temp, job.id).exists()

    await job.run(attempt=2)

    record = await job.record()
    assert record["status"] == "completed"
    assert record["result"]["transcription"]["reused_saved_response"] is True
    assert len(vendor.requests) == 1
    assert job.left_over() == []


async def test_half_written_outputs_of_a_killed_worker_are_removed(
    job: Job, converter: Converter
) -> None:
    await job.submit()
    raw = job.artifacts() / "raw"
    raw.mkdir(parents=True)
    # What a kill between a write and its rename leaves behind.
    half_written = job.artifacts() / ".tmp-k1ll3d.part"
    half_written.write_text("Speaker 1: half a sen")
    # This one may be the only copy of a paid response, so it stays.
    paid = raw / ".tmp-pa1d.part"
    paid.write_text("{")

    await job.run(attempt=2)

    assert (await job.record())["status"] == "completed"
    assert not half_written.exists()
    assert paid.exists()


@pytest.mark.parametrize("change", ["model", "privacy setting", "FFmpeg build"])
async def test_a_job_run_again_after_a_change_does_not_pay_again(
    job: Job,
    converter: Converter,
    vendor: FakeVendor,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """A deployment can change what a second attempt would send."""
    rendering, proceed = threading.Event(), threading.Event()
    render = pipeline.render_artifacts

    def held(*args: Any) -> dict[str, str]:
        rendering.set()
        assert proceed.wait(timeout=10)
        return render(*args)

    monkeypatch.setattr(pipeline, "render_artifacts", held)
    await job.submit()
    first = asyncio.create_task(job.run(attempt=1))
    await _wait_for(rendering)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    proceed.set()

    if change == "model":
        monkeypatch.setattr(settings, "deepgram_model", "nova-2")
    elif change == "privacy setting":
        monkeypatch.setattr(settings, "deepgram_mip_opt_out", False)
    else:
        converter.level = 0.4  # Other prepared bytes for the same upload.
    await job.run(attempt=2)

    record = await job.record()
    assert record["status"] == "completed", record
    assert len(vendor.requests) == 1
    assert record["result"]["transcription"]["reused_saved_response"] is True
    assert record["result"]["transcription"]["model"] == "nova-3"
    # The metadata names the audio that was sent, not the one prepared again.
    metadata = json.loads((job.artifacts() / "TranscriptMetadata.json").read_text())
    sent = hashlib.sha256(vendor.requests[0].body).hexdigest()
    assert sent in json.dumps(metadata)


@pytest.mark.parametrize("in_vendor_call", [True, False])
async def test_an_interrupted_last_attempt_ends_as_failed(
    job: Job,
    converter: Converter,
    vendor: FakeVendor,
    in_vendor_call: bool,
) -> None:
    if in_vendor_call:
        vendor.release.clear()
        busy = vendor.received
    else:
        converter.gate = threading.Event()
        busy = converter.entered
    await job.submit()
    task = asyncio.create_task(job.run(attempt=3))
    # Cancel only once the call or the conversion thread is really running.
    await _wait_for(busy)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    record = await job.record()
    expected = "OUTCOME_UNKNOWN" if in_vendor_call else "INTERNAL_ERROR"
    assert record["status"] == "failed"
    assert record["error_code"] == expected
    await _assert_nothing_left(job, vendor)
    vendor.release.set()
    if converter.gate is not None:
        converter.gate.set()


async def test_a_call_with_no_saved_answer_is_not_sent_again(
    job: Job, converter: Converter, vendor: FakeVendor
) -> None:
    await job.submit()
    raw = job.artifacts() / "raw"
    raw.mkdir(parents=True)
    # The mark a killed worker leaves: a call started, nothing was saved.
    (raw / "deepgram.call-started.json").write_text('{"fingerprint": "x"}')

    await job.run(attempt=2)

    record = await job.record()
    assert record["error_code"] == "OUTCOME_UNKNOWN"
    assert "billed again" in record["error"]
    assert str(raw) not in record["error"]
    assert vendor.requests == []


@pytest.mark.parametrize(
    ("error", "code", "text"),
    [
        (
            ValidationError(
                "No audio in /srv/private/x.wav", error_code="INVALID_FILE_TYPE"
            ),
            "INVALID_FILE_TYPE",
            "No audio in [path]",
        ),
        (
            RuntimeError("secret detail at /srv/private"),
            "INTERNAL_ERROR",
            "An unexpected error occurred",
        ),
    ],
)
async def test_a_failure_is_recorded_without_server_details(
    job: Job, converter: Converter, error: Exception, code: str, text: str
) -> None:
    converter.error = error
    await job.submit()

    await job.run()

    record = await job.record()
    assert record["status"] == "failed"
    assert record["error_code"] == code
    assert record["error"] == text
    assert job.left_over() == []


async def test_a_missing_upload_fails_the_job(job: Job, converter: Converter) -> None:
    await job.submit()
    job.upload.unlink()

    await job.run()

    record = await job.record()
    assert record["error_code"] == "INTERNAL_ERROR"
    assert "no longer available" in record["error"]


async def test_a_finished_job_is_left_alone_and_its_files_removed(
    job: Job, converter: Converter, vendor: FakeVendor
) -> None:
    await job.submit()
    await job.store.update(job.id, status="failed", error="job lost")

    outcome = await job.run()

    record = await job.record()
    assert outcome["status"] == "failed"
    assert record["error"] == "job lost"
    assert converter.written == []
    assert vendor.requests == []
    assert job.left_over() == []


async def test_a_job_without_a_record_only_removes_its_files(
    job: Job, converter: Converter, vendor: FakeVendor
) -> None:
    job.upload.write_bytes(b"expired")

    outcome = await job.run()

    assert outcome["status"] == "missing"
    assert await job.store.get(job.id) is None
    assert vendor.requests == []
    assert job.left_over() == []


async def test_a_job_finished_by_another_writer_is_not_brought_back(
    job: Job,
    converter: Converter,
    vendor: FakeVendor,
) -> None:
    converter.gate = threading.Event()
    await job.submit()
    task = asyncio.create_task(job.run())
    await _until(job.is_preparing)

    await job.store.update(job.id, status="failed", error="job lost")
    converter.gate.set()
    await task

    record = await job.record()
    assert record["status"] == "failed"
    assert record["error"] == "job lost"
    assert vendor.requests == []
    assert job.left_over() == []


async def test_a_retry_is_called_back_as_queued_and_then_starts_again(
    job: Job, vendor: FakeVendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    receiver = CallbackReceiver()
    for name, value in {
        "callback_allowed_hosts": receiver.host,
        "callback_secret": SecretStr(SECRET),
        "callback_allow_http": True,
        "asr_max_attempts": 1,
    }.items():
        monkeypatch.setattr(settings, name, value)
    vendor.statuses = [503]
    callbacks = CallbackSender()
    try:
        await job.submit(callback_url=f"{receiver.url}/status")

        with pytest.raises(Retry):
            await job.run(callbacks=callbacks)
        await job.run(attempt=2, callbacks=callbacks)
        await callbacks.drain()
    finally:
        receiver.close()

    assert receiver.states() == [
        "conditioning",
        "transcribing",
        "queued",
        "conditioning",
        "transcribing",
        "assembling",
        "completed",
    ]


class _UnreadableOnce(InMemoryJobStore):
    """A store whose next read fails, as Redis does when it drops away."""

    def __init__(self) -> None:
        super().__init__()
        self.failures = 0

    async def get(self, job_id: str) -> dict[str, object] | None:
        if self.failures:
            self.failures -= 1
            msg = "connection lost"
            raise ConnectionError(msg)
        return await super().get(job_id)


async def test_a_job_that_fails_before_reading_its_record_still_calls_back(
    directories: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receiver = CallbackReceiver()
    for name, value in {
        "callback_allowed_hosts": receiver.host,
        "callback_secret": SecretStr(SECRET),
        "callback_allow_http": True,
    }.items():
        monkeypatch.setattr(settings, name, value)
    store = _UnreadableOnce()
    job = Job(store, directories)
    callbacks = CallbackSender()
    try:
        await job.submit(callback_url=f"{receiver.url}/status")
        store.failures = 1

        await job.run(callbacks=callbacks)
        await callbacks.drain()
    finally:
        receiver.close()

    assert (await job.record())["status"] == "failed"
    assert receiver.states() == ["failed"]


def _asked(vendor: FakeVendor) -> list[str]:
    return [request.vendor for request in vendor.requests]


@pytest.fixture
def second_key(vendor: FakeVendor, monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure the second vendor of a cross-check."""
    monkeypatch.setattr(settings, "elevenlabs_api_key", SecretStr(KEY))
    monkeypatch.setattr(settings, "elevenlabs_base_url", vendor.url)


@pytest.mark.usefixtures("second_key")
async def test_a_cross_checked_job_run_again_pays_neither_vendor_twice(
    job: Job,
    converter: Converter,
    vendor: FakeVendor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rendering, proceed = threading.Event(), threading.Event()
    render = pipeline.render_artifacts

    def held(*args: Any) -> dict[str, str]:
        rendering.set()
        assert proceed.wait(timeout=10)
        return render(*args)

    monkeypatch.setattr(pipeline, "render_artifacts", held)
    await job.submit(cross_check=True)
    first = asyncio.create_task(job.run(attempt=1))
    await _wait_for(rendering)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    proceed.set()

    await job.run(attempt=2)

    facts = (await job.record())["result"]["cross_check"]
    assert _asked(vendor) == ["deepgram", "elevenlabs"]
    assert facts["transcribed"] is True
    assert facts["reused_saved_response"] is True
    assert facts["vendor_requests"] == 0


@pytest.mark.usefixtures("second_key")
async def test_a_second_call_with_no_saved_answer_is_not_sent_again(
    job: Job, converter: Converter, vendor: FakeVendor
) -> None:
    await job.submit(cross_check=True)
    raw = job.artifacts() / "raw"
    raw.mkdir(parents=True)
    # The mark a worker killed during the second call leaves.
    (raw / "elevenlabs.call-started.json").write_text('{"fingerprint": "x"}')

    await job.run(attempt=2)

    record = await job.record()
    assert record["status"] == "completed", record
    assert record["result"]["cross_check"]["error_code"] == "OUTCOME_UNKNOWN"
    assert str(raw) not in record["result"]["cross_check"]["error"]
    assert _asked(vendor) == ["deepgram"]


@pytest.mark.usefixtures("second_key")
async def test_a_second_key_removed_after_paying_does_not_lose_the_job(
    job: Job,
    converter: Converter,
    vendor: FakeVendor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The first vendor answered in an earlier run of this job.
    await job.submit(cross_check=True)
    raw = job.artifacts() / "raw"
    raw.mkdir(parents=True)
    monkeypatch.setattr(settings, "elevenlabs_api_key", None)
    other = Job(job.store, job.temp)
    await other.submit()
    await other.run()
    for saved in (other.artifacts() / "raw").iterdir():
        (raw / saved.name).write_bytes(saved.read_bytes())

    await job.run(attempt=2)

    record = await job.record()
    assert record["status"] == "completed", record
    assert record["result"]["cross_check"]["error_code"] == "ASR_NOT_CONFIGURED"
    assert _asked(vendor) == ["deepgram"]


@pytest.mark.usefixtures("second_key")
@pytest.mark.parametrize(
    ("statuses", "body", "code", "requests"),
    [
        ([200, 429], None, None, 3),
        ([200, 500], None, "ASR_ERROR", 2),
        (
            [200, 200],
            b'{"language_code": "eng", "text": "", "words": []}',
            "NO_SPEECH",
            2,
        ),
        ([200, 200], b"not json", "TRANSCRIPT_PARSE_ERROR", 2),
    ],
)
async def test_the_second_vendor_is_retried_only_when_it_cannot_have_billed(
    job: Job,
    converter: Converter,
    vendor: FakeVendor,
    statuses: list[int],
    body: bytes | None,
    code: str | None,
    requests: int,
) -> None:
    await job.submit(cross_check=True)
    vendor.statuses = list(statuses)
    if body is not None:
        # The first answer is the recording, the second this body.
        answer = vendor.answer

        def second_differs(handler: Any) -> None:
            vendor.body = body if vendor.requests else None
            answer(handler)

        vendor.answer = second_differs

    await job.run()

    record = await job.record()
    assert record["status"] == "completed", record
    facts = record["result"]["cross_check"]
    assert facts["error_code"] == code
    assert facts["transcribed"] is (code is None)
    assert len(vendor.requests) == requests
    assert (job.artifacts() / "transcript.txt").read_text()
