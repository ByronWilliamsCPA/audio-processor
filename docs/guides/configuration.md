---
title: "Configuration"
schema_type: common
status: published
owner: core-maintainer
purpose: "Every setting the service and the command line read, with its default."
tags:
  - guide
  - configuration
---

The API, the worker and the command line read the same settings, from environment variables and from a `.env` file in
the working directory. An environment variable wins over the file. Names have no prefix and are not case sensitive, a
name the service does not know is ignored, and a blank API key or secret counts as unset. The settings are defined in
`src/audio_processor/core/config.py`.

```bash
cp .env.example .env
# then edit .env
```

Copying `.env.example` unchanged changes nothing: every line in it that sets a value is commented out or blank.

## What you must set

| To run | Set |
| --- | --- |
| The command line | The key of one vendor: `DEEPGRAM_API_KEY`, or `ELEVENLABS_API_KEY` with `ASR_PROVIDER=elevenlabs` |
| The service | The key, plus `JOB_STORE_BACKEND=redis`, `ENQUEUE_ENABLED=true` and, if Redis is elsewhere, `REDIS_URL` |

The service also needs a running Redis and a running worker. Without `ENQUEUE_ENABLED=true` an upload is accepted and
reports `queued`, but nothing processes it: after `JOB_TIMEOUT_SECONDS` plus a minute, a status request marks it
`failed` and deletes the upload. A missing vendor key does not stop the service from starting: the upload is
accepted and the job then fails with `ASR_NOT_CONFIGURED`.

Both need FFmpeg (`ffmpeg` and `ffprobe`) on the `PATH`.

## Speech-to-text

| Variable | Default | What it does |
| --- | --- | --- |
| `ASR_PROVIDER` | `deepgram` | `deepgram` or `elevenlabs`. A request may name the other one |
| `ASR_LANGUAGE` | `en` | A language code such as `en` or `pt-BR`, or `multi` |
| `ASR_KEYTERMS` | empty | Names and terms to expect, separated by commas. Added to those of each request |
| `ASR_TIMEOUT_SECONDS` | `900` | Longest silence from a vendor. It does not cut off an answer that keeps arriving |
| `ASR_MAX_ATTEMPTS` | `3` | 1 to 5. Only failures the code treats as not billed are tried again |
| `DEEPGRAM_API_KEY` | unset | Needed to use Deepgram |
| `DEEPGRAM_BASE_URL` | `https://api.deepgram.com` | Where Deepgram requests go |
| `DEEPGRAM_MODEL` | `nova-3` | Model name |
| `DEEPGRAM_MIP_OPT_OUT` | `true` | Send Deepgram's model improvement program opt-out |
| `ELEVENLABS_API_KEY` | unset | Needed to use ElevenLabs |
| `ELEVENLABS_BASE_URL` | `https://api.elevenlabs.io` | Where ElevenLabs requests go |
| `ELEVENLABS_MODEL` | `scribe_v3` | Model name |

Speaker labels and the summary are not settings: each upload chooses them (`enable_diarization`,
`enable_summarization`).

## Files

| Variable | Default | What it does |
| --- | --- | --- |
| `ARTIFACT_DIR` | `audio_processor/artifacts` in the user data folder | One folder per job: output files and `raw/` vendor responses |
| `AUDIO_TEMP_DIR` | `audio_processor` in the user cache folder | Uploads and prepared audio while a job runs |
| `REVIEW_BUDGET_MINUTES` | `10` | Listening time the review list may fill. `0` lists no windows |

The API and the worker must see the same two folders. The service never deletes a job's output files or vendor
responses, so `ARTIFACT_DIR` holds transcripts until you remove them. On Linux the two defaults are under
`~/.local/share` and `~/.cache`. The container image sets them to `/app/artifacts` and `/app/temp`.

## Audio limits and quality

| Variable | Default | What it does |
| --- | --- | --- |
| `AUDIO_MAX_FILE_SIZE_MB` | `500` | 1 to 2000. A larger upload is refused with `FILE_TOO_LARGE` |
| `AUDIO_MAX_DURATION_HOURS` | `4.0` | 0.1 to 24. A longer recording is refused with `FILE_TOO_LARGE` |
| `AUDIO_TARGET_SAMPLE_RATE` | `16000` | Sample rate of the audio sent to the vendor |
| `AUDIO_TARGET_CHANNELS` | `1` | Channels of the audio sent to the vendor |
| `QUALITY_SNR_EXCELLENT_DB` | `25.0` | Thresholds of the quality report |
| `QUALITY_SNR_GOOD_DB` | `15.0` | |
| `QUALITY_SNR_FAIR_DB` | `10.0` | |
| `QUALITY_MAX_SILENCE_RATIO` | `0.5` | Above this the report carries a warning |
| `QUALITY_MAX_CLIPPING_RATIO` | `0.01` | Above this the report carries a warning |

The quality report never rejects a recording, except a silent one, which is not sent to a vendor (`QUALITY_TOO_LOW`).
A recording shorter than one second is refused with `FILE_TOO_SHORT`.

## Queue and jobs

| Variable | Default | What it does |
| --- | --- | --- |
| `JOB_STORE_BACKEND` | `memory` | `redis` for the service. `memory` is private to one process |
| `ENQUEUE_ENABLED` | `false` | `true` hands uploads to the worker. Needs `JOB_STORE_BACKEND=redis` |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis for the queue and the job records |
| `JOB_MAX_RETRIES` | `3` | 1 to 10. Runs of one job, the first included |
| `JOB_TIMEOUT_SECONDS` | `1800` | Time budget of one run of a job |
| `JOB_RESULT_TTL_SECONDS` | `86400` | How long Redis keeps a job record. The output files stay |
| `WORKER_MAX_JOBS` | `2` | 1 to 32. Jobs one worker runs at once |

A run that ends in a failure the code treats as not billed, such as a 429 answer, is repeated after a pause, while
`JOB_MAX_RETRIES` allows another run and the vendor does not ask for a wait of more than 300 s. One upload can
therefore reach a vendor up to `ASR_MAX_ATTEMPTS` times `JOB_MAX_RETRIES` times, 9 with the defaults.

Once a job record has expired, the status, results and artifact endpoints answer 404 for that job. The `memory`
store never expires a record; it forgets them all when the process stops.

## API security

| Variable | Default | What it does |
| --- | --- | --- |
| `AUTH_REQUIRED` | `false` | Require the `X-API-Key` header on every `/api/v1` route |
| `API_KEYS` | empty | Accepted keys, separated by commas. Required when `AUTH_REQUIRED=true` |
| `RATE_LIMIT_ENABLED` | `false` | Limit `POST /api/v1/process` per API key, or per client address |
| `RATE_LIMIT_REQUESTS` | `60` | Requests allowed per window, counted in each API process |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | Length of the window |

With `AUTH_REQUIRED=false`, anyone who can reach the API can spend your vendor credit.

## Status callbacks

A caller may pass `callback_url` with an upload. Callbacks are off until you name the hosts they may go to.
[ADR-012](../planning/adr/adr-012-pipeline-connection-command-line-and-cross-check.md) records the rules.

| Variable | Default | What it does |
| --- | --- | --- |
| `CALLBACK_ALLOWED_HOSTS` | empty | Exact host names, each with an optional port, separated by commas. ASCII only |
| `CALLBACK_SECRET` | unset | Sent as `X-Callback-Secret`. At least 16 visible ASCII characters, without spaces |
| `CALLBACK_ALLOW_HTTP` | `false` | Also allow `http` |
| `CALLBACK_TIMEOUT_SECONDS` | `10.0` | 0.1 to 60. Limit of one attempt |
| `CALLBACK_MAX_ATTEMPTS` | `3` | 1 to 10 |
| `PUBLIC_BASE_URL` | empty | `http` or `https` address clients use, put before `output_uri` in the last callback. No query or fragment, not even a bare `?` or `#` |

## Logging

| Variable | Default | What it does |
| --- | --- | --- |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` |
| `JSON_LOGS` | `false` | Write log lines as JSON |
| `INCLUDE_TIMESTAMP` | `true` | Put the time on each log line |

These three apply to the API and the worker. `audio_processor process` ignores them: it logs warnings and errors as
console text, and `audio_processor --debug process ...` logs everything.

## Settings that do nothing

`ENVIRONMENT` (`development`, `staging` or `production`), `API_HOST` and `API_PORT` are accepted and validated, but
nothing reads them. The server command decides where the API listens. There are no `SENTRY_*` settings:
`core/sentry.py` exists and nothing calls it.

## Startup checks

The process refuses to start, naming the setting, when a value is out of range, when `AUTH_REQUIRED=true` has no
`API_KEYS`, when `ENQUEUE_ENABLED=true` is used with the memory store, or when `CALLBACK_ALLOWED_HOSTS` has no valid
`CALLBACK_SECRET` or holds a wildcard.

## Docker Compose

`docker-compose.yml` (development) and `docker-compose.prod.yml` (production) set `JOB_STORE_BACKEND`,
`ENQUEUE_ENABLED`, `REDIS_URL` and the two folders themselves, and pass the other settings through from your shell or
`.env`. The production file sets `LOG_LEVEL` to `WARNING` and `JSON_LOGS` to `true` when they are unset. These
variables are read by Compose, not by the application:

| Variable | Default | What it does |
| --- | --- | --- |
| `VERSION` | `latest` | Image tag |
| `APP_BIND_ADDRESS` | `127.0.0.1` in development, `0.0.0.0` in production | Address the API port is published on |
| `APP_PORT` | `8000` | Published API port |
| `REDIS_PORT` | `6379` | Published Redis port, development only, on loopback |
| `REDIS_PASSWORD` | none | Required in production. Letters, digits, `.`, `_`, `~` and `-` only |
| `WORKER_REPLICAS` | `1` | Number of workers, production only |

The production file also requires `API_KEYS` and turns authentication on. It needs Docker Compose 2.24.4 or later.

## Vendor keys

Create them at [console.deepgram.com](https://console.deepgram.com/) or [elevenlabs.io](https://elevenlabs.io/). Keep
them in the environment or in `.env`, which Git ignores.
