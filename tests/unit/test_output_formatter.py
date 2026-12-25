"""Text and subtitle outputs, and the render_artifacts entry point."""

from __future__ import annotations

import itertools
import re

import pytest
from docling_core.types.doc.webvtt import WebVTTCueVoiceSpan, WebVTTFile

from audio_processor.core.exceptions import (
    AudioProcessorError,
    ErrorCode,
    ValidationError,
)
from audio_processor.core.models import UtteranceKind
from audio_processor.services.transcript_formatter import (
    ARTIFACT_CONTENT_TYPES,
    DRAFT_NOTICE,
    render_artifacts,
)

from .output_factories import (
    make_context,
    make_result,
    make_unspaced_utterance,
    make_utterance,
    meeting,
)

pytestmark = pytest.mark.unit

SRT_TIME = re.compile(
    r"^(\d\d):(\d\d):(\d\d),(\d{3}) --> (\d\d):(\d\d):(\d\d),(\d{3})$"
)


def srt_cues(srt: str) -> list[tuple[float, float, list[str]]]:
    """Parse SubRip strictly: any stray line fails the test."""
    cues = []
    for number, block in enumerate(srt.strip("\n").split("\n\n"), 1):
        index, timing, *lines = block.split("\n")
        assert index == str(number)
        match = SRT_TIME.match(timing)
        assert match, timing
        h1, m1, s1, ms1, h2, m2, s2, ms2 = (int(g) for g in match.groups())
        cues.append(
            (
                h1 * 3600 + m1 * 60 + s1 + ms1 / 1000,
                h2 * 3600 + m2 * 60 + s2 + ms2 / 1000,
                lines,
            )
        )
    return cues


def vtt_texts(vtt: str) -> list[str]:
    """Parse WebVTT with docling and return the decoded text of each cue."""

    def texts(components) -> list[str]:
        found: list[str] = []
        for item in components:
            component = getattr(item, "component", item)
            inner = getattr(component, "internal_text", None)
            if inner is None:
                found.append(component.text)
            else:
                found.extend(texts(inner.components))
        return found

    parsed = WebVTTFile.parse(vtt)
    return [" ".join(texts(cue.payload)) for cue in parsed.cue_blocks]


def test_every_named_artifact_is_returned():
    artifacts = render_artifacts(meeting(), make_context())

    assert list(artifacts) == list(ARTIFACT_CONTENT_TYPES)
    assert set(artifacts) == {
        "transcript.txt",
        "transcript_simple.txt",
        "transcript.srt",
        "transcript.vtt",
        "transcript.html",
        "docling_dom.json",
        "review.json",
        "TranscriptMetadata.json",
    }
    assert all(content.endswith("\n") for content in artifacts.values())


def test_the_same_job_renders_the_same_bytes():
    first = render_artifacts(meeting(), make_context())
    second = render_artifacts(meeting(), make_context())

    assert second == first


def test_content_types_cannot_be_changed_by_a_caller():
    with pytest.raises(TypeError):
        ARTIFACT_CONTENT_TYPES["transcript.html"] = "text/plain"  # type: ignore[index]


def test_text_has_the_notice_and_one_line_per_turn():
    artifacts = render_artifacts(meeting(), make_context())
    first_turn = " ".join(u.text for u in meeting().utterances[:2])

    assert artifacts["transcript.txt"].splitlines() == [
        DRAFT_NOTICE,
        "",
        f"[00:00:00] Speaker 1: {first_turn}",
        "[00:00:09] Speaker 2: The fund returned 4.7% net of fees.",
        "[00:00:14] Speaker 1: Thank you, Commissioner Okonkwo.",
    ]
    assert artifacts["transcript_simple.txt"].splitlines()[-1] == (
        "Speaker 1: Thank you, Commissioner Okonkwo."
    )


def test_every_human_readable_artifact_says_it_is_a_draft():
    artifacts = render_artifacts(meeting(), make_context())

    for name in ("transcript.txt", "transcript_simple.txt", "transcript.vtt"):
        assert DRAFT_NOTICE in artifacts[name], name
    assert "not reviewed" in artifacts["transcript.srt"]
    assert "has not been reviewed" in artifacts["transcript.html"]
    assert '"review_status": "machine_draft"' in artifacts["TranscriptMetadata.json"]
    assert '"status": "machine_draft"' in artifacts["review.json"]


def test_subtitle_cues_are_short_ordered_and_complete():
    long = " ".join(f"word{i}" for i in range(120)) + "."
    result = make_result(
        make_utterance(1, long, 0.0, 50.0),
        make_utterance(2, "Yes.", 50.5, 50.6, speaker="speaker_1"),
        make_utterance(3, "And the last one.", 55.0, 57.0),
    )

    cues = srt_cues(render_artifacts(result, make_context())["transcript.srt"])

    spoken = cues[1:]
    for start, end, lines in spoken:
        assert 1 <= len(lines) <= 2
        assert all(len(line) <= 42 for line in lines), lines
        assert 0 < end - start <= 7.0
    assert [start for start, _, _ in spoken] == sorted(s for s, _, _ in spoken)
    text = " ".join(line for _, _, lines in spoken for line in lines)
    expected = f"Speaker 1: {long} Speaker 2: Yes. Speaker 1: And the last one."
    assert text == expected


def test_a_very_short_cue_is_lengthened_only_into_silence():
    result = make_result(
        make_utterance(1, "Yes.", 1.0, 1.1),
        make_utterance(2, "No.", 1.5, 1.6, speaker="speaker_1"),
        make_utterance(3, "Fine.", 9.0, 9.1),
    )

    cues = srt_cues(render_artifacts(result, make_context())["transcript.srt"])[1:]

    assert [(start, end) for start, end, _ in cues] == [
        (1.0, 1.5),
        (1.5, 2.3),
        (9.0, 9.8),
    ]


def test_people_talking_at_once_keep_their_own_times():
    result = make_result(
        make_utterance(1, "I think that we should wait.", 0.0, 3.0),
        make_utterance(2, "No, not at all.", 1.0, 2.5, speaker="speaker_1"),
    )

    cues = srt_cues(render_artifacts(result, make_context())["transcript.srt"])[1:]

    assert [(start, end) for start, end, _ in cues] == [(0.0, 3.0), (1.0, 2.5)]


def test_a_word_longer_than_a_line_is_split():
    address = "https://example.org/" + "a" * 90
    result = make_result(make_utterance(1, address, 0.0, 3.0))

    cues = srt_cues(render_artifacts(result, make_context())["transcript.srt"])[1:]

    lines = [line for _, _, cue_lines in cues for line in cue_lines]
    assert all(len(line) <= 42 for line in lines)
    assert "".join(lines).replace("Speaker 1:", "") == address


HOSTILE = (
    '<script>alert("x")</script> a --> b AT&T </v> <v Evil> {{7*7}} '
    "00:00:01.000 --> 00:00:02.000"
)


@pytest.mark.security
def test_hostile_words_stay_text_in_vtt():
    result = make_result(make_utterance(1, HOSTILE, 0.0, 6.0))

    vtt = render_artifacts(result, make_context())["transcript.vtt"]

    parsed = WebVTTFile.parse(vtt)
    timings = [line for line in vtt.splitlines() if "-->" in line]
    assert len(timings) == len(parsed.cue_blocks), "no line can pose as a timing"
    assert "<script>" not in vtt
    spoken = " ".join(vtt_texts(vtt)[1:])
    assert spoken.startswith('Speaker 1: <script>alert("x")</script> a -> b AT&T </v>')
    voices = [
        item.component.start_tag.annotation
        for cue in parsed.cue_blocks
        for item in cue.payload
        if isinstance(item.component, WebVTTCueVoiceSpan)
    ]
    assert set(voices) == {"Speaker 1"}


@pytest.mark.security
def test_hostile_words_cannot_break_srt_timing():
    result = make_result(
        make_utterance(1, HOSTILE + "\n\n99\n", 0.0, 6.0),
    )

    srt = render_artifacts(result, make_context())["transcript.srt"]

    cues = srt_cues(srt)
    assert sum("-->" in line for line in srt.splitlines()) == len(cues)


def test_sounds_are_shown_without_a_speaker_and_break_the_turn():
    result = make_result(
        make_utterance(1, "That is all", 0.0, 2.0),
        make_utterance(2, "laughter", 2.0, 3.0, kind=UtteranceKind.AUDIO_EVENT),
        make_utterance(3, "I have.", 3.0, 4.0),
    )

    artifacts = render_artifacts(result, make_context())

    assert artifacts["transcript_simple.txt"].splitlines()[2:] == [
        "Speaker 1: That is all",
        "[laughter]",
        "Speaker 1: I have.",
    ]
    assert vtt_texts(artifacts["transcript.vtt"])[1:] == [
        "Speaker 1: That is all",
        "[laughter]",
        "I have.",
    ]
    assert "laughter" not in artifacts["docling_dom.json"]
    assert '"kind": "audio_event"' in artifacts["TranscriptMetadata.json"]


def test_a_transcript_without_speaker_labels_names_nobody():
    result = make_result(
        make_utterance(1, "Hello there.", 0.0, 2.0, speaker=None),
    )

    artifacts = render_artifacts(result, make_context())

    assert artifacts["transcript_simple.txt"].splitlines()[2] == "Hello there."
    assert "<v " not in artifacts["transcript.vtt"]
    for name, content in artifacts.items():
        assert "Speaker 1" not in content, name
        assert "Unknown speaker" not in content, name


@pytest.mark.parametrize(
    "result",
    [
        make_result(),
        make_result(make_utterance(1, "   ", 0.0, 1.0)),
        make_result(
            make_utterance(1, "music", 0.0, 9.0, kind=UtteranceKind.AUDIO_EVENT),
            transcript="(music)",
        ),
    ],
    ids=["nothing", "blank", "only-sounds"],
)
def test_no_speech_fails_instead_of_writing_empty_files(result):
    with pytest.raises(AudioProcessorError) as error:
        render_artifacts(result, make_context())

    assert error.value.error_code == ErrorCode.NO_SPEECH


def test_text_without_utterances_is_a_parse_error():
    result = make_result(transcript="words that have no times")

    with pytest.raises(AudioProcessorError) as error:
        render_artifacts(result, make_context())

    assert error.value.error_code == ErrorCode.TRANSCRIPT_PARSE_ERROR


def test_the_summary_stays_out_of_text_and_subtitles():
    result = meeting(summary="The committee met.\nThe report was accepted.")

    artifacts = render_artifacts(result, make_context())

    for name in (
        "transcript.txt",
        "transcript_simple.txt",
        "transcript.srt",
        "transcript.vtt",
    ):
        assert "committee met" not in artifacts[name], name
    for name in ("transcript.html", "docling_dom.json", "TranscriptMetadata.json"):
        assert "The committee met." in artifacts[name], name


@pytest.mark.parametrize("duration", [0.0, -1.0, float("nan"), float("inf")])
def test_a_duration_that_cannot_be_right_is_refused(duration):
    with pytest.raises(ValidationError):
        render_artifacts(meeting(), make_context(audio_duration_seconds=duration))


def test_utterances_without_word_timings_still_render_everything():
    first = make_utterance(1, "We approved the budget of 4.7 million.", 0.0, 4.0)
    second = make_utterance(2, "Thank you.", 5.0, 6.0, speaker="speaker_1")
    result = make_result(
        first.model_copy(update={"words": ()}),
        second.model_copy(update={"words": ()}),
    )
    other = make_result(
        make_utterance(1, "We approved the budget of 4.9 million.", 0.0, 4.0),
        make_utterance(2, "Thank you.", 5.0, 6.0, speaker="speaker_1"),
        provider="elevenlabs",
    )

    artifacts = render_artifacts(result, make_context(secondary_result=other))

    assert "of 4.7 million." in " ".join(vtt_texts(artifacts["transcript.vtt"]))
    assert srt_cues(artifacts["transcript.srt"])[-1][:2] == (5.0, 6.0)
    assert '"number_differs"' in artifacts["review.json"]
    assert '"contains_name"' not in artifacts["review.json"]
    assert '"speech_ratio": 0.0556' in artifacts["TranscriptMetadata.json"]


@pytest.mark.security
@pytest.mark.filterwarnings("error::RuntimeWarning")
@pytest.mark.parametrize("arrow", ["-->", "--->", "----->"])
def test_no_arrow_of_any_length_leaves_a_timing_mark_in_a_cue(arrow):
    result = make_result(make_utterance(1, f"go {arrow} there", 0.0, 3.0))

    artifacts = render_artifacts(result, make_context())

    cues = srt_cues(artifacts["transcript.srt"])
    assert cues[1][2] == ["Speaker 1: go -> there"]
    # docling drops a cue whose text holds "-->", escaped or not.
    assert vtt_texts(artifacts["transcript.vtt"])[1:] == ["Speaker 1: go -> there"]


UNSPACED = "これは長い会議の記録です。次の議題に進みます。予算は承認されました。" * 4


def test_cues_of_unspaced_text_follow_the_word_times():
    result = make_result(make_unspaced_utterance(UNSPACED), language="ja")

    srt = render_artifacts(result, make_context())["transcript.srt"]

    spoken = srt_cues(srt)[1:]
    assert len(spoken) > 3
    for (start, end, lines), (next_start, _, _) in itertools.pairwise(spoken):
        assert 0 < end - start <= 7.0
        assert end <= next_start, "cues of one voice must not stack"
        assert all(len(line) <= 42 for line in lines)
    assert spoken[-1][1] == result.utterances[0].end
    text = "".join(line for _, _, lines in spoken for line in lines)
    assert text.removeprefix("Speaker 1: ") == UNSPACED, "no spaces are added"


@pytest.mark.parametrize("timed", [True, False], ids=["one-word", "no-words"])
def test_the_parts_of_a_very_long_token_follow_each_other(timed):
    token = "x" * 840
    utterance = make_utterance(1, token, 0.0, 40.0)
    if not timed:
        utterance = utterance.model_copy(update={"words": ()})

    srt = render_artifacts(make_result(utterance), make_context())["transcript.srt"]

    spoken = srt_cues(srt)[1:]
    starts = [start for start, _, _ in spoken]
    assert len(set(starts)) == len(starts) > 5
    assert starts == sorted(starts)
    assert starts[-1] > 30


def speakers_read_from(srt: str) -> list[tuple[str, str]]:
    """Each word with the speaker a reader of the subtitles would give it."""
    said: list[tuple[str, str]] = []
    speaker = ""
    for _, _, lines in srt_cues(srt)[1:]:
        text = " ".join(lines)
        name = re.match(r"(Speaker \d): (.*)", text)
        if name:
            speaker, text = name.group(1), name.group(2)
        said += [(speaker, word) for word in text.split()]
    return said


@pytest.mark.parametrize(
    "others",
    [
        [(1.0, 1.5)],
        [(1.0, 1.5), (30.0, 31.0)],
        [(1.0, 19.0)],
        [(0.0, 20.0)],
    ],
    ids=["interjection", "then-again", "long-overlap", "same-start"],
)
def test_overlapping_speech_is_never_read_as_the_other_speaker(others):
    first = " ".join(f"a{i}" for i in range(60))
    utterances = [make_utterance(1, first, 0.0, 20.0)]
    for number, (start, end) in enumerate(others, 2):
        words = " ".join(f"b{number}-{i}" for i in range(int(3 * (end - start))))
        utterances.append(
            make_utterance(number, words, start, end, speaker="speaker_1")
        )

    srt = render_artifacts(make_result(*utterances), make_context())["transcript.srt"]

    said = speakers_read_from(srt)
    expected = {"a": "Speaker 1", "b": "Speaker 2"}
    assert [w for w in said if expected[w[1][0]] != w[0]] == []
    assert len(said) == sum(len(u.words) for u in utterances)


@pytest.mark.security
def test_an_upload_name_with_unencodable_characters_still_renders():
    # A client picks the multipart charset, and utf-7 can yield a lone surrogate.
    name = b"two  part+3P8-\x00.mp3".decode("utf-7")

    artifacts = render_artifacts(meeting(), make_context(source_filename=name))

    for content in artifacts.values():
        content.encode("utf-8")
    assert '"source_file": "two  part.mp3"' in artifacts["TranscriptMetadata.json"]
