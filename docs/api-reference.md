---
title: "API Reference"
schema_type: common
status: published
owner: core-maintainer
purpose: "The HTTP API, its error codes, the callback body and the command line."
tags:
  - api
  - reference
---

This page describes what the code does today. A running service also serves the OpenAPI schema at `/openapi.json`,
with browsable copies at `/docs` and `/redoc`.

The requests, responses and codes below were checked against a running API, worker and Redis, with a local stand-in
vendor that answers with recorded Deepgram and ElevenLabs responses. `INTERNAL_ERROR` was not provoked. Calls to the
real vendors are on record only for a synthetic one-minute meeting
([ADR-005](planning/adr/adr-005-asr-provider-strategy.md)).

## Authentication and limits

When `AUTH_REQUIRED=true`, every `/api/v1` route needs the `X-API-Key` header. A missing or wrong key gets 401. The
upload route checks the key and the declared size before it reads the body.

When `RATE_LIMIT_ENABLED=true`, `POST /api/v1/process` is limited per key, or per client address when authentication
is off. A refused request gets 429 with a `Retry-After` header. The other routes are not limited.

## Endpoints

| Method and path | What it does |
| --- | --- |
| `POST /api/v1/process` | Upload a recording and queue a job |
| `GET /api/v1/status/{job_id}` | State and progress of a job |
| `GET /api/v1/results/{job_id}` | Numbers about a completed job and the URLs of its files |
| `GET /api/v1/artifacts/{job_id}/{artifact_name}` | Download one output file |
| `GET /health` | `{"status": "healthy"}`; it does not check Redis or a vendor |
| `GET /` | Title, version and the path of the documentation |

### POST /api/v1/process

A `multipart/form-data` request. It answers 202 once the file is stored and a job record exists. The job goes on the
queue only with `ENQUEUE_ENABLED=true`, which is off by default; without it nothing processes the job (see
[configuration](guides/configuration.md)).

| Field | Default | Meaning |
| --- | --- | --- |
| `file` | required | Audio or video. The content decides what it is, not the name |
| `document_id` | the job id | UUID the pipeline knows the document by |
| `trace_id` | the job id | UUID for tracing |
| `enable_diarization` | `true` | Ask for speaker labels |
| `enable_summarization` | `false` | Ask for a summary. Deepgram and English only; otherwise skipped |
| `language` | `ASR_LANGUAGE` | A code such as `en` or `pt-BR`, or `multi` |
| `provider` | `ASR_PROVIDER` | `deepgram` or `elevenlabs` |
| `keyterms` | none | Names and terms to expect; repeat the field or separate with commas |
| `callback_url` | none | Where to report state changes. The host must be allowed |
| `cross_check` | `false` | Also ask the other vendor, at a second fee. Differences go to `review.json` |

Key terms: at most 100, each at most 50 characters and 5 words, about 500 tokens together, without `<>{}[]\`.

Accepted containers are AAC, ASF (WMA), AVI, FLAC, Matroska (MKV, WebM), MP4 (M4A, MOV), MP3, Ogg (Opus, Vorbis) and
WAV. The first audio stream is transcribed. Playlists and other formats are refused.

```json
{
  "job_id": "01309dde-d3fa-444d-b3a5-1c41e5757f63",
  "status": "queued",
  "status_url": "http://127.0.0.1:8000/api/v1/status/01309dde-d3fa-444d-b3a5-1c41e5757f63",
  "message": "Audio file queued for processing. Duration: 62.0s"
}
```

### GET /api/v1/status/{job_id}

| Field | Meaning |
| --- | --- |
| `job_id`, `document_id`, `trace_id` | Identifiers |
| `status` | `queued`, `preprocessing`, `transcribing`, `postprocessing`, `completed` or `failed` |
| `progress` | `stage`, `percent_complete`, `message`, `started_at`, `updated_at`; null until a worker starts |
| `result_url` | The results route, once completed |
| `error`, `error_code` | Set when the job failed |
| `attempt`, `max_attempts` | Which run of the job this is |
| `created_at`, `completed_at` | UTC times |

The code also defines a `pending` state, which the service never sets. A job whose vendor call fails in a way the
code treats as not billed, such as a 429 answer, goes back to `queued` and runs again, up to `JOB_MAX_RETRIES` runs.

Redis keeps a job record for `JOB_RESULT_TTL_SECONDS` (24 hours). After that the status, results and artifact routes
answer 404, although the files stay in `ARTIFACT_DIR`.

### GET /api/v1/results/{job_id}

| Field | Contents |
| --- | --- |
| `job_id`, `status`, `document_id`, `trace_id` | As above |
| `processing` | `created_at`, `completed_at` |
| `transcription` | `provider`, `model`, `language`, `word_count`, `speaker_count`, `duration_seconds`, `duration_ms`, `confidence_mean`, `cost_usd`, `processing_time_seconds`, `vendor_requests`, `reused_saved_response` |
| `quality` | `snr_db`, `silence_ratio`, `clipping_ratio`, `peak_amplitude`, `rms_level_db`, `duration_seconds`, `sample_rate`, `channels`, `quality_score`, `quality_level`, `warnings` |
| `artifacts` | One URL per file: `transcript_txt`, `transcript_simple`, `transcript_srt`, `transcript_vtt`, `transcript_html`, `docling_dom`, `review`, `transcript_metadata` |
| `cross_check` | Null unless asked for. `provider`, `transcribed`, `model`, `cost_usd`, `vendor_requests`, `reused_saved_response`, `error_code`, `error` |
| `result` | The stored job result, which repeats `transcription`, `quality` and `cross_check` and lists the file names |

`cost_usd` is a decimal number in a string. It is computed from the audio length and a price table in the code, or
taken from the vendor's response when it states a cost. Check it against your invoice.

A job that is not finished answers 400 with `NOT_COMPLETED`. A failed job answers 400 with the job's own error code.
If the cross-check failed after the first vendor was paid, the job still completes and `cross_check.transcribed` is
`false`.

### GET /api/v1/artifacts/{job_id}/{artifact_name}

| `artifact_name` | Content type | What it is |
| --- | --- | --- |
| `transcript.txt` | `text/plain` | Turns with times and speaker labels |
| `transcript_simple.txt` | `text/plain` | Turns with speaker labels, no times |
| `transcript.srt` | `application/x-subrip` | Subtitles |
| `transcript.vtt` | `text/vtt` | Subtitles |
| `transcript.html` | `text/html` | A readable page |
| `docling_dom.json` | `application/json` | A DoclingDocument of the turns |
| `review.json` | `application/json` | Where a person should listen first. It is not an error rate |
| `TranscriptMetadata.json` | `application/json` | The record for Unify, schema version `1.1` |

Every transcript is marked as a machine-generated draft. Speaker labels are numbers, not names. An unknown artifact
name answers 400 with `INVALID_REQUEST`.

The `TranscriptMetadata.json` model is `audio_processor.contracts.transcript_metadata`. It still carries
`deepgram_metadata` for every vendor, as a copy of part of `asr_metadata`.

## Errors

An error from a route has a message and a code:

```json
{"detail": "Job not found: 00000000-0000-0000-0000-000000000000", "error_code": "NOT_FOUND"}
```

A request that fails form validation answers 422 with `detail` as a list of `loc`, `msg` and `type`, and the code
`INVALID_REQUEST`.

### Codes of a request

| Code | Status | When |
| --- | --- | --- |
| `INVALID_REQUEST` | 422, or 400 for a missing file name or unknown artifact | A field or name is not acceptable |
| `UNAUTHORIZED` | 401 | Missing or wrong API key |
| `NOT_FOUND` | 404 | No such job or file |
| `NOT_COMPLETED` | 400 | Results or a file were asked for too early |
| `RATE_LIMITED` | 429 | Over the upload limit |
| `CALLBACKS_DISABLED` | 422 | `callback_url` sent, but no callback host is configured |
| `CALLBACK_URL_NOT_ALLOWED` | 422 | The URL's scheme, host or port is not allowed, or it holds a user name |

### Codes of a recording or a job

A code found while the upload is checked is returned by `POST /api/v1/process` with the status shown. A code found by
the worker appears as `error_code` of a `failed` job.

| Code | Status at upload | Meaning |
| --- | --- | --- |
| `INVALID_FILE_TYPE` | 400 | Not a supported audio or video file, or it has no audio |
| `FILE_TOO_LARGE` | 413 | Over `AUDIO_MAX_FILE_SIZE_MB` or `AUDIO_MAX_DURATION_HOURS` |
| `FILE_TOO_SHORT` | 422 | Shorter than one second |
| `QUALITY_TOO_LOW` | job only | The recording is silent, so it was not sent |
| `NO_SPEECH` | job only | The vendor found no words |
| `ASR_NOT_CONFIGURED` | job only | No key for the vendor the job needs |
| `ASR_AUTH_ERROR` | job only | The vendor refused the key |
| `ASR_ERROR` | job only | Another vendor failure |
| `ASR_TIMEOUT` | job only | The vendor did not answer in time |
| `TRANSCRIPT_PARSE_ERROR` | job only | The vendor's response could not be read |
| `OUTCOME_UNKNOWN` | job only | An earlier call may have been billed and saved no response, so it is not sent again |
| `INTERNAL_ERROR` | 500 | Anything else |

`ASR_TIMEOUT`, or `ASR_ERROR` after a lost connection, can mean the vendor did the work and will bill it. Look before
you upload the same file again.

## Callbacks

With `callback_url`, the service tries to post JSON to it for each state change. A post can fail after its retries, or
be dropped when too many are waiting, so the status endpoint is the record. See
[configuration](guides/configuration.md#status-callbacks) for the settings and
[ADR-012](planning/adr/adr-012-pipeline-connection-command-line-and-cross-check.md) for the rules.

```json
{
  "trace_id": "66666666-7777-8888-9999-000000000000",
  "document_id": "11111111-2222-3333-4444-555555555555",
  "state": "failed",
  "timestamp": "2026-12-25T22:33:40.267Z",
  "progress_pct": 100,
  "error": {
    "code": "QUALITY_TOO_LOW",
    "message": "The recording is silent, so it was not sent for transcription",
    "details": {"service_code": "QUALITY_TOO_LOW"}
  }
}
```

| Job status | `state` | `progress_pct` |
| --- | --- | --- |
| `queued` | `queued` | 0 |
| `preprocessing` | `conditioning` | 10 |
| `transcribing` | `transcribing` | 40 |
| `postprocessing` | `assembling` | 80 |
| `completed` | `completed` | 100 |
| `failed` | `failed` | 100 |

A completed job adds `output_uri`, the artifact route of `TranscriptMetadata.json`, under `PUBLIC_BASE_URL` or as a
path when that is unset. In `error.code`, `NO_SPEECH` is sent as `QUALITY_TOO_LOW`; `ASR_ERROR`, `ASR_AUTH_ERROR` and
`TRANSCRIPT_PARSE_ERROR` as `DEEPGRAM_ERROR` (`ASR_ERROR` for ElevenLabs); `ASR_TIMEOUT` as `DEEPGRAM_TIMEOUT`
(`ASR_TIMEOUT` for ElevenLabs); `ASR_NOT_CONFIGURED` and `OUTCOME_UNKNOWN` as `INTERNAL_ERROR`.
`details.service_code` always holds the service's own code.

Delivery is best effort and held in memory, so a callback can be lost. Keep polling the status route as the record.
No Ingest service has received one of these callbacks yet; they have only reached a local test receiver.

## Command line

```bash
audio_processor [--debug] [--version] COMMAND
```

| Command | What it does |
| --- | --- |
| `process FILE -o DIR` | Transcribe one local file, without Redis or a server |
| `config` | Print the project name, version, debug flag and log level |
| `hello [-n NAME]` | A greeting, left over from the project template |

Options of `process`:

| Option | Meaning |
| --- | --- |
| `-o`, `--output-dir DIRECTORY` | Required. Where the files go |
| `--provider TEXT` | `deepgram` or `elevenlabs` |
| `--keyterm TEXT` | Repeat, or separate with commas |
| `--language TEXT` | As the `language` field |
| `--summary` | Ask for a summary |
| `--cross-check` | Also ask the other vendor |

| Exit status | Meaning |
| --- | --- |
| 0 | The files were written |
| 1 | Failed; the message starts with `Error [CODE]:` |
| 2 | Wrong usage, such as a missing file or option |
| 3 | The transcript was written, but the cross-check could not be done |

`process` keeps the vendor's responses and `raw/run.json` in the output directory. A rerun with the same file and
options sends nothing. Another file, provider, language, key terms or summary choice is refused for that
directory. Adding `--cross-check` to a rerun is accepted, and sends only the second vendor's request.

When the second vendor's share of the time runs out, the files are written without its answer. The command says so and
waits for the rest of `JOB_TIMEOUT_SECONDS`, and an answer that arrives in that time is saved for the next run. A
request that has been silent for `ASR_TIMEOUT_SECONDS`, or is unanswered at that limit, is given up, and a rerun
reports `OUTCOME_UNKNOWN`. Without the second key, a rerun with `--cross-check` writes a saved first answer, and is
refused if a second answer is saved too.

## Python modules

These are internal modules of the application, not a stable library.

### Configuration

::: audio_processor.core.config
    options:
      show_root_heading: true
      members_order: source

### Logging

::: audio_processor.utils.logging
    options:
      show_root_heading: true
      members_order: source

### Command line module

::: audio_processor.cli
    options:
      show_root_heading: true
      members_order: source
