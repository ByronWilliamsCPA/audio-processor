"""The queued job: run the stages in order and keep the job record true.

One job is prepare, assess, silence gate, transcribe, write outputs. The rules
(ADR-003, ADR-004):

* Every status change is a guarded transition, so a job already declared
  finished is never brought back.
* Each attempt has one time budget. A job that runs out of it ends as failed.
* Only this module asks the queue to retry, and only after a vendor error that
  cannot have been billed. A stopped worker's job is run again by the queue;
  a response saved by the earlier run is used instead of a second paid call.
* Prepared audio is deleted at the end of every attempt, and the upload once
  the job is finished.
"""

from __future__ import annotations

import asyncio
import threading
import traceback
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypeVar, cast

import anyio
import anyio.to_thread
import structlog
from arq.worker import Retry

from audio_processor.asr.base import ASRRequest
from audio_processor.asr.factory import create_provider
from audio_processor.core.artifact_store import ArtifactStore
from audio_processor.core.config import settings
from audio_processor.core.exceptions import (
    AudioProcessorError,
    ErrorCode,
    JobTimeoutError,
    ProjectBaseError,
    TranscriptionError,
)
from audio_processor.core.failures import describe_failure
from audio_processor.core.job_files import remove_job_files, remove_work_dir
from audio_processor.core.job_store import RedisJobStore
from audio_processor.core.models import (
    NON_TERMINAL_STATUSES,
    TERMINAL_STATUSES,
    ArtifactContext,
    AudioJobInput,
    JobStatus,
)
from audio_processor.jobs.deadline import StageDeadline
from audio_processor.jobs.pipeline import (
    CROSS_CHECK_TIMED_OUT,
    assess_audio,
    cross_check_deadline,
    failed_cross_check,
    prepare_audio,
    require_second_vendor,
    run_cross_check,
    second_vendor,
    summarize_job,
    transcribe,
    write_outputs,
)
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable

    from redis.asyncio import Redis

    from audio_processor.core.job_store import JobStore
    from audio_processor.core.models import PreparedAudio
    from audio_processor.jobs.pipeline import CrossCheckRun
    from audio_processor.services.callbacks import CallbackSender

logger = get_logger(__name__)

_T = TypeVar("_T")

_FIRST_RETRY_DEFER_SECONDS: Final = 10
_MAX_RETRY_DEFER_SECONDS: Final = 300

_ATTEMPTS_EXHAUSTED: Final = "The worker stopped and the job has no attempts left"
# A job's saved vendor data is per job, so there is nothing to clear: the way to
# get a transcript is a new job, and that is a new billed call.
_AFTER_UNKNOWN_OUTCOME: Final = (
    " The saved vendor data is kept in the job's raw response folder for an"
    " operator to check. Submitting the file again starts a new job, which is"
    " billed again."
)


class _SupersededError(Exception):
    """The job was finished by another writer while this attempt ran."""


def _now() -> str:
    """Return the current time as an ISO-8601 string in UTC."""
    return datetime.now(UTC).isoformat()


class _Attempt:
    """One run of one job.

    Args:
        ctx (dict[str, object]): Context the queue passes to a job.
        job_id (str): Job identifier.
    """

    def __init__(self, ctx: dict[str, object], job_id: str) -> None:
        self.job_id: str = job_id
        store = cast("JobStore | None", ctx.get("job_store"))
        self.store: JobStore = (
            RedisJobStore(cast("Redis", ctx["redis"])) if store is None else store
        )
        self.limiter: anyio.CapacityLimiter | None = cast(
            "anyio.CapacityLimiter | None", ctx.get("stage_limiter")
        )
        self.number: int = cast("int", ctx.get("job_try", 1))
        self.deadline: StageDeadline = StageDeadline(settings.job_timeout_seconds)
        self.stop: threading.Event = threading.Event()
        self.temp_dir: Path = Path(settings.audio_temp_dir)
        self.upload: str | None = None
        self.stage: str = JobStatus.PREPROCESSING.value
        self.started_at: str = _now()
        self.callbacks: CallbackSender | None = cast(
            "CallbackSender | None", ctx.get("callbacks")
        )
        self.input: dict[str, object] = {}
        self.announced: JobStatus | None = None

    def _announce(
        self,
        status: JobStatus,
        percent: int,
        error_code: str | None = None,
        message: str | None = None,
    ) -> None:
        """Send the callback of a state the job has just entered.

        Progress within a state is not a state change and sends nothing. The
        callback is only queued here, so no receiver can spend the job's time.

        Args:
            status (JobStatus): State now recorded.
            percent (int): Share done.
            error_code (str | None): Why the job failed.
            message (str | None): The failure, safe to send.
        """
        if self.callbacks is None or status is self.announced:
            return
        self.announced = status
        self.callbacks.notify(
            self.job_id,
            self.input,
            status,
            percent=percent,
            error_code=error_code,
            message=message,
        )

    def _progress(self, percent: int, message: str) -> dict[str, object]:
        """Describe how far the job is.

        Args:
            percent (int): Share done.
            message (str): What is happening.

        Returns:
            dict[str, object]: Fields of ``AudioJobProgress``.
        """
        return {
            "stage": self.stage,
            "percent_complete": percent,
            "message": message,
            "started_at": self.started_at,
            "updated_at": _now(),
        }

    async def _move(
        self, status: JobStatus, percent: int, message: str, **fields: object
    ) -> None:
        """Record the next step, unless the job has been finished meanwhile.

        Args:
            status (JobStatus): New state.
            percent (int): Share done.
            message (str): What is happening.
            **fields (object): Other record fields.

        Raises:
            _SupersededError: If the job is finished or gone.
        """
        self.stage = status.value
        moved = await self.store.transition(
            self.job_id,
            from_statuses=NON_TERMINAL_STATUSES,
            to_status=status.value,
            progress=self._progress(percent, message),
            **fields,
        )
        if not moved:
            raise _SupersededError
        self._announce(status, percent)

    async def _stage(
        self, function: Callable[[], _T], deadline: StageDeadline | None = None
    ) -> _T:
        """Run a blocking stage in a thread, within the time budget.

        Args:
            function (Callable[[], _T]): Stage to run, arguments bound.
            deadline (StageDeadline | None): A tighter budget for this stage.

        Returns:
            _T: What the stage returned.

        Raises:
            JobTimeoutError: If the budget ran out. The thread is left to end by
                itself.
            TimeoutError: If the stage itself timed out within the budget.
        """
        deadline = deadline or self.deadline
        try:
            with anyio.fail_after(deadline.remaining()):
                return await anyio.to_thread.run_sync(
                    function,
                    abandon_on_cancel=True,
                    limiter=self.limiter,
                )
        except TimeoutError as exc:
            if not deadline.expired:
                raise
            raise JobTimeoutError from exc

    async def _cross_check(
        self,
        audio: PreparedAudio,
        request: ASRRequest,
        primary: str | None,
        raw_dir: Path,
    ) -> CrossCheckRun:
        """Ask the second vendor within what the job can spare.

        A wait that runs out ends the cross-check, not the job. The thread is
        left to save the response it may have paid for.

        Args:
            audio (PreparedAudio): The prepared file.
            request (ASRRequest): What the job asked of the first vendor.
            primary (str | None): The job's vendor.
            raw_dir (Path): Where the job's vendor responses are saved.

        Returns:
            CrossCheckRun: The second transcript, or why there is none.
        """
        await self._move(JobStatus.TRANSCRIBING, 60, "Asking the second vendor")
        try:
            budget = cross_check_deadline(self.deadline)
            return await self._stage(
                partial(
                    run_cross_check,
                    audio,
                    request,
                    primary,
                    raw_dir,
                    deadline=budget,
                    stop=self.stop,
                ),
                budget,
            )
        except JobTimeoutError:
            return failed_cross_check(
                second_vendor(primary), ErrorCode.ASR_TIMEOUT, CROSS_CHECK_TIMED_OUT
            )

    async def _read_record(self) -> dict[str, object]:
        """Read the job's input and remember where its upload is.

        Returns:
            dict[str, object]: The record's ``input``; empty if there is none.
        """
        record = await self.store.get(self.job_id) or {}
        values = cast("dict[str, object]", record.get("input") or {})
        self.input = values
        upload = values.get("file_path")
        if isinstance(upload, str):
            self.upload = upload
        return values

    async def _pipeline(self) -> None:
        """Run every stage and record the result."""
        options = AudioJobInput.model_validate(await self._read_record())
        # A missing key or unknown vendor fails the job before any audio work.
        _ = create_provider(settings, options.provider)
        artifacts = ArtifactStore(Path(settings.artifact_dir))
        if options.cross_check:
            await self._stage(
                partial(
                    require_second_vendor,
                    options.provider,
                    artifacts.raw_dir(self.job_id),
                )
            )

        prepared, source_sha256 = await self._stage(
            partial(
                prepare_audio,
                self.temp_dir / options.file_path,
                self.temp_dir,
                self.job_id,
                deadline=self.deadline,
                stop=self.stop,
            )
        )
        await self._move(JobStatus.PREPROCESSING, 30, "Checking audio quality")
        quality = await self._stage(partial(assess_audio, prepared.path))

        request = ASRRequest(
            language=options.language,
            diarize=options.enable_diarization,
            summarize=options.enable_summarization,
            keyterms=options.keyterms,
        )
        # Before the vendor's response is saved below it: the folders hold the
        # transcript, so they are made for their owner only.
        _ = artifacts.make_job_dir(self.job_id)
        await self._move(JobStatus.TRANSCRIBING, 40, "Transcribing")
        outcome = await self._stage(
            partial(
                transcribe,
                prepared,
                request,
                options.provider,
                artifacts.raw_dir(self.job_id),
                deadline=self.deadline,
                stop=self.stop,
            )
        )

        check: CrossCheckRun | None = None
        if options.cross_check:
            check = await self._cross_check(
                prepared, request, options.provider, artifacts.raw_dir(self.job_id)
            )

        await self._move(JobStatus.POSTPROCESSING, 80, "Writing transcript files")
        context = ArtifactContext(
            job_id=self.job_id,
            source_filename=options.original_filename,
            source_sha256=source_sha256,
            # The audio the response was made from, which a response saved by an
            # earlier run need not share with the file prepared by this one.
            audio_sha256=outcome.raw.audio_sha256,
            audio_duration_seconds=prepared.duration_seconds,
            quality=quality,
            document_id=options.document_id,
            trace_id=options.trace_id,
            keyterms=options.keyterms,
            review_budget_seconds=settings.review_budget_minutes * 60,
            secondary_result=None if check is None else check.result,
            cross_check_failure=None if check is None else check.facts.error,
        )
        names = await self._stage(
            partial(write_outputs, outcome.result, context, artifacts, self.job_id)
        )

        result = summarize_job(outcome, quality, names, check)
        self.stage = JobStatus.COMPLETED.value
        await self._move(
            JobStatus.COMPLETED,
            100,
            "Processing complete; the cross-check could not be done"
            if check is not None and check.result is None
            else "Processing complete",
            result=result.model_dump(mode="json"),
            completed_at=_now(),
        )
        logger.info(
            "job_completed",
            job_id=self.job_id,
            provider=result.transcription.provider,
            words=result.transcription.word_count,
            speakers=result.transcription.speaker_count,
        )

    async def _fail(self, error: BaseException) -> None:
        """Record why the job failed.

        Args:
            error (BaseException): What stopped it.
        """
        code, described = describe_failure(error, stage=self.stage)
        if code is ErrorCode.OUTCOME_UNKNOWN:
            described += _AFTER_UNKNOWN_OUTCOME
        frames = (
            None
            if isinstance(error, ProjectBaseError)
            # Frames only: the message of an unexpected error is not ours.
            else "".join(traceback.format_tb(error.__traceback__))
        )
        logger.warning(
            "job_failed",
            job_id=self.job_id,
            error_code=code.value,
            stage=self.stage,
            error_type=type(error).__name__,
            traceback=frames,
        )
        failed_stage = self.stage
        self.stage = JobStatus.FAILED.value
        if not self.input:
            # The failure may be that the record could not be read, and the
            # callback URL is in it. Without it the sender never hears.
            try:
                _ = await self._read_record()
            except Exception as exc:  # noqa: BLE001 - the failure comes first
                logger.warning("job_record_not_read", error_type=type(exc).__name__)
        if await self.store.transition(
            self.job_id,
            from_statuses=NON_TERMINAL_STATUSES,
            to_status=JobStatus.FAILED.value,
            error=described,
            error_code=code.value,
            completed_at=_now(),
            progress=self._progress(100, f"Failed while {failed_stage}"),
        ):
            self._announce(JobStatus.FAILED, 100, code.value, described)

    def _retry_delay(self, error: TranscriptionError) -> float | None:
        """Decide whether the queue should run the job again, and when.

        Args:
            error (TranscriptionError): The vendor failure.

        Returns:
            float | None: Seconds to wait, or None to fail the job.
        """
        if not error.transient or self.number >= settings.job_max_retries:
            return None
        asked: float = getattr(error, "retry_after_seconds", None) or 0
        if asked > _MAX_RETRY_DEFER_SECONDS:
            return None
        backoff = _FIRST_RETRY_DEFER_SECONDS * (1 << (self.number - 1))
        return max(min(backoff, _MAX_RETRY_DEFER_SECONDS), asked)

    async def _requeue(self, delay: float) -> bool:
        """Put the job back to wait for another attempt.

        Args:
            delay (float): Seconds the queue will wait.

        Returns:
            bool: False if the job was finished meanwhile.
        """
        self.stage = JobStatus.QUEUED.value
        logger.warning("job_will_retry", job_id=self.job_id, delay_seconds=delay)
        moved = await self.store.transition(
            self.job_id,
            from_statuses=NON_TERMINAL_STATUSES,
            to_status=JobStatus.QUEUED.value,
            progress=self._progress(0, "Waiting to retry after a vendor error"),
        )
        if moved:
            self._announce(JobStatus.QUEUED, 0)
        return moved

    async def _give_up_interrupted(self) -> None:
        """Fail a job the queue will not run again after this interruption."""
        code = (
            ErrorCode.OUTCOME_UNKNOWN
            if self.stage == JobStatus.TRANSCRIBING.value
            else ErrorCode.INTERNAL_ERROR
        )
        await self._fail(AudioProcessorError(_ATTEMPTS_EXHAUSTED, error_code=code))

    async def _finish(self) -> str:
        """Delete what this attempt no longer needs.

        Returns:
            str: The job's status.
        """
        self.stop.set()
        remove_work_dir(self.temp_dir, self.job_id)
        _ = await self._read_record()
        record = await self.store.get(self.job_id)
        status = "missing" if record is None else str(record.get("status"))
        if record is None or status in TERMINAL_STATUSES:
            remove_job_files(self.temp_dir, self.job_id, upload=self.upload)
            ArtifactStore(Path(settings.artifact_dir)).remove_partial_files(self.job_id)
        return status

    async def run(self) -> str:
        """Run the attempt.

        Returns:
            str: The job's status afterwards.

        Raises:
            Retry: For a vendor error that cannot have been billed, while the
                job has attempts left.
            asyncio.CancelledError: When the worker stops.
        """
        status = self.stage  # Replaced in the finally block.
        try:
            # For the callback URL, which the first state change needs.
            _ = await self._read_record()
            await self._move(
                JobStatus.PREPROCESSING,
                10,
                "Preparing audio",
                attempt=self.number,
                max_attempts=settings.job_max_retries,
                started_at=self.started_at,
            )
            await self._pipeline()
        except _SupersededError:
            logger.info("job_already_finished", job_id=self.job_id)
        except asyncio.CancelledError:
            # The queue runs a cancelled job again, if it has an attempt left.
            logger.warning("job_interrupted", job_id=self.job_id, stage=self.stage)
            if self.number >= settings.job_max_retries:
                with anyio.CancelScope(shield=True):
                    await self._give_up_interrupted()
            raise
        except TranscriptionError as exc:
            delay = self._retry_delay(exc)
            if delay is None:
                await self._fail(exc)
            elif await self._requeue(delay):
                raise Retry(defer=delay) from None
        except Exception as exc:  # noqa: BLE001 - every failure must end the job
            await self._fail(exc)
        finally:
            with anyio.CancelScope(shield=True):
                status = await self._finish()
        return status


async def process_audio_job(ctx: dict[str, object], job_id: str) -> dict[str, str]:
    """Process one uploaded recording.

    The job record holds the input; only the id travels through the queue.

    Args:
        ctx (dict[str, object]): Context from the queue: ``redis``, ``job_try``
            and, optionally, ``job_store`` and ``stage_limiter``.
        job_id (str): Job identifier.

    Returns:
        dict[str, str]: The job id and its status.
    """
    # Every log line of the job, from any module or stage thread, names it.
    with structlog.contextvars.bound_contextvars(job_id=job_id):
        status = await _Attempt(ctx, job_id).run()
    return {"job_id": job_id, "status": status}
