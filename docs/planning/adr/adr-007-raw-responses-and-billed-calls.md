---
title: "ADR-007: Save Raw Vendor Responses and Limit Billed Calls"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Save every paid response before parsing it, and define when a paid call may be repeated."
tags:
  - adr
  - architecture
  - decisions
component: Development-Tools
source: "ASR lessons review 2026-12-25"
---

> **Status**: Accepted
> **Date**: 2026-12-25
> **Amends**: [ADR-003](./adr-003-async-execution-model.md) section 4 and
> [ADR-004](./adr-004-job-lifecycle-state-machine.md) sections 2 and 3
> **Relates to**: [ADR-005](./adr-005-asr-provider-strategy.md)

## Context

A transcription request costs money each time it is sent, even when we lose the answer.

- **The answer was thrown away on any parsing error.** The paid call and the parsing sat in one `try` block, and nothing
  wrote the raw response to disk.
- **A restart would pay twice.** The review stopped a worker during a call to a stand-in vendor, as any deployment
  does.
  The queue ran the job again and made a second call, which a real vendor would bill. ADR-004 had accepted this risk
  because it judged the window to be "a few
  milliseconds wide". The window is the whole vendor call, plus the work after it.
- **One setting closes the most common case.** With `job_completion_wait` set to 30 seconds, the same restart let the
  running job finish, with one billed call.
- **A timeout does not tell us whether we were billed.** The vendor may finish the work after we stop waiting.

The asr-transcription study met the same problem. It [saves the raw response first and parses it
later](https://github.com/ByronWilliamsCPA/asr-transcription/blob/main/docs/adr/0003-save-raw-responses-parse-at-build.md),
and it [never repeats an ElevenLabs
call](https://github.com/ByronWilliamsCPA/asr-transcription/blob/main/docs/adr/0004-single-attempt-native-elevenlabs-calls.md).

## Decision

### Save first, parse second

1. The thread that makes the call writes the vendor's response to disk before anything reads it.
2. Two files are written: the raw response, then a small companion file (the sidecar). Each is written to a temporary
   name and then renamed, so a half-written file is never visible. The sidecar comes last, so a crash between the two
   reads as "no saved response".
3. The sidecar records the audio hash, provider, model, request parameters and a digest of the key terms. It never holds
   the API key.
4. Before calling the vendor, the job looks for a saved response. If every recorded value matches, the saved response is
   used and nothing is billed.
5. Files live in the job's own folder on disk, not in Redis.

### When a paid call may be repeated

A provider call is one HTTP request. Only the job code may ask for another one.

| What happened | Deepgram | ElevenLabs |
| --- | --- | --- |
| Could not connect (`ConnectError`, `ConnectTimeout`) | may retry | may retry |
| 429 (too many requests) | may retry | may retry |
| 500, 502, 503 | may retry | no retry |
| 504 (vendor gave up after processing) | no retry | no retry |
| Read or write timeout, connection dropped after sending | no retry | no retry |
| Any other 4xx | no retry | no retry |

ElevenLabs is stricter because one request may be long and expensive, and it may have been billed whatever the error
says.

The 'call started' mark is removed when a call fails in a way the table allows to be repeated. If a job is run again
and finds the mark with no saved response, it does not call again. It fails with
the code `OUTCOME_UNKNOWN`, and a person decides whether to pay for another attempt.

### Shutting down

The worker sets `job_completion_wait` so that a running job can finish. The container's stop period must be at least as
long, because Docker otherwise kills the process after 10 seconds.

## Alternatives considered

- **Keep ADR-004's position and accept double billing.** Its argument rested on a window of milliseconds, which testing
  disproved.
- **Retry everything a fixed number of times.** Simple, but a read timeout on a long file could bill the same audio
  several times.
- **Keep raw responses in Redis.** They are large, and Redis drops job records after 24 hours.
- **A database of vendor calls.** Two files per job give the same protection for less work.

## Consequences

- A parser fix can be applied to old recordings for free.
- Some failures that a retry would have fixed now need a person. That is the price of never paying twice by accident.
- Raw responses contain the full transcript, so they need the same care as the transcript. How long to keep them is an
  open decision for the owner.
- Reuse works inside one job. Uploading the same file twice creates two jobs and two charges. Detecting that is
  deferred.

## Validation

- A test breaks the parser on purpose, runs the job again and counts one vendor call.
- A test stops the worker during a call and counts one vendor call.
- A test leaves a "call started" mark with no response and checks for `OUTCOME_UNKNOWN` and zero vendor calls.
- Each row of the table has a test for each vendor.
- No API key appears in any file, log line or error message these tests produce.
