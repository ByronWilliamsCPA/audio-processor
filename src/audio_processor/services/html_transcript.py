"""Render a transcript as one self-contained, accessible HTML page.

Ported from the page of the asr-transcription study. The page needs no network
and runs no script, and a Content Security Policy enforces both. Every piece of
vendor text is escaped by the template engine.

It is written with WCAG in mind (language, title, one main heading, landmarks,
a skip link, time elements, checked contrast, no meaning carried by colour
alone). No conformance is claimed: nobody has audited it.
"""

from __future__ import annotations

import base64
import hashlib
import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from jinja2 import Environment, StrictUndefined

from audio_processor.core.models import UtteranceKind
from audio_processor.services.turns import (
    format_clock,
    time_blocks,
    utterance_pieces,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from audio_processor.core.models import ArtifactContext, TranscriptionResult
    from audio_processor.services.review import ReviewReport, ReviewWindow
    from audio_processor.services.turns import Piece, SpeakerLabels, Turn

# Contrast on white, enforced by tests: #1a1a1a 17.4:1, #3d3d3d 10.9:1,
# #0b4f9c 8.0:1, #6b3500 9.8:1, and #767676 4.5:1 for borders.
CSS: Final = """
body { font-family: system-ui, sans-serif; font-size: 1.125rem; line-height: 1.6;
  color: #1a1a1a; background: #ffffff; max-width: 46rem; margin: 0 auto;
  padding: 1rem; overflow-wrap: anywhere; }
a { color: #0b4f9c; }
.skip { position: absolute; left: -999px; top: 0; }
.skip:focus { left: 1rem; top: 1rem; background: #ffffff; padding: .5rem 1rem;
  outline: 3px solid #0b4f9c; z-index: 10; }
:focus-visible { outline: 3px solid #0b4f9c; outline-offset: 2px; }
aside { border: 2px solid #1a1a1a; padding: .75rem 1rem; margin: 1rem 0; }
time { font-variant-numeric: tabular-nums; color: #3d3d3d; margin-right: .5rem; }
.sound { font-style: italic; color: #3d3d3d; }
mark { background: #ffe9a8; color: #1a1a1a; text-decoration: underline; }
.check { color: #6b3500; }
h2 { margin-top: 2rem; border-bottom: 1px solid #767676; }
"""

_TEMPLATE_TEXT: Final = (
    """<!DOCTYPE html>
<html lang="{{ language }}">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{{ policy }}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{{ heading }}</title>
<style>{% raw %}"""
    + CSS
    + """{% endraw %}</style>
</head>
<body>
<a class="skip" href="#main" lang="en">Skip to transcript</a>
<header>
<h1>{{ heading }}</h1>
</header>
<aside aria-labelledby="about" lang="en">
<h2 id="about">About this draft</h2>
<p>This transcript is a machine-generated draft. It has not been reviewed by a
person and may contain errors in words, names, numbers and speaker labels.</p>
<p>Produced by {{ provider }} ({{ model }}) on
<time datetime="{{ date }}">{{ date }}</time>.</p>
{% if marked %}<p>Words marked [check] are places a person should listen to
first. Unmarked words have not been checked.</p>
{% endif %}{% for warning in warnings %}<p>Audio quality warning: {{ warning }}</p>
{% endfor %}</aside>
{% if sections %}<nav aria-labelledby="contents" lang="en">
<h2 id="contents">Contents</h2>
<ol>
{% if summary %}<li><a href="#summary">Summary</a></li>
{% endif %}{% for s in sections %}<li><a href="#{{ s.id }}">{{ s.title }}</a></li>
{% endfor %}{% if checks %}<li><a href="#checks">Places to check</a></li>
{% endif %}</ol>
</nav>
{% endif %}<main id="main" tabindex="-1">
{% if summary %}<section aria-labelledby="summary">
<h2 id="summary" lang="en">Summary (machine generated)</h2>
{% for paragraph in summary %}<p dir="auto">{{ paragraph }}</p>
{% endfor %}</section>
{% endif %}{% if not sections %}<p lang="en">No speech was recognised.</p>
{% endif %}{% for s in sections %}<section aria-labelledby="{{ s.id }}">
<h2 id="{{ s.id }}">{{ s.title }}</h2>
{% for t in s.turns %}<p id="{{ t.id }}"{% if t.sound %} class="sound"{% endif %}>
<time datetime="{{ t.iso }}">{{ t.clock }}</time>
{% if t.speaker %}<strong>{{ t.speaker }}:</strong>
{% endif %}<span dir="auto">{% for run in t.runs %}{% if run.check %}<mark>{{ run.text }}</mark>
<span class="check" lang="en">[check]</span>{% else %}{{ run.text }}{% endif %}{{ run.gap }}{% endfor %}</span></p>
{% endfor %}</section>
{% endfor %}{% if checks %}<section aria-labelledby="checks" lang="en">
<h2 id="checks">Places to check</h2>
<p>{{ disclaimer }}</p>
<ul>
{% for c in checks %}<li><a href="#{{ c.target }}">{{ c.clock }} to {{ c.until }}</a>:
{{ c.reasons }}.
{% for d in c.differences %}<br>Transcript:
{% if d.primary %}<q>{{ d.primary }}</q>.{% else %}no words.{% endif %}
Second engine:
{% if d.second %}<q>{{ d.second }}</q>.{% else %}no words.{% endif %}
{% endfor %}</li>
{% endfor %}</ul>
</section>
{% endif %}</main>
</body>
</html>
"""
)

_TEMPLATE = Environment(
    autoescape=True, undefined=StrictUndefined, keep_trailing_newline=True
).from_string(_TEMPLATE_TEXT)

# ElevenLabs reports ISO 639-3 codes; HTML wants the two-letter form.
_TWO_LETTER: Final = {
    "ara": "ar",
    "ces": "cs",
    "cmn": "zh",
    "dan": "da",
    "deu": "de",
    "ell": "el",
    "eng": "en",
    "fin": "fi",
    "fra": "fr",
    "heb": "he",
    "hin": "hi",
    "ind": "id",
    "ita": "it",
    "jpn": "ja",
    "kor": "ko",
    "nld": "nl",
    "nor": "no",
    "pol": "pl",
    "por": "pt",
    "rus": "ru",
    "spa": "es",
    "swe": "sv",
    "tur": "tr",
    "ukr": "uk",
    "vie": "vi",
    "zho": "zh",
}
_LANGUAGE_TAG: Final = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{1,8})*")
_REASONS: Final = {
    "number_differs": "the two engines give different numbers",
    "name_differs": "the two engines give different names",
    "only_in_primary": "words the second engine did not report",
    "only_in_second": "words only the second engine reported",
    "wording_differs": "the two engines word this differently",
    "low_confidence": "low confidence",
    "contains_number": "contains a number",
    "contains_name": "contains a name",
}


@dataclass(frozen=True, slots=True)
class _Run:
    """Consecutive words that are either all marked or all unmarked.

    ``gap`` is written after the run: a line break, which a browser shows as a
    space, or nothing when the next word is written without one.
    """

    text: str
    check: bool
    gap: str = ""


@dataclass(frozen=True, slots=True)
class _Paragraph:
    """One turn on the page."""

    id: str
    clock: str
    iso: str
    speaker: str | None
    sound: bool
    runs: tuple[_Run, ...]


@dataclass(frozen=True, slots=True)
class _Section:
    """One time block on the page."""

    id: str
    title: str
    turns: tuple[_Paragraph, ...]


@dataclass(frozen=True, slots=True)
class _Check:
    """One entry of the list of places to check."""

    target: str
    clock: str
    until: str
    reasons: str
    differences: tuple[object, ...]


def language_tag(code: str) -> str:
    """Turn a vendor language code into a tag a browser understands.

    Args:
        code (str): Such as ``en``, ``en-US``, ``eng`` or ``multi``.

    Returns:
        str: A language tag, or ``und`` when the code is not one language.
    """
    primary, separator, rest = code.strip().replace("_", "-").partition("-")
    primary = primary.lower()
    tag = f"{_TWO_LETTER.get(primary, primary)}{separator}{rest}"
    return tag if _LANGUAGE_TAG.fullmatch(tag) else "und"


def _duration_attribute(seconds: float) -> str:
    """ISO 8601 duration for the ``datetime`` attribute of a time element.

    Args:
        seconds (float): Offset into the recording.

    Returns:
        str: For example ``PT1H2M3S``.
    """
    total = int(seconds)
    return f"PT{total // 3600}H{total % 3600 // 60}M{total % 60}S"


def _runs(turn: Turn, marked: frozenset[tuple[str, int | None]]) -> tuple[_Run, ...]:
    """Split a turn's text where the marking changes.

    Args:
        turn (Turn): The turn.
        marked (frozenset[tuple[str, int | None]]): Utterance and word
            positions to mark; a None position marks the whole utterance.

    Returns:
        tuple[_Run, ...]: Runs in reading order.
    """
    flagged = {identifier for identifier, _ in marked}
    groups: list[tuple[bool, list[Piece]]] = []
    for utterance in turn.utterances:
        pieces = utterance_pieces(utterance)
        # A flagged word with no place in the text marks its whole utterance,
        # so that the page never promises a mark it does not show.
        whole = (utterance.id, None) in marked or (
            utterance.id in flagged and all(p.word_index is None for p in pieces)
        )
        for piece in pieces:
            check = whole or (
                piece.word_index is not None
                and (utterance.id, piece.word_index) in marked
            )
            if groups and groups[-1][0] == check:
                groups[-1][1].append(piece)
            else:
                groups.append((check, [piece]))
    gaps = ["" if pieces[0].joined else "\n" for _, pieces in groups[1:]]
    return tuple(
        _Run(_written(pieces), check, gap)
        for (check, pieces), gap in zip(groups, [*gaps, ""], strict=True)
    )


def _written(pieces: Sequence[Piece]) -> str:
    """Put pieces back together as the text writes them.

    Args:
        pieces (Sequence[Piece]): Pieces in reading order.

    Returns:
        str: The text.
    """
    first, *rest = pieces
    return first.text + "".join(f"{'' if p.joined else ' '}{p.text}" for p in rest)


def _sections(
    turns: Sequence[Turn],
    labels: SpeakerLabels,
    marked: frozenset[tuple[str, int | None]],
) -> tuple[_Section, ...]:
    """Lay the turns out under their time blocks.

    Args:
        turns (Sequence[Turn]): Turns in time order.
        labels (SpeakerLabels): Display labels.
        marked (frozenset[tuple[str, int | None]]): Words to mark.

    Returns:
        tuple[_Section, ...]: Sections with numbered paragraphs.
    """
    sections: list[_Section] = []
    number = 0
    for index, block in enumerate(time_blocks(turns)):
        paragraphs: list[_Paragraph] = []
        for turn in block.turns:
            sound = turn.kind is UtteranceKind.AUDIO_EVENT
            paragraphs.append(
                _Paragraph(
                    id=f"t{number}",
                    clock=format_clock(turn.start),
                    iso=_duration_attribute(turn.start),
                    speaker=None if sound else labels.for_speaker(turn.speaker),
                    sound=sound,
                    runs=_runs(turn, marked),
                )
            )
            number += 1
        sections.append(_Section(f"s{index}", block.title, tuple(paragraphs)))
    return tuple(sections)


def _checks(
    windows: Sequence[ReviewWindow], turns: Sequence[Turn]
) -> tuple[_Check, ...]:
    """Link each listed passage to the paragraph to read.

    That is the paragraph holding its first flagged word. A passage without one
    links to the last spoken paragraph that has started by then. A sound can
    fall inside a sentence, so it is never chosen over speech.

    Args:
        windows (Sequence[ReviewWindow]): Passages to check.
        turns (Sequence[Turn]): Turns in time order, numbered as on the page.

    Returns:
        tuple[_Check, ...]: One entry per passage.
    """
    holding = {u.id: n for n, turn in enumerate(turns) for u in turn.utterances}
    spoken = [n for n, turn in enumerate(turns) if turn.kind is UtteranceKind.SPEECH]
    starts = [turns[n].start for n in spoken]
    checks: list[_Check] = []
    for window in windows:
        if window.flagged_words:
            number = holding[window.flagged_words[0].utterance_id]
        else:
            # Half a millisecond covers the rounding of the window's start.
            at = bisect_right(starts, (window.start_ms + 0.5) / 1000)
            number = spoken[max(0, at - 1)]
        checks.append(
            _Check(
                target=f"t{number}",
                clock=format_clock(window.start_ms / 1000),
                until=format_clock(window.end_ms / 1000),
                reasons=", ".join(_REASONS[reason] for reason in window.reasons),
                differences=window.differences,
            )
        )
    return tuple(checks)


def render_html(
    result: TranscriptionResult,
    context: ArtifactContext,
    turns: Sequence[Turn],
    labels: SpeakerLabels,
    review: ReviewReport,
) -> str:
    """Render the transcript page.

    Args:
        result (TranscriptionResult): The prepared transcript.
        context (ArtifactContext): Job facts.
        turns (Sequence[Turn]): Turns in time order.
        labels (SpeakerLabels): Display labels.
        review (ReviewReport): Passages to mark and list.

    Returns:
        str: A complete HTML document.
    """
    marked = frozenset(
        (word.utterance_id, word.word_index)
        for window in review.windows
        for word in window.flagged_words
    )
    digest = base64.b64encode(hashlib.sha256(CSS.encode()).digest()).decode()
    # #CRITICAL: security: vendor and upload text is written into HTML. It is
    # only ever passed as a template value, so it is escaped, and the policy
    # forbids every script and every request.
    # #VERIFY: tests render hostile text and parse the page for stray tags.
    return _TEMPLATE.render(
        language=language_tag(result.metadata.language),
        policy=(
            f"default-src 'none'; style-src 'sha256-{digest}'; "
            "base-uri 'none'; form-action 'none'"
        ),
        heading=f"Transcript: {context.source_filename}",
        provider=result.metadata.provider,
        model=result.metadata.model,
        date=context.created_at.date().isoformat(),
        marked=bool(marked),
        warnings=context.quality.warnings if context.quality else (),
        summary=result.summary.splitlines() if result.summary else (),
        sections=_sections(turns, labels, marked),
        checks=_checks(review.windows, turns),
        disclaimer=review.disclaimer,
    )
