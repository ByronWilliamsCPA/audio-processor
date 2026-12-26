---
title: "Level 1: Prepare-Audio Architecture"
schema_type: common
status: published
owner: core-maintainer
purpose: "Component view of Prepare-Audio as the code has it, and what has or has not been seen working."
tags:
  - architecture
  - pipeline
---

Level 1 shows the components inside Prepare-Audio (`audio-processor`), taken from the code in `src/audio_processor/`.
Context is on [Level 0](../level-0/index.md). The diagram on this page is Mermaid source kept in this file.

## Components

```mermaid
flowchart LR
    CLIENT["Caller<br/>(Ingest, or any client)"]
    USER["Command line user"]
    subgraph svc["audio-processor"]
        API["API<br/>api/"]
        WORKER["ARQ worker<br/>jobs/worker.py, audio_tasks.py"]
        CLI["audio_processor process<br/>cli.py, jobs/local.py"]
        subgraph stages["Stages, jobs/pipeline.py"]
            PREP["Prepare audio<br/>services/audio_converter.py"]
            QUAL["Check quality<br/>services/quality_assessor.py"]
            ASR["Transcribe<br/>asr/"]
            XC["Cross-check, when asked<br/>services/crosscheck.py"]
            OUT["Write files<br/>services/transcript_formatter.py"]
        end
        CB["Callbacks<br/>services/callbacks.py"]
    end
    REDIS[("Redis<br/>queue and job records")]
    DISK[("Local disk<br/>AUDIO_TEMP_DIR, ARTIFACT_DIR")]
    VENDOR["Deepgram or ElevenLabs"]
    CLIENT -- "upload, status, results, files" --> API
    API -- "job record, enqueue" --> REDIS
    API -- "upload" --> DISK
    REDIS -- "job" --> WORKER
    USER --> CLI
    WORKER --> stages
    CLI --> stages
    PREP --> QUAL --> ASR --> XC --> OUT
    ASR -- "FLAC audio" --> VENDOR
    stages -- "audio, saved responses, output files" --> DISK
    WORKER -- "status, result" --> REDIS
    API -- "state changes" --> CB
    WORKER -- "state changes" --> CB
    CB -- "POST to callback_url" --> CLIENT
```

## Data flow

1. `POST /api/v1/process` checks the API key (only with `AUTH_REQUIRED=true`; it is off by default) and the declared
   size (`api/upload_guard.py`), streams the upload to `AUDIO_TEMP_DIR`, probes it with FFprobe and stores a job
   record. With `ENQUEUE_ENABLED=true`, as the compose files set it, it puts the job on the queue. It answers 202.
2. The worker (`process_audio_job`) runs the stages. **Prepare audio** makes one 16 kHz mono FLAC file with FFmpeg,
   which is limited to local files, a fixed list of containers and audio and video decoders.
3. **Check quality** measures signal, silence and clipping. A silent file fails the job before anything is paid for.
4. **Transcribe** looks for a response already saved for this job, and uses it with a warning even if a setting has
   changed since. Without one it records that a call is starting, sends the request, and writes the response to disk
   before parsing it
   ([ADR-007](../../../planning/adr/adr-007-raw-responses-and-billed-calls.md)).
5. **Cross-check** sends the audio to the second vendor when the upload asked for it. A failed call does not fail the
   job. Asking for it without the second vendor's key refuses the job before anything is paid for. A retried job whose
   first answer is already saved runs on and reports the cross-check as failed.
6. **Write files** renders the eight output files into `ARTIFACT_DIR/<job_id>/`. The job record holds facts and file
   names, not transcript text.
7. Clients poll `GET /api/v1/status/{job_id}`, then read results and files. With a `callback_url` on an allowed host,
   the service also tries to post each state change to it; a post can fail or be dropped
   ([ADR-012](../../../planning/adr/adr-012-pipeline-connection-command-line-and-cross-check.md)).
8. A worker asks for a retry only after a failure the code treats as not billed. The queue also runs a stopped
   worker's job again: that run uses a saved response, or fails if a call was started and its outcome is unknown. Every
   few minutes the worker fails jobs that were lost and removes temporary files nothing will use (`jobs/lost_jobs.py`,
   `jobs/housekeeping.py`).

`audio_processor process` runs the same stages on one local file, without the API, the queue or Redis.

## Inputs and outputs

| Direction | Today (code) | Pipeline contract |
| --- | --- | --- |
| Input | HTTP multipart upload, or a local file | Audio or video from `{trace_id}/00-source/` in object storage |
| Output | Eight files on local disk, served over HTTP | `TranscriptMetadata.json` in `{trace_id}/02-transcribed/`, with `source_track: "audio"` and the pre-assembled DOM |
| Status | Polling endpoints, and a callback when the job names an allowed `callback_url` | Callback to Ingest |

Contracts: `ingest-prepare-audio-contract.md` and `prepare-audio-unify-contract.md` in
[image-preprocessing-detector](https://github.com/williaby/image-preprocessing-detector) under
`docs/development/RAG Pipeline/`. The [plan](../../../planning/PROJECT-PLAN.md#change-requests-for-the-pipeline-contracts)
lists where this service and the contracts differ.

## What has been seen working

"With stand-ins" means on one machine, with real FFmpeg, Redis and ARQ, and local HTTP servers that answer with recorded
vendor responses or receive callbacks.

| Part | State |
| --- | --- |
| Upload, API key, rate limit, size and length limits | Seen working |
| Audio preparation and quality check | Seen working on generated test files |
| Queue, worker, retries, job records | Seen working with stand-ins |
| Vendor calls | Seen with stand-ins, and with both vendors on a synthetic one-minute clip only |
| Transcript files, Docling document, `TranscriptMetadata.json` | Written from recorded and live responses. Unify has not read them |
| Status callbacks | Seen with a local receiver. Ingest has not received one |
| Command line, cross-check | Seen working with stand-ins, and once with both vendors on the synthetic clip |
| Docker image and compose stacks | Not run while this page was written |
| Object storage (`00-source/`, `02-transcribed/`) | Not written. There is no storage client in `src/` |
| Error reports to Sentry | `core/sentry.py` exists and nothing calls it |

The audit under `docs/audit/2026-05-29/` describes an earlier version of the code.
