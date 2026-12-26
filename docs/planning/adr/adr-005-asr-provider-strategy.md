---
title: "ADR-005: Speech-to-Text Provider Strategy"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Choose the speech-to-text vendors, how the service calls them, and which options it sends."
tags:
  - adr
  - architecture
  - integration
component: Development-Tools
source: "ASR lessons review 2026-12-25"
---

> **Status**: Accepted
> **Date**: 2026-12-25
> **Supersedes**: [ADR-001](./adr-001-initial-architecture.md)
> **Relates to**: [ADR-007](./adr-007-raw-responses-and-billed-calls.md) (saved responses and retries),
> [ADR-008](./adr-008-no-accuracy-claims-without-a-reference.md) (no accuracy claims)

## Context

ADR-001 chose Deepgram Nova-2 as the only speech-to-text (ASR) engine. Its reasons were built-in speaker labels, no
GPU and simple
integration, supported by error rates and prices that nobody measured here.

- **The call never worked.** The code used a path in the vendor's Python package (SDK) that does not exist in the
  installed version, 7.16, or in 5.3, the version first locked. The unit tests replaced that same path with a fake
  object, so they passed.
- **The SDK hid behaviour we have to control.** Our 300 second timeout was stored but never used. The SDK's own default
  of 60 seconds applied, and it could send one failed request up to three times without telling us.
- **There was no room for a second vendor.** The client, the models and the tests were all written for Deepgram.

The [asr-transcription](https://github.com/ByronWilliamsCPA/asr-transcription) study ran six services on one two-hour
public meeting. One reviewer scored them by reading, with no human-checked reference. ElevenLabs Scribe v2 scored 19 of
25 and Deepgram Nova-3 scored 17. The study calls the choice between them close. Deepgram took the whole file in one
request, answered in 17.2 seconds, and kept one number per speaker through the meeting. The study reached ElevenLabs
through a reseller in 12 pieces, and its speaker labels restarted in every piece.

A live check on 2026-12-25 used a synthetic one-minute clip with three voices and a known script:

| | Deepgram Nova-3 | ElevenLabs Scribe v3 |
| --- | --- | --- |
| SAIF, no key terms | "SIFF" and "SAFE" | "SIF" |
| Oakhurst, no key terms | "Old Coast" | "Old Coast" |
| Okonkwo, no key terms | "O'Komkwo" | correct |
| The same names with 4 key terms | all correct | all correct |
| Speakers found (3 real voices) | 2 | 4 |

This clip shows how the interfaces behave. It says nothing about accuracy on real recordings.

The code was run on the same clip later that day, with six key terms (SAIF, Marisol, Okonkwo, Oakhurst, Wellington,
Tran):

- The HTTP service (API, Redis and worker) ran one job per vendor on an early build, made before identifiers, callbacks,
  the cross-check, the command line and many fixes. Both completed. Deepgram found 2 speakers and ElevenLabs 4, for 3
  voices.
- With the code merged in pull request 100, `audio_processor process --cross-check` sent one request to each vendor and
  wrote eight files. The two vendors agreed on all 129 compared positions. The same command again sent nothing.
- Apart from punctuation and capitals, the words of the service's transcripts differ from the script in how numbers are
  written ("09:02AM" for "nine oh two a.m.") and, for ElevenLabs, in one contraction.

## Decision

1. **Deepgram Nova-3 is the default. ElevenLabs Scribe v3 can be selected by configuration.** Both go through one small
   provider interface with two steps: `transcribe` makes the paid call, `parse` turns the saved response into our model
   and never touches the network.
2. **No vendor SDKs.** Each provider call is exactly one HTTP request made with `httpx`. Timeouts are set by us and
   retries are decided by the job code (ADR-007).
3. **The whole recording goes in one request.** We do not split files. Splitting restarts speaker labels.
4. **Key terms are supported.** A key term is a name or piece of jargon the vendor should expect. A request may send up
   to 100 terms, each at most 50 characters and 5 words, without the characters `< > { } [ ] \`, and about 500 tokens
   in
   total (Deepgram's limit). Requests outside those limits get a 422. No terms are sent by default.
5. **Summaries are off by default.** A live Deepgram summary invented content ("the permanent callback is being
   reassured atams 15"). A caller who asks for a summary still gets one.
6. **Deepgram is told not to keep our audio** (`mip_opt_out=true`, which its documentation describes as zero retention).
7. **We build speech segments from words, for both vendors.** Deepgram's own segments broke in the middle of sentences,
   in the study and in the live clip. A segment ends when the speaker changes, after a silence of more than 2.0 seconds,
   or at a sentence end once it is 10 seconds long.
8. **Unknown stays unknown.** A missing speaker or confidence is stored as empty, never as speaker 1 or 0.0.
9. **A missing API key fails the job**, and so does a result with no speech. A job is never "completed" without a
   transcript.

Official list prices, read 2026-12-25. Our cost figures are estimates unless the vendor reports a cost.

| Vendor | Base price | Key terms add |
| --- | --- | --- |
| Deepgram Nova-3, recorded audio, one language | 0.0043 USD per minute | 0.0013 USD per minute |
| ElevenLabs Scribe | 0.20 USD per hour | 0.05 USD per hour |

Deepgram's price includes speaker labels. Its summaries are billed per token, and we do not estimate them. ElevenLabs
reports a cost in its response headers.

## Alternatives considered

- **Keep the Deepgram SDK and pin its version.** The correct method exists. But the SDK moved from version 5 to 7 with
  no code change here, and it adds hidden retries around a paid call. One HTTP request is less to maintain.
- **ElevenLabs as the default.** It scored slightly higher in the study, partly for sound cues that nobody checked
  against the audio. Deepgram handled the full length in one request with steady labels, and the upstream contract names
  it.
- **ElevenLabs through a reseller.** The study did this. It forced splitting and restarted the speaker labels.
- **A local model for sensitive audio.** ADR-001 promised this path, but it was never built. It is deferred.

## Consequences

- **All audio leaves our systems.** There is no local option. Whether some recordings must not be sent to a vendor is an
  open decision for the owner; see [PROJECT-PLAN.md](../PROJECT-PLAN.md).
- ElevenLabs offers zero retention to enterprise accounts only, so choosing it means accepting its normal retention.
- Confidence values from the two vendors use different scales. They are stored with the provider name and never
  compared.
- Speaker numbers are valid inside one transcript only. In the study, a repeat of the same Deepgram request gave the
  same words, but 14.8 percent of them carried a different speaker number.
- **Known limit**: a recording with one speaker per channel is mixed down to one channel, so that exact separation is
  lost. Per-channel transcription is deferred.
- Deepgram has deprecated `diarize=true`, which stays on its older v1 diarizer, in favour of `diarize_model`. On the
  live
  clip the newer model found the same two speakers and differed on one word of 127, so switching is left for later.

## Validation

- Tests drive the real client code against a fake HTTP transport and check the URL, parameters, headers and body.
- Parser tests use recorded vendor responses, not objects invented for the test.
- One failed request results in exactly one HTTP request, for every error type.
- A vendor feature counts as built only after one recorded live call.
