---
title: "Overview"
schema_type: common
status: published
owner: core-maintainer
purpose: "What Audio Processor takes in, what it writes and what it does not do."
tags:
  - guide
  - overview
---

Audio Processor is Prepare-Audio, the audio track of the Foundry RAG pipeline. It takes a recording of a meeting, as
audio or video, and writes a draft transcript with numbered speakers, subtitles, a web page, a Docling document and the
`TranscriptMetadata.json` record that the next stage, Unify, is meant to read.

## What it does

1. Checks the upload: size, length, and that FFmpeg reads it as one of the accepted containers.
2. Converts the first audio stream to one FLAC file that keeps the recording's timeline.
3. Measures signal, silence and clipping, and stops on a silent file before anything is paid for.
4. Sends the audio once to Deepgram or ElevenLabs, and saves the response before reading it.
5. Writes eight files, including a list of places a person should listen to.

Chosen per upload: speaker labels (on unless turned off), a summary (Deepgram, English), key terms, a second-vendor
cross-check and status callbacks.

## What it does not do

- It does not claim accuracy. Nothing has been measured against a checked transcript.
- It does not name speakers or edit what the vendor heard.
- It does not remove silence, noise or filler from the audio.
- It does not use object storage. Files go to local folders, and the service keeps job records in Redis.
- It does not chunk, embed or search. Those belong to later stages.

## How far it is proven

The service and the command line were run against a local stand-in vendor answering with recorded responses, and
against Deepgram and ElevenLabs for a synthetic one-minute meeting only
([ADR-005](../planning/adr/adr-005-asr-provider-strategy.md)). No real meeting has been transcribed with it. Neither
Ingest nor Unify has been connected to it. The [plan](../planning/PROJECT-PLAN.md) records the state of each part.

## Where to go next

- [Usage](usage.md): run it
- [Configuration](configuration.md): settings
- [API reference](../api-reference.md): endpoints, fields, codes
- [Level 1 architecture](../architecture/diagrams/level-1/index.md): components and flow
