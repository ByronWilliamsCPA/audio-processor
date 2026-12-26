"""Transcribe one local file, without Redis or a server.

The stages are the service's own (``jobs/pipeline.py``). The output directory
plays the part of a job's folder: it holds the output files, the vendor's
responses under ``raw/``, and ``raw/run.json``, which says what recording and
options those responses belong to. A rerun with the same ones sends nothing
again; with others it is refused (ADR-012).
"""

from __future__ import annotations

import contextlib
import os
import queue
import shutil
import tempfile
import threading
import uuid
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError

from audio_processor.asr.base import LANGUAGE_PATTERN, ASRRequest
from audio_processor.asr.factory import PROVIDER_NAMES, create_provider
from audio_processor.asr.keyterms import parse_keyterms
from audio_processor.asr.raw_store import DamagedResponseError, RawStore
from audio_processor.core.artifact_store import (
    ARTIFACT_CONTENT_TYPES,
    write_artifacts,
)
from audio_processor.core.config import settings
from audio_processor.core.exceptions import (
    ErrorCode,
    JobTimeoutError,
    TranscriptionError,
    ValidationError,
)
from audio_processor.core.files import sync_directory
from audio_processor.core.models import ArtifactContext, JobCrossCheck
from audio_processor.jobs.deadline import StageDeadline
from audio_processor.jobs.pipeline import (
    CROSS_CHECK_TIMED_OUT,
    CrossCheckRun,
    assess_audio,
    cross_check_deadline,
    failed_cross_check,
    prepare_audio,
    require_second_key,
    require_second_vendor,
    run_cross_check,
    second_vendor,
    summarize_job,
    transcribe,
)
from audio_processor.services.audio_converter import AudioConverter
from audio_processor.services.transcript_formatter import render_artifacts

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from audio_processor.core.models import JobResult, PreparedAudio
    from audio_processor.jobs.pipeline import TranscriptionOutcome

_RUN_FILE: Final = "run.json"
_SAVED_LATE: Final = (
    "The second vendor answered after the files were written. Run the same "
    "command again to add its answer; nothing is sent."
)
# The form str(uuid.uuid4()) gives, which is what a run records.
_JOB_ID_FORM: Final = r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"
# Files in raw/ that mean a vendor was, or may have been, paid.
_PAID_FILES: Final = ("*.response.json", "*.meta.json", "*.call-started.json")
_DIFFERENCES: Final = (
    ("source_sha256", "the recording"),
    ("provider", "the provider"),
    ("language", "the language"),
    ("keyterms", "the key terms"),
    ("summarize", "the summary option"),
)


@dataclass(frozen=True, slots=True)
class LocalOptions:
    """What to ask for when transcribing a local file.

    Attributes:
        provider (str): Speech-to-text vendor.
        language (str): Language code of the recording.
        keyterms (tuple[str, ...]): Names and terms the vendor should expect.
        summarize (bool): Whether to ask the vendor for a summary.
        cross_check (bool): Whether to also ask the second vendor.
    """

    provider: str
    language: str
    keyterms: tuple[str, ...] = ()
    summarize: bool = False
    cross_check: bool = False


@dataclass(frozen=True, slots=True)
class _Unfinished:
    """A second-vendor call that the command stopped waiting for."""

    call: threading.Thread
    answer: queue.Queue[CrossCheckRun]


class _Run(BaseModel):
    """The content of raw/run.json: what the folder's responses belong to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1] = 1
    # #CRITICAL: security: the identifier names temporary files, and the folder
    # may come from someone else, so a path in it must not be accepted.
    # #VERIFY: tests/integration/test_cli_process.py edits the record.
    job_id: str = Field(pattern=_JOB_ID_FORM)
    source_sha256: str
    provider: str
    language: str
    keyterms: tuple[str, ...]
    summarize: bool


def resolve_options(
    *,
    provider: str | None = None,
    language: str | None = None,
    keyterms: Iterable[str] = (),
    summarize: bool = False,
    cross_check: bool = False,
) -> LocalOptions:
    """Fill in the configured defaults and refuse what no vendor could use.

    The rules are those of the API: the configured key terms are added to the
    given ones.

    Args:
        provider (str | None): Vendor; None uses the configured one.
        language (str | None): Language code; None uses the configured one.
        keyterms (Iterable[str]): Names and terms to expect.
        summarize (bool): Whether to ask for a summary.
        cross_check (bool): Whether to also ask the second vendor.

    Returns:
        LocalOptions: The complete options.

    Raises:
        ValidationError: For an unknown vendor, a malformed language or key
            terms over the limits.
    """
    chosen = (provider or "").strip().lower() or settings.asr_provider
    if chosen not in PROVIDER_NAMES:
        msg = f"provider must be one of {', '.join(PROVIDER_NAMES)}"
        raise ValidationError(msg, field="provider")
    code = (language or "").strip() or settings.asr_language
    if not LANGUAGE_PATTERN.fullmatch(code):
        msg = "language must be a code such as en or pt-BR, or multi"
        raise ValidationError(msg, field="language")
    requested = parse_keyterms(list(keyterms))
    return LocalOptions(
        provider=chosen,
        language=code,
        keyterms=parse_keyterms([settings.asr_keyterms, *requested]),
        summarize=summarize,
        cross_check=cross_check,
    )


def _read_run(raw_dir: Path) -> _Run | None:
    """Read what an earlier run recorded.

    Args:
        raw_dir (Path): The output directory's ``raw`` folder.

    Returns:
        _Run | None: None when no run was recorded.

    Raises:
        ValidationError: If the record is there and cannot be read.
    """
    try:
        content = (raw_dir / _RUN_FILE).read_bytes()
    except FileNotFoundError:
        return None
    try:
        return _Run.model_validate_json(content)
    except PydanticValidationError:
        msg = (
            "raw/run.json in the output directory cannot be read; use another "
            "output directory"
        )
        raise ValidationError(msg, field="output_dir") from None


def _require_unused(output_dir: Path, raw_dir: Path) -> None:
    """Refuse a folder that holds files no recorded run accounts for.

    Args:
        output_dir (Path): The output directory.
        raw_dir (Path): Its ``raw`` folder.

    Raises:
        ValidationError: If it holds vendor responses or output files.
    """
    if any(next(raw_dir.glob(pattern), None) for pattern in _PAID_FILES):
        msg = (
            "The output directory holds vendor responses but no raw/run.json, "
            "so what recording they belong to is unknown; use another output "
            "directory"
        )
        raise ValidationError(msg, field="output_dir")
    present = [name for name in ARTIFACT_CONTENT_TYPES if (output_dir / name).exists()]
    if present:
        msg = (
            f"The output directory already holds {present[0]}, which this command "
            "did not write; use another output directory"
        )
        raise ValidationError(msg, field="output_dir")


def _require_same(saved: _Run, asked: _Run) -> None:
    """Refuse to mix two recordings or two sets of options in one folder.

    Args:
        saved (_Run): What the folder was used for.
        asked (_Run): What is asked for now.

    Raises:
        ValidationError: Naming what differs.
    """
    different = [
        label
        for field, label in _DIFFERENCES
        if getattr(saved, field) != getattr(asked, field)
    ]
    if different:
        msg = (
            "The output directory belongs to another run, which differs in "
            f"{', '.join(different)}; use another output directory"
        )
        raise ValidationError(msg, field="output_dir")


def _record_run(raw_dir: Path, run: _Run) -> _Run:
    """Say what the folder is used for, before anything is sent from it.

    A folder another run claimed first for something else is refused with
    ``ValidationError``.

    Args:
        raw_dir (Path): The output directory's ``raw`` folder.
        run (_Run): This run.

    Returns:
        _Run: The record now in the folder.
    """
    # #CRITICAL: concurrency: exclusive creation, so two commands started
    # together on one folder cannot both take it, and one then be handed the
    # transcript of the other's recording.
    # #VERIFY: tests/integration/test_cli_process.py writes the record twice.
    try:
        descriptor = os.open(
            raw_dir / _RUN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
        )
    except FileExistsError:
        other = _read_run(raw_dir)
        if other is None:  # Removed in the same moment; try again.
            return _record_run(raw_dir, run)
        _require_same(other, run)
        return other
    with os.fdopen(descriptor, "wb") as handle:
        _ = handle.write(run.model_dump_json(indent=2).encode())
        handle.flush()
        os.fsync(handle.fileno())
    sync_directory(raw_dir)
    return run


def _transcribe(
    audio: PreparedAudio,
    request: ASRRequest,
    provider: str | None,
    raw_dir: Path,
    *,
    deadline: StageDeadline,
    stop: threading.Event,
) -> TranscriptionOutcome:
    """Get the transcript, naming the vendor's stage if the time ran out.

    The worker knows which stage it was in. Here the error has to say it, or a
    vendor that was too slow is reported as an internal error.
    """
    try:
        return transcribe(
            audio, request, provider, raw_dir, deadline=deadline, stop=stop
        )
    except JobTimeoutError as exc:
        msg = f"{exc.message} (stage: transcribing)"
        raise TranscriptionError(msg, error_code=ErrorCode.ASR_TIMEOUT) from exc


def _require_second_key_for(provider: str | None, raw_dir: Path) -> None:
    """Refuse a cross-check without a second key before anything changes.

    A first answer that an earlier run saved is still written out without the
    key. Not if a second answer is saved too: the new files would drop a
    comparison that was paid for.
    """
    try:
        paid = RawStore(raw_dir).load_latest(second_vendor(provider)) is not None
    except DamagedResponseError:
        paid = True  # Something was paid for, so change nothing.
    if paid:
        require_second_key(provider)
    else:
        require_second_vendor(provider, raw_dir)


def _cross_check_in_time(
    audio: PreparedAudio,
    request: ASRRequest,
    provider: str | None,
    raw_dir: Path,
    *,
    deadline: StageDeadline,
    stop: threading.Event,
) -> tuple[CrossCheckRun, _Unfinished | None]:
    """Ask the second vendor, but wait no longer than the budget allows.

    A second vendor that is slow must not hold back the files of a transcript
    already paid for. The wait is given up and the call goes on in its thread,
    which is returned with its answer still to come (see ``_let_finish``). The request
    listens until the job's time limit, not only until the budget ends: a
    vendor works in silence and then sends its whole answer.
    """
    budget = cross_check_deadline(deadline)
    ask = partial(
        run_cross_check,
        audio,
        request,
        provider,
        raw_dir,
        deadline=budget,
        stop=stop,
        hear_until=deadline,
    )
    try:
        wait = budget.remaining()
    except JobTimeoutError:
        return ask(), None  # No time is left: it reports that without calling.
    answer: queue.Queue[CrossCheckRun] = queue.Queue(maxsize=1)
    # #CRITICAL: timing: a call that nobody waits for must not keep the command
    # running, so its thread is a daemon. If the command ends during the call,
    # the marker in raw/ keeps a rerun from paying for it again.
    # #VERIFY: tests/integration/test_cli_process.py trickles the answer, and
    # holds one back in silence.
    call = threading.Thread(target=lambda: answer.put(ask()), daemon=True)
    call.start()
    try:
        return answer.get(timeout=wait), None
    except queue.Empty:
        stop.set()  # No further attempt is made.
        failed = failed_cross_check(
            second_vendor(provider), ErrorCode.ASR_TIMEOUT, CROSS_CHECK_TIMED_OUT
        )
        return failed, _Unfinished(call, answer)


def _let_finish(
    unfinished: _Unfinished,
    deadline: StageDeadline,
    on_wait: Callable[[float], None] | None,
) -> CrossCheckRun | None:
    """Give a call that was given up on the rest of the job's time to end.

    The files are written by now, or could not be. A call that ends saves the
    answer that was paid for, or removes its marker, and a rerun can use
    either. ``on_wait`` is told how long this may take, so that the user is not
    left to guess why the command has not ended. Returns what became of the
    call, or None if it has not ended.
    """
    with contextlib.suppress(JobTimeoutError):
        left = deadline.remaining()
        if on_wait is not None and unfinished.call.is_alive():
            on_wait(left)
        # Read again: saying so can take time that the job does not have.
        unfinished.call.join(deadline.remaining())
    try:
        return unfinished.answer.get_nowait()
    except queue.Empty:
        return None


def _after_the_files(late: CrossCheckRun) -> CrossCheckRun:
    """Report a call that ended after the files were written.

    A failure is reported as it is. An answer is saved by now, but it is not in
    the files, so the cross-check still counts as not done.
    """
    if not late.facts.transcribed:
        return late
    facts = JobCrossCheck(
        provider=late.facts.provider,
        transcribed=False,
        error_code=ErrorCode.ASR_TIMEOUT.value,
        error=_SAVED_LATE,
    )
    return CrossCheckRun(result=None, facts=facts)


def process_file(
    source: Path,
    output_dir: Path,
    options: LocalOptions,
    *,
    on_wait: Callable[[float], None] | None = None,
) -> JobResult:
    """Transcribe a local file and write the output files.

    Nothing is paid for until the keys, the file and the output directory have
    been checked. A response saved by an earlier run of the same recording and
    options is used instead of a new call. A missing key, audio that cannot be
    used and a failed transcription raise the stages' own ``ProjectBaseError``;
    an output directory that cannot be written raises ``OSError``.

    Args:
        source (Path): Audio or video file.
        output_dir (Path): Where the output files and ``raw/`` go; made if it
            does not exist.
        options (LocalOptions): What to ask for.
        on_wait (Callable[[float], None] | None): Called with the most seconds
            left before the command waits for a late second-vendor answer.

    Returns:
        JobResult: What the service would report for the same job. A failed
        cross-check is reported in it and raises nothing.

    Raises:
        ValidationError: If the file or the output directory is refused.
    """
    # Keys first: nothing is worth doing without them.
    _ = create_provider(settings, options.provider)
    if output_dir.exists() and not output_dir.is_dir():
        msg = "The output directory is a file"
        raise ValidationError(msg, field="output_dir")
    raw_dir = output_dir / "raw"
    # #CRITICAL: security: the folder may come from someone else, and a link
    # here would put the vendor's answers, which hold the transcript, wherever
    # it points. The output files and the files in raw/ are written by rename,
    # which replaces a link instead of following it.
    # #VERIFY: tests/integration/test_cli_process.py plants a link.
    if raw_dir.is_symlink():
        msg = "raw in the output directory is a link; use another output directory"
        raise ValidationError(msg, field="output_dir")
    if options.cross_check:
        _require_second_key_for(options.provider, raw_dir)
    saved = _read_run(raw_dir)
    if saved is None:
        _require_unused(output_dir, raw_dir)
    job_id = str(uuid.uuid4()) if saved is None else saved.job_id

    deadline = StageDeadline(settings.job_timeout_seconds)
    stop = threading.Event()
    temp_root = Path(settings.audio_temp_dir)
    temp_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Removed as soon as both vendors were asked, before any late answer is
    # waited for: a command that is killed then leaves no recording behind.
    with tempfile.TemporaryDirectory(
        dir=temp_root, prefix="cli-", ignore_cleanup_errors=True
    ) as temporary:
        # The size and duration limits an upload is held to.
        _ = AudioConverter(temp_dir=temporary).validate_file(source)
        prepared, source_sha256 = prepare_audio(
            source, Path(temporary), job_id, deadline=deadline, stop=stop
        )
        run = _Run(
            job_id=job_id,
            source_sha256=source_sha256,
            provider=options.provider,
            language=options.language,
            keyterms=options.keyterms,
            summarize=options.summarize,
        )
        if saved is not None:
            _require_same(saved, run)
        quality = assess_audio(prepared.path)
        # The folders hold the transcript, so new ones are their owner's only.
        output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        raw_dir.mkdir(mode=0o700, exist_ok=True)
        job_id = _record_run(raw_dir, run).job_id

        request = ASRRequest(
            language=options.language,
            summarize=options.summarize,
            keyterms=options.keyterms,
        )
        outcome = _transcribe(
            prepared, request, options.provider, raw_dir, deadline=deadline, stop=stop
        )
        check = None
        unfinished = None
        if options.cross_check:
            check, unfinished = _cross_check_in_time(
                prepared,
                request,
                options.provider,
                raw_dir,
                deadline=deadline,
                stop=stop,
            )

    late = None
    waiting_for = unfinished
    try:
        context = ArtifactContext(
            job_id=job_id,
            source_filename=source.name,
            source_sha256=source_sha256,
            audio_sha256=outcome.raw.audio_sha256,
            audio_duration_seconds=prepared.duration_seconds,
            quality=quality,
            keyterms=options.keyterms,
            review_budget_seconds=settings.review_budget_minutes * 60,
            secondary_result=None if check is None else check.result,
            cross_check_failure=None if check is None else check.facts.error,
        )
        names = write_artifacts(output_dir, render_artifacts(outcome.result, context))
    except (KeyboardInterrupt, SystemExit):
        # The command was told to stop, so no late answer is waited for.
        waiting_for = None
        raise
    finally:
        # Also when writing failed: the second answer is paid for.
        if waiting_for is not None:
            late = _let_finish(waiting_for, deadline, on_wait)
        # Windows cannot remove a file that a request still had open.
        shutil.rmtree(temporary, ignore_errors=True)
    if late is not None:
        check = _after_the_files(late)
    return summarize_job(outcome, quality, names, check)
