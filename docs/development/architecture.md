---
title: "Architecture"
schema_type: common
status: published
owner: core-maintainer
purpose: "Architecture documentation for Audio Processor."
tags:
  - development
  - architecture
---

This page is a map of the source tree. The components and the data flow are on the
[Level 1 page](../architecture/diagrams/level-1/index.md).

## Project Structure

```text
audio-processor/
├── src/audio_processor/
│   ├── api/          # FastAPI application, routes, errors, authentication, upload guard
│   ├── asr/          # Deepgram and ElevenLabs over httpx, saved responses, key terms
│   ├── contracts/    # TranscriptMetadata model
│   ├── core/         # Settings, job store, models, error codes, files, redaction
│   ├── jobs/         # Pipeline stages, ARQ worker, deadlines, housekeeping, local runs
│   ├── middleware/   # Empty package
│   ├── services/     # Audio preparation, quality, transcript files, callbacks
│   ├── utils/        # Logging
│   └── cli.py        # Command line
├── tests/            # Test suite
├── docs/             # Documentation
└── pyproject.toml    # Project configuration
```

## Design Principles

- **Types**: BasedPyright checks `src/` in strict mode.
- **Logging**: structlog; set `JSON_LOGS=true` for JSON lines.
- **Configuration**: Pydantic Settings, read from the environment and `.env`.
- **Command line**: Click.
- **One pipeline**: the worker and the command line run the same stages (`jobs/pipeline.py`).

## Dependencies

See `pyproject.toml` for the complete dependency list.

## Architecture Decision Records

See the [decision records](../planning/adr/README.md).
