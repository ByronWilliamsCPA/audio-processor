"""The Docling document, checked with docling-core itself."""

from __future__ import annotations

import json
from typing import Any

import pytest
from docling_core.types.doc import (
    DoclingDocument,
    GroupItem,
    SectionHeaderItem,
    TextItem,
    TrackSource,
)

from audio_processor.core.models import UtteranceKind
from audio_processor.services.dom_builder import SUMMARY_HEADING
from audio_processor.services.transcript_formatter import render_artifacts

from .output_factories import make_context, make_result, make_utterance, meeting

pytestmark = pytest.mark.unit

# Facts that must never reach the text a model embeds.
INTERNAL = ("utt-0", "speaker_", "#t=", "audio__", "4500", "9000", "0.41")


def document_of(result, **context: Any) -> DoclingDocument:
    text = render_artifacts(result, make_context(**context))["docling_dom.json"]
    return DoclingDocument.model_validate(json.loads(text))


def walk(document: DoclingDocument):
    """Items and groups in reading order, without the root group."""
    return [
        (item, level)
        for item, level in document.iterate_items(with_groups=True)
        if item.self_ref != "#/body"
    ]


def outline(document: DoclingDocument) -> list[tuple[int, str, str]]:
    """Items in reading order as (depth, type, text or group name)."""
    return [
        (level, type(item).__name__, getattr(item, "text", getattr(item, "name", "")))
        for item, level in walk(document)
    ]


def first_group(document: DoclingDocument) -> GroupItem:
    return next(item for item, _ in walk(document) if isinstance(item, GroupItem))


def two_block_result():
    return make_result(
        make_utterance(1, "First speaker starts.", 1.0, 3.0),
        make_utterance(2, "Second speaker answers.", 4.0, 6.0, speaker="speaker_1"),
        make_utterance(3, "First speaker again.", 7.0, 9.0),
        make_utterance(4, "Much later.", 700.0, 702.0, speaker="speaker_1"),
    )


def test_items_are_in_time_order_under_blocks_and_turns():
    document = document_of(two_block_result(), audio_duration_seconds=720.0)

    assert outline(document) == [
        (1, "SectionHeaderItem", "00:00:00 to 00:10:00"),
        (2, "GroupItem", "turn-00001"),
        (3, "TextItem", "Speaker 1: First speaker starts."),
        (2, "GroupItem", "turn-00002"),
        (3, "TextItem", "Speaker 2: Second speaker answers."),
        (2, "GroupItem", "turn-00003"),
        (3, "TextItem", "Speaker 1: First speaker again."),
        (1, "SectionHeaderItem", "00:10:00 to 00:20:00"),
        (2, "GroupItem", "turn-00004"),
        (3, "TextItem", "Speaker 2: Much later."),
    ]


def test_timing_is_in_track_source_and_text_items_carry_no_meta():
    document = document_of(meeting())

    items = [i for i, _ in document.iterate_items() if isinstance(i, TextItem)]
    items = [i for i in items if not isinstance(i, SectionHeaderItem)]
    sources = [source for item in items for source in item.source]
    assert all(item.meta is None for item in items)
    assert all(isinstance(source, TrackSource) for source in sources)
    assert [s.identifier for s in sources] == [f"utt-{n:05d}" for n in range(1, 5)]
    assert [(s.start_time, s.end_time, s.voice) for s in sources][2] == (
        9.0,
        13.0,
        "Speaker 2",
    )
    assert items[1].orig == "Our first item is the annual review."
    assert items[1].text == items[1].orig, "only the first item of a turn is prefixed"


def test_turn_facts_are_on_the_group():
    document = document_of(meeting())

    meta = first_group(document).meta.model_dump()

    assert meta["audio__speaker_id"] == "speaker_0"
    assert meta["audio__speaker_label"] == "Speaker 1"
    assert (meta["audio__start_ms"], meta["audio__end_ms"]) == (0, 8000)
    assert meta["audio__playback_url"] == "#t=0,8"
    assert meta["audio__utterance_ids"] == ["utt-00001", "utt-00002"]
    assert meta["audio__confidence"] == pytest.approx(0.97)


def test_the_saved_document_reloads_unchanged():
    saved = render_artifacts(meeting(), make_context())["docling_dom.json"]

    reloaded = DoclingDocument.model_validate_json(saved)

    assert reloaded.export_to_dict() == json.loads(saved)


def test_no_internal_field_reaches_markdown_without_meta():
    markdown = document_of(meeting()).export_to_markdown(allowed_meta_names=set())

    assert "Speaker 2: The fund returned 4.7% net of fees." in markdown
    for secret in INTERNAL:
        assert secret not in markdown


class _WordTokenizer:
    """Count words, so that the chunker needs no downloaded model."""

    @staticmethod
    def build(limit: int):
        from docling_core.transforms.chunker.tokenizer.base import BaseTokenizer

        class Words(BaseTokenizer):
            def count_tokens(self, text: str) -> int:
                return len(text.split())

            def get_max_tokens(self) -> int:
                return limit

            def get_tokenizer(self):
                return self.count_tokens

        return Words()


@pytest.mark.parametrize("limit", [12, 500])
def test_docling_chunkers_see_only_speech_and_speaker_names(limit):
    chunker_module = pytest.importorskip(
        "docling_core.transforms.chunker.hybrid_chunker"
    )
    document = document_of(meeting())
    chunker = chunker_module.HybridChunker(tokenizer=_WordTokenizer.build(limit))

    chunks = list(chunker.chunk(document))

    text = "\n".join(chunker.contextualize(chunk) for chunk in chunks)
    for secret in INTERNAL:
        assert secret not in text
    assert "Speaker 1: Good morning." in text
    assert "Speaker 2: The fund returned" in text
    assert "00:00:00 to 00:10:00" in text
    assert all(chunk.meta.doc_items for chunk in chunks)


def test_hierarchical_chunks_keep_their_track_source():
    chunker_module = pytest.importorskip(
        "docling_core.transforms.chunker.hierarchical_chunker"
    )

    chunks = list(chunker_module.HierarchicalChunker().chunk(document_of(meeting())))

    times = [s.start_time for c in chunks for i in c.meta.doc_items for s in i.source]
    assert times == [0.0, 4.5, 9.0, 14.0]


def test_the_summary_comes_first_and_is_marked():
    document = document_of(meeting(summary="The committee met.\nIt adjourned."))

    first = outline(document)[:3]
    assert first == [
        (1, "SectionHeaderItem", SUMMARY_HEADING),
        (2, "TextItem", "The committee met."),
        (2, "TextItem", "It adjourned."),
    ]
    heading = next(i for i, _ in document.iterate_items())
    assert heading.meta.model_dump()["audio__is_summary"] is True
    assert all(not item.source for item in document.texts[:3])


def test_sounds_are_not_in_the_document():
    result = make_result(
        make_utterance(1, "Right.", 0.0, 1.0),
        make_utterance(2, "coughs", 1.0, 2.0, kind=UtteranceKind.AUDIO_EVENT),
    )

    assert [text.text for text in document_of(result).texts[1:]] == [
        "Speaker 1: Right."
    ]


def test_without_speaker_labels_there_is_no_voice_or_prefix():
    result = make_result(make_utterance(1, "Hello.", 0.0, 1.0, speaker=None))

    document = document_of(result)

    item = document.texts[-1]
    assert item.text == "Hello."
    assert item.source[0].voice is None
    meta = first_group(document).meta.model_dump(exclude_none=True)
    assert "audio__speaker_id" not in meta


def test_an_instant_utterance_still_has_a_valid_cue():
    result = make_result(make_utterance(1, "Hm.", 5.0, 5.0))

    source = document_of(result).texts[-1].source[0]

    assert source.end_time > source.start_time


@pytest.mark.parametrize(
    ("filename", "mimetype"),
    [
        ("board.mp3", "audio/mpeg"),
        ("board.mp4", "video/mp4"),
        ("board", "application/octet-stream"),
    ],
)
def test_origin_names_the_upload(filename, mimetype):
    origin = document_of(meeting(), source_filename=filename).origin

    assert origin is not None
    assert (origin.filename, origin.mimetype) == (filename, mimetype)


def test_without_a_source_hash_there_is_no_origin():
    assert document_of(meeting(), source_sha256=None).origin is None
