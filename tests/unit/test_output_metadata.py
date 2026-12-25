"""TranscriptMetadata.json against the Prepare-Audio to Unify contract.

``CONTRACT`` transcribes sections 3.1 to 3.6 of
``prepare-audio-unify-contract.md`` (version 1.0.0). The contract lives in
another repository, so it is restated here as a JSON schema, as a consumer
would check it.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError as PydanticValidationError

from audio_processor.contracts.transcript_metadata import TranscriptMetadata
from audio_processor.core.exceptions import ValidationError
from audio_processor.services.transcript_formatter import render_artifacts

from .output_factories import (
    JOB_ID,
    make_context,
    make_quality,
    make_result,
    make_utterance,
    meeting,
)

pytestmark = pytest.mark.unit


def _object(**fields: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "required": list(fields), "properties": fields}


STRING = {"type": "string"}
FLOAT = {"type": "number"}
INTEGER = {"type": "integer"}
RATIO = {"type": "number", "minimum": 0, "maximum": 1}
UUID_STRING = {"type": "string", "format": "uuid"}

CONTRACT = _object(
    document_id=UUID_STRING,
    trace_id=UUID_STRING,
    source_track={"const": "audio"},
    source_file={"type": "string", "minLength": 1},
    audio_properties=_object(
        duration_seconds=FLOAT,
        sample_rate_hz=INTEGER,
        channels=INTEGER,
        format=STRING,
    ),
    audio_quality=_object(
        snr_db=FLOAT,
        clipping_ratio=RATIO,
        silence_ratio=RATIO,
        speech_ratio=RATIO,
    ),
    deepgram_metadata=_object(
        model=STRING,
        language=STRING,
        confidence=RATIO,
        processing_time_seconds=FLOAT,
    ),
    transcription=_object(
        full_text={"type": "string", "minLength": 1},
        utterances={
            "type": "array",
            "minItems": 1,
            "items": _object(
                start_ms=INTEGER,
                end_ms=INTEGER,
                text=STRING,
                speaker_id=STRING,
                confidence=RATIO,
            ),
        },
    ),
    speakers={
        "type": "array",
        "items": _object(id=STRING, label=STRING, speaking_time_seconds=FLOAT),
    },
    docling_document={"type": "object", "required": ["schema_name", "body"]},
)


def metadata_of(result=None, **context: Any) -> dict[str, Any]:
    artifacts = render_artifacts(result or meeting(), make_context(**context))
    return json.loads(artifacts["TranscriptMetadata.json"])


def contract_errors(data: dict[str, Any]) -> list[str]:
    validator = Draft202012Validator(
        CONTRACT, format_checker=Draft202012Validator.FORMAT_CHECKER
    )
    return [
        f"{'/'.join(str(p) for p in error.absolute_path)}: {error.message}"
        for error in validator.iter_errors(data)
    ]


def test_a_complete_job_meets_the_contract():
    data = metadata_of(quality=make_quality())

    assert contract_errors(data) == []
    assert data["audio_properties"] == {
        "duration_seconds": 90.0,
        "sample_rate_hz": 16000,
        "channels": 1,
        "format": "mp3",
    }


def test_the_file_reads_back_into_its_own_model():
    text = render_artifacts(meeting(), make_context())["TranscriptMetadata.json"]

    assert TranscriptMetadata.model_validate_json(text).schema_version == "1.1"


def test_what_is_unknown_is_null_and_not_invented():
    result = make_result(
        make_utterance(1, "Hello there.", 0.0, 2.0, speaker=None, confidence=None)
    )
    result = result.model_copy(
        update={
            "metadata": result.metadata.model_copy(
                update={"processing_time_seconds": None}
            )
        }
    )

    data = metadata_of(result)

    utterance = data["transcription"]["utterances"][0]
    assert utterance["speaker_id"] is None
    assert utterance["confidence"] is None
    assert data["speakers"] == []
    assert data["asr_metadata"]["confidence_method"] is None
    assert data["audio_quality"]["snr_db"] is None
    # These are the places where the contract asks for more than is known.
    assert sorted(path.split(":")[0] for path in contract_errors(data)) == [
        "audio_quality/clipping_ratio",
        "audio_quality/silence_ratio",
        "audio_quality/snr_db",
        "deepgram_metadata/confidence",
        "deepgram_metadata/processing_time_seconds",
        "transcription/utterances/0/confidence",
        "transcription/utterances/0/speaker_id",
    ]


def test_an_unmeasurable_snr_is_null():
    data = metadata_of(quality=make_quality(snr_db=float("inf")))

    assert data["audio_quality"]["snr_db"] is None


def test_speakers_match_the_utterances():
    data = metadata_of()

    assert data["speakers"] == [
        {
            "id": "speaker_0",
            "label": "Speaker 1",
            "speaking_time_seconds": 9.5,
            "utterance_count": 3,
        },
        {
            "id": "speaker_1",
            "label": "Speaker 2",
            "speaking_time_seconds": 4.0,
            "utterance_count": 1,
        },
    ]


def test_utterances_carry_word_times_in_milliseconds():
    utterance = metadata_of()["transcription"]["utterances"][2]

    assert (utterance["id"], utterance["start_ms"], utterance["end_ms"]) == (
        "utt-00003",
        9000,
        13000,
    )
    assert utterance["playback_url"] == "#t=9,13"
    assert utterance["words"][0] == {
        "text": "The",
        "start_ms": 9000,
        "end_ms": 9571,
        "confidence": 0.99,
    }


def test_speech_ratio_counts_overlapping_speech_once():
    result = make_result(
        make_utterance(1, "one", 0.0, 6.0),
        make_utterance(2, "two", 3.0, 9.0, speaker="speaker_1"),
    )

    data = metadata_of(result, audio_duration_seconds=18.0)

    assert data["audio_quality"]["speech_ratio"] == 0.5
    assert data["audio_quality"]["speech_ratio_method"] == "asr_words"


def test_supplied_identifiers_are_kept():
    document = "11111111-2222-4333-8444-555555555555"
    trace = "99999999-2222-4333-8444-555555555555"

    data = metadata_of(document_id=document, trace_id=trace)

    assert (data["document_id"], data["trace_id"]) == (document, trace)


def test_without_identifiers_the_job_id_stands_in():
    data = metadata_of()

    assert data["document_id"] == data["trace_id"] == JOB_ID


def test_a_job_id_that_is_not_a_uuid_gives_a_repeatable_one():
    first = metadata_of(job_id="job-17")
    second = metadata_of(job_id="job-17")

    assert UUID(first["document_id"]).version == 5
    assert first["document_id"] == second["document_id"]
    assert first["job_id"] == "job-17"


@pytest.mark.parametrize("field", ["document_id", "trace_id"])
def test_a_supplied_identifier_that_is_not_a_uuid_is_refused(field):
    with pytest.raises(ValidationError):
        render_artifacts(meeting(), make_context(**{field: "DOC-7"}))


def test_the_contract_block_mirrors_the_engine_block():
    data = metadata_of()
    data["deepgram_metadata"]["model"] = "other"

    with pytest.raises(PydanticValidationError, match="mirror"):
        TranscriptMetadata.model_validate(data)


def test_an_utterance_cannot_name_an_unlisted_speaker():
    data = metadata_of()
    data["speakers"] = data["speakers"][:1]

    with pytest.raises(PydanticValidationError, match="unlisted"):
        TranscriptMetadata.model_validate(data)


def test_the_embedded_document_is_the_docling_artifact():
    artifacts = render_artifacts(meeting(), make_context())

    embedded = json.loads(artifacts["TranscriptMetadata.json"])["docling_document"]

    assert embedded == json.loads(artifacts["docling_dom.json"])


def test_the_engine_is_named_for_every_vendor():
    data = metadata_of(
        meeting(provider="elevenlabs", model="scribe_v2", language="eng")
    )

    assert data["asr_metadata"]["provider"] == "elevenlabs"
    assert data["asr_metadata"]["confidence_method"] == "exp_logprob_word_mean"
    assert data["deepgram_metadata"]["model"] == "scribe_v2"
    assert data["producer"]["name"] == "audio-processor"
    assert (
        data["producer"]["docling_schema_version"]
        == (data["docling_document"]["version"])
    )
