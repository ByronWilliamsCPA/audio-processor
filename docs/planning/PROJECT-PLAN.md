---
schema_type: planning
title: "Audio Processor - Project Plan"
status: published
owner: core-maintainer
purpose: "The single live plan: goals, honest status, work packages, deferred items and open decisions."
tags:
  - planning
  - project_management
  - scope
component: Strategy
source: "ASR lessons review 2026-12-25"
---
<!--
SPDX-FileCopyrightText: 2025 Byron Williams <byron@williamshome.family>
SPDX-License-Identifier: CC-BY-4.0
-->

> **Status**: Active. This is the only live plan. It replaces the four-week plan from December 2025, the
> [roadmap](./roadmap.md) and the [phase files](./phases/), which are kept as history.
> **Started**: 2026-12-25
> **Why this plan exists**: [ASR lessons review](./asr-lessons-review.md)

## Where we are

Audio Processor turns a recording of a meeting or call into a transcript that the rest of the document pipeline can
search. It sends the audio to an outside speech-to-text service, then writes the result in several formats.

**When this plan was written there was no record of it producing a real transcript.** The call to the speech-to-text
vendor used a function that did not exist, and the tests replaced that function with a fake. The review explains how this
went unseen. The call has since been rewritten. Both vendors have now answered real calls for a synthetic one-minute clip
([ADR-005](./adr/adr-005-asr-provider-strategy.md)), and the files were written. Speaker labels were wrong with both
vendors and no real meeting has been transcribed, so goal 1 is not yet met.

## Goals

1. One recording goes in and a correct, complete set of files comes out, proven with a real vendor call.
2. No recording is paid for twice by accident, and no paid result is lost.
3. A failure says what went wrong. A job is never "completed" without a transcript.
4. A person can check a transcript quickly, and can see that it is a machine draft.
5. The output works for the next pipeline stage, Unify, without that stage knowing which vendor was used.
6. The documents say only what is true.

We do not set an accuracy target. There is no human-checked transcript to measure against
([ADR-008](./adr/adr-008-no-accuracy-claims-without-a-reference.md)).

## Status when this work started (2026-12-25)

| Part | State | What we saw |
| --- | --- | --- |
| Upload endpoint, file check | Built, works | A valid upload returns 202 |
| Queue hand-off to the worker | Built, works by hand | Works only when two settings are added that our compose files leave out |
| Audio conversion | Built, works with faults | Loses the timing of late-starting audio, and can read another file on the server |
| Audio quality check | Built, works with faults | Uses about 5 GB of memory for two hours of audio, and rates silence as good |
| Text, subtitle and document outputs | Built, unproven | Never run on real vendor output |
| API keys and rate limits | Built, unproven | Off by default, tested only in unit tests |
| Vendor call | Built, broken | Every job with a key ends "failed" |
| Results endpoint | Built, broken | Always reports 0 words, 0 speakers and 0 seconds |
| Docker image | Built, broken | Contains no web server, queue or vendor packages, so nothing can start |
| Compose stack | Built, broken | Jobs would stay queued even with a working image |
| Structured logging | Built, broken | Never switched on, and switching it on makes uploads fail |
| Time limits, retries, file clean-up (ADR-003, ADR-004) | Not built | Accepted in July 2026, never implemented |
| Key terms, second vendor, saved responses | Not built | |
| `TranscriptMetadata.json`, pipeline ids, callbacks | Not built | The callback address is accepted and never used |
| End-to-end test | Not built | `tests/integration` is empty |

The 475 unit tests passed with 93 percent coverage while all of this was true. Coverage shows which lines ran. It does
not show that the service works.

## Work packages

Each package lands as one or more pull requests and updates its row here. "Done" means that every point under "Done
when" is true on `main`.

| Package | What it gives us | Status |
| --- | --- | --- |
| [WP0](#wp0-green-main) | The checks needed to merge into `main` pass | Done (PR 93) |
| [WP1](#wp1-plan-and-decisions) | This plan, the review and ADR-005 to ADR-011 | Done |
| [WP2](#wp2-vendor-neutral-speech-to-text-layer) | Working calls to Deepgram and ElevenLabs | Done |
| [WP3](#wp3-audio-preparation) | One correct audio file, low memory use | Done (PR 94): a four hour file peaks at about 134 MB |
| [WP4](#wp4-transcript-outputs) | Readable and usable transcript files | Done |
| [WP5](#wp5-job-reliability-and-storage) | Jobs that finish, fail clearly and are billed once | Done |
| [WP6](#wp6-deployable-image-compose-and-end-to-end-test) | An image and stack that start, and a test that proves it | Done |
| [WP7](#wp7-pipeline-connection-command-line-and-cross-check) | Pipeline ids, callbacks, command line, cross-check | Done (PR 100): stand-ins, plus one real cross-check ([ADR-012](./adr/adr-012-pipeline-connection-command-line-and-cross-check.md)) |
| [WP8](#wp8-documentation-truth-pass) | Guides that match the code | Pages updated; outdated issues not yet closed |

WP2, WP3 and WP4 can be built side by side. WP5 joins them together. WP6 and WP7 need WP5. WP8 comes last.

### WP0: green main

Nothing could be merged, because 36 published security warnings in four packages failed the required checks. Updating
one package and removing two unused ones cleared all but one. The last, in Pillow, has no fix yet and is recorded in
[known vulnerabilities](../known-vulnerabilities.md). The container scan, Scorecard and fuzzing checks were also red.
They are not required for a merge. WP6 deals with the container scan and fuzzing; Scorecard needs working credentials
(see the open decisions).

### WP1: plan and decisions

This plan, the review report, seven new decision records, corrections to the older ones, and a "superseded" note on
every old plan.

### WP2: vendor-neutral speech-to-text layer

Decisions: [ADR-005](./adr/adr-005-asr-provider-strategy.md),
[ADR-007](./adr/adr-007-raw-responses-and-billed-calls.md).

A small interface with a Deepgram and an ElevenLabs version, plain HTTP calls, key terms, and saved responses. The
Deepgram SDK and the Nova-2 default are removed.

Done when:

- One live call to each vendor has been made, and the tests read those recorded responses.
- Each attempt sends exactly one request, only failures that ADR-007 allows are tried again, and each kind of
  failure returns its own error code.
- The raw response is on disk before it is parsed, and a matching saved response is reused without a new call.
- Length, cost, speakers and word count come from the real response.
- A missing key fails the job, and so does a result with no speech.
- A summary is requested only when the caller asks for one.
- The API key appears in no log, error message or saved file.

### WP3: audio preparation

Decision: [ADR-006](./adr/adr-006-minimal-audio-conditioning.md).

One FLAC file that covers the whole recording, a quality check that reads in small blocks, and limits on what FFmpeg may
open. The unused silence-cutting and loudness code is removed, along with its 5.4 GB of packages.

Done when:

- Sound that starts at 6.0 seconds in a video starts at 6.0 seconds in the prepared file.
- A playlist file cannot make the server read another file.
- The quality check stays under 150 MB for any length.
- Silent audio stops the job before a paid call.
- The tests run real FFmpeg.

### WP4: transcript outputs

Decisions: [ADR-009](./adr/adr-009-turn-ordered-dom-and-transcript-metadata.md),
[ADR-010](./adr/adr-010-human-review-aids.md).

Fragments joined into speaker turns, text files, subtitles, an accessible web page, a list of passages to check, the
Docling document, and `TranscriptMetadata.json`.

Done when:

- All outputs are in time order, and all are produced when speaker labels are off or unknown.
- No internal value reaches the text that Docling's chunker produces.
- Subtitles stay within 2 lines, 42 characters and 7 seconds, and special characters are escaped.
- Every readable file says that it is a machine draft.
- `TranscriptMetadata.json` contains every field the contract requires.

### WP5: job reliability and storage

Decisions: [ADR-003](./adr/adr-003-async-execution-model.md) and [ADR-004](./adr/adr-004-job-lifecycle-state-machine.md)
as amended, ADR-007, [ADR-011](./adr/adr-011-arq-as-the-job-queue.md).

Time limits that work, retries only where safe, files with one owner, logging that is on and hides secrets, clear error
codes, and transcripts stored on disk and not in Redis.

Done when:

- Four jobs sent to one worker all finish, and `/health` answers while they run.
- A job that runs out of time ends as "failed", not stuck.
- Stopping the worker during a paid call leads to one charge.
- No input or prepared file is left after a job ends.
- The results endpoint reports real words, speakers, length, cost and quality.
- Every failure has a code from the agreed list and shows no server path.
- An upload is rejected for a bad key or excess size before the whole file is accepted.

### WP6: deployable image, compose and end-to-end test

Done when:

- The image starts the API and the worker, and contains no machine-learning or GPU packages.
- The development and production compose files start a stack that finishes a job against a fake local vendor.
- Redis has no published port in production and needs a password.
- The integration tests run in CI with real Redis, a real worker and real FFmpeg, and block a merge when they fail.
- A test fails if `.env.example`, the compose files and the settings disagree.
- The dependency check in CI can fail, the mutation and fuzz jobs either test something or are removed, and each open
  container scan warning is fixed or has a current review date.

### WP7: pipeline connection, command line and cross-check

Done when:

- `document_id` and `trace_id` are accepted, stored, and returned in the output and in callbacks.
- Callbacks go out at each state change, carry a shared secret, and can reach only allowed addresses.
- A command processes one local file without Redis.
- The two-vendor cross-check runs when asked, adds to the review list, and leaves the transcript unchanged.

### WP8: documentation truth pass

Done when:

- README, the usage and configuration guides, the technical specification and the Level 1 architecture page match the
  code.
- No page says "built" for something that has not been seen working.
- Outdated issues are closed with a reason.

## Deferred

| Item | Why it waits |
| --- | --- |
| Reading from and writing to object storage | The contract says Google Cloud Storage and the shared Level 0 page says S3-compatible storage. The owner needs to confirm which applies. |
| Speech-to-text on our own machines | Needs a GPU and a real need for sensitive recordings. See the open decisions. |
| One transcript per audio channel | No multi-channel recording has been seen yet. It changes billing and speaker handling. |
| Daily spending limit | Needs a shared counter and a number from the owner. Each job's cost is reported from WP2 on. |
| Detecting the same file uploaded twice | Useful, but saved responses already cover repeat runs of one job. |
| Naming speakers, and checking that expected terms appear | Both help a reviewer. Neither blocks the pipeline. |
| Our own text chunks if the later stages are late | The Chunk stage owns chunking. Doing it twice would cause conflicts. |
| Live streaming, translation | Out of scope in the original vision, and still so. |
| Silence cutting (VAD) | Moves every timestamp and has no measured benefit (ADR-006). |
| Error reports to Sentry | The code exists but is not switched on. Reports can include local variables, so keys and transcript text must be kept out first. |

## Open decisions for the owner

Work continues on the default until you decide.

| Question | What we do until then |
| --- | --- |
| May every recording go to an outside vendor? There is no local option. | All audio goes to the chosen vendor. |
| Is it right to opt out of Deepgram keeping our audio? | Yes, and the service does. Deepgram's changelog of 2026-03-05 says list prices for pay-as-you-go and growth plans do not change. |
| Who will check part of a real recording by hand, and which one? Without it we cannot measure accuracy. | No accuracy claims. |
| How large may an upload be? The contract says 2 GB. | 500 MB. |
| Which object storage: Google Cloud Storage, or something compatible with S3? | Files stay on a local disk volume. |
| How long should transcripts and raw vendor responses be kept? | Nothing in this plan deletes them. Status records in Redis expire after 24 hours. |
| Should there be a daily spending limit, and how much? | No limit. |
| May the old plans and drafts be deleted? They are about 5,000 lines. | Kept, marked as superseded. |
| Who can supply working credentials for the Scorecard, SonarCloud and baseline review checks? | Those checks stay as they are. |
| Should the change requests below go to the contract's owners? | The output will carry both old and new field names, so it works either way. |

## Change requests for the pipeline contracts

The contracts live in another repository
([image-preprocessing-detector](https://github.com/williaby/image-preprocessing-detector)) and are not changed from
here. The list covers `ingest-prepare-audio-contract.md`, `prepare-audio-unify-contract.md`, `chunk-embed-contract.md`
and the Unify design. In
review notes this list is called OUT-10.

1. **Document format.** Say that the audio document is a real Docling document inside an envelope. If Unify wants plain
   layout elements, give them a source with start, end, speaker and confidence, and make the page box optional.
2. **Fields that only fit paper.** Allow `page_range` to be null for audio. Say what `trust_score` means for audio.
   The contract already allows null for an unscored chunk set.
3. **Speakers.** Change `audio_fields.speaker_id` to a list, `speaker_ids`, because one passage can hold two speakers.
   Let speaker and confidence be null. Let `audio_fields` be null for a summary.
4. **Vendor names.** Rename `deepgram_metadata` to `asr_metadata` and add the provider. Accept the old name for one
   version. Add `ASR_ERROR` and `ASR_TIMEOUT` next to the Deepgram codes.
5. **Mapping words.** A turn is a group, a passage is a text item with a time source, and a summary is a heading marked
   as a summary. Docling has no `SectionItem`. Say that consumers must not print custom fields into passages.
6. **Missing details.** Add a schema version, the shape of `words[]`, the signal-to-noise threshold, and a minimum
   `docling-core` version. The Unify design says 2.3.0. This output needs 2.70.0.
7. **Playback links.** Make `playback_url` a relative time fragment such as `#t=12.5,18.0`. The consumer knows where the
   recording is stored.

Smaller mismatches to settle at the same time:

- the storage names (`source_gcs_uri`, `GCS_WRITE_ERROR`) assume one storage vendor;
- the job states differ (`validating`, `conditioning` and `assembling` there, `preprocessing` and `postprocessing`
  here);
- the contract turns summaries on by default; ADR-005 turns them off, and the service follows ADR-005;
- the diagrams still show silence cutting and Nova-2.

## How we keep this honest

- **No fakes for things we do not own.** Vendor tests use recorded responses or a small local server. A test may not
  replace a vendor's interface with an object that accepts anything.
- **Risky assumptions are marked in the code** and state how to check them.
- **Decisions live in [ADRs](./adr/README.md).** If a package needs to do something else, it changes the ADR in the same
  pull request.
- **This page changes with the work.** A package that is only partly done is not marked as done.

## Related documents

- [ASR lessons review](./asr-lessons-review.md): what was found, and how serious each finding is
- [Architecture decision records](./adr/README.md)
- [Project vision](./project-vision.md) and [technical specification](./tech-spec.md)
- [Test plan for the review gaps](./test-plan-review-gaps.md): tests T-1 to T-7, used by WP5 and WP6
- [Pipeline Level 0](../architecture/pipeline-level-0.md) and [Level 1
  architecture](../architecture/diagrams/level-1/index.md)
