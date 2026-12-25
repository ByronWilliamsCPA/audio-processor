"""The HTML transcript: structure, escaping and contrast."""

from __future__ import annotations

import base64
import hashlib
import re
from html.parser import HTMLParser
from typing import Any

import pytest

from audio_processor.core.models import UtteranceKind
from audio_processor.services.html_transcript import CSS, language_tag, render_html
from audio_processor.services.review import build_review
from audio_processor.services.transcript_formatter import render_artifacts
from audio_processor.services.turns import merge_turns, prepared_result, speaker_labels

from .output_factories import (
    make_context,
    make_quality,
    make_result,
    make_unspaced_utterance,
    make_utterance,
    make_words,
    meeting,
)

pytestmark = pytest.mark.unit


class Page(HTMLParser):
    """Tags, attributes and visible text of a page."""

    def __init__(self, source: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.text: list[str] = []
        self._in_style = False
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self._in_style = tag == "style"

    def handle_endtag(self, tag):
        self._in_style = False

    def handle_data(self, data):
        if not self._in_style:
            self.text.append(data)

    def all(self, tag: str) -> list[dict[str, str | None]]:
        return [attrs for name, attrs in self.tags if name == tag]

    @property
    def words(self) -> str:
        return " ".join(" ".join(self.text).split())


def html_of(result=None, **context: Any) -> str:
    artifacts = render_artifacts(result or meeting(), make_context(**context))
    return artifacts["transcript.html"]


def test_the_page_has_its_landmarks_and_one_main_heading():
    page = Page(html_of(summary=None))

    assert page.all("html") == [{"lang": "en"}]
    for tag in ("title", "h1", "header", "main", "nav", "aside"):
        assert len(page.all(tag)) == 1, tag
    skip = page.all("a")[0]
    assert skip["href"] == "#main"
    assert page.all("main")[0]["id"] == "main"


def test_every_link_and_label_points_somewhere():
    page = Page(html_of(meeting(summary="Short summary.")))

    ids = [attrs["id"] for _, attrs in page.tags if "id" in attrs]
    assert len(ids) == len(set(ids))
    targets = [a["href"][1:] for a in page.all("a")]
    labels = [s["aria-labelledby"] for s in page.all("section")]
    assert set(targets + labels) <= set(ids)


def test_times_are_machine_readable():
    result = make_result(make_utterance(1, "Late words.", 3723.0, 3725.0))

    page = Page(html_of(result, audio_duration_seconds=4000.0))

    assert {"datetime": "PT1H2M3S"} in page.all("time")
    assert "01:02:03" in page.words


def test_doubtful_words_are_marked_in_words_and_not_only_colour():
    page = Page(html_of())

    assert page.all("mark")
    assert "Okonkwo. [check]" in page.words
    assert "Places to check" in page.words


def test_sounds_have_no_speaker():
    result = make_result(
        make_utterance(1, "Right.", 0.0, 1.0),
        make_utterance(2, "applause", 1.0, 3.0, kind=UtteranceKind.AUDIO_EVENT),
    )

    source = html_of(result)

    assert re.search(r'class="sound">\s*<time[^>]*>00:00:01</time>\s*<span', source)
    assert "[applause]" in source


def test_quality_warnings_and_provenance_are_shown():
    words = Page(
        html_of(quality=make_quality(warnings=("Low signal-to-noise ratio",)))
    ).words

    assert "Audio quality warning: Low signal-to-noise ratio" in words
    assert "Produced by deepgram (nova-3) on 2026-01-02" in words
    assert "has not been reviewed by a person" in words


HOSTILE = '<script>alert(1)</script> <img src=x onerror=alert(2)> {{ 7*7 }} " &amp;'


@pytest.mark.security
def test_hostile_text_from_every_source_stays_text():
    result = make_result(
        make_utterance(1, HOSTILE, 0.0, 5.0, confidence=0.3),
        model='"><script>m</script>',
        summary="<b onclick=x()>bold</b></p></main>",
    )
    context = {
        "source_filename": '</title><script>f</script>".mp3',
        "quality": make_quality(warnings=("<iframe src=//evil>",)),
    }

    source = html_of(result, **context)
    page = Page(source)

    assert {tag for tag, _ in page.tags}.isdisjoint({"script", "img", "b", "iframe"})
    assert not [n for _, attrs in page.tags for n in attrs if n.startswith("on")]
    assert "{{ 7*7 }}" in page.words
    assert "&amp;amp;" in source
    assert "<script>alert(1)</script>" in page.words


@pytest.mark.security
def test_the_policy_allows_only_the_inline_style():
    source = html_of()
    page = Page(source)

    policy = next(
        m["content"]
        for m in page.all("meta")
        if m.get("http-equiv") == "Content-Security-Policy"
    )
    style = re.search(r"<style>(.*?)</style>", source, re.DOTALL).group(1)
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
    assert style == CSS
    assert f"style-src 'sha256-{digest}'" in policy
    assert policy.startswith("default-src 'none'")
    assert not [a for a in page.tags if "style" in a[1] or "src" in a[1]]


def _luminance(colour: str) -> float:
    channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(first: str, second: str) -> float:
    low, high = sorted((_luminance(first), _luminance(second)))
    return (high + 0.05) / (low + 0.05)


def test_text_colours_contrast_with_their_backgrounds():
    text = set(re.findall(r"(?<![-\w])color: (#[0-9a-f]{6})", CSS))
    backgrounds = set(re.findall(r"background: (#[0-9a-f]{6})", CSS))

    assert text
    assert backgrounds == {"#ffffff", "#ffe9a8"}
    for colour in text:
        assert _contrast(colour, "#ffffff") >= 4.5, colour
    assert _contrast("#1a1a1a", "#ffe9a8") >= 4.5
    for border in re.findall(r"solid (#[0-9a-f]{6})", CSS):
        assert _contrast(border, "#ffffff") >= 3.0, border


@pytest.mark.parametrize(
    ("code", "tag"),
    [
        ("en", "en"),
        ("en-US", "en-US"),
        ("eng", "en"),
        ("fra", "fr"),
        ("multi", "und"),
        ("", "und"),
        ('"><x', "und"),
    ],
)
def test_vendor_language_codes_become_browser_tags(code, tag):
    assert language_tag(code) == tag


def test_the_draft_words_stay_english_on_a_page_in_another_language():
    page = Page(html_of(meeting(language="fra")))

    assert page.all("html") == [{"lang": "fr"}]
    assert page.all("aside")[0]["lang"] == "en"


UNSPACED = "これは長い会議の記録です。次の議題に進みます。予算は承認されました。"


def paragraph_of(page: str) -> str:
    """The first transcript paragraph, without tags."""
    body = page.split('<p id="t0"', 1)[1].split("</p>", 1)[0]
    return re.sub(r"<[^>]+>", "", body.split('<span dir="auto">', 1)[1])


def paragraph_html(page: str, identifier: str) -> str:
    """One transcript paragraph."""
    return page.split(f'<p id="{identifier}"', 1)[1].split("</p>", 1)[0]


def test_a_doubtful_word_in_unspaced_text_is_marked_where_it_is():
    utterance = make_unspaced_utterance(UNSPACED, doubtful=6, confidence=1.0)

    page = html_of(make_result(utterance, language="ja"))

    doubtful = utterance.words[6].word
    assert f"<mark>{doubtful}</mark>" in page
    text = paragraph_of(page).replace("\n[check]", "")
    assert text == UNSPACED, "no spaces or breaks are added"


def test_a_flagged_word_that_cannot_be_placed_marks_its_utterance():
    utterance = make_utterance(1, "the new chair", 0.0, 3.0)
    # The text is not what the words spell, so no word has a place in it.
    utterance = utterance.model_copy(
        update={"words": make_words("teh chairr", 0.0, 3.0, confidence=[0.99, 0.2])}
    )

    page = html_of(make_result(utterance))

    assert "<mark>the new chair</mark>" in page


def test_a_place_to_check_links_to_the_paragraph_that_holds_the_word():
    # A sound can fall inside a sentence; it gets its own, later paragraph.
    words = "one two three four five six seven eight nine ten"
    result = make_result(
        make_utterance(1, words, 0.0, 30.0, confidence=[0.999] * 8 + [0.2, 0.999]),
        make_utterance(2, "laughs", 10.0, 11.0, kind=UtteranceKind.AUDIO_EVENT),
    )

    page = html_of(result)

    assert "<mark>nine</mark>" in paragraph_html(page, "t0")
    checks = page.split('<h2 id="checks">', 1)[1]
    assert re.findall(r'href="#(t\d+)"', checks) == ["t0"]


def test_words_only_the_second_engine_heard_link_past_a_sound():
    words = "one two three four five six seven eight nine ten"
    primary = make_result(
        make_utterance(1, words, 0.0, 30.0, confidence=1.0),
        make_utterance(2, "laughs", 3.0, 4.0, kind=UtteranceKind.AUDIO_EVENT),
    )
    second = make_result(
        make_utterance(
            1, words.replace("nine", "nine all say aye"), 0.0, 30.0, confidence=1.0
        ),
        provider="elevenlabs",
    )

    # The pipeline gives the page the list without a second vendor (ADR-012),
    # so the renderer is handed the other list directly.
    context = make_context(secondary_result=second)
    prepared = prepared_result(primary, context.audio_duration_seconds)
    page = render_html(
        prepared,
        context,
        merge_turns(prepared.utterances),
        speaker_labels(prepared),
        build_review(prepared, context),
    )

    checks = page.split('<h2 id="checks">', 1)[1]
    assert re.findall(r'href="#(t\d+)"', checks) == ["t0"]
    assert "Second engine:" in checks
    # And through the pipeline the second vendor leaves no trace on the page.
    assert html_of(primary, secondary_result=second) == html_of(primary)
