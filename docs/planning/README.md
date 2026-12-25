---
title: "Project Planning Documents"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Index of project planning documentation."
tags:
  - planning
  - documentation
component: Context
source: "Project initialization"
---

This directory contains the essential planning documents for Audio Processor.

## Quick Start

The plan for this project already exists: start with [PROJECT-PLAN.md](./PROJECT-PLAN.md). The commands below are for a
new project.

> **Complete Guide**: See [PROJECT_SETUP.md](../PROJECT_SETUP.md#project-planning-with-claude-code) for the full workflow.

```bash
# 1. Generate planning documents
/plan <your project description>

# 2. Synthesize into project plan
"Synthesize my planning documents into a project plan"

# 3. Review docs/planning/PROJECT-PLAN.md

# 4. Start development
/git/milestone start feat/phase-0-foundation
```

## Documents

| Document | Purpose | Status |
| ---------- | --------- | -------- |
| [PROJECT-PLAN.md](./PROJECT-PLAN.md) | The live plan: status, work packages, open decisions | Live |
| [asr-lessons-review.md](./asr-lessons-review.md) | What the December 2026 review found | Published |
| [adr/](./adr/README.md) | Architecture decisions | Published |
| [project-vision.md](./project-vision.md) | What & Why | Published |
| [tech-spec.md](./tech-spec.md) | How to build | Published |
| [test-plan-review-gaps.md](./test-plan-review-gaps.md) | Tests T-1 to T-7 for the gaps found in July 2026 | Published |
| [roadmap.md](./roadmap.md) and [phase files](./phases/) | Four-week plan from December 2025 | Superseded |
| [project-plan-template.md](./project-plan-template.md) | Unfilled template | Superseded |

## Using Documents During Development

### Starting a Session

```text
Load context from:
- project-vision.md sections 2-3
- PROJECT-PLAN.md (the work package you are on)
- the ADRs that work package names
- tech-spec.md section [relevant section]

Then implement [feature].
```

### Validating Code

```text
Review this code against:
- tech-spec.md section 6 (security)
- the ADRs that apply (skip superseded ones)

Flag any violations.
```

### Updating Documents

Update documents when:

- **Project Plan**: When a work package changes state
- **ADR**: When making architectural decisions
- **Tech Spec**: When architecture changes
- **PVS**: When scope changes

## Document Relationships

```text
┌─────────────────────────────┐
│   Project Vision & Scope    │  ← WHAT & WHY
└──────────────┬──────────────┘
               │
               ▼
┌─────────────────────────────┐
│  Architecture Decisions     │  ← KEY CHOICES
└──────────────┬──────────────┘
               │
               ▼
┌─────────────────────────────┐
│  Technical Specification    │  ← HOW
└──────────────┬──────────────┘
               │
               ▼
┌─────────────────────────────┐
│  Project Plan               │  ← WHAT NEXT
└─────────────────────────────┘
```

## More Information

- Skill instructions: `.claude/skills/project-planning/SKILL.md`
- Document templates: `.claude/skills/project-planning/templates/`
- Detailed guidance: `.claude/skills/project-planning/reference/`
