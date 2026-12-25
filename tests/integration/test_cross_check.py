"""The opt-in second-vendor cross-check, end to end.

Real uvicorn, redis-server, ARQ worker and FFmpeg. Both vendors are one
localhost server answering with recorded responses.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import SecretStr

from audio_processor.core.config import settings
from tests.callback_receiver import SECRET, CallbackReceiver
from tests.integration.job_env import api_client, submit
from tests.integration.loop_guard import (
    event_loop_stays_free,  # noqa: F401
    heavy_imports,  # noqa: F401
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from tests.integration.job_env import JobEnv

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

# What differs between any two jobs: when it ran and how long the vendor took.
_VARIES = re.compile(
    r"\d{4}-\d\d-\d\dT[\d:.]+(?:Z|\+00:00)|\"processing_time_seconds\": [\d.]+"
)


@pytest.fixture
def speech(make_media: Callable[..., Path]) -> Path:
    """A short audible recording."""
    return make_media(
        "meeting.m4a", "-f", "lavfi", "-i", "sine=frequency=220:duration=5"
    )


async def _run(
    job_env: JobEnv, speech: Path, **data: Any
) -> tuple[str, dict[str, Any], dict[str, str]]:
    """Submit, process and read back one job."""
    async with api_client() as client:
        job_id = await submit(client, speech, **data)
        await job_env.run_worker()
        status = (await client.get(f"/api/v1/status/{job_id}")).json()
        if status["status"] != "completed":
            return job_id, status, {}
        results = (await client.get(f"/api/v1/results/{job_id}")).json()
        files = {
            url.rsplit("/", 1)[-1]: (await client.get(url)).text
            for url in results["artifacts"].values()
        }
    return job_id, {**results, "progress": status["progress"]}, files


def _vendors(job_env: JobEnv) -> list[str]:
    return [request.vendor for request in job_env.vendor.requests]


@pytest.mark.parametrize(
    ("primary", "second"), [("deepgram", "elevenlabs"), ("elevenlabs", "deepgram")]
)
async def test_only_the_review_list_changes(
    job_env: JobEnv, speech: Path, primary: str, second: str
) -> None:
    same = {
        "provider": primary,
        "keyterms": "Hortense",
        "document_id": str(uuid.uuid4()),
        "trace_id": str(uuid.uuid4()),
        "enable_summarization": "true",
    }
    alone_id, alone, without = await _run(job_env, speech, **same)
    assert _vendors(job_env) == [primary]
    checked_id, checked, with_check = await _run(
        job_env, speech, cross_check="true", **same
    )

    assert _vendors(job_env) == [primary, primary, second]
    assert alone["cross_check"] is None
    facts = checked["cross_check"]
    assert (facts["provider"], facts["transcribed"]) == (second, True)
    assert facts["vendor_requests"] == 1
    assert float(facts["cost_usd"]) > 0
    assert checked["progress"]["message"] == "Processing complete"
    assert checked["transcription"]["provider"] == primary
    assert checked["transcription"]["cost_usd"] == alone["transcription"]["cost_usd"]

    def plain(files: dict[str, str], job_id: str) -> dict[str, str]:
        return {
            name: _VARIES.sub("-", text.replace(job_id, "JOB"))
            for name, text in files.items()
            if name != "review.json"
        }

    assert plain(with_check, checked_id) == plain(without, alone_id)
    report = json.loads(with_check["review.json"])
    assert report["method"] == "cross_check"
    assert report["cross_check"]["provider"] == second
    assert report["cross_check"]["compared_positions"] > 100
    assert json.loads(without["review.json"])["cross_check"] is None


async def test_the_second_vendor_is_asked_for_words_only(
    job_env: JobEnv, speech: Path
) -> None:
    _ = await _run(
        job_env,
        speech,
        cross_check="true",
        enable_summarization="true",
        keyterms="Hortense",
    )

    primary, second = job_env.vendor.requests
    assert primary.query["diarize"] == ["true"]
    assert primary.query["summarize"] == ["v2"]
    assert b"Hortense" in second.body
    assert re.search(rb'name="diarize"\r\n\r\nfalse', second.body)
    # The same prepared audio went to both.
    assert primary.body in second.body


async def test_it_is_off_unless_asked(job_env: JobEnv, speech: Path) -> None:
    _, results, _ = await _run(job_env, speech)

    assert results["status"] == "completed"
    assert _vendors(job_env) == ["deepgram"]


@pytest.mark.parametrize(
    ("primary", "variable"),
    [("deepgram", "ELEVENLABS_API_KEY"), ("elevenlabs", "DEEPGRAM_API_KEY")],
)
async def test_a_missing_second_key_is_refused_before_anything_is_paid_for(
    job_env: JobEnv,
    speech: Path,
    monkeypatch: pytest.MonkeyPatch,
    primary: str,
    variable: str,
) -> None:
    monkeypatch.setattr(settings, variable.lower(), None)

    job_id, status, _ = await _run(
        job_env, speech, provider=primary, cross_check="true"
    )

    assert status["status"] == "failed"
    assert status["error_code"] == "ASR_NOT_CONFIGURED"
    assert variable in status["error"]
    assert "cross-check" in status["error"]
    assert job_env.vendor.requests == []
    assert not (job_env.artifacts / job_id).exists()


async def test_a_refusing_second_vendor_loses_nothing(
    job_env: JobEnv, speech: Path
) -> None:
    job_env.vendor.statuses = [200, 401]

    job_id, results, files = await _run(job_env, speech, cross_check="true")

    assert results["status"] == "completed", results
    assert _vendors(job_env) == ["deepgram", "elevenlabs"]
    facts = results["cross_check"]
    assert facts["transcribed"] is False
    assert facts["error_code"] == "ASR_AUTH_ERROR"
    assert facts["error"]
    assert results["progress"]["message"] == (
        "Processing complete; the cross-check could not be done"
    )
    assert files["transcript.txt"]
    report = json.loads(files["review.json"])
    assert report["cross_check"] is None
    assert f"No cross-check: {facts['error']}" in report["notes"]
    record = await job_env.record(job_id)
    assert record["result"]["cross_check"] == facts


async def test_a_silent_second_vendor_costs_the_job_its_findings_only(
    job_env: JobEnv, speech: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "job_timeout_seconds", 10)
    job_env.vendor.held = {"elevenlabs"}
    job_env.vendor.release.clear()

    job_id, results, files = await _run(job_env, speech, cross_check="true")
    job_env.vendor.release.set()

    assert results["status"] == "completed", results
    assert results["cross_check"]["transcribed"] is False
    assert results["cross_check"]["error_code"] == "ASR_TIMEOUT"
    assert files["transcript.html"]
    assert _vendors(job_env) == ["deepgram", "elevenlabs"]
    # The call may have been billed, so its mark stays for an operator.
    raw = job_env.artifacts / job_id / "raw"
    assert (raw / "elevenlabs.call-started.json").exists() or list(
        raw.glob("elevenlabs.*.meta.json")
    )


async def test_the_callbacks_are_those_of_any_job(
    job_env: JobEnv, speech: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receiver = CallbackReceiver()
    for name, value in {
        "callback_allowed_hosts": receiver.host,
        "callback_secret": SecretStr(SECRET),
        "callback_allow_http": True,
    }.items():
        monkeypatch.setattr(settings, name, value)
    try:
        _ = await _run(
            job_env,
            speech,
            cross_check="true",
            callback_url=f"{receiver.url}/status",
        )
    finally:
        receiver.close()

    assert [call.body["state"] for call in receiver.from_the_worker()] == [
        "conditioning",
        "transcribing",
        "assembling",
        "completed",
    ]
