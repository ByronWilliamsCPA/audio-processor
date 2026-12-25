"""Unit tests for audio processing API routes.

FFprobe is replaced by a stand-in with the converter's signature; the job store,
the output files and the request handling are real.
"""

from __future__ import annotations

import asyncio
import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import create_autospec

import anyio.to_thread
import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from audio_processor.api import app, routes
from audio_processor.api.routes import ARTIFACT_KEYS, _get_job_store
from audio_processor.api.upload_guard import MULTIPART_OVERHEAD_BYTES
from audio_processor.core.artifact_store import ARTIFACT_CONTENT_TYPES, ArtifactStore
from audio_processor.core.config import settings
from audio_processor.core.exceptions import ValidationError
from audio_processor.core.models import (
    AudioQualityMetrics,
    JobResult,
    JobStatus,
    JobTranscription,
    QualityLevel,
)
from audio_processor.services.audio_converter import AudioConverter, AudioInfo
from audio_processor.services.callbacks import CallbackSender

if TYPE_CHECKING:
    from unittest.mock import NonCallableMagicMock


@pytest.fixture
def client() -> TestClient:
    """Create a test client for the FastAPI app."""
    return TestClient(app)


@pytest.fixture(autouse=True)
def isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give each test an empty store and its own directories."""
    _get_job_store().clear()
    # A callback sender belongs to the event loop of the request that made it.
    monkeypatch.setattr(app.state, "callbacks", None, raising=False)
    monkeypatch.setattr(settings, "audio_temp_dir", str(tmp_path / "temp"))
    monkeypatch.setattr(settings, "artifact_dir", str(tmp_path / "artifacts"))


def _uploads() -> list[str]:
    directory = Path(settings.audio_temp_dir)
    return sorted(p.name for p in directory.iterdir()) if directory.exists() else []


@pytest.fixture
def converter(monkeypatch: pytest.MonkeyPatch) -> NonCallableMagicMock:
    """Stand in for the FFprobe check, keeping the converter's signature."""
    double = create_autospec(AudioConverter, instance=True)
    double.validate_file.return_value = AudioInfo(
        duration_seconds=120.0,
        sample_rate=44100,
        channels=2,
        codec="pcm_s16le",
        bit_rate=1411200,
        format_name="wav",
        is_video=False,
    )
    monkeypatch.setattr(routes, "AudioConverter", lambda: double)
    return double


def _records() -> list[dict[str, Any]]:
    return list(_get_job_store()._jobs.values())


def _upload(client: TestClient, name: str = "test.wav", **data: Any) -> Any:
    return client.post(
        "/api/v1/process",
        files={"file": (name, b"RIFF\x00\x00\x00\x00WAVEfmt ", "audio/wav")},
        data=data,
    )


def _record(status: JobStatus, **fields: Any) -> str:
    job_id = str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()
    _get_job_store()[job_id] = {
        "id": job_id,
        "status": status.value,
        "input": {},
        "created_at": now,
        "updated_at": now,
        **fields,
    }
    return job_id


def _job_result(*artifacts: str) -> dict[str, Any]:
    return JobResult(
        transcription=JobTranscription(
            provider="deepgram",
            model="nova-3",
            language="en",
            word_count=200,
            speaker_count=2,
            duration_seconds=120.5,
            duration_ms=120500,
            cost_usd=Decimal("0.0155"),
            vendor_requests=1,
            reused_saved_response=False,
        ),
        quality=AudioQualityMetrics(
            snr_db=20.0,
            silence_ratio=0.1,
            clipping_ratio=0.0,
            peak_amplitude=0.8,
            rms_level_db=-18.0,
            duration_seconds=120.5,
            sample_rate=16000,
            channels=1,
            quality_score=0.9,
            quality_level=QualityLevel.GOOD,
        ),
        artifacts=artifacts,
    ).model_dump(mode="json")


@pytest.fixture
def queued_job_id() -> str:
    """Inject a queued job into the store."""
    return _record(JobStatus.QUEUED)


@pytest.fixture
def completed_job_id() -> str:
    """Inject a completed job and write two of its output files."""
    job_id = _record(
        JobStatus.COMPLETED,
        completed_at=datetime.now(UTC).isoformat(),
        result=_job_result("docling_dom.json", "transcript.txt", "transcript.srt"),
    )
    ArtifactStore(Path(settings.artifact_dir)).write(
        job_id, {"docling_dom.json": '{"type":"doc"}', "transcript.txt": "Hello"}
    )
    return job_id


@pytest.mark.usefixtures("converter")
class TestProcessAudioRoute:
    """Tests for POST /api/v1/process."""

    def test_returns_4xx_when_no_filename(self, client: TestClient) -> None:
        """Uploading a file with an empty filename should be rejected."""
        response = client.post(
            "/api/v1/process",
            files={"file": ("", b"fake content", "audio/wav")},
        )
        assert response.status_code in (400, 422)
        assert response.json()["error_code"] == "INVALID_REQUEST"

    def test_returns_413_when_the_declared_size_is_over_the_limit(
        self, client: TestClient
    ) -> None:
        oversized = settings.max_file_size_bytes + MULTIPART_OVERHEAD_BYTES + 1
        response = client.post(
            "/api/v1/process",
            files={"file": ("test.wav", b"fake content", "audio/wav")},
            headers={"content-length": str(oversized)},
        )
        assert response.status_code == 413
        assert response.json()["error_code"] == "FILE_TOO_LARGE"
        assert _uploads() == []

    @pytest.mark.parametrize(
        ("code", "status"),
        [
            ("INVALID_FILE_TYPE", 400),
            ("FILE_TOO_SHORT", 422),
            ("FILE_TOO_LARGE", 413),
        ],
    )
    def test_a_refused_file_has_its_code_and_is_deleted(
        self,
        client: TestClient,
        converter: NonCallableMagicMock,
        code: str,
        status: int,
    ) -> None:
        converter.validate_file.side_effect = ValidationError(
            "Refused: /srv/private/upload", field="file", error_code=code
        )

        response = _upload(client)

        assert response.status_code == status
        assert response.json() == {"detail": "Refused: [path]", "error_code": code}
        assert _uploads() == []
        assert _records() == []

    def test_stores_the_resolved_options_and_the_upload(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(settings, "asr_keyterms", "Hortense")
        monkeypatch.setattr(settings, "callback_allowed_hosts", "example.org")
        monkeypatch.setattr(settings, "callback_secret", SecretStr("s" * 16))
        notify = create_autospec(CallbackSender.notify)
        monkeypatch.setattr(CallbackSender, "notify", notify)

        response = _upload(client, callback_url="https://example.org/done")

        assert response.status_code == 202
        job_id = response.json()["job_id"]
        assert response.json()["status"] == "queued"
        assert response.json()["status_url"].endswith(f"/api/v1/status/{job_id}")
        record = _get_job_store()[job_id]
        options = record["input"]
        assert options["enable_diarization"] is True
        assert options["enable_summarization"] is False
        assert options["language"] == "en"
        assert options["provider"] == "deepgram"
        assert options["keyterms"] == ["Hortense"]
        assert options["callback_url"] == "https://example.org/done"
        notify.assert_called_once()
        assert _uploads() == [f"{job_id}.input.wav"]
        # The record names the file only; both processes know the directory.
        assert options["file_path"] == f"{job_id}.input.wav"
        stored = Path(settings.audio_temp_dir) / options["file_path"]
        assert stored.read_bytes().startswith(b"RIFF")
        if os.name == "posix":  # Windows has no file modes to check.
            assert stored.stat().st_mode & 0o777 == 0o600

    def test_takes_the_options_of_the_request(self, client: TestClient) -> None:
        response = _upload(
            client,
            enable_diarization="false",
            enable_summarization="true",
            language="pt-BR",
            provider="ElevenLabs",
            keyterms=["Ana Lima, Docling", "docling"],
        )

        options = _get_job_store()[response.json()["job_id"]]["input"]
        assert options["enable_diarization"] is False
        assert options["enable_summarization"] is True
        assert options["language"] == "pt-BR"
        assert options["provider"] == "elevenlabs"
        assert options["keyterms"] == ["Ana Lima", "Docling"]

    @pytest.mark.parametrize(
        "data",
        [
            {"keyterms": "x" * 51},
            {"keyterms": "one two three four five six"},
            {"provider": "whisper"},
            {"language": "english language"},
        ],
    )
    def test_bad_options_are_refused_before_anything_is_kept(
        self, client: TestClient, data: dict[str, str]
    ) -> None:
        response = _upload(client, **data)

        assert response.status_code == 422
        assert response.json()["error_code"] == "INVALID_REQUEST"
        assert _uploads() == []
        assert _records() == []

    @pytest.mark.parametrize(
        ("name", "suffix"),
        [
            ("talk.WAV", ".wav"),
            ("list.m3u8", ".upload"),
            ("no-extension", ".upload"),
        ],
    )
    def test_stored_copy_keeps_only_an_accepted_extension(
        self,
        client: TestClient,
        converter: NonCallableMagicMock,
        name: str,
        suffix: str,
    ) -> None:
        """The client's file name cannot choose how the upload is read."""
        response = _upload(client, name)

        assert response.status_code == 202
        probed = converter.validate_file.call_args.args[0]
        assert probed.name == f"{response.json()['job_id']}.input{suffix}"

    def test_returns_500_on_unexpected_error(
        self, client: TestClient, converter: NonCallableMagicMock
    ) -> None:
        converter.validate_file.side_effect = RuntimeError("disk full at /srv/x")

        response = _upload(client)

        assert response.status_code == 500
        assert response.json() == {
            "detail": "Failed to process audio upload",
            "error_code": "INTERNAL_ERROR",
        }
        assert _uploads() == []

    def test_a_job_that_cannot_be_queued_is_failed_and_its_upload_deleted(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(settings, "enqueue_enabled", True)

        response = _upload(client)

        assert response.status_code == 500
        assert response.json()["error_code"] == "INTERNAL_ERROR"
        (record,) = _records()
        assert record["status"] == "failed"
        assert record["error_code"] == "INTERNAL_ERROR"
        assert _uploads() == []


class TestGetJobStatusRoute:
    """Tests for GET /api/v1/status/{job_id}."""

    def test_returns_404_for_unknown_job(self, client: TestClient) -> None:
        response = client.get(f"/api/v1/status/{uuid.uuid4()}")
        assert response.status_code == 404
        assert response.json()["error_code"] == "NOT_FOUND"

    def test_returns_status_for_queued_job(
        self, client: TestClient, queued_job_id: str
    ) -> None:
        response = client.get(f"/api/v1/status/{queued_job_id}")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == JobStatus.QUEUED.value
        assert body["result_url"] is None
        assert body["error_code"] is None

    def test_returns_result_url_for_completed_job(
        self, client: TestClient, completed_job_id: str
    ) -> None:
        response = client.get(f"/api/v1/status/{completed_job_id}")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == JobStatus.COMPLETED.value
        assert body["result_url"].endswith(f"/api/v1/results/{completed_job_id}")

    def test_returns_the_stored_progress(self, client: TestClient) -> None:
        written = datetime.now(UTC) - timedelta(minutes=2)
        job_id = _record(
            JobStatus.TRANSCRIBING,
            attempt=2,
            max_attempts=3,
            progress={
                "stage": "transcribing",
                "percent_complete": 50,
                "message": "Halfway there",
                "started_at": written.isoformat(),
                "updated_at": written.isoformat(),
            },
        )

        body = client.get(f"/api/v1/status/{job_id}").json()

        assert body["progress"]["stage"] == "transcribing"
        assert body["progress"]["percent_complete"] == 50
        # When the job last moved, not when it was asked about.
        assert datetime.fromisoformat(body["progress"]["updated_at"]) == written
        assert (body["attempt"], body["max_attempts"]) == (2, 3)

    def test_returns_the_error_and_its_code(self, client: TestClient) -> None:
        job_id = _record(JobStatus.FAILED, error="No speech", error_code="NO_SPEECH")

        body = client.get(f"/api/v1/status/{job_id}").json()

        assert (body["error"], body["error_code"]) == ("No speech", "NO_SPEECH")

    def test_a_job_nothing_will_finish_is_reported_failed(
        self, client: TestClient
    ) -> None:
        old = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
        job_id = _record(JobStatus.PREPROCESSING, created_at=old, updated_at=old)

        body = client.get(f"/api/v1/status/{job_id}").json()

        assert body["status"] == "failed"
        assert body["error_code"] == "INTERNAL_ERROR"
        assert body["error"].startswith("job lost")


class TestGetJobResultsRoute:
    """Tests for GET /api/v1/results/{job_id}."""

    def test_returns_404_for_unknown_job(self, client: TestClient) -> None:
        response = client.get(f"/api/v1/results/{uuid.uuid4()}")
        assert response.status_code == 404

    def test_returns_400_when_job_not_completed(
        self, client: TestClient, queued_job_id: str
    ) -> None:
        response = client.get(f"/api/v1/results/{queued_job_id}")
        assert response.status_code == 400
        assert "not completed" in response.json()["detail"].lower()
        assert response.json()["error_code"] == "NOT_COMPLETED"

    def test_a_failed_job_answers_with_its_own_code(self, client: TestClient) -> None:
        job_id = _record(
            JobStatus.FAILED,
            error="No deepgram API key is configured",
            error_code="ASR_NOT_CONFIGURED",
        )

        response = client.get(f"/api/v1/results/{job_id}")

        assert response.status_code == 400
        assert response.json()["error_code"] == "ASR_NOT_CONFIGURED"
        assert "No deepgram API key" in response.json()["detail"]

    def test_returns_404_when_no_result_stored(self, client: TestClient) -> None:
        job_id = _record(JobStatus.COMPLETED)

        response = client.get(f"/api/v1/results/{job_id}")

        assert response.status_code == 404

    def test_returns_the_facts_of_a_completed_job(
        self, client: TestClient, completed_job_id: str
    ) -> None:
        response = client.get(f"/api/v1/results/{completed_job_id}")

        assert response.status_code == 200
        body = response.json()
        transcription = body["transcription"]
        assert body["job_id"] == completed_job_id
        assert body["status"] == JobStatus.COMPLETED.value
        assert transcription["word_count"] == 200
        assert transcription["speaker_count"] == 2
        assert transcription["duration_ms"] == 120500
        assert transcription["cost_usd"] == "0.0155"
        assert body["quality"]["quality_level"] == "good"
        assert body["processing"]["completed_at"]
        assert body["result"]["transcription"] == transcription
        # Only files that exist are offered.
        assert set(body["artifacts"]) == {"docling_dom", "transcript_txt"}
        assert body["artifacts"]["docling_dom"].endswith("/docling_dom.json")

    def test_every_output_file_has_a_key(self) -> None:
        assert set(ARTIFACT_KEYS) == set(ARTIFACT_CONTENT_TYPES)


class TestGetArtifactRoute:
    """Tests for GET /api/v1/artifacts/{job_id}/{artifact_name}."""

    def test_returns_404_for_unknown_job(self, client: TestClient) -> None:
        response = client.get(f"/api/v1/artifacts/{uuid.uuid4()}/transcript.txt")
        assert response.status_code == 404

    def test_returns_400_when_job_not_completed(
        self, client: TestClient, queued_job_id: str
    ) -> None:
        response = client.get(f"/api/v1/artifacts/{queued_job_id}/transcript.txt")
        assert response.status_code == 400

    @pytest.mark.parametrize("name", ["unknown.pdf", "raw"])
    def test_returns_400_for_invalid_artifact_name(
        self, client: TestClient, completed_job_id: str, name: str
    ) -> None:
        response = client.get(f"/api/v1/artifacts/{completed_job_id}/{name}")
        assert response.status_code == 400
        assert name in response.json()["detail"]

    def test_returns_404_when_specific_artifact_missing(
        self, client: TestClient, completed_job_id: str
    ) -> None:
        response = client.get(f"/api/v1/artifacts/{completed_job_id}/transcript.srt")
        assert response.status_code == 404

    @pytest.mark.parametrize(
        ("name", "content_type", "content"),
        [
            ("transcript.txt", "text/plain; charset=utf-8", "Hello"),
            ("docling_dom.json", "application/json", '{"type":"doc"}'),
        ],
    )
    def test_serves_the_file_from_disk(
        self,
        client: TestClient,
        completed_job_id: str,
        name: str,
        content_type: str,
        content: str,
    ) -> None:
        response = client.get(f"/api/v1/artifacts/{completed_job_id}/{name}")

        assert response.status_code == 200
        assert response.headers["content-type"] == content_type
        assert (
            response.headers["content-disposition"] == f'attachment; filename="{name}"'
        )
        assert response.text == content


@pytest.mark.asyncio
async def test_health_answers_while_an_upload_is_probed(
    converter: NonCallableMagicMock,
) -> None:
    started, release = threading.Event(), threading.Event()
    probed = converter.validate_file.return_value

    def slow_probe(path: Path) -> AudioInfo:
        _ = path
        started.set()
        # Gives up by itself, so a probe on the event loop fails the test
        # instead of hanging it.
        _ = release.wait(timeout=3)
        return probed

    converter.validate_file.side_effect = slow_probe
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        upload = asyncio.create_task(
            http.post(
                "/api/v1/process",
                files={"file": ("test.wav", b"RIFF0000WAVE", "audio/wav")},
            )
        )
        assert await anyio.to_thread.run_sync(started.wait, 5)
        health = await http.get("/health")
        still_probing = not upload.done()
        release.set()
        assert (await upload).status_code == 202

    assert health.status_code == 200
    assert still_probing


@pytest.mark.usefixtures("converter")
class TestPipelineIdentifiers:
    """document_id and trace_id, as the Ingest contract sends them."""

    def test_stores_and_reports_the_callers_identifiers(
        self, client: TestClient
    ) -> None:
        document, trace = str(uuid.uuid4()), str(uuid.uuid4())

        response = _upload(client, document_id=document.upper(), trace_id=trace)

        assert response.status_code == 202
        job_id = response.json()["job_id"]
        options = _get_job_store()[job_id]["input"]
        assert (options["document_id"], options["trace_id"]) == (document, trace)
        status = client.get(f"/api/v1/status/{job_id}").json()
        assert (status["document_id"], status["trace_id"]) == (document, trace)

    def test_the_job_id_stands_in_for_an_identifier_not_sent(
        self, client: TestClient
    ) -> None:
        response = _upload(client, trace_id="  ")

        job_id = response.json()["job_id"]
        status = client.get(f"/api/v1/status/{job_id}").json()
        assert status["document_id"] == status["trace_id"] == job_id

    @pytest.mark.parametrize(
        "written",
        [
            "12345678-ABCD-4bcd-9abc-123456789ABC",
            "12345678abcd4bcd9abc123456789abc",  # pragma: allowlist secret
            "urn:uuid:12345678-abcd-4bcd-9abc-123456789abc",
            "{12345678-abcd-4bcd-9abc-123456789abc}",
        ],
    )
    def test_takes_the_usual_ways_of_writing_a_uuid(
        self, client: TestClient, written: str
    ) -> None:
        response = _upload(client, document_id=written)

        assert response.status_code == 202, response.json()
        stored = _get_job_store()[response.json()["job_id"]]["input"]["document_id"]
        assert stored == "12345678-abcd-4bcd-9abc-123456789abc"

    @pytest.mark.parametrize("field", ["document_id", "trace_id"])
    @pytest.mark.parametrize(
        "value",
        [
            "doc-42/secret",
            # uuid.UUID reads these as an identifier nobody sent.
            "+1234567812341234123412345678901",
            "1234_567812341234123412345678901",
            "{{{12345678-1234-1234-1234-123456789012",
        ],
    )
    def test_refuses_an_identifier_that_is_no_uuid_before_touching_the_file(
        self,
        client: TestClient,
        converter: NonCallableMagicMock,
        field: str,
        value: str,
    ) -> None:
        response = _upload(client, **{field: value})

        assert response.status_code == 422
        assert response.json() == {
            "detail": f"{field} must be a UUID",
            "error_code": "INVALID_REQUEST",
        }
        assert converter.validate_file.call_count == 0
        assert _uploads() == []
        assert _records() == []

    def test_results_carry_the_identifiers(self, client: TestClient) -> None:
        document = str(uuid.uuid4())
        job_id = _record(
            JobStatus.COMPLETED,
            input={"document_id": document, "trace_id": "not-kept"},
            result=_job_result("transcript.txt"),
        )

        results = client.get(f"/api/v1/results/{job_id}").json()

        assert results["document_id"] == document
        assert results["trace_id"] is None
