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

> **Status**: Approved | **Version**: 1.1 | **Updated**: 2026-12-25
> **How to read this**: This page describes the target design. Statements that later decisions replaced were corrected on
> 2026-12-25 and point to the decision record. The status table in [PROJECT-PLAN.md](./PROJECT-PLAN.md) says what is
> built. Work package 8 will bring the rest of this page in line with the code.

## TL;DR

FastAPI-based async audio processing service that sends one lossless copy of each recording to a speech-to-text vendor (Deepgram Nova-3 by default, ElevenLabs Scribe v3 by choice), with ARQ and Redis for job management, FFmpeg for media handling, and Docling DOM for pipeline-compatible output. Python 3.12 with UV, Ruff, BasedPyright, and pytest.

## 1. Technology Stack

### Core

- **Language**: Python 3.12
- **Package Manager**: UV
- **Framework**: FastAPI 0.109+ (async API server)
- **CLI**: Click (command-line interface)

### Code Quality

- **Linter**: Ruff (PyStrict-aligned rules, 88-char line length)
- **Type Checker**: BasedPyright (strict mode)
- **Formatter**: Ruff format
- **Testing**: pytest 9.x with pytest-asyncio

### External Services

- **ASR Engine**: Deepgram Nova-3 or ElevenLabs Scribe v3 over plain HTTP (`httpx`), no vendor SDK - See [ADR-005](./adr/adr-005-asr-provider-strategy.md)
- **Queue**: Redis 7.x + ARQ 0.28 (job management) - See [ADR-011](./adr/adr-011-arq-as-the-job-queue.md)

### Audio Processing Stack

- **Media Handling**: FFmpeg and ffprobe, called directly. One FLAC file, 16 kHz mono, covering the full timeline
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
├────────────────┬────────────────┬──────────────────────────┤
│  POST /process │  GET /status   │  GET /results            │
│  (ingest)      │  (tracking)    │  (artifacts)             │
└───────┬────────┴────────┬───────┴────────┬─────────────────┘
        │                 │                │
        ▼                 ▼                ▼
┌─────────────────────────────────────────────────────────────┐
│                     REDIS (State + Queue)                   │
│  • Job Queue (ARQ)   • Status Store    • Progress Tracking  │
└────────────────────────────┬────────────────────────────────┘
                             │
                             ▼
┌─────────────────────────────────────────────────────────────┐
│                      ARQ WORKER PROCESS                     │
│  ┌──────────────────────────────────────────────────────┐   │
│  │              AudioProcessor Orchestrator             │   │
│  │  ┌────────┐  ┌──────────┐  ┌────────────┐           │   │
│  │  │Validate│─►│Prepare   │─►│Quality     │           │   │
│  │  │File    │  │(FFmpeg)  │  │Assessment  │           │   │
│  │  └────────┘  └──────────┘  └──────┬─────┘           │   │
│  │                                    │                 │   │
│  │                                    ▼                 │   │
│  │  ┌────────┐  ┌──────────┐  ┌────────────┐           │   │
│  │  │Build   │◄─│Save, then│◄─│Vendor      │           │   │
│  │  │Outputs │  │Parse     │  │API Call    │           │   │
│  │  └────────┘  └──────────┘  └────────────┘           │   │
│  └──────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
```

### Component Responsibilities

| Component | Purpose | Key Functions |
| ----------- | --------- | --------------- |
| **FastAPI App** | HTTP API server | Request validation, job submission, status queries |
| **Pipeline** | Processing orchestrator | Runs the stages in order, with time limits, progress tracking and error handling |
| **QualityAssessor** | Audio analysis | SNR calculation, silence/clipping detection, quality scoring, warning generation |
| **ASR providers** | Vendor API integration | One paid HTTP request per call; the response is saved before it is parsed ([ADR-007](./adr/adr-007-raw-responses-and-billed-calls.md)) |
| **AudioConverter** | Media manipulation | FFmpeg wrapper for extraction and conversion. No splitting |
| **DOMBuilder** | Output formatting | Speaker turns in time order as Docling groups and text items ([ADR-009](./adr/adr-009-turn-ordered-dom-and-transcript-metadata.md)) |
| **ARQ Worker** | Background processing | Async job execution, retry only where safe, status updates |

## 3. Data Model

### Core Entities

```python
# AudioFile (Input)
class AudioFile:
    filename: str
    file_hash: str          # SHA-256
    size_bytes: int
    mime_type: str
    format: AudioFormat     # Enum: mp3, wav, m4a, flac, ogg, etc.

# AudioProperties (Metadata)
class AudioProperties:
    duration_ms: int
    sample_rate: int
    channels: int
    bit_depth: int | None
    bitrate_kbps: int | None

# AudioQuality (Assessment)
class AudioQuality:
    snr_db: float                # Signal-to-noise ratio
    silence_ratio: float         # 0.0-1.0
    clipping_ratio: float        # 0.0-1.0
    quality_score: float         # 0.0-1.0 (composite)
    warnings: list[str]

# Speaker (Diarization Result)
class Speaker:
    id: str                      # speaker_0, speaker_1, ...
    label: str                   # Speaker 1, Speaker 2, ...
    duration_ms: int
    utterance_count: int
    word_count: int
    confidence_mean: float | None

# Utterance (Transcription Segment)
class Utterance:
    id: str                      # utt-00001, in time order
    speaker_id: str | None       # None means unknown, never guessed
    text: str
    start_ms: int
    end_ms: int
    confidence: float | None     # the vendor's own score
    words: list[Word]

# Job (Processing State)
class Job:
    job_id: str
    status: JobStatus            # Enum: pending, queued, preprocessing, transcribing, postprocessing, completed, failed
    progress: JobProgress | None
    source_file: AudioFile
    created_at: datetime
    updated_at: datetime
    error: JobError | None
```

### Relationships

- Job → 1 AudioFile (source)
- AudioFile → 1 AudioProperties (metadata)
- AudioFile → 1 AudioQuality (assessment)
- Job → N Speakers (diarization results)
- Speaker → N Utterances (speech segments)
- Utterance → N Words (word-level transcription)

## 4. API Specification

### Endpoints

| Method | Path | Purpose | Auth |
| -------- | ------ | --------- | ------ |
| POST | /api/v1/process | Submit audio/video for processing | API key |
| GET | /api/v1/status/{job_id} | Get job status and progress | API key |
| GET | /api/v1/results/{job_id} | Get completed results | API key |
| GET | /api/v1/artifacts/{job_id}/{name} | Download specific artifact | API key |
| GET | /health | Health check | No |

The API key goes in the `X-API-Key` header and is checked when `AUTH_REQUIRED=true`. A cancel endpoint was planned here and
does not exist.

### Request/Response Format

**POST /api/v1/process** (multipart/form-data):

| Field | Default | Meaning |
| --- | --- | --- |
| `file` | required | The audio or video file |
| `enable_diarization` | `true` | Label the speakers |
| `enable_summarization` | `false` (target; see [ADR-005](./adr/adr-005-asr-provider-strategy.md)) | Ask the vendor for a summary |
| `language` | `en` | Language code |
| `keyterms` | none (target) | Names and jargon to expect. May be repeated |
| `document_id` | the job id | Ingest's identifier of the document, a UUID |
| `trace_id` | the job id | Identifier of the pipeline run, a UUID |
| `callback_url` | none | Receives a POST at each state change; only hosts the operator allows ([ADR-012](./adr/adr-012-pipeline-connection-command-line-and-cross-check.md)) |
| `cross_check` | `false` | Also ask the second vendor and list the differences in `review.json` ([ADR-010](./adr/adr-010-human-review-aids.md)) |

The server creates the job id. Priority and language detection are not supported.

**Response** (202 Accepted):

```json
{
  "job_id": "0f8b6c1e-2a4d-4b7e-9d3f-5c6a7b8e9f10",
  "status": "queued",
  "status_url": "/api/v1/status/0f8b6c1e-2a4d-4b7e-9d3f-5c6a7b8e9f10",
  "message": "Audio file accepted for processing"
}
```

**GET /api/v1/results/{job_id}** (200 OK):

```json
{
  "job_id": "0f8b6c1e-2a4d-4b7e-9d3f-5c6a7b8e9f10",
  "status": "completed",
  "processing": {
    "created_at": "2026-12-25T10:30:00Z",
    "completed_at": "2026-12-25T10:36:30Z"
  },
  "transcription": {
    "language": "en",
    "word_count": 8500,
    "speaker_count": 3,
    "duration_ms": 3600000
  },
  "quality": { "quality_level": "good" },
  "artifacts": {
    "docling_dom": "/api/v1/artifacts/0f8b6c1e-2a4d-4b7e-9d3f-5c6a7b8e9f10/docling_dom.json",
    "transcript_txt": "/api/v1/artifacts/0f8b6c1e-2a4d-4b7e-9d3f-5c6a7b8e9f10/transcript.txt"
  },
  "result": {}
}
```

## 5. CLI Specification

### Commands

The `status` command described in version 1.0 of this page was never built.

| Command | Purpose | State |
| --------- | --------- | --------- |
| `audio_processor config` | Show configuration | Exists |
| `audio_processor process FILE -o DIR` | Process one local file without Redis | Exists |

`process` takes `--provider`, `--keyterm`, `--language`, `--summary` and `--cross-check`. A rerun into the same directory
does not pay again, and another recording or other options are refused. Exit status is 0, 1 for a failure, or 3 when the
transcript was written but the cross-check could not be done
([ADR-012](./adr/adr-012-pipeline-connection-command-line-and-cross-check.md)).

## 6. Security

### Authentication

**API key** in the `X-API-Key` header, required when `AUTH_REQUIRED=true`. It is off by default, for local development.

### Authorization

**None (MVP)** - Single-tenant deployment. Future: RBAC for multi-tenant scenarios.

### Data Protection

- **At Rest**: The uploaded file is deleted when its job completes or fails
  ([ADR-004](./adr/adr-004-job-lifecycle-state-machine.md) as amended). Transcripts and raw vendor responses stay in the
  job's folder on disk
- **In Transit**: TLS for vendor API calls
- **Outside Vendor**: All audio is sent to the chosen vendor. There is no local option
- **Sensitive Data**: API keys stored in environment variables, never logged

### Input Validation

- File type verification (by reading the file with ffprobe, not by extension)
- File size limit enforcement (500 MB by default)
- Duration validation (>1 second minimum)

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

Callbacks to Ingest use the contract's names `DEEPGRAM_ERROR` and `DEEPGRAM_TIMEOUT` when the vendor is Deepgram. The full
mapping of states and codes, the `X-Callback-Secret` header and the delivery rules are in
[ADR-012](./adr/adr-012-pipeline-connection-command-line-and-cross-check.md). A refused `callback_url` is answered with 422
and `CALLBACKS_DISABLED` or `CALLBACK_URL_NOT_ALLOWED`.

### Logging

- **Format**: Structured JSON (structlog)
- **Levels**: DEBUG (development), INFO (production), WARNING, ERROR
- **Sensitive**: Never log API keys, file contents, or user data
- **Correlation**: Include `job_id` in all log entries for traceability

## 8. Performance Requirements

| Metric | Target | Measurement |
| -------- | -------- | ------------- |
| **Processing Speed** | < 0.2x real-time | End-to-end timing for 1-hour test file |
| **API Response Time** | < 200ms (submit), < 50ms (status) | 95th percentile |
| **Throughput** | 2 concurrent jobs per worker to begin with | Load testing with varied file sizes |
| **Memory** | Quality check < 150 MB for any file length; < 2GB per worker | Container resource monitoring |
| **Cost** | < $0.50 per hour audio | Vendor billing + compute costs |

## 9. Testing Strategy

### Coverage Target

- **Minimum**: 80% overall
- **Critical paths**: 100% (Deepgram integration, DOM mapping, quality assessment)

### Test Types

- **Unit**: Component isolation, without faking interfaces we do not own
  - Vendor clients (real client code against a fake HTTP transport, with recorded vendor responses)
  - Output builders (test mapping logic)
  - QualityAssessor (test SNR calculations)
  - AudioConverter (real FFmpeg on small generated files)

- **Integration**: Real Redis, worker and FFmpeg, with a small local server in place of the vendor
  - Queue and job lifecycle, including restarts and timeouts
  - The full path from upload to finished files

- **Live**: One real call per vendor, run by hand because it costs money

## Related Documents

- [Project Plan](./PROJECT-PLAN.md): Status, work packages and open decisions
- [Project Vision](./project-vision.md): Overall goals and constraints
- [Architecture Decisions](./adr/README.md): ADR-001 to ADR-011
