"""Word-level comparison of two transcripts.

The normalisation and alignment cases are ported from the asr-transcription
study.
"""

from __future__ import annotations

import pytest

from audio_processor.services.crosscheck import (
    align,
    compare_transcripts,
    normalize_words,
)
from audio_processor.services.turns import SpokenWord

from .output_factories import make_result, make_utterance

pytestmark = pytest.mark.unit


def words(text: str) -> list[SpokenWord]:
    return [
        SpokenWord(token, i, i + 0.8, 1.0, "speaker_0", "utt-00001", i)
        for i, token in enumerate(text.split())
    ]


def normalised(text: str, *, english: bool = True) -> list[str]:
    return [t.text for t in normalize_words(words(text), english=english)]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Long-Term, Plans: (Yes).", "long term plans yes"),
        ("Don't it's we're can't MIRK's", "do not it is we are can not mirks"),
        ("7.5% of $50", "7.5 percent of 50"),
        ("four point seven billion dollars", "4700000000"),
        ("$4.7 billion", "4700000000"),
        ("$4,700,000,000", "4700000000"),
        ("one hundred and twenty", "120"),
        ("one hundred thousand two hundred", "100200"),
        ("twenty twenty-four", "2024"),
        ("nineteen ninety five", "1995"),
        ("twenty first", "21st"),
        ("Fund VI", "fund 6"),
        ("fund six", "fund 6"),
        ("so um we uh agree Mm-hmm", "so we agree"),
        ("$1.5B", "1500000000"),
        ("10K", "10000"),
        ("401(k)", "401 k"),
        ("5m", "5 m"),
        ("$5m", "5000000"),
        ("10km", "10 km"),
        ("in the Eighties", "in the 80s"),
        ("nine oh two", "9 oh 2"),
        ("five and a half", "5 and a half"),
        ("gonna", "going to"),
    ],
)
def test_formatting_differences_are_normalised_away(raw, expected):
    assert normalised(raw) == expected.split()


def test_other_languages_get_no_english_rules():
    assert normalised("Um eins zwei", english=False) == ["um", "eins", "zwei"]


def kinds(primary: str, second: str) -> list[tuple[str, bool]]:
    positions, _ = align(
        normalize_words(words(primary)), normalize_words(words(second))
    )
    return [(p.kind, p.repeat) for p in positions]


def test_one_wrong_word_is_one_substitution():
    assert [k for k, _ in kinds("ask dana brevoort now", "ask dana brevort now")] == [
        "match",
        "match",
        "sub",
        "match",
    ]


def test_a_stutter_is_marked_as_a_repeat():
    assert kinds("we met right right today", "we met right today")[3] == (
        "a_only",
        True,
    )


def test_split_and_joined_words_match():
    assert [k for k, _ in kinds("a non core fund", "a noncore fund")] == ["match"] * 3


def test_an_empty_side_is_all_insertions():
    assert [k for k, _ in kinds("", "a b")] == ["b_only", "b_only"]
    assert kinds("", "") == []


def test_a_very_large_differing_block_is_still_reported():
    left = " ".join(f"alpha{i}" for i in range(80))
    right = " ".join(f"omega{i}" for i in range(90))

    positions, unpaired = align(
        normalize_words(words(left), english=False),
        normalize_words(words(right), english=False),
    )

    assert unpaired == 1
    assert sum(len(p.a) for p in positions) == 80
    assert sum(len(p.b) for p in positions) == 90


def spoken_names(count: int) -> list[str]:
    """Distinct alphabetic words, so that every run of four is unique."""
    letters = "abcdefghij"
    return [
        "w" + "".join(letters[int(digit)] for digit in str(1000 + n))
        for n in range(count)
    ]


def test_a_long_transcript_is_compared_in_pieces_without_inventing_differences():
    vocabulary = spoken_names(1500)
    changed = list(vocabulary)
    changed[299], changed[300], changed[901] = "xylophone", "quartz", "zephyr"
    del changed[1200]

    positions, unpaired = align(
        normalize_words(words(" ".join(vocabulary))),
        normalize_words(words(" ".join(changed))),
    )

    assert unpaired == 0
    assert [p.kind for p in positions if p.kind != "match"] == [
        "sub",
        "sub",
        "sub",
        "a_only",
    ]
    assert [t.text for p in positions for t in p.a] == vocabulary
    assert [t.text for p in positions for t in p.b] == changed


def transcript(*sentences: str, provider: str = "deepgram"):
    utterances = [
        make_utterance(n, text, (n - 1) * 5.0, n * 5.0 - 1.0)
        for n, text in enumerate(sentences, 1)
    ]
    return make_result(*utterances, provider=provider)


def test_differences_are_classified():
    primary = transcript("We paid Commissioner Okonkwo 15 dollars for the big report.")
    second = transcript(
        "We paid Commissioner O'Komkwo 50 dollars for the large report today.",
        provider="elevenlabs",
    )

    check = compare_transcripts(primary, second)

    found = {
        (d.kind, d.side, d.primary_text, d.secondary_text) for d in check.differences
    }
    assert found == {
        ("proper_name", "both", "Okonkwo", "O'Komkwo"),
        ("number", "both", "15", "50"),
        ("word_substitution", "both", "big", "large"),
        ("insertion_deletion", "secondary", "", "today."),
    }
    assert check.agreed == check.positions - 4


def test_identical_words_formatted_differently_agree():
    check = compare_transcripts(
        transcript("Returns were four point seven percent, okay?"),
        transcript("returns were 4.7% OK", provider="elevenlabs"),
    )

    assert check.differences == ()


def test_neither_transcript_is_changed():
    primary, second = transcript("one two"), transcript("one too")
    before = (primary.model_dump(), second.model_dump())

    compare_transcripts(primary, second)

    assert (primary.model_dump(), second.model_dump()) == before


@pytest.mark.parametrize(
    ("primary", "secondary"),
    [
        ("a change of -5 points", "a change of 5 points"),
        ("a change of \u22125 points", "a change of 5 points"),
        ("the line reads -$200 today", "the line reads $200 today"),
    ],
)
def test_a_lost_minus_sign_is_a_difference(primary, secondary):
    check = compare_transcripts(transcript(primary), transcript(secondary))

    assert check.differences


@pytest.mark.parametrize(
    ("primary", "secondary"),
    [
        ("a change of -5 points", "a change of minus five points"),
        ("the 2023-2024 plan", "the 2023 2024 plan"),
        ("item A-1 is next", "item A 1 is next"),
        ("chapter -- 5 begins", "chapter 5 begins"),
    ],
)
def test_a_hyphen_is_not_read_as_a_minus_sign(primary, secondary):
    check = compare_transcripts(transcript(primary), transcript(secondary))

    assert check.differences == ()


@pytest.mark.parametrize(
    ("language", "primary", "secondary"),
    [
        ("hi", "\u0915\u093e \u0926\u093f\u0928", "\u0915\u0940 \u0926\u093f\u0928"),
        ("th", "\u0e01\u0e34\u0e19", "\u0e01\u0e31\u0e19"),
    ],
    ids=["hindi", "thai"],
)
def test_words_that_differ_only_in_a_vowel_mark_are_a_difference(
    language, primary, secondary
):
    first = transcript(primary)
    first = first.model_copy(
        update={"metadata": first.metadata.model_copy(update={"language": language})}
    )

    check = compare_transcripts(first, transcript(secondary))

    assert len(check.differences) == 1


def test_punctuation_and_joiners_are_still_ignored_in_other_languages():
    assert normalised("\u0915\u093e\u200d, \u0926\u093f\u0928!", english=False) == [
        "\u0915\u093e",
        "\u0926\u093f\u0928",
    ]
