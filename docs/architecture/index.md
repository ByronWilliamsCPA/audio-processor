---
schema_type: common
title: "Architecture Overview"
status: published
owner: core-maintainer
purpose: "Canonical home for architecture reference material: ADRs, system diagrams, and component descriptions."
tags:
  - architecture
  - documentation
---

This directory is the canonical home for architecture reference material:
Architecture Decision Records (ADRs), system diagrams, and component
descriptions.

## Architecture Decision Records

ADRs for this project live in two locations:

| Location | Contents |
|----------|----------|
| [`docs/planning/adr/`](../planning/adr/README.md) | All accepted and superseded ADRs, with an index |
| [`docs/ADRs/`](../ADRs/README.md) | Template carried in from the project template |

The [ADR index](../planning/adr/README.md) lists every record and its status. The ones that shape the system most:

- [ADR-005](../planning/adr/adr-005-asr-provider-strategy.md): Deepgram Nova-3
  by default, ElevenLabs Scribe v3 by choice, called over plain HTTP.
- [ADR-006](../planning/adr/adr-006-minimal-audio-conditioning.md): one lossless
  copy of the full recording. No silence cutting or loudness change.
- [ADR-007](../planning/adr/adr-007-raw-responses-and-billed-calls.md): save the
  paid response first, and never pay twice by accident.
- [ADR-009](../planning/adr/adr-009-turn-ordered-dom-and-transcript-metadata.md):
  the files handed to Unify.
- [ADR-012](../planning/adr/adr-012-pipeline-connection-command-line-and-cross-check.md):
  pipeline ids, callbacks, the command line and the cross-check.

ADR-001 and ADR-002 are superseded and kept as history.

## Adding a New ADR

1. Copy the style of a recent record, such as ADR-006.
2. Name the file `adr-NNN-short-title.md` and place it in `docs/planning/adr/`.
3. Add a row to the [ADR index](../planning/adr/README.md).
4. If it replaces an older record, mark that record as superseded and keep its
   text.

## System Context

The audio processor is a pipeline service. By design it:

1. Accepts audio and video files through an API endpoint, or one local file
   through the command line.
2. Checks the file and makes one 16 kHz mono FLAC copy (ADR-006).
3. Sends that copy to a speech-to-text vendor and saves the response (ADR-005,
   ADR-007).
4. Writes the transcript files and a Docling document for the rest of the
   pipeline (ADR-009).

These steps have run with stand-ins for the vendors, and with the real vendors on
a synthetic one-minute clip only. The
[Level 1 page](diagrams/level-1/index.md) shows the components and what has been
seen working, and [PROJECT-PLAN.md](../planning/PROJECT-PLAN.md) tracks the work.

For detailed component specifications, see
[`docs/planning/tech-spec.md`](../planning/tech-spec.md).
