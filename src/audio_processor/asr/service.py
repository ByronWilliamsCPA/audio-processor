"""Get one transcript: reuse a saved response, or make one billed call.

The order is fixed: look for a saved response, record that a call is starting,
send exactly one request, save the answer, and only then read it.

``run_transcription`` blocks, so async code must run it in a thread. Because the
same thread sends and saves, a response is kept even if the waiting task has
been cancelled.
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Final

from audio_processor.asr.base import TranscriptionOutcome
from audio_processor.asr.http import ASRRequestError
from audio_processor.asr.raw_store import DamagedResponseError, request_fingerprint
from audio_processor.asr.utterances import TranscriptParseError
from audio_processor.core.exceptions import (
    ErrorCode,
    JobTimeoutError,
    TranscriptionError,
)
from audio_processor.core.models import UtteranceKind
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable

    from audio_processor.asr.base import (
        ASRProvider,
        ASRRequest,
        RawTranscription,
        RequestParams,
    )
    from audio_processor.asr.raw_store import RawStore
    from audio_processor.core.models import PreparedAudio

logger = get_logger(__name__)

# A longer wait than this is not slept through; the error is raised instead.
MAX_RETRY_AFTER_SECONDS: Final = 120.0
_FIRST_BACKOFF_SECONDS: Final = 1.0
_MAX_BACKOFF_SECONDS: Final = 30.0


def run_transcription(
    provider: ASRProvider,
    audio: PreparedAudio,
    request: ASRRequest,
    *,
    store: RawStore,
    max_attempts: int = 3,
    sleep: Callable[[float], None] = time.sleep,
    reuse_any_saved: bool = False,
) -> TranscriptionOutcome:
    """Transcribe prepared audio without ever paying twice by accident.

    A saved response for the same audio, vendor, model and parameters is used
    as it is. Otherwise one request is sent; it is repeated only after errors
    the vendor cannot have billed, waiting as long as ``Retry-After`` asks.

    Args:
        provider (ASRProvider): Vendor to use.
        audio (PreparedAudio): File to send.
        request (ASRRequest): What the caller wants.
        store (RawStore): The job's saved responses.
        max_attempts (int): Most requests to send, at least one.
        sleep (Callable[[float], None]): Waits between attempts. It may raise to
            stop further attempts, for example when a deadline has passed.
        reuse_any_saved (bool): True when the store holds the calls of one
            recording and one set of options, as a job's does. A response saved
            for it is then used even if the model, a setting or the converter
            has changed since it was paid for.

    Returns:
        TranscriptionOutcome: Parsed transcript with cost and request time.

    Raises:
        TranscriptionError: With ``OUTCOME_UNKNOWN`` if an earlier call started
            and saved nothing, ``NO_SPEECH`` for an empty transcript,
            ``TRANSCRIPT_PARSE_ERROR`` for an unreadable response,
            ``INTERNAL_ERROR`` if nothing could be sent, or the vendor's own
            error.
        ValueError: If ``max_attempts`` is less than one.
    """
    if max_attempts < 1:
        msg = "max_attempts must be at least 1"
        raise ValueError(msg)
    vendor = provider.name
    params = provider.request_params(request)
    _check_sendable(params, vendor)
    fingerprint = request_fingerprint(
        provider=vendor,
        model=provider.model,
        audio_sha256=audio.sha256,
        request_params=params,
    )

    attempts = 0
    while True:
        saved = _load_saved(store, vendor, fingerprint, any_request=reuse_any_saved)
        if saved is None:
            _claim_call(store, vendor, fingerprint)
            # Another run may have saved a response just before the claim.
            saved = _load_saved(store, vendor, fingerprint, any_request=reuse_any_saved)
        if saved is not None:
            if store.pending_call(vendor) == fingerprint:
                store.clear_call(vendor)
            logger.info("asr_response_reused", provider=vendor, attempts=attempts)
            return _finish(provider, audio, request, saved, attempts=attempts)

        attempts += 1
        logger.info(
            "asr_call_started",
            provider=vendor,
            model=provider.model,
            attempt=attempts,
            audio_seconds=audio.duration_seconds,
        )
        # #CRITICAL: payment: the marker stays unless we know the vendor did not
        # bill, so a crash or an unexpected exception blocks a second call.
        # #VERIFY: tests/unit/test_asr_service.py kills a process mid-call.
        try:
            raw = provider.transcribe(audio, request)
        except TranscriptionError as exc:
            if not _may_have_billed(exc):
                store.clear_call(vendor)
            delay = _retry_delay(exc, attempts)
            if delay is None or attempts >= max_attempts:
                raise
            logger.warning(
                "asr_call_retrying",
                provider=vendor,
                status_code=exc.details.get("status_code"),
                attempt=attempts,
                delay_seconds=delay,
            )
            try:
                sleep(delay)
            except JobTimeoutError as stopped:
                # No time to ask again, so this refusal is what happened.
                raise stopped from exc
            continue

        _save(store, raw)
        store.clear_call(vendor)
        logger.info(
            "asr_call_finished",
            provider=vendor,
            elapsed_seconds=round(raw.elapsed_seconds, 3),
            response_bytes=len(raw.body),
        )
        return _finish(provider, audio, request, raw, attempts=attempts, reused=False)


def _check_sendable(params: RequestParams, vendor: str) -> None:
    """Refuse a request that cannot be encoded, before anything is claimed.

    Encoding would fail while the request is built, after the call had been
    marked as started, and the job would then read as possibly billed.

    Args:
        params (RequestParams): Parameters that would be sent.
        vendor (str): Vendor name.

    Raises:
        TranscriptionError: With ``INTERNAL_ERROR`` if a value holds an
            unpaired surrogate.
    """
    try:
        _ = json.dumps(params, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        msg = (
            f"The {vendor} request holds bytes that are not valid text, so "
            "nothing was sent"
        )
        raise TranscriptionError(
            msg, service_name=vendor, error_code=ErrorCode.INTERNAL_ERROR
        ) from None


def _load_saved(
    store: RawStore, vendor: str, fingerprint: str, *, any_request: bool
) -> RawTranscription | None:
    """Read the saved response, refusing to replace a damaged one.

    Args:
        store (RawStore): Saved responses.
        vendor (str): Vendor name.
        fingerprint (str): Request fingerprint.
        any_request (bool): Whether a response saved for another fingerprint
            will do when this one has none.

    Returns:
        RawTranscription | None: Saved response, if any.

    Raises:
        TranscriptionError: With ``OUTCOME_UNKNOWN`` if it is damaged.
    """
    try:
        saved = store.load(vendor, fingerprint)
        if saved is None and any_request:
            # #CRITICAL: payment: a redeploy can change the model, a parameter
            # or the bytes FFmpeg writes between two runs of one job. The job's
            # recording is the same, so it has been paid for.
            # #VERIFY: tests/unit/test_audio_tasks.py changes each between runs.
            saved = store.load_latest(vendor)
            if saved is not None:
                logger.warning("asr_response_predates_a_change", provider=vendor)
    except DamagedResponseError as exc:
        msg = (
            f"A {vendor} response was saved but {exc}. It was billed once, so "
            "the audio was not sent again."
        )
        raise TranscriptionError(
            msg, service_name=vendor, error_code=ErrorCode.OUTCOME_UNKNOWN
        ) from None
    return saved


def _claim_call(store: RawStore, vendor: str, fingerprint: str) -> None:
    """Mark the call as started, or refuse to start it.

    Args:
        store (RawStore): Saved responses.
        vendor (str): Vendor name.
        fingerprint (str): Request fingerprint.

    Raises:
        TranscriptionError: With ``OUTCOME_UNKNOWN`` if a call is already
            marked, or ``INTERNAL_ERROR`` if the mark cannot be written.
    """
    try:
        claimed = store.begin_call(vendor, fingerprint)
    except OSError as exc:
        msg = (
            f"Could not record the {vendor} call before sending it "
            f"({type(exc).__name__}), so nothing was sent"
        )
        raise TranscriptionError(
            msg, service_name=vendor, error_code=ErrorCode.INTERNAL_ERROR
        ) from None
    if not claimed:
        logger.error("asr_outcome_unknown", provider=vendor)
        msg = (
            f"An earlier {vendor} call started and saved no response, so it may "
            "already have been billed. It was not sent again."
        )
        raise TranscriptionError(
            msg, service_name=vendor, error_code=ErrorCode.OUTCOME_UNKNOWN
        )


def _save(store: RawStore, raw: RawTranscription) -> None:
    """Save a response before anything reads it.

    Args:
        store (RawStore): Saved responses.
        raw (RawTranscription): Response as received.

    Raises:
        TranscriptionError: With ``INTERNAL_ERROR`` if it cannot be written.
    """
    try:
        _ = store.save(raw)
    except OSError as exc:
        logger.error(  # noqa: TRY400 - a traceback would print the response
            "asr_response_not_saved", provider=raw.provider, error=type(exc).__name__
        )
        msg = (
            f"{raw.provider} answered but the response could not be saved "
            f"({type(exc).__name__}). The call was not repeated."
        )
        raise TranscriptionError(
            msg, service_name=raw.provider, error_code=ErrorCode.INTERNAL_ERROR
        ) from None


def _may_have_billed(error: TranscriptionError) -> bool:
    """Say whether a failed call may still be charged for.

    Args:
        error (TranscriptionError): What the provider raised.

    Returns:
        bool: False only when the error says so.
    """
    if error.transient:
        return False
    return not isinstance(error, ASRRequestError) or error.may_have_billed


def _retry_delay(error: TranscriptionError, attempt: int) -> float | None:
    """Work out how long to wait before sending again.

    Args:
        error (TranscriptionError): What the provider raised.
        attempt (int): Number of requests sent so far.

    Returns:
        float | None: Seconds to wait, or None if it must not be sent again.
    """
    if not error.transient:
        return None
    asked = error.retry_after_seconds if isinstance(error, ASRRequestError) else None
    if asked is None:
        return min(_FIRST_BACKOFF_SECONDS * (1 << (attempt - 1)), _MAX_BACKOFF_SECONDS)
    return asked if asked <= MAX_RETRY_AFTER_SECONDS else None


def _finish(
    provider: ASRProvider,
    audio: PreparedAudio,
    request: ASRRequest,
    raw: RawTranscription,
    *,
    attempts: int,
    reused: bool = True,
) -> TranscriptionOutcome:
    """Parse a saved response and add cost and timing.

    Args:
        provider (ASRProvider): Vendor that produced it.
        audio (PreparedAudio): File that was sent.
        request (ASRRequest): What the caller wanted.
        raw (RawTranscription): Saved response.
        attempts (int): Requests sent while getting it.
        reused (bool): True when it had been saved by an earlier run.

    Returns:
        TranscriptionOutcome: Finished transcript.

    Raises:
        TranscriptParseError: If the parser fails on the response.
        TranscriptionError: With ``NO_SPEECH`` for an empty transcript.
    """
    try:
        result = provider.parse(raw, request)
    except (
        ArithmeticError,
        AttributeError,
        IndexError,
        KeyError,
        RecursionError,
        TypeError,
        ValueError,
    ) as exc:
        # The message of a validation error quotes the transcript; drop it.
        raise TranscriptParseError(raw.provider, type(exc).__name__) from None

    if not any(
        utterance.kind is UtteranceKind.SPEECH and utterance.text.strip()
        for utterance in result.utterances
    ):
        msg = "No speech was found in the recording"
        raise TranscriptionError(
            msg, service_name=raw.provider, error_code=ErrorCode.NO_SPEECH
        )

    duration = result.metadata.duration_seconds or audio.duration_seconds
    cost = raw.vendor_cost_usd
    if cost is None:
        cost = provider.estimate_cost(duration, request)
    metadata = result.metadata.model_copy(
        update={
            "duration_seconds": duration,
            "cost_usd": cost,
            "processing_time_seconds": raw.elapsed_seconds,
        }
    )
    return TranscriptionOutcome(
        result=result.model_copy(update={"metadata": metadata}),
        raw=raw,
        reused=reused,
        attempts=attempts,
    )
