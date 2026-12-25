---
title: "Level 1: Prepare-Audio Architecture"
schema_type: common
status: published
owner: core-maintainer
purpose: "Component view of Prepare-Audio as implemented, with built, built-not-wired, and not-built status."
tags:
  - architecture
  - pipeline
---

Level 1 shows the components inside Prepare-Audio (`audio-processor`), taken from the code in `src/audio_processor/`.
Context is on [Level 0](../level-0/index.md). Status below describes the code, not the plans.

## Components

```mermaid
flowchart LR
    CLIENT["Caller<br/>(Ingest, or any client)"]
    subgraph svc["audio-processor"]
        API["FastAPI API<br/>api/routes.py<br/>X-API-Key, rate limit"]
        WORKER["ARQ worker<br/>jobs/worker.py<br/>jobs/audio_tasks.py"]
        CONV["AudioConverter<br/>FFmpeg"]
        QA["QualityAssessor"]
        DG["DeepgramClient"]
        ART["ArtifactGenerator<br/>TranscriptFormatter, DOMBuilder"]
        UNWIRED["AudioConditioner, VADProcessor<br/>(not called)"]
    end
    REDIS[("Redis<br/>ARQ queue + job store")]
    DEEPGRAM["Deepgram API"]
    CLIENT -- "POST /api/v1/process" --> API
    CLIENT -- "GET status, results, artifacts" --> API
    API -- "job record, enqueue" --> REDIS
    REDIS -- "job" --> WORKER
    WORKER --> CONV --> QA --> DG
    DG -- "audio" --> DEEPGRAM
    DG --> ART
    WORKER -- "status, result, artifacts" --> REDIS
    API -- "read" --> REDIS
```

## Data flow

1. `POST /api/v1/process` takes a multipart upload (`file`, `enable_diarization`, `enable_summarization`, `language`,
   `document_id`, `trace_id`, `callback_url`, `cross_check`, and others). The API streams it to a temp file, validates it
   with `AudioConverter.validate_file`, stores a job record in Redis, and returns 202 with a job ID. When `auth_required`
   is true, every route under `/api/v1` requires an `X-API-Key` header.
2. The ARQ worker (`process_audio_job`) converts the audio with FFmpeg, runs `QualityAssessor`, and transcribes with
   Deepgram (skipped with a warning if no API key is configured).
3. When transcription returns a result, the worker attempts to generate the artifacts through `ArtifactGenerator`:
   `docling_dom.json`, `transcript.txt`, `transcript_simple.txt`, `transcript.srt`, and `transcript.vtt`.
   `TranscriptFormatter` and `DOMBuilder` are reached through `ArtifactGenerator`.
4. State and result are written to the Redis job store, along with any generated artifact text. Clients poll
   `GET /api/v1/status/{job_id}`, then read `GET /api/v1/results/{job_id}` and `GET /api/v1/artifacts/{job_id}/{artifact_name}`.
5. For a job with a `callback_url`, each state change is also posted to it (`services/callbacks.py`,
   [ADR-012](../../../planning/adr/adr-012-pipeline-connection-command-line-and-cross-check.md)). Only hosts the operator
   lists are allowed.
6. `audio_processor process` runs the same stages on one local file, without the API or Redis.

## Inputs and outputs

| Direction | Today (code) | Pipeline contract |
| --- | --- | --- |
| Input | HTTP multipart upload | Audio or video from `{trace_id}/00-source/` in object storage |
| Output | `TranscriptMetadata.json`, Docling DOM and transcript files, served over HTTP | `TranscriptMetadata.json` in `{trace_id}/02-transcribed/`, with `source_track: "audio"` and the pre-assembled DOM |
| Status | Polling endpoints, and a callback when the job names an allowed `callback_url` | Callback to Ingest |

Contracts: `ingest-prepare-audio-contract.md` and `prepare-audio-unify-contract.md` in
[image-preprocessing-detector](https://github.com/williaby/image-preprocessing-detector) under
`docs/development/RAG Pipeline/`.

## Interface-contract mismatch (noted, not fixed here)

- The Ingest contract expects Prepare-Audio to call back to a `rag-processor` route
  `/api/v1/jobs/{trace_id}/status`. `rag-processor` did not have that route when this page was first written. The
  service now sends the contract's body to whatever allowed `callback_url` the job names.
- The service reads uploads over HTTP and keeps files on its own disk. It does not read from `00-source/` or write
  `02-transcribed/`; object storage waits for the owner to choose one.

## Status

| Component | Status | Evidence |
| --- | --- | --- |
| API with X-API-Key auth, rate limit, upload cap | Built | `api/routes.py`, `api/security.py` |
| ARQ worker and Redis job store | Built | `jobs/`, `core/job_store.py` |
| FFmpeg conversion, quality assessment | Built | called in `jobs/audio_tasks.py` |
| Deepgram transcription with diarization | Built | `services/deepgram_client.py` |
| Transcript formats and Docling DOM | Built | via `ArtifactGenerator` |
| `AudioConditioner`, `VADProcessor` | Built, not wired | no callers in `src/`; ADR-002 expects them before ASR (audit ARCH-03) |
| `callback_url` delivery, `document_id`, `trace_id` | Built | `services/callbacks.py`, ADR-012 |
| `TranscriptMetadata.json` | Built | written with the other artifacts (ADR-009) |
| Command line for one local file | Built | `audio_processor process`, `jobs/local.py` |
| Second-vendor cross-check | Built, off by default | `cross_check`, findings in `review.json` |
| Object storage I/O (`00-source/`, `02-transcribed/`) | Not built | no storage client in `src/` |

The audit in `docs/audit/2026-05-29/00-final-report.md` lists `DOMBuilder` and `TranscriptFormatter` as having no
production callers. The code now reaches both through `ArtifactGenerator`, so only the conditioner and VAD remain
unwired. The audit finding SEC-01 (no API authentication) is also out of date: `api/security.py` now enforces
`X-API-Key`. Treat SEC-01 and ARCH-03 as partly superseded by this page.
