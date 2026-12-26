---
title: "Audio Processor"
schema_type: common
status: published
owner: core-maintainer
purpose: "Documentation home page for Audio Processor."
tags:
  - documentation
  - home
---

Audio Processor is Prepare-Audio, the audio track of the Foundry RAG pipeline. It takes a recording of a meeting, sends
it to Deepgram or ElevenLabs, and writes a draft transcript with numbered speakers, subtitles, a Docling document and
`TranscriptMetadata.json`.

It has been run against a local stand-in vendor that answers with recorded responses, and against Deepgram and
ElevenLabs for a synthetic one-minute meeting only
([ADR-005](planning/adr/adr-005-asr-provider-strategy.md)). No real meeting has been transcribed with it.

## Quick start

The package is not published on PyPI. Install it from a clone of the repository, with Python 3.11 to 3.13,
[UV](https://docs.astral.sh/uv/) and FFmpeg:

```bash
git clone https://github.com/ByronWilliamsCPA/audio-processor.git
cd audio-processor
uv sync --all-extras
cp .env.example .env    # then set DEEPGRAM_API_KEY, or ELEVENLABS_API_KEY with ASR_PROVIDER=elevenlabs
uv run audio_processor process meeting.mp3 --output-dir meeting-transcript
```

[Usage](guides/usage.md) covers the HTTP service and Docker Compose.

## Documentation

- [User guide](guides/overview.md): what it does, how to run and configure it
- [API reference](api-reference.md): endpoints, fields, error codes, callbacks, command line
- [Architecture](architecture/diagrams/level-1/index.md): components and data flow
- [Development](development/setup.md): setup, tests, code quality
- [Project](project/roadmap.md): plan and changelog

## License

This project is licensed under the MIT License; see [License](project/license.md).
