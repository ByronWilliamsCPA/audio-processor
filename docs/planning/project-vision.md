---
title: "Audio Processor - Project Vision & Scope"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Document the project vision, scope, and success criteria."
tags:
  - planning
  - scope
component: Strategy
source: "/plan command generation"
---

> **Status**: Active | **Version**: 1.1 | **Updated**: 2026-12-25
> **What changed on 2026-12-25**: Statements that measurements or later decisions disproved were corrected in place. The
> reasons are in [ADR-005 to ADR-011](./adr/README.md). For what works today, see the status table in
> [PROJECT-PLAN.md](./PROJECT-PLAN.md).

## TL;DR

Audio Processor converts audio/video files into structured, RAG-ready content through speech-to-text from an outside vendor (Deepgram by default) and speaker diarization, outputting unified Docling DOM format for direct integration with the Foundry RAG pipeline (Unify, then Chunk).

## Problem Statement

### Pain Point

The document track of the Foundry pipeline (Prepare-Doc, `image-preprocessing-detector`) handles text documents and images but lacks support for audio content. Organizations increasingly need to ingest meeting recordings, podcasts, interviews, and video content into knowledge bases, but this content remains unsearchable and disconnected from document-based knowledge without a parallel audio processing path.

### Target Users

- **Primary**: Knowledge management teams and researchers who need to index audio/video content alongside documents
- **Context**: Processing meeting recordings, interviews, podcasts, and educational content for semantic search and retrieval in a unified RAG system accessed through a shared web UI

### Success Metrics

- **Transcription Accuracy**: No target. There is no human-checked transcript to measure against ([ADR-008](./adr/adr-008-no-accuracy-claims-without-a-reference.md))
- **Processing Speed**: < 0.2x real-time end to end (1 hour of audio in < 12 minutes), not yet measured on a recording of realistic length
- **Pipeline Integration**: 100% compatibility with downstream chunking and vector indexing (no special handling required)
- **Cost Efficiency**: < $0.50 per hour of audio processed, without the optional second-vendor cross-check
- **Uptime**: > 99.5% excluding external API dependencies

## Solution Overview

### Core Value

Audio Processor transforms spoken content into searchable, attributable text chunks that integrate directly with existing document processing pipelines, enabling unified semantic search across all content types.

### Key Capabilities (MVP)

1. **Universal Audio Ingestion**: Accept audio files (MP3, WAV, M4A, FLAC, OGG, AAC) and video files (MP4, MOV, AVI, MKV, WEBM) with automatic audio extraction from video
2. **Transcription**: Deepgram Nova-3 by default or ElevenLabs Scribe v3, with diarization, key terms, word-level timestamps, and confidence scores ([ADR-005](./adr/adr-005-asr-provider-strategy.md))
3. **Speaker Attribution**: Diarization by the vendor, giving a speaker number for each word without separate processing steps
4. **Content Summarization**: Optional Deepgram summary, off by default because a live summary invented content
5. **RAG Integration**: Output Docling Document Object Model (DOM) format matching the document track for unified downstream processing

## Scope Definition

### In Scope (MVP)

- ✅ **Audio/Video Support**: All major audio formats plus video files with audio extraction via FFmpeg
- ✅ **Vendor Processing**: Transcription, diarization, key terms and an optional summary in a single API call
- ✅ **Quality Assessment**: Pre-transcription quality analysis (SNR, silence ratio, clipping detection) with user warnings
- ✅ **Long File Handling**: Files up to 4 hours sent whole. No splitting, because it restarts speaker labels ([ADR-005](./adr/adr-005-asr-provider-strategy.md))
- ✅ **Docling DOM Output**: Speaker turns in time order under 10-minute headings, delivered inside `TranscriptMetadata.json` ([ADR-009](./adr/adr-009-turn-ordered-dom-and-transcript-metadata.md))
- ✅ **Key Terms**: Names and jargon sent with a request so that the vendor expects them
- ✅ **Job Management**: Async processing via ARQ and Redis with status tracking, progress updates, and retry logic
- ✅ **Playback URLs**: Media fragment URIs for timestamp-based playback links in RAG responses
- ✅ **Review Aids**: A machine-draft notice on every readable output and a list of passages to check first ([ADR-010](./adr/adr-010-human-review-aids.md))

### Out of Scope

- ❌ **Real-time Streaming**: Batch processing only (real-time transcription excluded)
- ❌ **Speaker Identification**: Anonymous speaker labels only (no name matching)
- ❌ **Audio Enhancement**: No noise reduction, equalization, silence cutting, loudness change, or audio cleanup ([ADR-006](./adr/adr-006-minimal-audio-conditioning.md))
- ❌ **Translation**: Single-language output only (the caller names the language; language detection is not supported)
- ❌ **Custom Models**: No domain-specific training (key terms are in scope, see above)
- 🔄 **Local ASR Deployment**: Deferred. Until it exists, all audio goes to an outside vendor
- 🔄 **Advanced Analytics**: Sentiment analysis, topic extraction, action item detection deferred

## Constraints

### Technical

- **Platform**: Python 3.12 CLI application with FastAPI endpoints
- **Language**: Python with UV package manager, Ruff linting, BasedPyright type checking
- **Performance**:
  - Process 1 hour of audio in < 12 minutes end-to-end
  - Support files up to 4 hours (longer files are rejected)
  - Max file size: 500 MB by default. The Ingest contract says 2 GB; see the open decisions in [PROJECT-PLAN.md](./PROJECT-PLAN.md#open-decisions-for-the-owner)
- **External Dependencies**:
  - Deepgram or ElevenLabs API (critical path - no offline mode)
  - FFmpeg for media manipulation
  - Redis for job queue and status

### Business

- **Timeline**: Work packages without dates, in [PROJECT-PLAN.md](./PROJECT-PLAN.md)
- **Resources**: Single developer, leveraging existing RAG pipeline infrastructure
- **Cost Model**: List prices read on 2026-12-25. Deepgram Nova-3: $0.0043/minute, plus $0.0013/minute with key terms (about $0.34/hour). ElevenLabs Scribe: $0.20/hour, plus $0.05/hour with key terms

## Integration Architecture

```text
Ingest (rag-processor)
    │
    ├── Route: Documents/Images → Prepare-Doc (image-preprocessing-detector)
    │                               ↓
    │                        DocumentMetadata.json
    │                               ↓
    └── Route: Audio/Video    → Prepare-Audio (audio_processor/)
                                    ↓
                             Vendor transcription
                                    ↓
                             TranscriptMetadata.json
                                    ↓
                  Unify (both tracks meet here; audio track skips OCR)
                                    ↓
                             DoclingDOM.json
                                    ↓
                       Chunk (same logic for all content types)
                                    ↓
                             RAGChunkSet.json
                                    ↓
          ── pipeline ends; applications consume the chunks ──
                                    ↓
                  Applications: embedding and vector indexing
```

## Assumptions to Validate

- [ ] A person has corrected part of a real recording, so that accuracy can be measured at all
- [ ] Vendor diarization separates speakers well enough for a reviewer to follow a real meeting
- [ ] The turn-ordered Docling DOM gives useful passages once Unify and Chunk exist
- [ ] Downstream pipeline (chunking, embedding, vector indexing) handles audio-sourced DOMs without modification
- [ ] Processing cost stays under $0.50/hour including API calls and compute
- [ ] Redis queue handles expected job volumes with adequate retry/persistence

## Related Documents

- [Project Plan](./PROJECT-PLAN.md)
- [Architecture Decisions](./adr/README.md)
- [Technical Spec](./tech-spec.md)
- [ASR Lessons Review](./asr-lessons-review.md)
