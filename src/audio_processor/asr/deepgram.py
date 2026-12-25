"""Deepgram pre-recorded speech-to-text over its REST API.

One ``POST /v1/listen`` with the audio as the request body. No vendor SDK is
used, so there are no hidden retries around a billed call.
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Final

from audio_processor.asr.base import RawTranscription
from audio_processor.asr.http import (
    APIKeyAuth,
    audio_content_type,
    open_audio,
    send_once,
)
from audio_processor.asr.utterances import (
    SpokenWord,
    TranscriptParseError,
    WordClock,
    as_list,
    as_mapping,
    assemble_result,
    clip_unit,
    finite_float,
    language_code,
    load_payload,
)
from audio_processor.core.models import Word, speaker_id
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    import httpx
    from pydantic import SecretStr

    from audio_processor.asr.base import ASRRequest, RequestParams
    from audio_processor.core.models import PreparedAudio, TranscriptionResult

logger = get_logger(__name__)

PROVIDER: Final = "deepgram"
DEFAULT_BASE_URL: Final = "https://api.deepgram.com"
DEFAULT_MODEL: Final = "nova-3"

# #ASSUME: payment: Deepgram does not bill a request it answers with one of
# these, so sending it again cannot pay twice. 504 is left out: it means the
# vendor gave up after processing.
# #VERIFY: compare the account's usage page with the job log after any retry.
RETRY_STATUSES: Final[frozenset[int]] = frozenset({429, 500, 502, 503})

# List prices for pre-recorded Nova-3, US dollars per minute, read 2026-12-25.
# Speaker labels are included. Summaries are billed per token and left out.
_PRICE_PER_MINUTE: Final = Decimal("0.0043")
_MULTILINGUAL_PRICE_PER_MINUTE: Final = Decimal("0.0052")
_KEYTERM_PRICE_PER_MINUTE: Final = Decimal("0.0013")


class DeepgramProvider:
    """Transcribe with Deepgram.

    Args:
        api_key (SecretStr): Deepgram API key.
        model (str): Model to request.
        base_url (str): API origin.
        mip_opt_out (bool): Ask Deepgram not to keep the audio for training.
        timeout_seconds (float): Longest wait for the response.
        client (httpx.Client | None): Client to use; None opens one per call.
    """

    def __init__(
        self,
        api_key: SecretStr,
        *,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        mip_opt_out: bool = True,
        timeout_seconds: float = 900.0,
        client: httpx.Client | None = None,
    ) -> None:
        self._api_key: SecretStr = api_key
        self._model: str = model
        self._url: str = f"{base_url.rstrip('/')}/v1/listen"
        self._mip_opt_out: bool = mip_opt_out
        self._timeout_seconds: float = timeout_seconds
        self._client: httpx.Client | None = client

    @property
    def name(self) -> str:
        """Vendor name.

        Returns:
            str: ``deepgram``.
        """
        return PROVIDER

    @property
    def model(self) -> str:
        """Model this instance requests.

        Returns:
            str: For example ``nova-3``.
        """
        return self._model

    def request_params(self, request: ASRRequest) -> RequestParams:
        """List the query parameters ``transcribe`` sends.

        Utterances are always requested, whether or not speakers are labelled.
        Summaries are only offered for English, and key terms only by Nova-3;
        asking otherwise would make the whole request fail.

        Args:
            request (ASRRequest): What the caller wants.

        Returns:
            RequestParams: Query parameters without credentials or audio.
        """
        params: RequestParams = {
            "model": self._model,
            "smart_format": "true",
            "punctuate": "true",
            "diarize": _flag(request.diarize),
            "utterances": "true",
            "paragraphs": "true",
            "language": request.language,
            "mip_opt_out": _flag(self._mip_opt_out),
        }
        if request.summarize and _is_english(request.language):
            params["summarize"] = "v2"
        if request.keyterms and self._supports_keyterms():
            params["keyterm"] = list(request.keyterms)
        return params

    def transcribe(self, audio: PreparedAudio, request: ASRRequest) -> RawTranscription:
        """Send the audio in exactly one request.

        Args:
            audio (PreparedAudio): File to send.
            request (ASRRequest): What the caller wants.

        Returns:
            RawTranscription: The untouched response.
        """
        params = self.request_params(request)
        if request.summarize and "summarize" not in params:
            logger.warning("asr_summary_skipped", reason="summaries are English only")
        if request.keyterms and "keyterm" not in params:
            logger.warning("asr_keyterms_skipped", model=self._model)

        with open_audio(audio.path, vendor=PROVIDER) as audio_file:
            response = send_once(
                self._url,
                vendor=PROVIDER,
                label="Deepgram",
                auth=APIKeyAuth("Authorization", self._api_key, scheme="Token"),
                api_key=self._api_key,
                client=self._client,
                read_timeout_seconds=self._timeout_seconds,
                retry_statuses=RETRY_STATUSES,
                params=params,
                headers={"Content-Type": audio_content_type(audio.path)},
                content=audio_file,
            )
        return RawTranscription(
            provider=PROVIDER,
            model=self._model,
            body=response.body,
            request_params=params,
            audio_sha256=audio.sha256,
            received_at=response.received_at,
            elapsed_seconds=response.elapsed_seconds,
            request_id=response.headers.get("dg-request-id"),
        )

    def parse(self, raw: RawTranscription, request: ASRRequest) -> TranscriptionResult:
        """Read a saved Deepgram response. Makes no network calls.

        Args:
            raw (RawTranscription): Saved response.
            request (ASRRequest): What the caller wanted.

        Returns:
            TranscriptionResult: Duration is 0.0 if the response has none.

        Raises:
            TranscriptParseError: If the response is not a transcript.
        """
        payload = load_payload(raw.body, vendor=PROVIDER)
        results = as_mapping(payload.get("results")) or {}
        channels = as_list(results.get("channels")) or []
        channel = (as_mapping(channels[0]) if channels else None) or {}
        alternatives = as_list(channel.get("alternatives")) or []
        alternative = as_mapping(alternatives[0]) if alternatives else None
        if alternative is None:
            raise TranscriptParseError(
                PROVIDER, "no results.channels[0].alternatives[0]"
            )
        transcript = alternative.get("transcript")
        entries = as_list(alternative.get("words"))
        if not isinstance(transcript, str) or entries is None:
            raise TranscriptParseError(PROVIDER, "no transcript text or word list")

        metadata = as_mapping(payload.get("metadata")) or {}
        duration = max(finite_float(metadata.get("duration")) or 0.0, 0.0)
        clock = WordClock(duration)
        words = [
            word
            for entry in entries
            if (word := _read_word(entry, clock, diarize=request.diarize)) is not None
        ]
        if clock.repaired:
            logger.warning(
                "asr_word_times_adjusted", provider=PROVIDER, count=clock.repaired
            )

        language = request.language
        # Multilingual requests list the detected languages, most words first.
        spoken = as_list(alternative.get("languages")) if language == "multi" else None
        detected = language_code(channel.get("detected_language"))
        if detected is None and spoken:
            detected = language_code(spoken[0])
        language = detected or language
        return assemble_result(
            transcript=transcript,
            words=words,
            events=(),
            provider=PROVIDER,
            model=raw.model,
            language=language,
            duration_seconds=duration,
            summary=_read_summary(results) if request.summarize else None,
        )

    def estimate_cost(self, duration_seconds: float, request: ASRRequest) -> Decimal:
        """Estimate the list price, without any summary tokens.

        Args:
            duration_seconds (float): Audio duration.
            request (ASRRequest): What the caller wants.

        Returns:
            Decimal: Estimated cost in US dollars.
        """
        rate = (
            _MULTILINGUAL_PRICE_PER_MINUTE
            if request.language == "multi"
            else _PRICE_PER_MINUTE
        )
        if request.keyterms and self._supports_keyterms():
            rate += _KEYTERM_PRICE_PER_MINUTE
        minutes = Decimal(str(max(duration_seconds, 0.0))) / 60
        return (minutes * rate).quantize(Decimal("0.000001"))

    def _supports_keyterms(self) -> bool:
        """Say whether the model accepts the ``keyterm`` parameter.

        Returns:
            bool: True for Nova-3 models.
        """
        return self._model.startswith("nova-3")


def _flag(value: bool) -> str:
    """Write a boolean the way the query string expects it.

    Args:
        value (bool): Flag.

    Returns:
        str: ``true`` or ``false``.
    """
    return "true" if value else "false"


def _is_english(language: str) -> bool:
    """Say whether a language tag is English.

    Args:
        language (str): Language tag such as ``en-US``.

    Returns:
        bool: True for ``en`` and ``en-*``.
    """
    return language.lower().partition("-")[0] == "en"


def _read_word(entry: object, clock: WordClock, *, diarize: bool) -> SpokenWord | None:
    """Read one item of the Deepgram word list.

    Args:
        entry (object): Decoded item.
        clock (WordClock): Cleans its timestamps.
        diarize (bool): Whether speaker labels were asked for.

    Returns:
        SpokenWord | None: None for a blank word.

    Raises:
        TranscriptParseError: If the item holds no text.
    """
    fields = as_mapping(entry) or {}
    punctuated = fields.get("punctuated_word")
    text = fields.get("word")
    if not isinstance(text, str):
        text = punctuated
    if not isinstance(text, str):
        raise TranscriptParseError(PROVIDER, "a word has no text")
    if not text.strip():
        return None
    number = fields.get("speaker")
    speaker = (
        speaker_id(number) if diarize and type(number) is int and number >= 0 else None
    )
    start, end = clock.read(fields.get("start"), fields.get("end"))
    return SpokenWord(
        Word(
            word=text.strip(),
            start=start,
            end=end,
            confidence=clip_unit(finite_float(fields.get("confidence"))),
            speaker=speaker,
            punctuated_word=(
                punctuated.strip()
                if isinstance(punctuated, str) and punctuated.strip()
                else None
            ),
        )
    )


def _read_summary(results: dict[str, object]) -> str | None:
    """Read the summary, when Deepgram produced one.

    Args:
        results (dict[str, object]): The ``results`` object.

    Returns:
        str | None: Summary text, or None when unsupported or missing.
    """
    summary = as_mapping(results.get("summary")) or {}
    text = summary.get("short")
    if summary.get("result") != "success" or not isinstance(text, str):
        return None
    return text.strip() or None
