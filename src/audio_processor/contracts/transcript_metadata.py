"""TranscriptMetadata.json, the file Prepare-Audio hands to Unify.

It follows ``prepare-audio-unify-contract.md`` (version 1.0.0) of the pipeline
and adds a few fields, which is why ``schema_version`` is 1.1.

Where this service cannot honestly fill a field the contract requires, the value
is null instead of a guess:

* ``speaker_id`` when the vendor named no speaker;
* ``confidence`` when the vendor reported none;
* ``processing_time_seconds`` when it was not measured;
* the ``audio_quality`` figures when quality was not assessed.

``deepgram_metadata`` is the contract's name. It is written for every vendor,
mirrors ``asr_metadata`` and can be removed once the contract is changed.
``source_file`` holds the uploaded file's name: this service receives no
storage URI.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - Required at runtime for Pydantic
from decimal import Decimal  # noqa: TC003 - Required at runtime for Pydantic
from typing import Final, Literal
from uuid import UUID  # noqa: TC003 - Required at runtime for Pydantic

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

SCHEMA_VERSION: Final = "1.1"


class _Contract(BaseModel):
    """Base of every part of the file."""

    model_config = ConfigDict(frozen=True, extra="forbid", ser_json_inf_nan="null")


class SourceInfo(_Contract):
    """The uploaded file (added to the contract).

    Attributes:
        original_filename (str): Name of the upload.
        sha256 (str | None): Digest of the upload.
        audio_sha256 (str): Digest of the audio sent to the vendor.
    """

    original_filename: str
    sha256: str | None
    audio_sha256: str


class AudioProperties(_Contract):
    """Contract section 3.2.

    Attributes:
        duration_seconds (float): Duration of the audio.
        sample_rate_hz (int): Sample rate after conditioning.
        channels (int): Channels after conditioning.
        format (str): Original container, taken from the file name.
    """

    duration_seconds: float = Field(gt=0)
    sample_rate_hz: int = Field(gt=0)
    channels: int = Field(ge=1)
    format: str


class AudioQuality(_Contract):
    """Contract section 3.3.

    Attributes:
        snr_db (float | None): Signal-to-noise ratio in dB.
        clipping_ratio (float | None): Share of clipped samples.
        silence_ratio (float | None): Share of silence.
        speech_ratio (float): Share of the recording covered by spoken words.
        speech_ratio_method (Literal["asr_words"]): How ``speech_ratio`` was
            computed.
        quality_level (str | None): Overall grade.
        warnings (tuple[str, ...]): Quality warnings.
    """

    snr_db: float | None
    clipping_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    silence_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    speech_ratio: float = Field(ge=0.0, le=1.0)
    speech_ratio_method: Literal["asr_words"] = "asr_words"
    quality_level: str | None = None
    warnings: tuple[str, ...] = ()


class AsrMetadata(_Contract):
    """Which engine wrote the transcript (added to the contract).

    Attributes:
        provider (str): Vendor.
        model (str): Model.
        language (str): Language code.
        confidence (float | None): Mean word confidence.
        confidence_method (Literal["vendor_word_mean", "exp_logprob_word_mean"] | None):
            How the vendor's numbers were turned into ``confidence``. Scales of different vendors do not compare.
        processing_time_seconds (float | None): Vendor request time.
        diarized (bool): Whether speakers are labelled.
        key_terms_count (int): Terms given to the vendor.
        cost_usd (Decimal | None): Cost, reported or estimated.
    """

    provider: str
    model: str
    language: str
    confidence: float | None = Field(ge=0.0, le=1.0)
    confidence_method: Literal["vendor_word_mean", "exp_logprob_word_mean"] | None = (
        None
    )
    processing_time_seconds: float | None = Field(default=None, ge=0)
    diarized: bool
    key_terms_count: int = Field(default=0, ge=0)
    cost_usd: Decimal | None = None


class DeepgramMetadata(_Contract):
    """Contract section 3.4, under the contract's name.

    Attributes:
        model (str): Model.
        language (str): Language code.
        confidence (float | None): Overall confidence.
        processing_time_seconds (float | None): Vendor request time.
    """

    model: str
    language: str
    confidence: float | None = Field(ge=0.0, le=1.0)
    processing_time_seconds: float | None = Field(ge=0)


class WordTiming(_Contract):
    """One word. The contract leaves this shape open.

    Attributes:
        text (str): Word as written.
        start_ms (int): Start in milliseconds.
        end_ms (int): End in milliseconds.
        confidence (float | None): Vendor confidence.
    """

    text: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class TranscriptUtterance(_Contract):
    """Contract section 3.5.

    Attributes:
        id (str): Stable identifier; also the DOM cue identifier (added).
        start_ms (int): Start in milliseconds.
        end_ms (int): End in milliseconds.
        text (str): Words, or the description of a sound.
        speaker_id (str | None): Speaker, or null when unknown.
        confidence (float | None): Mean word confidence.
        words (tuple[WordTiming, ...]): Word timings.
        kind (Literal["speech", "audio_event"]): Speech or a sound (added).
        playback_url (str): Relative media fragment (added).
    """

    id: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    text: str
    speaker_id: str | None
    confidence: float | None = Field(ge=0.0, le=1.0)
    words: tuple[WordTiming, ...] = ()
    kind: Literal["speech", "audio_event"] = "speech"
    playback_url: str

    @model_validator(mode="after")
    def _ordered(self) -> TranscriptUtterance:
        """Refuse an utterance that ends before it starts.

        Returns:
            TranscriptUtterance: The utterance.

        Raises:
            ValueError: If ``end_ms`` is before ``start_ms``.
        """
        if self.end_ms < self.start_ms:
            msg = "end_ms is before start_ms"
            raise ValueError(msg)
        return self


class Transcription(_Contract):
    """Contract section 3.5. Unify rejects an empty transcript.

    Attributes:
        full_text (str): The whole transcript.
        utterances (tuple[TranscriptUtterance, ...]): In time order.
    """

    full_text: str = Field(min_length=1)
    utterances: tuple[TranscriptUtterance, ...] = Field(min_length=1)


class TranscriptSpeaker(_Contract):
    """Contract section 3.6.

    Attributes:
        id (str): Identifier such as ``speaker_0``.
        label (str): Readable label.
        speaking_time_seconds (float): Total speaking time.
        utterance_count (int): Utterances by this speaker (added).
    """

    id: str
    label: str
    speaking_time_seconds: float = Field(ge=0)
    utterance_count: int = Field(ge=0)


class Producer(_Contract):
    """What wrote the file (added to the contract).

    Attributes:
        name (Literal["audio-processor"]): This service.
        version (str): Its version.
        docling_core_version (str): Library that wrote the DOM.
        docling_schema_version (str): DOM schema version.
    """

    name: Literal["audio-processor"] = "audio-processor"
    version: str
    docling_core_version: str
    docling_schema_version: str


class TranscriptMetadata(_Contract):
    """The whole of TranscriptMetadata.json (contract section 3.1).

    Attributes:
        schema_version (Literal["1.1"]): Version of this shape (added).
        job_id (str): Processing job (added).
        document_id (UUID): Document identifier from Ingest.
        trace_id (UUID): Pipeline run identifier.
        source_track (Literal["audio"]): Tells Unify to skip OCR.
        source_file (str): Name of the uploaded file.
        source (SourceInfo): Hashes of the upload and the sent audio (added).
        audio_properties (AudioProperties): Duration and format.
        audio_quality (AudioQuality): Measured quality.
        asr_metadata (AsrMetadata): Engine facts (added).
        deepgram_metadata (DeepgramMetadata): The contract's copy of them.
        transcription (Transcription): Text and utterances.
        speakers (tuple[TranscriptSpeaker, ...]): Speakers.
        summary (str | None): Vendor summary.
        review_status (Literal["machine_draft", "human_reviewed"]): Whether a
            person has checked it (added).
        producer (Producer): What wrote the file (added).
        created_at (datetime): When it was written (added).
        docling_document (dict[str, JsonValue]): The assembled DOM.
    """

    schema_version: Literal["1.1"] = SCHEMA_VERSION
    job_id: str
    document_id: UUID
    trace_id: UUID
    source_track: Literal["audio"] = "audio"
    source_file: str
    source: SourceInfo
    audio_properties: AudioProperties
    audio_quality: AudioQuality
    asr_metadata: AsrMetadata
    deepgram_metadata: DeepgramMetadata
    transcription: Transcription
    speakers: tuple[TranscriptSpeaker, ...]
    summary: str | None = None
    review_status: Literal["machine_draft", "human_reviewed"] = "machine_draft"
    producer: Producer
    created_at: datetime
    docling_document: dict[str, JsonValue] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> TranscriptMetadata:
        """Check the parts of the file against each other.

        Returns:
            TranscriptMetadata: The file.

        Raises:
            ValueError: If an utterance names a speaker that is not listed, or
                the two engine blocks disagree.
        """
        engine, mirror = self.asr_metadata, self.deepgram_metadata
        ours = (
            engine.model,
            engine.language,
            engine.confidence,
            engine.processing_time_seconds,
        )
        theirs = (
            mirror.model,
            mirror.language,
            mirror.confidence,
            mirror.processing_time_seconds,
        )
        if ours != theirs:
            msg = "deepgram_metadata must mirror asr_metadata"
            raise ValueError(msg)
        known = {speaker.id for speaker in self.speakers}
        named = {u.speaker_id for u in self.transcription.utterances if u.speaker_id}
        if named - known:
            msg = f"utterances name unlisted speakers: {sorted(named - known)}"
            raise ValueError(msg)
        return self
