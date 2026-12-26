---
title: "Audio Processor - Technical Specification"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Document the technical architecture and implementation details."
tags:
  - planning
  - architecture
component: Development-Tools
source: "/plan command generation"
---

> **Status**: Approved | **Version**: 1.2 | **Updated**: 2026-12-25
> **How to read this**: This page describes the design as the code has it, and marks targets as targets. Code that exists
> is not the same as behaviour that has been seen: the
> [Level 1 page](../architecture/diagrams/level-1/index.md#what-has-been-seen-working) says what has been seen working.
> Calls to the real vendors are on record only for a synthetic one-minute clip
> ([ADR-005](./adr/adr-005-asr-provider-strategy.md)).

## TL;DR

FastAPI-based async audio processing service that sends one lossless copy of each recording to a speech-to-text vendor
(Deepgram Nova-3 by default, ElevenLabs Scribe v3 by choice), with ARQ and Redis for job management, FFmpeg for media
handling, and Docling DOM for pipeline-compatible output. Python 3.11 to 3.13 with UV, Ruff, BasedPyright, and pytest.

## 1. Technology Stack

### Core

- **Language**: Python 3.11 to 3.13
- **Package Manager**: UV
- **Framework**: FastAPI 0.133 or later (async API server)
- **CLI**: Click (command-line interface)

### Code Quality

- **Linter**: Ruff (PyStrict-aligned rules, 88-char line length)
- **Type Checker**: BasedPyright (strict mode)
- **Formatter**: Ruff format
- **Testing**: pytest 9.x with pytest-asyncio

### External Services

- **ASR Engine**: Deepgram Nova-3 or ElevenLabs Scribe v3 over plain HTTP (`httpx`), no vendor SDK - See [ADR-005](./adr/adr-005-asr-provider-strategy.md)
- **Queue**: Redis 7.x + ARQ 0.28 (job management) - See [ADR-011](./adr/adr-011-arq-as-the-job-queue.md)
- **Outputs**: `docling-core` for the Docling document, Jinja2 for the HTML transcript

### Audio Processing Stack

- **Media Handling**: FFmpeg and ffprobe, called directly. One FLAC file, 16 kHz mono by default, covering the full
  timeline
- **Quality Assessment** (numpy and soundfile, read in small blocks):
  - SNR (Signal-to-Noise Ratio) calculation
  - Silence ratio detection
  - Clipping detection
  - Composite quality scoring
- **Not used**: silence cutting (VAD), loudness changes, librosa, pydub, ffmpeg-python

See [ADR-006](./adr/adr-006-minimal-audio-conditioning.md), which supersedes the preprocessing pipeline in ADR-002.

### Infrastructure

- **CI/CD**: GitHub Actions (linting, testing, security scans)
- **Container**: Docker (multi-stage build, non-root user)
- **Deployment**: Docker Compose (service orchestration)

## 2. Architecture

### Pattern

**Async Queue-Based Microservice** - FastAPI frontend receives requests, ARQ workers process jobs asynchronously, Redis manages state.

### Component Diagram

```text
┌─────────────────────────────────────────────────────────────┐
│                      FASTAPI APPLICATION                    │
├────────────────┬────────────────┬───────────────────────────┤
│  POST /process │  GET /status   │  GET /results, /artifacts │
│  (check, queue)│  (tracking)    │  (read)                   │
└───────┬────────┴────────┬───────┴────────┬──────────────────┘
        │                 │                │
        ▼                 ▼                ▼
┌─────────────────────────────────────────────────────────────┐
│                     REDIS (State + Queue)                   │
│  • Job Queue (ARQ)   • Job Records     • Progress           │
└────────────────────────────┬────────────────────────────────┘
                             │
                             ▼
┌─────────────────────────────────────────────────────────────┐
│                      ARQ WORKER PROCESS                     │
│        stages in jobs/pipeline.py, also used by the CLI     │
│  ┌──────────┐  ┌──────────┐  ┌──────────────────────────┐   │
│  │Prepare   │─►│Check     │─►│Transcribe: reuse, or call│   │
│  │(FFmpeg)  │  │quality   │  │once, save, then parse    │   │
│  └──────────┘  └──────────┘  └────────────┬─────────────┘   │
│                                           ▼                 │
│                 ┌──────────┐  ┌──────────────────────────┐  │
│                 │Write     │◄─│Cross-check, when asked   │  │
│                 │files     │  │                          │  │
│                 └──────────┘  └──────────────────────────┘  │
└─────────────────────────────────────────────────────────────┘
```

### Component Responsibilities

| Component | Where | Purpose |
| --- | --- | --- |
| **FastAPI app** | `api/` | Authentication, upload checks, job submission, status and downloads |
| **Pipeline** | `jobs/pipeline.py` | The stages, run by the worker and by the command line within a time budget |
| **AudioConverter** | `services/audio_converter.py` | Probing and conversion with FFmpeg. No splitting |
| **QualityAssessor** | `services/quality_assessor.py` | Signal-to-noise, silence, clipping, quality score and warnings |
| **ASR providers** | `asr/` | One HTTP request per attempt; the response is saved before it is parsed ([ADR-007](./adr/adr-007-raw-responses-and-billed-calls.md)) |
| **Output builders** | `services/transcript_formatter.py`, `dom_builder.py` and others | Speaker turns in time order, rendered as eight files ([ADR-009](./adr/adr-009-turn-ordered-dom-and-transcript-metadata.md)) |
| **Artifact store** | `core/artifact_store.py` | One folder per job under `ARTIFACT_DIR` |
| **Callback sender** | `services/callbacks.py` | Posts state changes to an allowed address |
| **ARQ worker** | `jobs/worker.py` | Job execution, retry only where safe, housekeeping |

## 3. Data Model

The models are in `core/models.py`. The ones that carry a job's data:

| Model | Holds |
| --- | --- |
| `PreparedAudio` | The FLAC file sent to the vendor: path, hash, duration, sample rate, channels, size |
| `AudioQualityMetrics` | `snr_db`, `silence_ratio`, `clipping_ratio`, levels, `quality_score`, `quality_level`, `warnings` |
| `Word` | Text, start and end in seconds, `confidence` and `speaker` (either may be unknown) |
| `Utterance` | `id`, `speaker`, start, end, text, `confidence`, its words, and `kind` (speech or audio event) |
| `Speaker` | `id`, `label`, `total_duration`, `utterance_count` |
| `TranscriptionResult` | Transcript text, utterances, speakers, words, `summary`, and `TranscriptionMetadata` (vendor, model, language, cost) |
| `JobResult` | What the job record keeps: transcription facts, quality, file names, cross-check |

An unknown speaker is stored as none, never guessed. A job record is a Redis hash holding the job's input, status,
progress, result or error, and times; it holds no transcript text. `JobStatus` is one of `pending`, `queued`,
`preprocessing`, `transcribing`, `postprocessing`, `completed` or `failed`
([ADR-004](./adr/adr-004-job-lifecycle-state-machine.md)).

## 4. API Specification

The [API reference](../api-reference.md) lists every field, state and code. This section records the shape.

### Endpoints

| Method | Path | Purpose | Auth |
| -------- | ------ | --------- | ------ |
| POST | /api/v1/process | Submit audio/video for processing | API key |
| GET | /api/v1/status/{job_id} | Get job status and progress | API key |
| GET | /api/v1/results/{job_id} | Get completed results | API key |
| GET | /api/v1/artifacts/{job_id}/{artifact_name} | Download one output file | API key |
| GET | /health | Health check | No |
| GET | / | Title, version and documentation path | No |

The API key goes in the `X-API-Key` header and is checked when `AUTH_REQUIRED=true`. A cancel endpoint was planned here and
does not exist.

### Request/Response Format

**POST /api/v1/process** (multipart/form-data):

| Field | Default | Meaning |
| --- | --- | --- |
| `file` | required | The audio or video file |
| `enable_diarization` | `true` | Label the speakers |
| `enable_summarization` | `false` | Ask the vendor for a summary (Deepgram, English; see [ADR-005](./adr/adr-005-asr-provider-strategy.md)) |
| `language` | `ASR_LANGUAGE` (`en`) | Language code, or `multi` |
| `provider` | `ASR_PROVIDER` (`deepgram`) | `deepgram` or `elevenlabs` |
| `keyterms` | none | Names and jargon to expect. May be repeated |
| `document_id` | the job id | Ingest's identifier of the document, a UUID |
| `trace_id` | the job id | Identifier of the pipeline run, a UUID |
| `callback_url` | none | Receives a POST at each state change; only hosts the operator allows ([ADR-012](./adr/adr-012-pipeline-connection-command-line-and-cross-check.md)) |
| `cross_check` | `false` | Also ask the second vendor and list the differences in `review.json` ([ADR-010](./adr/adr-010-human-review-aids.md)) |

The server creates the job id. Job priority is not supported.

**Response** (202 Accepted):

```json
{
  "job_id": "0f8b6c1e-2a4d-4b7e-9d3f-5c6a7b8e9f10",
  "status": "queued",
  "status_url": "http://localhost:8000/api/v1/status/0f8b6c1e-2a4d-4b7e-9d3f-5c6a7b8e9f10",
  "message": "Audio file queued for processing. Duration: 62.0s"
}
```

**GET /api/v1/results/{job_id}** (200 OK) returns `job_id`, `status`, `document_id`, `trace_id`, `processing`,
`transcription`, `quality`, `artifacts` (one URL per file), `cross_check` and `result`.

## 5. CLI Specification

### Commands

The `status` command described in version 1.0 of this page was never built.

| Command | Purpose |
| --------- | --------- |
| `audio_processor process FILE -o DIR` | Process one local file without Redis |
| `audio_processor config` | Show project name, version, debug flag and log level |
| `audio_processor hello` | A greeting left over from the project template |

`process` takes `--provider`, `--keyterm`, `--language`, `--summary` and `--cross-check`. A rerun into the same
directory does not pay again, and another recording or other options are refused; adding `--cross-check` is accepted,
and pays the second vendor unless its answer is already saved. Exit status is 0, 1 for a failure, 2 for wrong usage, or
3 when the transcript was written but the cross-check could not be done
([ADR-012](./adr/adr-012-pipeline-connection-command-line-and-cross-check.md)).

## 6. Security

### Authentication

**API key** in the `X-API-Key` header, required when `AUTH_REQUIRED=true`. It is off by default, for local development.
`RATE_LIMIT_ENABLED=true` limits uploads per key, or per client address without authentication. It is off by default.

### Authorization

**None (MVP)** - Single-tenant deployment. Future: RBAC for multi-tenant scenarios.

### Data Protection

- **At Rest**: The uploaded file is deleted when its job completes or fails
  ([ADR-004](./adr/adr-004-job-lifecycle-state-machine.md) as amended). Transcripts and raw vendor responses stay in the
  job's folder on disk
- **In Transit**: The default vendor addresses are `https`. The API itself serves plain HTTP
- **Outside Vendor**: All audio is sent to the chosen vendor. There is no local option
- **Sensitive Data**: Keys come from the environment or `.env` and are kept out of logs and job records
- **Callbacks**: Only hosts the operator lists, over `https` unless allowed otherwise, with a shared secret

### Input Validation

- File type verification (by reading the file with ffprobe, not by extension), against a fixed list of containers, with
  FFmpeg limited to local files and audio and video decoders
- File size limit enforcement (500 MB by default)
- Duration between 1 second and 4 hours by default

## 7. Error Handling

### Strategy

**Fail fast, retry only where it cannot cost twice** - Validate early, fail explicitly, log all failures. The retry table is in [ADR-007](./adr/adr-007-raw-responses-and-billed-calls.md).

### Error Codes

| Code | HTTP | Meaning |
| ------ | --------- | ------------- |
| `INVALID_FILE_TYPE` | 400 | Not a supported audio or video file |
| `FILE_TOO_LARGE` | 413 | Over the size limit |
| `FILE_TOO_SHORT` | 422 | Shorter than the minimum length |
| `QUALITY_TOO_LOW` | 422 | Silent audio, stopped before a paid call |
| `NO_SPEECH` | 422 | The vendor found no speech |
| `ASR_NOT_CONFIGURED` | 503 | No API key for the chosen vendor |
| `ASR_AUTH_ERROR` | 502 | The vendor rejected our API key |
| `ASR_ERROR` | 502 | The vendor returned an error |
| `ASR_TIMEOUT` | 504 | The vendor did not answer in time |
| `TRANSCRIPT_PARSE_ERROR` | 502 | The saved response could not be read. A re-run is free |
| `OUTCOME_UNKNOWN` | 502 | A paid call was started and no answer was saved. A person decides what to do |
| `INTERNAL_ERROR` | 500 | Unexpected failure |

A code found by the worker is recorded on the job. The HTTP status in this table applies when a request itself fails with
the code; asking for the results of a failed job answers 400 with the job's code.

Callbacks to Ingest use the contract's names `DEEPGRAM_ERROR` and `DEEPGRAM_TIMEOUT` when the vendor is Deepgram. The full
mapping of states and codes, the `X-Callback-Secret` header and the delivery rules are in
[ADR-012](./adr/adr-012-pipeline-connection-command-line-and-cross-check.md). A refused `callback_url` is answered with 422
and `CALLBACKS_DISABLED` or `CALLBACK_URL_NOT_ALLOWED`.

### Logging

- **Format**: Structured (structlog), written as JSON when `JSON_LOGS=true`
- **Level**: `LOG_LEVEL`, `INFO` by default
- **Sensitive**: Never log API keys, file contents, or user data
- **Correlation**: The service's own log entries made while a job runs carry its `job_id`

## 8. Performance Requirements

These are targets. Only the memory of the quality check has been measured.

| Metric | Target | Measurement |
| -------- | -------- | ------------- |
| **Processing Speed** | < 0.2x real-time | Not measured on a recording of realistic length |
| **API Response Time** | < 200ms (submit), < 50ms (status) | Not measured |
| **Throughput** | 2 concurrent jobs per worker to begin with (`WORKER_MAX_JOBS`) | Not load tested |
| **Memory** | Quality check < 150 MB for any file length; < 2GB per worker | The plan records about 134 MB for the quality check of a four hour file; the worker is not measured |
| **Cost** | < $0.50 per hour audio | List prices in the code are about $0.26 (Deepgram) and $0.20 (ElevenLabs) per hour, before extras; compute not measured |

## 9. Testing Strategy

### Coverage Target

- **Minimum**: 80% overall, enforced
- **Critical paths**: aim for full coverage of the vendor calls, DOM mapping and quality assessment; not enforced

### Test Types

- **Unit**: Component isolation, without faking interfaces we do not own
  - Vendor clients (real client code against a fake HTTP transport, with recorded vendor responses)
  - Output builders (test mapping logic)
  - QualityAssessor (test SNR calculations)
  - AudioConverter (real FFmpeg on small generated files)

- **Integration**: Real Redis, worker and FFmpeg, with a small local server in place of the vendor
  - Queue and job lifecycle, including restarts and timeouts
  - The full path from upload to finished files

- **Live**: No automated test calls a real vendor. The tests read responses that both vendors returned for a short
  synthetic meeting ([ADR-005](./adr/adr-005-asr-provider-strategy.md) records that live check)

## Related Documents

- [Project Plan](./PROJECT-PLAN.md): Status, work packages and open decisions
- [Project Vision](./project-vision.md): Overall goals and constraints
- [Architecture Decisions](./adr/README.md): ADR-001 to ADR-012
