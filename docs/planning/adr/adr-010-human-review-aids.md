---
title: "ADR-010: Human Review Aids and What Is Not Ported"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Help a person check a machine transcript, and record which parts of the asr-transcription study stay out."
tags:
  - adr
  - quality
  - scope
component: Development-Tools
source: "ASR lessons review 2026-12-25"
---

> **Status**: Accepted
> **Date**: 2026-12-25
> **Supersedes**: None
> **Relates to**: [ADR-008](./adr-008-no-accuracy-claims-without-a-reference.md),
> [ADR-009](./adr-009-turn-ordered-dom-and-transcript-metadata.md)

## Context

A machine transcript is a draft. The asr-transcription study ends with the same advice for every service it tested: a
person has to check it before anyone relies on it. This service gave that person no help. No output said that it was a
machine draft, and per-word confidence was collected but not used.

Two lessons from the study shape what we build:

- **A fixed confidence cutoff does not work across vendors.** Flagging every word below 0.90 marks 33.4 percent of the
  two-hour meeting for Deepgram and 16.0 percent for ElevenLabs. The scales differ, and neither is calibrated.
- **Comparing two vendors finds problems but misses shared ones.** On the live test clip, Deepgram and ElevenLabs both
  wrote "Old Coast" for "Oakhurst". They agreed, so no comparison would flag it.

The study's code was written for one meeting and one comparison. Its cross-check module alone is 2,734 lines.

## Decision

1. **Every output a person reads says it is a machine draft.** This covers the text files, the subtitles and the HTML
   page. The metadata carries a review status, which starts as "machine draft".
2. **The service writes a review list, `review.json`.** It holds the passages most worth checking, with times.
   - The size is set by a **listening budget**: how many minutes of audio a person is asked to check. The default is 10
     minutes per transcript (`REVIEW_BUDGET_MINUTES`). This number is a starting guess and nobody has tested it.
   - Words are ranked by the vendor's own confidence, lowest first. Each word is widened by three words on each side,
     and windows less than 2.0 seconds apart are joined. The list stops when the budget is used.
   - Words with no confidence value are not treated as zero.
3. **A two-vendor cross-check is available on request, and off by default.** It sends the same audio to the second
   vendor, which costs a second fee, and adds the places where the two differ to the review list. It never changes the
   transcript and never says which vendor is right.
4. **The HTML transcript is one self-contained page.** It has a language, a title, one main heading, landmarks, a skip
   link, time elements and checked colour contrast. It uses no JavaScript. All transcript text is escaped.
5. **Nothing here is called a quality score or an error rate** (ADR-008), and no page is claimed to meet WCAG 2.1 AA,
   the web accessibility standard.

### Deliberately not ported from asr-transcription

| Left out | Why |
| --- | --- |
| The blinded A/B review page and its answer key | It compares two study runs. A service has one transcript. |
| The 1 to 5 scoring and the report generator | They belong to a study with a reviewer. The rubric can still be used by hand. |
| Agenda sections | Agenda times were typed in for one meeting. We use 10-minute blocks. |
| The list of known confusions, such as "safe" for SAIF | It was read off one meeting and does not carry over. |
| The review rules P1 to P5 and the cutoff tables | They size a study. One budget is easier to understand. |
| Automated page audits in Chrome | One fixed template can be checked by hand, plus tests for structure and contrast. |
| Speaker names guessed by a vendor | The study found invented names. |
| Splitting audio into pieces | It restarts speaker labels (ADR-005). |

## Alternatives considered

- **No review help.** Cheapest, but a reader would have to listen to everything or trust everything.
- **A fixed cutoff.** Simple, but it would mean something different for each vendor.
- **Always run both vendors.** Roughly doubles the cost, sends the audio to two companies, and still misses shared
  errors.
- **Merge two transcripts into one.** We cannot tell which vendor is right, so the merged text would be a guess.

## Consequences

- The review list shows where to listen first. It does not show that the rest is correct.
- Key terms (ADR-005) are the only aid here that can fix a word both vendors get wrong.
- Naming speakers by hand and checking that expected terms appear are deferred.

## Validation

- A test checks for the draft notice in every readable file.
- The review list never exceeds its budget by more than one window, and reports the seconds it covers.
- Tests check the page's structure and colour contrast, and that hostile text in a transcript is shown as plain text.
- The cross-check is off unless requested, and a test shows that the transcript is the same with it on or off.
