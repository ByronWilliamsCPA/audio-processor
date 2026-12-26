---
title: "ADR-012: Callbacks, the Command Line and the Cross-Check"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Record how the service reports to the pipeline, what a local rerun may reuse, and what a failed cross-check costs."
tags:
  - adr
  - architecture
  - security
component: Development-Tools
source: "Work package WP7, 2026-12-25"
---

> **Status**: Accepted
> **Date**: 2026-12-25
> **Supersedes**: None
> **Relates to**: [ADR-004](./adr-004-job-lifecycle-state-machine.md),
> [ADR-007](./adr-007-raw-responses-and-billed-calls.md),
> [ADR-009](./adr-009-turn-ordered-dom-and-transcript-metadata.md),
> [ADR-010](./adr-010-human-review-aids.md)

## Context

The Ingest contract expects Prepare-Audio to report each state change to a `callback_url`, under the pipeline's
`document_id` and `trace_id`. The service accepted a `callback_url` and never used it. Sending to it as it was would have
let any caller make the service post to addresses inside the network.

The same work package adds a command for one local file, and the second-vendor cross-check that ADR-010 allows. Both pay
a vendor, so both need the rules of ADR-007.

## Decision

### Identifiers

`POST /api/v1/process` takes optional `document_id` and `trace_id` fields. Each must be a UUID and is checked before the
upload is stored. A missing one is set to the job id. Status, results, `TranscriptMetadata.json` and callbacks carry
them.

### Callbacks: where they may go

- `CALLBACK_ALLOWED_HOSTS` lists exact host names, each with an optional port. There are no wildcards, and an
  international name is written in its `xn--` form. An entry without a port allows the default port only. An empty list
  turns callbacks off, and a submission with a `callback_url` is then refused with `CALLBACKS_DISABLED`.
- Any other URL is refused at submission with `CALLBACK_URL_NOT_ALLOWED`, and checked again before each send.
- The scheme is `https`. `CALLBACK_ALLOW_HTTP=true` also allows `http`. A user name or password in the URL is refused.
- Redirects are not followed.
- Callbacks are sent straight to the host. `HTTP_PROXY`, `HTTPS_PROXY` and `ALL_PROXY` are ignored: a proxy would look
  the allowed host up for itself and, over `http`, be given the secret and the URL. `SSL_CERT_FILE` and `SSL_CERT_DIR`
  still apply, for a receiver with a private certificate authority. A receiver that can only be reached through a proxy
  cannot be used.
- `CALLBACK_SECRET` (at least 16 printable ASCII characters) is required with the list and is sent in the
  `X-Callback-Secret` header. The contract asks for a shared-secret header and does not name it.
- Logs hold the host of a callback URL and nothing else of it, and never the secret.

### Callbacks: what they say

The body is the contract's. Our names are mapped to its names:

| Our state | Contract `state` | `progress_pct` |
| --- | --- | --- |
| `pending`, `queued` | `queued` | 0 |
| `preprocessing` | `conditioning` | 10 |
| `transcribing` | `transcribing` | 40 |
| `postprocessing` | `assembling` | 80 |
| `completed` | `completed` | 100 |
| `failed` | `failed` | 100 |

The contract's `validating` is never sent, because the upload is validated while the request is still open. A job that
is retried reports `queued` again.

| Our error code | Contract `error.code` |
| --- | --- |
| `INVALID_FILE_TYPE`, `FILE_TOO_LARGE`, `FILE_TOO_SHORT`, `QUALITY_TOO_LOW`, `INTERNAL_ERROR` | the same |
| `NO_SPEECH` | `QUALITY_TOO_LOW` |
| `ASR_ERROR`, `ASR_AUTH_ERROR`, `TRANSCRIPT_PARSE_ERROR` | `DEEPGRAM_ERROR`, or `ASR_ERROR` for another vendor |
| `ASR_TIMEOUT` | `DEEPGRAM_TIMEOUT`, or `ASR_TIMEOUT` for another vendor |
| all others | `INTERNAL_ERROR` |

`error.details.service_code` always holds our own code, so that a receiver can tell `OUTCOME_UNKNOWN` (do not resubmit
without looking) from an ordinary failure.

A completed job adds `output_uri`: the artifact route of `TranscriptMetadata.json`, under `PUBLIC_BASE_URL`, or as a path
when that is not set. It is never built from the request's `Host` header. Object storage is out of scope until the owner
picks one.

### Callbacks: delivery

Delivery is best effort and held in the memory of the process that changed the state.

- It runs beside the job, so a slow or hostile receiver costs the job no time and cannot change its outcome.
- A job's callbacks from one process are sent in order. The API sends `queued` and the worker sends the rest, so the two
  are not ordered strictly; `timestamp` tells them apart.
- Network errors, 408, 425, 429 and 5xx are tried again with doubling waits, up to `CALLBACK_MAX_ATTEMPTS` (3). Each
  attempt is limited to `CALLBACK_TIMEOUT_SECONDS` (10) in all.
- A stopping process waits up to 15 seconds for queued callbacks and drops the rest.
- A job failed by the lost-job check or by the API sends `failed` like any other.

A callback can be lost: by a receiver that stays down, or a process that dies. `GET /api/v1/status` remains the record,
and a sender must be able to poll.

### Cross-check

- Only on request (`cross_check=true`, or `--cross-check`). The second vendor is the one the job does not use. It gets
  the same prepared audio and key terms and is asked for words only, without speakers or a summary.
- Its findings go to `review.json`. Every other file is the same as without it, the HTML page included.
- A missing second key fails the job before anything is paid for.
- The second call saves its response first and is never repeated once it may have been billed (ADR-007).
- **If the second vendor fails after the first was paid for, the job still completes.** `review.json` says why there is
  no comparison, the results carry `cross_check.transcribed: false` with an error code, and the progress message says the
  cross-check could not be done. The callback is that of any completed job, since the contract has no field for it.
- The wait for the second vendor ends early enough to write the files: a tenth of the job's time limit, at most 120
  seconds, is kept back.

### Command line

`audio_processor process FILE -o DIR` runs the service's stages on one file, without Redis. The directory plays the part
of a job's folder.

- `raw/run.json` records the recording's SHA-256, the vendor, language, key terms and summary option, and is written
  before anything is sent.
- A rerun that matches it sends nothing. Adding `--cross-check` pays the second vendor only.
- Without the second key, a rerun still writes a saved first answer. If a second answer is saved too it is refused,
  so that new files do not drop a comparison that was paid for.
- When the second vendor's share of the time runs out, the files are written without its answer. The command says so
  and waits for the rest of the job's time limit, and the request goes on listening. A response that arrives in that
  time is saved, the command says so, and the same command again uses it. The command waits in the same way when a file
  cannot be written. A request that has been silent for `ASR_TIMEOUT_SECONDS`, or is unanswered at the job's time
  limit, is given up: it may be billed, nothing is saved, and a rerun reports `OUTCOME_UNKNOWN`.
- The prepared audio is removed before that wait, so that a command which is killed while it waits leaves no recording
  in the temporary folder. Windows cannot remove a file that the request still has open: there the audio is removed
  after the wait, and a command that ends or is killed while the request is still open leaves it in its `cli-*`
  folder under `AUDIO_TEMP_DIR`.
- An answer from the first vendor that is still arriving at the time limit is not cut off. There is nothing to write
  without it, and giving up would lose a result that is usually billed. A person can stop the command.
- A rerun without `--cross-check` writes the files without the comparison. The second vendor's answer stays in `raw/`,
  and adding the option again puts the comparison back without a new request.
- Another recording or other options are refused, as is a directory with output files or vendor responses that no
  `run.json` accounts for. Nothing is overwritten by a transcript of something else, and nothing is paid without the
  user choosing a new directory.
- Exit status 0 is success, 1 is a failure, and 3 means the transcript was written but the cross-check could not be done.

## Alternatives considered

- **Callbacks as queued ARQ jobs.** They would survive a restart, but would wait behind long transcriptions for a worker
  slot, and add a second queue to run properly. Revisit if Ingest cannot poll.
- **Signing each body (HMAC) instead of a shared-secret header.** Stronger, but the contract asks for a shared secret.
  Over `https` the header is not visible on the way.
- **Resolving the host and refusing private addresses.** Ingest is expected to be on the private network, and the
  operator names each host. Not checking the resolved address leaves one gap: whoever controls DNS for an allowed name
  controls where the post goes.
- **Failing the job when the cross-check fails.** The caller would lose a transcript that was paid for.
- **Paying again on a rerun with other options.** One command could then spend money the user did not expect.

## Consequences

- Operators who want callbacks must set two variables; a `callback_url` sent before that is now refused instead of being
  ignored.
- `transcript.html` no longer marks places where two vendors differ. `review.json` is the one place to look.
- A cross-checked job costs two fees and sends the audio to two companies.

## Validation

- `tests/unit/test_callback_rules.py` and `tests/integration/test_callback_delivery.py`: refused URLs, redirects, a
  silent and a trickling receiver, and a log search for the secret and the URL.
- `tests/integration/test_pipeline_connection.py`: the state sequence from a real worker, and failures from the API and
  the lost-job check.
- `tests/integration/test_cross_check.py` and `tests/unit/test_audio_tasks.py`: only `review.json` changes, and neither
  vendor is paid twice.
- `tests/integration/test_cli_process.py`: reruns, refusals and exit statuses.
