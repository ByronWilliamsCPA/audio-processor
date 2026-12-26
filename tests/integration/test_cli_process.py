"""``audio_processor process``: one local file, no Redis, never paying twice.

Real FFmpeg and the real stages; the vendors are a localhost server answering
with recorded responses.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from pydantic import SecretStr

from audio_processor.cli import cli
from audio_processor.core.artifact_store import ARTIFACT_CONTENT_TYPES
from audio_processor.core.config import settings
from audio_processor.core.exceptions import ValidationError
from audio_processor.jobs import local, pipeline
from tests.fake_vendor import KEY
from tests.integration.job_env import require_media_tools

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from click.testing import Result

    from tests.fake_vendor import FakeVendor

pytestmark = pytest.mark.integration


def _closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture(autouse=True)
def configured(monkeypatch: pytest.MonkeyPatch, vendor: FakeVendor) -> None:
    """Point both vendors at the fake server and Redis at nothing."""
    require_media_tools()
    for name, value in {
        "asr_provider": "deepgram",
        "asr_keyterms": "",
        "asr_language": "en",
        "deepgram_api_key": SecretStr(KEY),
        "deepgram_base_url": vendor.url,
        "elevenlabs_api_key": SecretStr(KEY),
        "elevenlabs_base_url": vendor.url,
        "redis_url": f"redis://127.0.0.1:{_closed_port()}/0",
    }.items():
        monkeypatch.setattr(settings, name, value)


@pytest.fixture
def speech(make_media: Callable[..., Path]) -> Path:
    """A short audible recording."""
    return make_media(
        "meeting.m4a", "-f", "lavfi", "-i", "sine=frequency=220:duration=5"
    )


@pytest.fixture
def out(tmp_path: Path) -> Path:
    """An output directory that does not exist yet."""
    return tmp_path / "transcript"


def _process(source: Path, out: Path, *options: str) -> Result:
    return CliRunner().invoke(cli, ["process", str(source), "-o", str(out), *options])


def _vendors(vendor: FakeVendor) -> list[str]:
    return [request.vendor for request in vendor.requests]


def _installed(
    source: Path, out: Path, vendor: FakeVendor, *options: str, **environment: str
) -> subprocess.CompletedProcess[str]:
    program = shutil.which("audio_processor", path=str(Path(sys.executable).parent))
    assert program is not None
    return subprocess.run(  # noqa: S603 - the installed command
        [program, "process", str(source), "-o", str(out), *options],
        check=False,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(out.parent),
            "DEEPGRAM_API_KEY": KEY,
            "DEEPGRAM_BASE_URL": vendor.url,
            "AUDIO_TEMP_DIR": settings.audio_temp_dir,
            "REDIS_URL": f"redis://127.0.0.1:{_closed_port()}/0",
            **environment,
        },
        cwd=out.parent,
        timeout=120,
    )


def test_the_installed_command_needs_no_redis_and_pays_once(
    speech: Path, out: Path, vendor: FakeVendor, work_dir: Path
) -> None:
    assert settings.audio_temp_dir == str(work_dir)

    first = _installed(speech, out, vendor)
    second = _installed(speech, out, vendor)

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert "requests sent: 1" in first.stdout
    assert "saved response reused, nothing sent" in second.stdout
    assert _vendors(vendor) == ["deepgram"]
    assert KEY not in first.stdout + first.stderr + second.stdout + second.stderr
    assert {p.name for p in out.iterdir()} == {*ARTIFACT_CONTENT_TYPES, "raw"}
    assert (out / "raw" / "run.json").is_file()
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    for path in [*out.iterdir(), *(out / "raw").iterdir()]:
        assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0, path


def test_the_files_are_those_the_service_writes(speech: Path, out: Path) -> None:
    result = _process(speech, out, "--keyterm", "Hortense", "--keyterm", "A, B")

    assert result.exit_code == 0, result.output
    metadata = json.loads((out / "TranscriptMetadata.json").read_text())
    assert metadata["source_file"] == speech.name
    assert metadata["job_id"] == metadata["document_id"] == metadata["trace_id"]
    assert (
        json.loads((out / "raw" / "run.json").read_text())["job_id"]
        == (metadata["job_id"])
    )
    assert "Hortense" in (out / "raw" / "run.json").read_text()
    assert json.loads((out / "review.json").read_text())["cross_check"] is None


def test_the_options_reach_the_vendor(
    speech: Path, out: Path, vendor: FakeVendor
) -> None:
    result = _process(
        speech,
        out,
        "--provider",
        "deepgram",
        "--language",
        "en-US",
        "--keyterm",
        "Hortense",
        "--summary",
    )

    assert result.exit_code == 0, result.output
    (request,) = vendor.requests
    assert request.query["language"] == ["en-US"]
    assert request.query["keyterm"] == ["Hortense"]
    assert request.query["summarize"] == ["v2"]


def test_a_cross_check_added_later_pays_only_the_second_vendor(
    speech: Path, out: Path, vendor: FakeVendor
) -> None:
    assert _process(speech, out).exit_code == 0
    transcript = (out / "transcript.txt").read_text()

    added = _process(speech, out, "--cross-check")
    again = _process(speech, out, "--cross-check")

    assert added.exit_code == 0, added.output
    assert again.exit_code == 0, again.output
    assert _vendors(vendor) == ["deepgram", "elevenlabs"]
    assert "cross-check: elevenlabs" in added.output
    assert again.output.count("nothing sent") == 2
    assert (out / "transcript.txt").read_text() == transcript
    report = json.loads((out / "review.json").read_text())
    assert report["cross_check"]["provider"] == "elevenlabs"


def test_a_second_vendor_that_fails_keeps_the_transcript(
    speech: Path, out: Path, vendor: FakeVendor
) -> None:
    vendor.statuses = [200, 401]

    result = _process(speech, out, "--cross-check")

    assert result.exit_code == 3, result.output
    assert "Cross-check not done [ASR_AUTH_ERROR]" in result.stderr
    assert "Wrote 8 files" in result.stdout
    assert (out / "transcript.txt").read_text()
    report = json.loads((out / "review.json").read_text())
    assert any(note.startswith("No cross-check") for note in report["notes"])
    assert KEY not in result.output


def test_time_running_out_after_the_first_vendor_costs_only_the_cross_check(
    speech: Path, out: Path, vendor: FakeVendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first answer arrives piece by piece and ends after the time limit.
    monkeypatch.setattr(settings, "job_timeout_seconds", 6)
    vendor.trickle_seconds = 8

    result = _process(speech, out, "--cross-check")

    assert result.exit_code == 3, result.output
    assert "Cross-check not done [ASR_TIMEOUT]" in result.stderr
    assert (out / "transcript.txt").read_text()
    report = json.loads((out / "review.json").read_text())
    assert any(note.startswith("No cross-check") for note in report["notes"])
    assert _vendors(vendor) == ["deepgram"]


def test_a_second_vendor_that_trickles_does_not_hold_back_the_transcript(
    speech: Path, out: Path, vendor: FakeVendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No single read is slow, so only the time budget can end the wait.
    assert _process(speech, out).exit_code == 0
    (out / "transcript.txt").unlink()
    monkeypatch.setattr(settings, "job_timeout_seconds", 8)
    vendor.trickle_seconds = 20
    started = time.monotonic()

    result = _process(speech, out, "--cross-check")

    assert time.monotonic() - started < 15
    assert result.exit_code == 3, result.output
    assert "Cross-check not done [ASR_TIMEOUT]" in result.stderr
    assert (out / "transcript.txt").read_text()
    assert _vendors(vendor) == ["deepgram", "elevenlabs"]


def test_the_command_ends_without_waiting_for_a_trickling_vendor(
    speech: Path, out: Path, vendor: FakeVendor
) -> None:
    # In a process of its own: a thread that is waited for at exit would show.
    assert _process(speech, out).exit_code == 0
    vendor.trickle_seconds = 40
    started = time.monotonic()

    result = _installed(
        speech,
        out,
        vendor,
        "--cross-check",
        ELEVENLABS_API_KEY=KEY,
        ELEVENLABS_BASE_URL=vendor.url,
        JOB_TIMEOUT_SECONDS="8",
    )

    assert time.monotonic() - started < 30
    assert result.returncode == 3, result.stderr
    assert "Cross-check not done [ASR_TIMEOUT]" in result.stderr


def test_an_answer_that_ends_after_the_files_are_written_is_kept(
    speech: Path, out: Path, vendor: FakeVendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Most of the time limit is kept back, so the second vendor's share ends
    # well before the job's time does.
    assert _process(speech, out).exit_code == 0
    monkeypatch.setattr(pipeline, "_WRITE_RESERVE_SHARE", 0.7)
    monkeypatch.setattr(settings, "job_timeout_seconds", 20)
    vendor.trickle_seconds = 9

    late = _process(speech, out, "--cross-check")

    # Looked at as soon as the command returns: the process would end here.
    assert list((out / "raw").glob("elevenlabs.*.meta.json"))
    assert not (out / "raw" / "elevenlabs.call-started.json").exists()
    assert late.exit_code == 3, late.output
    assert "Cross-check not done [ASR_TIMEOUT]" in late.stderr
    vendor.trickle_seconds = 0
    again = _process(speech, out, "--cross-check")
    assert again.exit_code == 0, again.output
    assert _vendors(vendor) == ["deepgram", "elevenlabs"]


@pytest.fixture
def short_share(speech: Path, out: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A finished first run, then a second vendor with 6 of the job's 20 seconds."""
    # Most of the time limit is kept back, so the share ends well before the
    # job's time does.
    assert _process(speech, out).exit_code == 0
    monkeypatch.setattr(pipeline, "_WRITE_RESERVE_SHARE", 0.7)
    monkeypatch.setattr(settings, "job_timeout_seconds", 20)


@pytest.fixture
def late_second_answer(short_share: None, vendor: FakeVendor) -> None:
    """A second answer that comes after its share of the time, within the job's."""
    _ = short_share
    vendor.trickle_seconds = 9


@pytest.fixture
def silent_second_vendor(
    short_share: None, vendor: FakeVendor, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """A second vendor that says nothing until the command has given up on it."""
    _ = short_share
    vendor.held = {"elevenlabs"}
    vendor.release.clear()
    # Timed from the start of the late wait, so that a slow machine cannot get
    # the answer in before the share has ended. The pause lets a request that
    # stops listening at the share's end do so first.
    later = threading.Timer(2, vendor.release.set)
    wait = local._let_finish

    def watched(*args: Any) -> object:
        later.start()
        return wait(*args)

    monkeypatch.setattr(local, "_let_finish", watched)
    yield
    later.cancel()
    vendor.release.set()


@pytest.mark.usefixtures("silent_second_vendor")
def test_an_answer_that_follows_a_long_silence_is_kept(
    speech: Path, out: Path, vendor: FakeVendor
) -> None:
    # Speech-to-text vendors work first and then send the whole answer at once.
    late = _process(speech, out, "--cross-check")

    assert late.exit_code == 3, late.output
    assert "for the second vendor's answer" in late.stderr
    assert "Cross-check not done [ASR_TIMEOUT]" in late.stderr
    assert "Run the same command again to add its answer" in late.stderr
    assert list((out / "raw").glob("elevenlabs.*.meta.json"))
    assert not (out / "raw" / "elevenlabs.call-started.json").exists()
    again = _process(speech, out, "--cross-check")
    assert again.exit_code == 0, again.output
    assert _vendors(vendor) == ["deepgram", "elevenlabs"]


@pytest.mark.usefixtures("silent_second_vendor")
def test_no_request_is_sent_after_the_second_vendor_was_given_up_on(
    speech: Path, out: Path, vendor: FakeVendor
) -> None:
    # Hearing a late answer must not turn into asking again.
    vendor.statuses = [429]

    result = _process(speech, out, "--cross-check")

    assert result.exit_code == 3, result.output
    # The refusal is what happened, not silence.
    assert "Cross-check not done [ASR_ERROR]: ElevenLabs returned" in result.stderr
    assert _vendors(vendor) == ["deepgram", "elevenlabs"]
    assert not (out / "raw" / "elevenlabs.call-started.json").exists()


@pytest.mark.usefixtures("late_second_answer")
def test_a_late_second_answer_is_kept_when_a_file_cannot_be_written(
    speech: Path, out: Path
) -> None:
    (out / "transcript.txt").unlink()
    (out / "transcript.txt").mkdir()

    result = _process(speech, out, "--cross-check")

    assert result.exit_code == 1, result.output
    # The command did give up on the answer before the write failed.
    assert "for the second vendor's answer" in result.stderr
    assert list((out / "raw").glob("elevenlabs.*.meta.json"))
    assert not (out / "raw" / "elevenlabs.call-started.json").exists()


@pytest.mark.usefixtures("late_second_answer")
def test_no_audio_is_on_disk_while_a_late_answer_is_waited_for(
    speech: Path, out: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A command that is killed here must not leave the recording behind.
    temporary = tmp_path / "temporary"
    monkeypatch.setattr(settings, "audio_temp_dir", str(temporary))
    wait = local._let_finish
    seen: list[list[Path]] = []

    def watched(*args: Any) -> object:
        seen.append(list(temporary.iterdir()))
        return wait(*args)

    monkeypatch.setattr(local, "_let_finish", watched)

    result = _process(speech, out, "--cross-check")

    assert result.exit_code == 3, result.output
    # Windows cannot remove the file while the request has it open. There it
    # goes after the wait instead.
    if os.name != "nt":
        assert seen == [[]]
    assert list(temporary.iterdir()) == []


@pytest.mark.usefixtures("late_second_answer")
def test_audio_that_could_not_be_removed_is_removed_after_the_wait(
    speech: Path, out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows cannot delete a file that the request still has open. This puts
    # one back where such a delete would have left it.
    prepare, wait = local.prepare_audio, local._let_finish
    folders: list[Path] = []

    def prepared(source: Path, folder: Path, *args: Any, **kwargs: Any) -> object:
        folders.append(folder)
        return prepare(source, folder, *args, **kwargs)

    def left_behind(*args: Any) -> object:
        folders[0].mkdir(exist_ok=True)
        _ = (folders[0] / "held.flac").write_bytes(b"audio")
        return wait(*args)

    monkeypatch.setattr(local, "prepare_audio", prepared)
    monkeypatch.setattr(local, "_let_finish", left_behind)

    result = _process(speech, out, "--cross-check")

    assert result.exit_code == 3, result.output
    assert folders
    assert not folders[0].exists()


@pytest.mark.usefixtures("silent_second_vendor")
def test_ctrl_c_while_writing_does_not_wait_for_a_late_answer(
    speech: Path,
    out: Path,
    work_dir: Path,
    vendor: FakeVendor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def interrupted(*_: object) -> None:
        raise KeyboardInterrupt

    ask = local._cross_check_in_time
    requests: list[Any] = []

    def asked(*args: Any, **kwargs: Any) -> object:
        check, unfinished = ask(*args, **kwargs)
        requests.append(unfinished)
        return check, unfinished

    waits: list[object] = []
    monkeypatch.setattr(local, "_cross_check_in_time", asked)
    monkeypatch.setattr(local, "write_artifacts", interrupted)
    monkeypatch.setattr(local, "_let_finish", lambda *args: waits.append(args))

    result = _process(speech, out, "--cross-check")

    # The command leaves the request running, so the test ends it.
    vendor.release.set()
    for unfinished in requests:
        unfinished.call.join(30)
    # Windows could not remove the audio while the request had it open.
    if os.name == "nt":
        for left in work_dir.glob("cli-*"):
            shutil.rmtree(left)
    assert result.exit_code == 1, result.output
    assert "Aborted!" in result.output
    assert waits == []
    assert len(requests) == 1
    assert not requests[0].call.is_alive()


@pytest.mark.usefixtures("silent_second_vendor")
def test_a_late_refusal_is_reported_as_it_is(
    speech: Path, out: Path, vendor: FakeVendor
) -> None:
    vendor.statuses = [401]

    result = _process(speech, out, "--cross-check")

    assert result.exit_code == 3, result.output
    assert "Cross-check not done [ASR_AUTH_ERROR]" in result.stderr
    assert not (out / "raw" / "elevenlabs.call-started.json").exists()


def test_a_damaged_second_answer_says_which_files_to_delete(
    speech: Path, out: Path, vendor: FakeVendor
) -> None:
    assert _process(speech, out, "--cross-check").exit_code == 0
    (saved,) = (out / "raw").glob("elevenlabs.*.response.json")
    _ = saved.write_bytes(b"{}")

    again = _process(speech, out, "--cross-check")

    assert again.exit_code == 3, again.output
    assert "Cross-check not done [OUTCOME_UNKNOWN]" in again.stderr
    assert "*.response.json" in again.stderr
    assert _vendors(vendor) == ["deepgram", "elevenlabs"]


def test_a_cross_check_that_may_have_been_billed_says_how_to_go_on(
    speech: Path, out: Path, vendor: FakeVendor
) -> None:
    vendor.statuses = [200, 504]

    first = _process(speech, out, "--cross-check")
    second = _process(speech, out, "--cross-check")

    assert first.exit_code == 3, first.output
    assert second.exit_code == 3, second.output
    assert "Cross-check not done [OUTCOME_UNKNOWN]" in second.stderr
    assert "call-started.json" in second.stderr
    assert _vendors(vendor) == ["deepgram", "elevenlabs"]


def test_a_paid_comparison_is_not_dropped_when_the_second_key_is_gone(
    speech: Path, out: Path, vendor: FakeVendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _process(speech, out, "--cross-check").exit_code == 0
    report = (out / "review.json").read_text()
    monkeypatch.setattr(settings, "elevenlabs_api_key", None)

    result = _process(speech, out, "--cross-check")

    assert result.exit_code == 1, result.output
    assert "Error [ASR_NOT_CONFIGURED]" in result.stderr
    assert (out / "review.json").read_text() == report
    assert _vendors(vendor) == ["deepgram", "elevenlabs"]


def test_a_saved_transcript_is_written_even_without_the_second_key(
    speech: Path, out: Path, vendor: FakeVendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _process(speech, out).exit_code == 0
    (out / "transcript.txt").unlink()
    monkeypatch.setattr(settings, "elevenlabs_api_key", None)

    result = _process(speech, out, "--cross-check")

    assert result.exit_code == 3, result.output
    assert "Cross-check not done [ASR_NOT_CONFIGURED]" in result.stderr
    assert (out / "transcript.txt").read_text()
    assert _vendors(vendor) == ["deepgram"]


def test_time_running_out_between_attempts_is_the_vendors_timeout(
    speech: Path, out: Path, vendor: FakeVendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "job_timeout_seconds", 10)
    vendor.statuses = [429]
    vendor.error_headers = {"Retry-After": "60"}

    result = _process(speech, out)

    assert result.exit_code == 1, result.output
    assert "Error [ASR_TIMEOUT]" in result.stderr
    assert "stage: transcribing" in result.stderr
    assert _vendors(vendor) == ["deepgram"]


@pytest.mark.parametrize("planted", ["absolute", "../../planted"])
def test_an_edited_run_record_cannot_steer_where_files_go(
    speech: Path, out: Path, tmp_path: Path, vendor: FakeVendor, planted: str
) -> None:
    # A folder may come from someone else; its job_id names the temporary files.
    assert _process(speech, out).exit_code == 0
    record = out / "raw" / "run.json"
    run = json.loads(record.read_text())
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    run["job_id"] = str(elsewhere / "planted") if planted == "absolute" else planted
    record.write_text(json.dumps(run))
    before = sorted(tmp_path.rglob("*"))

    result = _process(speech, out)

    assert result.exit_code == 1, result.output
    assert "raw/run.json in the output directory cannot be read" in result.stderr
    assert sorted(tmp_path.rglob("*")) == before
    assert _vendors(vendor) == ["deepgram"]


@pytest.mark.parametrize("target_exists", [True, False])
def test_a_raw_folder_that_is_a_link_is_refused_before_anything_is_paid(
    speech: Path, out: Path, tmp_path: Path, vendor: FakeVendor, target_exists: bool
) -> None:
    # The vendor's answers hold the transcript and would be written wherever
    # the link points.
    elsewhere = tmp_path / "elsewhere"
    if target_exists:
        elsewhere.mkdir()
    out.mkdir()
    (out / "raw").symlink_to(elsewhere, target_is_directory=True)

    result = _process(speech, out)

    assert result.exit_code == 1, result.output
    assert "raw in the output directory is a link" in result.stderr
    assert elsewhere.exists() is target_exists
    assert not target_exists or list(elsewhere.iterdir()) == []
    assert vendor.requests == []


@pytest.mark.parametrize(
    ("options", "differs"),
    [
        (["--provider", "elevenlabs"], "the provider"),
        (["--language", "de"], "the language"),
        (["--keyterm", "Hortense"], "the key terms"),
        (["--summary"], "the summary option"),
    ],
)
def test_a_rerun_with_other_options_is_refused_and_sends_nothing(
    speech: Path, out: Path, vendor: FakeVendor, options: list[str], differs: str
) -> None:
    assert _process(speech, out).exit_code == 0
    written = (out / "transcript.txt").stat().st_mtime_ns

    result = _process(speech, out, *options)

    assert result.exit_code == 1
    assert "Error [INVALID_REQUEST]" in result.stderr
    assert differs in result.stderr
    assert _vendors(vendor) == ["deepgram"]
    assert (out / "transcript.txt").stat().st_mtime_ns == written


def test_another_recording_is_never_given_the_saved_transcript(
    speech: Path,
    out: Path,
    make_media: Callable[..., Path],
    vendor: FakeVendor,
) -> None:
    other = make_media(
        "other.m4a", "-f", "lavfi", "-i", "sine=frequency=330:duration=5"
    )
    assert _process(speech, out).exit_code == 0

    result = _process(other, out)

    assert result.exit_code == 1
    assert "differs in the recording" in result.stderr
    assert len(vendor.requests) == 1


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("transcript.txt", "my own notes", "did not write"),
        ("raw/deepgram.0123456789abcdef.response.json", "{}", "no raw/run.json"),
        ("raw/deepgram.call-started.json", "{}", "no raw/run.json"),
        ("raw/run.json", "{", "cannot be read"),
    ],
)
def test_a_folder_used_for_something_else_is_left_alone(
    speech: Path,
    out: Path,
    vendor: FakeVendor,
    name: str,
    content: str,
    message: str,
) -> None:
    (out / "raw").mkdir(parents=True)
    (out / name).write_text(content)

    result = _process(speech, out)

    assert result.exit_code == 1
    assert message in result.stderr
    assert vendor.requests == []
    assert (out / name).read_text() == content


def test_a_call_that_may_have_been_billed_is_not_repeated(
    speech: Path, out: Path, vendor: FakeVendor
) -> None:
    vendor.statuses = [504]

    first = _process(speech, out)
    second = _process(speech, out)

    assert first.exit_code == 1
    assert "Error [ASR_TIMEOUT]" in first.stderr
    assert second.exit_code == 1
    assert "Error [OUTCOME_UNKNOWN]" in second.stderr
    assert "call-started.json" in second.stderr
    # A run that is still waiting leaves the same mark, so say so first.
    assert second.stderr.index("delete nothing") < second.stderr.index("Deleting")
    assert len(vendor.requests) == 1
    assert KEY not in first.output + second.output


@pytest.mark.parametrize(
    ("setting", "options", "variable"),
    [
        ("deepgram_api_key", [], "DEEPGRAM_API_KEY"),
        ("elevenlabs_api_key", ["--cross-check"], "ELEVENLABS_API_KEY"),
    ],
)
def test_a_missing_key_is_refused_before_anything_is_paid_for(
    speech: Path,
    out: Path,
    vendor: FakeVendor,
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    options: list[str],
    variable: str,
) -> None:
    monkeypatch.setattr(settings, setting, None)

    result = _process(speech, out, *options)

    assert result.exit_code == 1
    assert "Error [ASR_NOT_CONFIGURED]" in result.stderr
    assert variable in result.stderr
    assert vendor.requests == []
    assert not out.exists()


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--provider", "whisper"], "provider must be one of"),
        (["--language", "en US"], "language must be a code"),
        (["--keyterm", "<b>"], "Error [INVALID_REQUEST]"),
    ],
)
def test_options_no_vendor_could_use_are_refused(
    speech: Path,
    out: Path,
    vendor: FakeVendor,
    options: list[str],
    message: str,
) -> None:
    result = _process(speech, out, *options)

    assert result.exit_code == 1
    assert message in result.stderr
    assert vendor.requests == []


def test_files_the_service_would_refuse_are_refused(
    out: Path,
    tmp_path: Path,
    make_media: Callable[..., Path],
    vendor: FakeVendor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corrupt = tmp_path / "corrupt.mp3"
    corrupt.write_bytes(b"this is not audio" * 100)
    silent = make_media(
        "silent.mp3", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "3"
    )
    large = make_media(
        "large.wav", "-f", "lavfi", "-i", "sine=frequency=220:duration=30"
    )
    monkeypatch.setattr(settings, "audio_max_file_size_mb", 1)

    codes = {
        source.name: _process(source, out).stderr for source in (corrupt, silent, large)
    }

    assert "[INVALID_FILE_TYPE]" in codes["corrupt.mp3"]
    assert "[QUALITY_TOO_LOW]" in codes["silent.mp3"]
    assert "[FILE_TOO_LARGE]" in codes["large.wav"]
    assert vendor.requests == []
    assert not out.exists()


def test_an_output_directory_that_cannot_be_made_is_reported_without_paths(
    speech: Path, tmp_path: Path, vendor: FakeVendor
) -> None:
    blocked = tmp_path / "a-file"
    blocked.write_text("")

    result = _process(speech, blocked / "out")

    assert result.exit_code == 1
    assert "NotADirectoryError" in result.stderr
    assert str(tmp_path) not in result.stderr
    assert vendor.requests == []


def test_two_runs_started_together_cannot_both_take_a_folder(tmp_path: Path) -> None:
    mine = local._Run(
        job_id=str(uuid.uuid4()),
        source_sha256="a" * 64,
        provider="deepgram",
        language="en",
        keyterms=(),
        summarize=False,
    )
    same = mine.model_copy(update={"job_id": str(uuid.uuid4())})
    other = mine.model_copy(update={"source_sha256": "b" * 64})

    assert local._record_run(tmp_path, mine) == mine
    # The later run of the same work takes the earlier one's identifier.
    assert local._record_run(tmp_path, same) == mine
    with pytest.raises(ValidationError, match="differs in the recording"):
        _ = local._record_run(tmp_path, other)
