---
schema_type: planning
title: "ASR Lessons Review"
status: published
owner: core-maintainer
purpose: "Report what a full review of this service found, and what the asr-transcription study teaches it."
tags:
  - planning
  - analysis
  - evaluation
component: Evaluation
source: "Repository review 2026-12-25"
---

> **Date**: 2026-12-25
> **Reviewed**: audio-processor at commit `8f3958c`, compared with the
> [asr-transcription](https://github.com/ByronWilliamsCPA/asr-transcription) study
> **What happens next**: [PROJECT-PLAN.md](./PROJECT-PLAN.md)
>
> Every finding describes the code at that commit, so the present tense below means "at the time of the review". The
> plan's status table says which work has landed since.

## The short version

**This service has never produced a real transcript.** The call to Deepgram, the speech-to-text vendor, uses a function
that does not exist in the vendor's package. It did not exist in the first version we locked either. With an API key
set, every job ends as "failed". Without a key it is worse: the job ends as "completed, 100 percent", with no transcript
and five download links that lead nowhere.

**Nobody noticed, for five reasons:**

1. **The tests faked the missing function.** Six tests replaced the vendor's package with a stand-in that accepts any
   call, so they passed.
2. **The tool that would have caught it was told to be quiet.** The type checker flagged the line, and a comment
   switched the warning off.
3. **The numbers looked good.** 475 tests passed with 93 percent of the code covered. No test ran FFmpeg, Redis, the
   worker or a vendor call. The folder for integration tests is empty.
4. **The service could not be deployed.** The Docker image contains no web server, no queue and no vendor package, so no
   job could run there.
5. **The documents said "Built".** The architecture page listed Deepgram transcription and the worker as done.

**Fixing that one line is not enough.** Once the call works, other faults become live: a network error would print the
API key in the logs, and a restart during a call would pay twice for the same audio. Others were live already: a
two-hour recording needs about 5 GB of memory before the call is even made. The plan fixes these together.

Much of the code is worth keeping: the upload endpoint, the job store, the FFmpeg wrapper, the text formatters, the
settings and the error classes. The restructure replaces the vendor layer and the job runner, and corrects the rest.

## What the asr-transcription study teaches this service

The study sent one public two-hour meeting to six speech-to-text services. One person scored the results by reading. No
human-checked transcript exists, so its ranking is provisional and it reports no error rate. These lessons carry over:

| Lesson | What we saw | What we plan to do |
| --- | --- | --- |
| **Names and jargon are where transcripts go wrong, and key terms visibly help.** A key term is a word the vendor is told to expect. | Going from 7 terms to 69 raised the listed names found in a spot check from 8 of 16 to 15 of 16. "SAIF" went from 0 mentions to 22. Of 65 changed passages, 3 looked wrong. (From the study's working notes, kept in its history.) | Key terms can be sent with every request, from WP2 |
| **Send the whole recording at once.** | Services that needed the audio in pieces restarted their speaker labels in each piece. Deepgram took all two hours and answered in 17.2 seconds. | No splitting |
| **Deepgram Nova-3 and ElevenLabs Scribe are a close call.** | 17 and 19 points out of 25. The study used Scribe v2 through a reseller. | Deepgram by default, ElevenLabs by choice |
| **Save the paid answer before reading it.** | The study builds its pages from saved responses, so a parser fix costs nothing. | Raw response saved first |
| **Do not repeat an expensive call blindly.** | A lost connection does not tell you whether you were billed. | A strict retry table |
| **Vendor text comes in fragments.** | Deepgram returned 1,727 pieces for one meeting, many of one to three words. | Pieces joined into speaker turns |
| **Speaker numbers are not names, and are not stable.** | Sending the same file again gave the same words, but 14.8 percent changed speaker number. | Numbers used inside one transcript only, never guessed |
| **Confidence scores cannot be compared between vendors.** | A 0.90 cutoff marks 33 percent of the meeting for one vendor and 16 percent for the other. | A review list sized by listening time |
| **Two vendors agreeing does not make it right.** | On our live clip, both wrote "Old Coast" for "Oakhurst". | Comparison is optional, and never called accuracy |
| **Without a checked transcript there is no accuracy figure.** | Our own plans set targets that disagreed with each other, and none was measured. | Those targets are removed |

We also made one live check of both vendors on 2026-12-25 with a synthetic one-minute clip and a known script. It
confirmed how both interfaces behave, that four key terms corrected every name we had listed, and that Deepgram's
automatic summary invented content. A synthetic clip says nothing about accuracy on real meetings.

## Findings

### How to read this

- **How they were checked.** Every finding came from reading or running the code. A second, separate pass then tried to
  disprove each one: 108 of 123 held up fully and 15 held up in part. None was thrown out. The wording below includes
  the corrections.
- **Severity is the rating after that second check.** Two findings, marked with an asterisk, kept their first rating
  because the second pass confirmed them without giving one. Where several findings describe the same fault, they share
  a row and the highest rating is shown.
- **Critical** means the service cannot do its job, or it loses money or recordings. **High** means wrong results or a
  serious risk. **Medium** and **Low** mean it should be fixed but does not block the work.
- **Fixed by** names the work package in the [plan](./PROJECT-PLAN.md#work-packages). It says where the fix belongs, not
  that it is done.

### No transcript comes out

| Finding | Severity | What is wrong | Fixed by |
| --- | --- | --- | --- |
| VEND-1, CI-4 | Critical | The Deepgram call uses a function that does not exist, and six tests hide it. | WP2 |
| PIPE-1, PLAN-18, VEND-9 | Critical | With no key, or a success reply that carries an error instead of a transcript, the job says "completed" without a transcript. | WP2, WP5 |
| AUD-5, CI-2, PLAN-2, PIPE-5 | Critical | The Docker image lacks every service package. The compose files also leave out two settings, so jobs would wait forever. | WP6 |
| PLAN-3 | Critical | The documents say transcription and the worker are built. (The wording alone rates medium.) | WP8 |
| REV-2, VEND-10, OUT-5 | High | Turning speaker labels off loses every output file, and the job still says "completed". | WP4 |
| REV-3, VEND-3 | High | The recording's length is read from the wrong place, so length and cost are always 0. | WP2 |
| OUT-4, PIPE-17, PLAN-4 | High | The results endpoint always reports 0 words, 0 speakers, 0 length and no quality data. | WP5 |
| PIPE-25, PLAN-11 | High | The example settings file, the compose files and the code disagree on names. | WP6 |
| VEND-19 | Medium | The `.env` file is not loaded, and there is no setting for an ElevenLabs key. | WP2 |

### Money and lost results

| Finding | Severity | What is wrong | Fixed by |
| --- | --- | --- | --- |
| PIPE-3, VEND-8 | Critical | A restart during a call bills the same audio twice, and the paid response is never saved. | WP2, WP5 |
| PIPE-2 | Critical | A job that runs out of time stays "transcribing" forever, after the vendor was paid. | WP5 |
| VEND-7 | High | Our timeout is ignored, the vendor's package repeats calls silently, and real timeouts are mislabelled. | WP2 |
| VEND-11 | High | Summaries are on by default and are requested in languages Deepgram rejects. | WP2 |
| PIPE-13 | High | Finished transcripts exist only in Redis, for 24 hours, and are reloaded at every status check. | WP5 |
| VEND-13, PLAN-12 | Medium | The price table is about three times too high. | WP2 |
| PIPE-22 | Medium | The retry settings do not do what they say, and queue ids do not match job ids. | WP5 |
| PIPE-19 | Medium | Nothing limits spending: there is no estimate before the call, no duplicate check and no budget. | WP2 for the estimate, rest deferred |

### Running jobs

| Finding | Severity | What is wrong | Fixed by |
| --- | --- | --- | --- |
| PIPE-4 | Critical | Heavy work blocks everything else. In a test with a stand-in vendor and a 12 second job limit, four short jobs on one worker made three vendor calls and none finished. | WP5 |
| AUD-3, PIPE-9* | Critical | Uploaded recordings are never deleted, and converted files are left behind when a job fails. | WP5 |
| PIPE-8, PLAN-1 | High | Switching on normal logging makes every upload fail while its job still runs. | WP5 |
| PLAN-8 | High | ADR-003 and ADR-004 were accepted in July 2026 and never built. Some of their rules were wrong. | WP1, WP5 |
| PIPE-16 | High | Bad input gives a server error, there are no error codes, and messages show server paths. | WP5 |
| PIPE-23 | High | The processing steps can only run inside the queue, The processing steps are tied to the queue task, so there is no way to run one file without Redis. | WP5, WP7 |
| PIPE-12 | Medium | The web process loads the machine-learning packages and goes over its own memory limit while idle. | WP3, WP6 |
| PIPE-18 | Medium | The operator's settings for speakers, summaries and language are ignored, and the language is not checked. | WP5 |
| PIPE-26 | Low | Error reporting is never started, one module is unused, and the health check looks at nothing. | WP5; Sentry deferred |

### Audio handling

| Finding | Severity | What is wrong | Fixed by |
| --- | --- | --- | --- |
| AUD-1, PIPE-11 | Critical | The quality check needs about 5 GB of memory for two hours of audio, five times what ADR-003 planned for. | WP3 |
| AUD-2, PIPE-6 | High | An uploaded playlist file makes the server read and convert other audio or video files on its disk. | WP3 |
| AUD-4 | High | Timestamps are wrong for any video whose sound starts late. | WP3 |
| AUD-8 | High | Silent audio is rated "good" and sent to the paid service. | WP3 |
| AUD-6, CI-6 | High | An unused silence detector brings in about 5.4 GB of packages. | WP3 |
| AUD-7, PLAN-7 | High | ADR-002 requires silence cutting and loudness changes. Neither was measured, and cutting silence breaks timestamps. | WP1, WP3 |
| AUD-9, VEND-12 | Medium | Audio is sent as uncompressed WAV and read whole into memory. | WP2, WP3 |
| AUD-11 | Medium | Broken uploads give a server error, and some browser recordings are refused. | WP3, WP5 |
| AUD-12 | Medium | FFmpeg failures put its full start-up text and file paths into the job's error. | WP3 |
| AUD-13 | Medium | Our size limit (500 MB) and the contract's (2 GB) differ. | Owner decision |
| AUD-15 | Low | Small faults, such as cover art counted as video. | WP3 |
| AUD-10 | Low | Mixing to one channel can cancel speech out, and loses one-speaker-per-channel recordings. | WP3 stops silent results; rest deferred |

### Transcript quality and vendor choice

| Finding | Severity | What is wrong | Fixed by |
| --- | --- | --- | --- |
| VEND-5, PLAN-19 | High | There is no way to send key terms, and the vision document rules them out. | WP1, WP2 |
| VEND-6 | High | There is no way to use a second vendor. | WP2 |
| VEND-4, PLAN-5 | High | The default model is the older Nova-2, chosen on accuracy and price claims that no longer hold. | WP1, WP2 |
| REV-5, VEND-14 | High | Output is one line per fragment, because fragments are never joined. | WP4 |
| VEND-15 | Medium | An unknown speaker becomes "Speaker 1", and missing confidence becomes 0. | WP2 |
| REV-12 | Medium | The data model cannot hold sound events or unknown speakers. | WP2 |
| REV-4, VEND-18 | Medium | Results do not say which vendor made them, and confidence is shown as if it were absolute. | WP2, WP4 |
| REV-8, OUT-11 | Medium | Confidence is collected but never used to tell a person what to check. | WP4 |
| PLAN-9, VEND-16 | Medium | The plan was to split long files, which would damage speaker labels. | WP1 |
| PLAN-6 | Medium | Accuracy targets have no source, disagree with each other and cannot be measured. | WP1 |
| REV-10, VEND-20 | Low | An optional comparison with a second vendor would improve the review list. | WP7 |
| REV-14 | Low | No record says which parts of the study stay out. | WP1 |
| REV-11 | Low | There is no check that expected names appear. | Deferred |
| REV-13 | Low | A reviewer cannot name the speakers without editing every file. | Deferred |

### Output files

| Finding | Severity | What is wrong | Fixed by |
| --- | --- | --- | --- |
| OUT-2 | Critical | The document is grouped by speaker, so one passage can mix remarks made an hour apart. | WP4 |
| OUT-1, REV-1 | High | Ids, times and confidence values are printed into the text that search will use. | WP4 |
| OUT-7 | High | The data model assumes Deepgram and distorts results from any other vendor. | WP2 |
| OUT-8, REV-6 | Medium | Long passages are not split into readable subtitles (rare with Deepgram today), and special characters are not escaped. | WP4 |
| REV-7 | Medium | There is no accessible web page, and no output says it is a machine draft. | WP4 |
| OUT-6 | Medium | Summaries are paid for and appear in no output file, only in the results reply. | WP4 |
| REV-9 | Medium | Ids are random, so reading the same response again changes them all. | WP2 |
| OUT-9* | Medium | The minimum version of the document library is too low for the output we write. | WP4 |
| OUT-12 | Low | Small faults in time rounding, playback links and loading time. | WP4 |

### Connection to the pipeline

| Finding | Severity | What is wrong | Fixed by |
| --- | --- | --- | --- |
| OUT-3, PLAN-10 | Critical | `TranscriptMetadata.json`, the one file the next stage expects, does not exist and was in no planned phase. A gap, not a regression. | WP4, WP7 |
| PIPE-14 | High | The request format in the Ingest contract is rejected. Nobody sends it yet. | WP7 for ids; storage deferred |
| OUT-10 | High | The Unify design has no place for speaker and time details and the Chunk contract demands them, along with page numbers audio does not have, so audio passages would be refused later. | [Change requests](./PROJECT-PLAN.md#change-requests-for-the-pipeline-contracts) |
| PIPE-15 | Medium | A callback address is accepted and never used. Used carelessly, it could reach internal servers. High once built. | WP7 |

### Security and privacy

| Finding | Severity | What is wrong | Fixed by |
| --- | --- | --- | --- |
| VEND-2, PIPE-7 | Critical | Logging is never set up, so error reports can print secrets: the service's own keys today, and the vendor key once the call works. | WP2, WP5 |
| PIPE-20 | High | Redis is open on all network interfaces with no password. Anyone who can write to it could run code in the worker. | WP6 |
| PIPE-10 | High | The API key and size limit are checked only after the whole upload is stored. Medium behind a proxy that limits size. | WP5 |
| VEND-17 | Medium | We do not opt out of the vendor keeping our audio and training on it. | WP2 |
| PLAN-20 | Medium | ADR-001 sends sensitive audio to a local model that does not exist. | WP1; owner decision |

### Tests and automation

| Finding | Severity | What is wrong | Fixed by |
| --- | --- | --- | --- |
| CI-1, PLAN-22 | Critical | 36 published package warnings blocked every merge. | WP0 |
| AUD-14, CI-5, PIPE-24 | High | No test runs FFmpeg, Redis, the worker and the API for real. | WP3, WP6 |
| CI-3 | High | Merges go through a merge queue, which the classic REST merge call does not support. | WP0, a change in how we merge |
| CI-7 | Medium | The vendor package has no upper version limit, and more Python versions are allowed than we support. | WP2, WP6 |
| CI-15 | Medium | The test guide says to fake everything, and tests can read real API keys. | WP2 |
| CI-8 | Medium | One required check can never fail. | WP6 |
| CI-9 | Medium | The weekly mutation test crashes and reports a perfect score. | WP6 |
| CI-10 | Medium | The container scan fails on 89 warnings with no fix available, and the review dates we read have passed. | WP6 |
| CI-11 | Low | The fuzz test's files are left out of its image, and it tests nothing. | WP6 |
| CI-12, CI-13 | Low | Scorecard fails on bad credentials. The baseline review, and SonarCloud in the merge queue, also fail, probably for access reasons. | Owner decision |
| CI-14 | Low | Pull request titles must follow a fixed form. | Working practice |

### Plans and documents

| Finding | Severity | What is wrong | Fixed by |
| --- | --- | --- | --- |
| PLAN-16 | Medium | The technical specification describes commands and endpoints that do not exist. | WP1, WP8 |
| PLAN-17 | Medium | README, the usage guide and the changelog contain false instructions and versions. | WP8 |
| PLAN-13 | Low to medium | The plan names one job queue and the code uses another. | WP1 |
| PLAN-14 | Low to medium | About 5,000 lines of old plans contradict the live ones. | WP1 marks them; deleting is an owner decision |
| PLAN-15 | Low | Decision record numbers clash, and the index points to missing records. | WP1 |
| PLAN-21 | Low | The open issues do not match the current state. | WP8 |

## Deliberately not ported

The study compared vendors on one meeting. This service runs one vendor on any recording. These parts stay in the study
([ADR-010](./adr/adr-010-human-review-aids.md) has the full list):

- the blinded A/B page, the answer key, the 1 to 5 scoring and the report generator;
- agenda sections typed in for one meeting;
- the list of known confusions, such as "safe" for SAIF, which came from that one meeting;
- the review rules P1 to P5 and the confidence cutoff tables;
- automated page audits in Chrome;
- speaker names guessed by a vendor, because the study found invented names;
- splitting audio into pieces.

We are also stricter or looser than the study in two places. The study never repeats an ElevenLabs call. We will allow
it
when the connection failed or the vendor answered "too many requests", because neither should have started any work. The
study sent MP3 files, which it proved on the real two-hour recording. We will send FLAC, which loses nothing, but we
have not yet tried it with a vendor on a recording that long.

## What was not checked

- **No real recording has been transcribed by this service.** The only live calls were on the synthetic clip and were
  made outside the service.
- **Accuracy.** We have no measurement, for either vendor, in either repository.
- **The Docker image was not built.** The finding rests on resolving its packages and reading the Dockerfile.
- **Billing of failed calls.** We do not know whether Deepgram charges for a request that ends in a 504 or that we
  abandon. We assume it does.
- **File formats and accuracy.** We did not compare WAV, FLAC and MP3 on the same recording.
- **Memory for a four-hour file** was estimated from shorter files.
- **The next stage.** Unify is not built yet, so nothing has read our output except Docling's own tools. Passage figures
  come from a synthetic meeting.
- **Object storage** was not tested. There is no storage code and no access.
- **Accessibility and subtitles** were not tried with a screen reader or in a browser.
- **The organisation's shared CI workflows** could not be read.
- **Our review settings are judgment calls.** Nobody has tested the 10 minute listening budget, the 60 second turn or
  the 7 second subtitle.
