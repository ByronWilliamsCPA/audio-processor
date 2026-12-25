"""Audio processing services.

This package contains the core services for audio file processing:
- AudioConverter: FFmpeg wrapper for format conversion and extraction
- QualityAssessor: Audio quality analysis and scoring
- build_document: Docling DOM document generation
- render_artifacts: Every transcript artifact (TXT, SRT, VTT, HTML, JSON)
"""

from __future__ import annotations

from audio_processor.services.audio_converter import AudioConverter
from audio_processor.services.dom_builder import build_document
from audio_processor.services.quality_assessor import QualityAssessor
from audio_processor.services.transcript_formatter import (
    ARTIFACT_CONTENT_TYPES,
    render_artifacts,
)

__all__ = [
    "ARTIFACT_CONTENT_TYPES",
    "AudioConverter",
    "QualityAssessor",
    "build_document",
    "render_artifacts",
]
