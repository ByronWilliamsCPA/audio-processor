---
title: "ADR-009: Turn-Ordered Docling DOM and TranscriptMetadata.json"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Define the files this stage hands to Unify and how the transcript is laid out inside them."
tags:
  - adr
  - architecture
  - integration
component: Development-Tools
source: "ASR lessons review 2026-12-25"
---

> **Status**: Accepted
> **Date**: 2026-12-25
> **Supersedes**: The output format chosen in [ADR-001](./adr-001-initial-architecture.md), and the "Docling DOM as
> Unified Output Format" entry in the December 2025 PROJECT-PLAN.md, which called itself ADR-003 but never had a file
> **Relates to**: [ADR-005](./adr-005-asr-provider-strategy.md), [ADR-010](./adr-010-human-review-aids.md)

## Context

The next stage, Unify, expects one file from this service: `TranscriptMetadata.json`, with a Docling document (the
"DOM") inside it. A later stage, Chunk, cuts that document into passages for search. The contract is
`prepare-audio-unify-contract.md` in
[image-preprocessing-detector](https://github.com/williaby/image-preprocessing-detector).

- **Nothing writes `TranscriptMetadata.json`.** Asking for it returns "Unknown artifact".
- **The document is grouped by speaker, not by time.** In one sample, two remarks by the same person 62 minutes apart
  landed in one passage, next to each other.
- **Internal data leaks into the text.** Docling prints our custom fields (ids, milliseconds, confidence, `#t=` links)
  as if they were words. In a synthetic two-hour meeting they made up 59 percent of the passage text.
- **Text output is one line per fragment**, because nothing joins the pieces of one person's turn.
- **With speaker labels switched off, every output file was lost** and the job still said "completed".

The review compared three layouts on that synthetic meeting. The figures show relative effect only.

| Layout | Passages | Median length | Longest time span in one passage |
| --- | --- | --- | --- |
| Grouped by speaker (today) | 111 | not recorded | 4,145 seconds |
| One heading per turn (the contract, read literally) | 205 | 58 tokens | not recorded |
| Turns in time order under 10-minute headings | 74 | 369 tokens | 116 seconds |

## Decision

1. **One function joins fragments into turns**, and the text files, the HTML page and the document all use it. A turn is
   speech by one speaker with gaps of at most 3.0 seconds and a length of at most 60 seconds.
2. **The document is in time order.** It has one level-1 heading per 10-minute block, one group per turn, and text items
   inside the group.
3. **Timing goes in Docling's own field, `TrackSource`** (start, end, voice, identifier). It survives a save and reload
   and does not enter the text. Text items carry no custom fields. Other details sit on the turn group.
4. **A summary, when there is one, comes first** under its own heading, marked as machine generated. It is never mixed
   into the word-for-word files.
5. **Subtitles use short cues** (2 lines, 42 characters, 7 seconds at most), not turns. Text in WebVTT files is escaped.
6. **`TranscriptMetadata.json` carries every field the contract requires**, plus a few additions: a schema version, the
   program that made it, the review status, and a vendor-neutral `asr_metadata` block. `deepgram_metadata` is still
   written, with the same values, until the contract is changed.
7. **Ids are stable.** Speech segments are numbered in time order (`utt-00001`), so reading the same response twice
   gives the same ids. Speakers are `speaker_0`, `speaker_1`, and so on.
8. **`speech_ratio` is worked out from word timings**, and the output names the method. Its old source, the silence
   detector, is gone (ADR-006).

### Where this differs from the contract

- **Speaker turns.** The contract calls a turn a `SectionItem`. Docling has no class of that name. We write a group
  under a time-block heading, because one heading per turn gives very short passages.
- **Timing, confidence and link.** The contract puts them on each `TextItem`. We put timing in `TrackSource` and the
  rest on the group and in the JSON, because custom fields on text items leak into the text.
- **`speaker_id` and `confidence`.** The contract says they are always present. We write null when the vendor gave none,
  because a guess would be wrong data.

These are requested as contract changes in [PROJECT-PLAN.md](../PROJECT-PLAN.md).

## Alternatives considered

- **Follow the contract word for word.** It gives 95 of 205 passages under 50 tokens, and the text still leaks.
- **Keep the speaker grouping and sort later.** The order of a conversation is lost before anyone can sort it.
- **Ask each consumer to filter out our fields.** Every consumer would have to know about them. The leak is ours to fix.
- **Wait until Unify is built.** Unify is still scaffolding, so changing the format now costs the least.

## Consequences

- A change to the output shape needs a new schema version.
- `docling-core` must be at least 2.70.0. Older releases refuse the document or lack `TrackSource`. The Unify design
  still says 2.3.0.
- No consumer has read this output yet. The shape is tested only with Docling's own tools.
- Sending the file to object storage and sending callbacks are separate work (WP7 in the plan).

## Validation

- A test runs Docling's chunker on the document and finds no id, millisecond value, confidence or `#t=` in the text.
- Passages come out in time order, and each keeps its start, end and voice.
- The document and `TranscriptMetadata.json` reload without loss.
- Every output file is produced for a recording with no speaker labels.
- Docling's own WebVTT parser accepts the subtitle file, including text that contains `&`, `<` and `-->`.
