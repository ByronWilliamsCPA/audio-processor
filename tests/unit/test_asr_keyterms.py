"""Tests for key term parsing and limits."""

from __future__ import annotations

import json
import time

import pytest

from audio_processor.asr.keyterms import parse_keyterms
from audio_processor.core.exceptions import ValidationError


@pytest.mark.parametrize("value", [None, "", "  ,  ,\n", [], ["", "  "]])
def test_nothing_to_send(value):
    assert parse_keyterms(value) == ()


def test_string_is_split_on_commas_and_line_breaks():
    value = " SAIF,Oakhurst ,\r\nChair   Okonkwo\tJr\n"

    assert parse_keyterms(value) == ("SAIF", "Oakhurst", "Chair Okonkwo Jr")


def test_list_items_are_split_too():
    # Deepgram would take "SAIF,Oakhurst" as one literal term and boost nothing.
    assert parse_keyterms(["SAIF,Oakhurst", "Wellington"]) == (
        "SAIF",
        "Oakhurst",
        "Wellington",
    )


def test_repeats_keep_the_first_spelling_and_order():
    assert parse_keyterms(["SAIF", "Albourne", "saif", "SAIF"]) == ("SAIF", "Albourne")


def test_any_iterable_is_accepted():
    assert parse_keyterms(term for term in ("a", "b")) == ("a", "b")


@pytest.mark.parametrize(
    "term",
    [
        "x" * 51,
        "one two three four five six",
        "a<b",
        "a>b",
        "a{b",
        "a}b",
        "a[b",
        "a]b",
        "a\\b",
        "bell\x07",
    ],
)
def test_rejected_terms(term):
    with pytest.raises(ValidationError) as error:
        parse_keyterms([term])

    assert error.value.details["field"] == "keyterms"


def test_limits_are_inclusive():
    assert parse_keyterms("x" * 50) == ("x" * 50,)
    assert parse_keyterms("one two three four five")
    assert len(parse_keyterms([f"t{i}" for i in range(100)])) == 100


def test_more_than_one_hundred_terms():
    with pytest.raises(ValidationError, match="At most 100"):
        parse_keyterms([f"t{i}" for i in range(101)])


def test_terms_too_long_together_for_deepgram():
    # 100 terms of 45 characters: each is allowed, together about 1,500 tokens.
    terms = [f"{i:03d}{'a' * 42}" for i in range(100)]

    with pytest.raises(ValidationError, match="tokens"):
        parse_keyterms(terms)


@pytest.mark.parametrize("term", ["Acme\udcff", "\ud800" * 60], ids=["one", "long"])
def test_a_term_that_is_not_valid_text_is_rejected(term):
    # Environment variables holding bytes that are not UTF-8 decode to these.
    with pytest.raises(ValidationError) as error:
        parse_keyterms([term])

    assert error.value.details == {"field": "keyterms"}
    # The error itself must still be sendable in an API response.
    assert json.dumps(error.value.to_dict(), ensure_ascii=False).encode()


def test_the_token_limit_is_five_hundred():
    # Each word of three letters counts as one token; five words per term.
    at_limit = [f"{i:03d} abc abc abc abc" for i in range(100)]

    assert len(parse_keyterms(at_limit)) == 100
    with pytest.raises(ValidationError, match="about 501 tokens"):
        parse_keyterms([*at_limit[:-1], f"{at_limit[-1]}d"])


def test_far_too_much_text_is_refused_before_it_is_split():
    """The API parses on its event loop, and a form can carry megabytes."""
    fields = ["a," * 250_000] * 200
    started = time.perf_counter()

    with pytest.raises(ValidationError, match="too long"):
        parse_keyterms(fields)

    assert time.perf_counter() - started < 1


def test_a_list_with_many_repeats_is_still_accepted():
    assert parse_keyterms(["SAIF, Oakhurst,"] * 500) == ("SAIF", "Oakhurst")
