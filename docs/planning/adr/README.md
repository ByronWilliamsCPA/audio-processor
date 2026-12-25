---
title: "Architecture Decision Records"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Index and documentation for Architecture Decision Records."
component: Context
source: "Generated from project planning workflow"
tags:
  - planning
  - architecture
  - decisions
---

This directory contains Architecture Decision Records (ADRs) for Audio Processor.

## What Are ADRs?

ADRs document significant architectural decisions along with their context and consequences. They help:

- Prevent architectural drift during AI-assisted development
- Provide rationale for technical choices
- Enable future developers to understand why decisions were made
- Maintain consistency across coding sessions

## ADR Index

| ADR | Title | Status | Date |
| --- | --- | --- | --- |
| [ADR-001](adr-001-initial-architecture.md) | Initial Architecture: Deepgram-Centric Audio Processing | Superseded by 005, 009, 011 | 2025-12-04 |
| [ADR-002](adr-002-audio-preprocessing-pipeline.md) | Audio Preprocessing Pipeline | Superseded by 006 | 2025-12-04 |
| [ADR-003](adr-003-async-execution-model.md) | Async Execution Model | Accepted, amended 2026-12-25 | 2026-07-02 |
| [ADR-004](adr-004-job-lifecycle-state-machine.md) | Job Lifecycle State Machine | Accepted, amended 2026-12-25 | 2026-07-02 |
| [ADR-005](adr-005-asr-provider-strategy.md) | Speech-to-Text Provider Strategy | Accepted | 2026-12-25 |
| [ADR-006](adr-006-minimal-audio-conditioning.md) | Minimal Audio Conditioning | Accepted | 2026-12-25 |
| [ADR-007](adr-007-raw-responses-and-billed-calls.md) | Save Raw Vendor Responses and Limit Billed Calls | Accepted | 2026-12-25 |
| [ADR-008](adr-008-no-accuracy-claims-without-a-reference.md) | No Accuracy Claims Without a Human-Checked Reference | Accepted | 2026-12-25 |
| [ADR-009](adr-009-turn-ordered-dom-and-transcript-metadata.md) | Turn-Ordered Docling DOM and TranscriptMetadata.json | Accepted | 2026-12-25 |
| [ADR-010](adr-010-human-review-aids.md) | Human Review Aids and What Is Not Ported | Accepted | 2026-12-25 |
| [ADR-011](adr-011-arq-as-the-job-queue.md) | ARQ as the Job Queue | Accepted (retrospective) | 2026-12-25 |
| [ADR-012](adr-012-pipeline-connection-command-line-and-cross-check.md) | Callbacks, the Command Line and the Cross-Check | Accepted | 2026-12-25 |

Superseded records keep their text as history. An accepted record can carry a dated amendment section, and the amendment
wins where the two disagree.

## Creating ADRs

### Automatic Generation

Run `/plan <project description>` to generate initial ADRs alongside other planning documents.

### Manual Creation

When making a new architectural decision:

```text
Create an ADR for [decision topic].
Use template: .claude/skills/project-planning/templates/adr-template.md
Save to: docs/planning/adr/adr-NNN-[decision-slug].md
```

## Naming Convention

ADRs follow this naming pattern:

```text
adr-NNN-short-description.md

Examples:
- adr-001-database-choice.md
- adr-002-auth-strategy.md
- adr-003-api-design.md
```

## When to Create an ADR

Create an ADR when:

- Choosing technology stack or framework
- Deciding on architectural patterns
- Selecting third-party services or libraries
- Making security or performance trade-offs
- Any decision that would be expensive to reverse

## ADR Lifecycle

```text
Proposed → Accepted → [Deprecated | Superseded]
```

- **Proposed**: Under discussion
- **Accepted**: Decision made and in use
- **Deprecated**: No longer relevant
- **Superseded**: Replaced by another ADR

## Template Reference

See `.claude/skills/project-planning/templates/adr-template.md` for the full template structure.

## More Information

See the project planning skill documentation in `.claude/skills/project-planning/reference/` for detailed guidance on creating and maintaining ADRs.
