---
title: "ADR-008: No Accuracy Claims Without a Human-Checked Reference"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Remove unmeasured accuracy targets and say what may be claimed about a transcript."
tags:
  - adr
  - quality
  - evaluation
component: Evaluation
source: "ASR lessons review 2026-12-25"
---

> **Status**: Accepted
> **Date**: 2026-12-25
> **Supersedes**: None
> **Relates to**: [ADR-010](./adr-010-human-review-aids.md) (review aids)

## Context

Word error rate (WER) is the share of words that differ from a reference transcript that a person has checked. Without
that reference there is no WER.

This repository has no reference transcript and no scoring code. Its planning documents still promised numbers, and the
numbers disagreed:

| Document | Claim |
| --- | --- |
| project-vision.md, success metrics | under 10 percent, "target 6-9%" |
| project-vision.md, assumptions | under 3 percent |
| roadmap.md and the phase 1 plan | under 3 percent |
| PROJECT-PLAN.md (December 2025 version) | under 10 percent |
| ADR-002 | preprocessing improves WER by 10 to 20 percent |

None of them had a measured source. ADR-001 and ADR-002 used them to justify design choices.

The asr-transcription study made the same decision for the same reason. It reports [no error rate and no accuracy
percentage](https://github.com/ByronWilliamsCPA/asr-transcription/blob/main/docs/adr/0001-no-ground-truth-no-wer.md) and
calls its own ranking provisional.

Vendor confidence cannot fill the gap. Each vendor scores its own words on its own scale. Agreement between vendors
cannot fill it either: on the live test clip, both vendors wrote "Old Coast" where the script said "Oakhurst".

## Decision

1. **No document, log, API response or page states an accuracy or error rate** unless it comes from a human-checked
   reference. The statement must name the reference, its length and the scoring method.
2. **WER targets are removed from live documents.** ADR-001 and ADR-002 keep their text as history and are marked
   superseded.
3. **Vendor confidence is shown as what it is**: a vendor's own score, stored with the vendor's name. It ranks passages
   for review. It is never called accuracy.
4. **We report what we can check without a reference:**
   - completeness: the end of the last word compared with the length of the audio;
   - whether each requested key term appears;
   - how many seconds a person is asked to check (ADR-010);
   - a reader's scores from 1 to 5, using the study's rubric, when someone provides them.
5. **Synthetic audio is for testing the interface only.** Results from the one-minute test clip are never presented as
   accuracy.

## Alternatives considered

- **Quote the vendors' published error rates.** They come from the vendors' own recordings, not ours.
- **Use one vendor's transcript as the reference for the other.** This measures agreement, and both can be wrong
  together.
- **Use published meeting minutes as the reference.** Minutes are not word for word. They are useful only for names and
  decisions.

## Consequences

- We cannot say that this service meets an accuracy target, and we say so.
- Choosing between vendors stays a judgment call until a reference exists.
- The way out is a person correcting part of one real recording. Who does that, and on which recording, is an open
  decision for the owner in [PROJECT-PLAN.md](../PROJECT-PLAN.md).

## Validation

- A search of live documents for "WER" and "error rate" finds only this decision, text that points to it, and records
  marked as superseded or historical.
- Every readable transcript says that it is a machine draft.
- The first accuracy figure this project publishes links to its reference and its scoring script.
