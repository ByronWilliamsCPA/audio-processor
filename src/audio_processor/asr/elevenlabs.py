"""ElevenLabs Scribe speech-to-text over its REST API.

One multipart ``POST /v1/speech-to-text``. No vendor SDK is used, so there are
no hidden retries around a billed call.
"""

from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Final

from audio_processor.asr.base import RawTranscription
from audio_processor.asr.http import (
    APIKeyAuth,
    audio_content_type,
    open_audio,
    send_once,
)
from audio_processor.asr.utterances import (
    AudioEvent,
    SpokenWord,
    TranscriptParseError,
    WordClock,
    as_list,
    as_mapping,
    assemble_result,
    finite_float,
    language_code,
    load_payload,
)
from audio_processor.core.models import Word, speaker_id
from audio_processor.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Mapping

    import httpx
    from pydantic import SecretStr

    from audio_processor.asr.base import ASRRequest, RequestParams
    from audio_processor.core.models import PreparedAudio, TranscriptionResult

logger = get_logger(__name__)

PROVIDER: Final = "elevenlabs"
DEFAULT_BASE_URL: Final = "https://api.elevenlabs.io"
DEFAULT_MODEL: Final = "scribe_v3"

# #CRITICAL: payment: a request may be long, costly and billed whatever error
# comes back, so only a rate limit refusal is ever sent again.
# #VERIFY: tests/unit/test_asr_service.py covers 500, 502, 503 and 504.
RETRY_STATUSES: Final[frozenset[int]] = frozenset({429})

# List prices in US dollars per hour of audio, read 2026-12-25. A response
# normally reports its own cost, which is used instead.
_PRICE_PER_HOUR: Final = Decimal("0.20")
_KEYTERM_PRICE_PER_HOUR: Final = Decimal("0.05")

# Longer numbers are not speaker labels, and int() refuses thousands of digits.
_SPEAKER: Final = re.compile(r"speaker_([0-9]{1,6})")


def _code_table(pairs: str) -> dict[str, str]:
    """Read ``three-letter:two-letter`` pairs separated by whitespace.

    Args:
        pairs (str): The pairs.

    Returns:
        dict[str, str]: Two-letter code by three-letter code.
    """
    return {pair[:3]: pair[4:] for pair in pairs.split()}


# ElevenLabs reports ISO 639-3 codes; documents expect the two-letter form where
# one exists. This covers its language list, plus cmn for Mandarin.
_TWO_LETTER_CODES: Final = _code_table(
    """
    afr:af amh:am ara:ar asm:as aze:az bel:be ben:bn bos:bs bul:bg cat:ca ces:cs
    cmn:zh cym:cy dan:da deu:de ell:el eng:en est:et fas:fa fin:fi fra:fr ful:ff
    gle:ga glg:gl guj:gu hau:ha heb:he hin:hi hrv:hr hun:hu hye:hy ibo:ig ind:id
    isl:is ita:it jav:jv jpn:ja kan:kn kat:ka kaz:kk khm:km kir:ky kor:ko kur:ku
    lao:lo lav:lv lin:ln lit:lt ltz:lb lug:lg mal:ml mar:mr mkd:mk mlt:mt mon:mn
    mri:mi msa:ms mya:my nep:ne nld:nl nor:no nya:ny oci:oc ori:or pan:pa pol:pl
    por:pt pus:ps ron:ro rus:ru sin:si slk:sk slv:sl sna:sn snd:sd som:so spa:es
    srp:sr swa:sw swe:sv tam:ta tel:te tgk:tg tha:th tur:tr ukr:uk urd:ur uzb:uz
    vie:vi wol:wo xho:xh zho:zh zul:zu
    """
)


class ElevenLabsProvider:
    """Transcribe with ElevenLabs Scribe.

    Args:
        api_key (SecretStr): ElevenLabs API key.
        model (str): Model to request.
        base_url (str): API origin.
        timeout_seconds (float): Longest wait for the response.
        client (httpx.Client | None): Client to use; None opens one per call.
    """

    def __init__(
        self,
        api_key: SecretStr,
        *,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = 900.0,
        client: httpx.Client | None = None,
    ) -> None:
        self._api_key: SecretStr = api_key
        self._model: str = model
        self._url: str = f"{base_url.rstrip('/')}/v1/speech-to-text"
        self._timeout_seconds: float = timeout_seconds
        self._client: httpx.Client | None = client

    @property
    def name(self) -> str:
        """Vendor name.

        Returns:
            str: ``elevenlabs``.
        """
        return PROVIDER

    @property
    def model(self) -> str:
        """Model this instance requests.

        Returns:
            str: For example ``scribe_v3``.
        """
        return self._model

    def request_params(self, request: ASRRequest) -> RequestParams:
        """List the form fields ``transcribe`` sends.

        ElevenLabs offers no summary, so ``request.summarize`` adds nothing.
        ``webhook``, ``num_speakers``, ``temperature``, ``seed`` and
        ``infer_speaker_names`` are deliberately never sent.

        Args:
            request (ASRRequest): What the caller wants.

        Returns:
            RequestParams: Form fields without the file.
        """
        params: RequestParams = {
            "model_id": self._model,
            "diarize": "true" if request.diarize else "false",
            "timestamps_granularity": "word",
            "tag_audio_events": "true",
        }
        language = _language_code(request.language)
        if language:
            params["language_code"] = language
        if request.keyterms:
            params["keyterms"] = list(request.keyterms)
        return params

    def transcribe(self, audio: PreparedAudio, request: ASRRequest) -> RawTranscription:
        """Send the audio in exactly one request.

        Args:
            audio (PreparedAudio): File to send.
            request (ASRRequest): What the caller wants.

        Returns:
            RawTranscription: The untouched response and its reported cost.
        """
        params = self.request_params(request)
        if request.summarize:
            logger.warning("asr_summary_skipped", reason="not offered by ElevenLabs")

        with open_audio(audio.path, vendor=PROVIDER) as audio_file:
            upload = (
                f"audio{audio.path.suffix.lower()}",
                audio_file,
                audio_content_type(audio.path),
            )
            response = send_once(
                self._url,
                vendor=PROVIDER,
                label="ElevenLabs",
                auth=APIKeyAuth("xi-api-key", self._api_key),
                api_key=self._api_key,
                client=self._client,
                read_timeout_seconds=self._timeout_seconds,
                retry_statuses=RETRY_STATUSES,
                data=params,
                files={"file": upload},
            )
        return RawTranscription(
            provider=PROVIDER,
            model=self._model,
            body=response.body,
            request_params=params,
            audio_sha256=audio.sha256,
            received_at=response.received_at,
            elapsed_seconds=response.elapsed_seconds,
            vendor_cost_usd=_reported_cost(response.headers),
            request_id=response.headers.get("transcription-id"),
        )

    def parse(self, raw: RawTranscription, request: ASRRequest) -> TranscriptionResult:
        """Read a saved ElevenLabs response. Makes no network calls.

        Args:
            raw (RawTranscription): Saved response.
            request (ASRRequest): What the caller wanted.

        Returns:
            TranscriptionResult: Duration is 0.0 if the response has none.

        Raises:
            TranscriptParseError: If the response is not a transcript.
        """
        payload = load_payload(raw.body, vendor=PROVIDER)
        transcript = payload.get("text")
        items = as_list(payload.get("words"))
        if not isinstance(transcript, str) or items is None:
            raise TranscriptParseError(PROVIDER, "no transcript text or word list")

        entries = [as_mapping(item) or {} for item in items]
        # Spacing items say where spaces go. Japanese, Chinese, Thai and a few
        # other languages get none, so then the vendor's full text decides.
        has_spacing = any(entry.get("type") == "spacing" for entry in entries)

        duration = max(finite_float(payload.get("audio_duration_secs")) or 0.0, 0.0)
        clock = WordClock(duration)
        words: list[SpokenWord] = []
        events: list[AudioEvent] = []
        spaced = False
        cursor = 0
        for entry in entries:
            if entry.get("type") == "spacing":
                spaced = True
                continue
            text = entry.get("text")
            if not isinstance(text, str):
                raise TranscriptParseError(PROVIDER, "a word has no text")
            if not text.strip():
                spaced = True
                continue
            start, end = clock.read(entry.get("start"), entry.get("end"))
            if entry.get("type") == "audio_event":
                events.append(AudioEvent(text=text.strip(), start=start, end=end))
                continue
            logprob = finite_float(entry.get("logprob"))
            word = Word(
                word=text.strip(),
                start=start,
                end=end,
                # #ASSUME: data-integrity: logprob is a natural logarithm.
                # #VERIFY: scores are only ranked within one transcript.
                confidence=(None if logprob is None else math.exp(min(logprob, 0.0))),
                speaker=_speaker(entry.get("speaker_id")) if request.diarize else None,
                punctuated_word=text.strip(),
            )
            joiner, cursor = _joiner(
                transcript, word.word, cursor, spaced if has_spacing else None
            )
            words.append(SpokenWord(word, joiner))
            spaced = False
        if clock.repaired:
            logger.warning(
                "asr_word_times_adjusted", provider=PROVIDER, count=clock.repaired
            )

        language = request.language
        if not _language_code(language):
            detected = language_code(payload.get("language_code"))
            if detected:
                language = _TWO_LETTER_CODES.get(detected, detected)
        return assemble_result(
            transcript=transcript,
            words=words,
            events=events,
            provider=PROVIDER,
            model=raw.model,
            language=language,
            duration_seconds=duration,
        )

    def estimate_cost(self, duration_seconds: float, request: ASRRequest) -> Decimal:
        """Estimate the list price.

        Args:
            duration_seconds (float): Audio duration.
            request (ASRRequest): What the caller wants.

        Returns:
            Decimal: Estimated cost in US dollars.
        """
        rate = _PRICE_PER_HOUR
        if request.keyterms:
            rate += _KEYTERM_PRICE_PER_HOUR
        hours = Decimal(str(max(duration_seconds, 0.0))) / 3600
        return (hours * rate).quantize(Decimal("0.000001"))


def _joiner(
    transcript: str, word: str, cursor: int, spaced: bool | None
) -> tuple[str, int]:
    """Say what separates a word from the one before it.

    Args:
        transcript (str): The vendor's full text.
        word (str): Next word, without surrounding whitespace.
        cursor (int): Position after the previous word found in the text.
        spaced (bool | None): Whether a spacing item came before the word, or
            None when the response has no spacing items to go by.

    Returns:
        tuple[str, int]: A space or nothing, and the new cursor. Without
            spacing items the full text decides; a word that cannot be found
            there gets a space.
    """
    if spaced is not None:
        return (" " if spaced else ""), cursor
    found = transcript.find(word, cursor)
    if found < 0:
        return " ", cursor
    joiner = " " if found and transcript[found - 1].isspace() else ""
    return joiner, found + len(word)


def _language_code(language: str) -> str:
    """Turn a language tag into the value of ``language_code``.

    Args:
        language (str): Tag such as ``en-US``; ``multi`` asks for detection.

    Returns:
        str: Primary subtag, or an empty string to let ElevenLabs detect it.
    """
    primary = language.lower().partition("-")[0].strip()
    return "" if primary in {"multi", "auto"} else primary


def _speaker(value: object) -> str | None:
    """Read a ``speaker_id``.

    Args:
        value (object): Decoded value.

    Returns:
        str | None: ``speaker_<n>``, or None when absent or unexpected.
    """
    match = _SPEAKER.fullmatch(value) if isinstance(value, str) else None
    return speaker_id(int(match.group(1))) if match else None


def _reported_cost(headers: Mapping[str, str]) -> Decimal | None:
    """Read the cost ElevenLabs reports in the response headers.

    Args:
        headers (Mapping[str, str]): Response headers, lower-case names.

    Returns:
        Decimal | None: US dollars, or None when absent or unreadable.
    """
    value = headers.get("fiat-cost-before-overages")
    if value is None or headers.get("fiat-currency", "usd").lower() != "usd":
        return None
    try:
        cost = Decimal(value.strip())
    except InvalidOperation:
        return None
    return cost if cost.is_finite() and cost >= 0 else None
