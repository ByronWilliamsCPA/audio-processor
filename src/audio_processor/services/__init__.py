"""Audio processing services.

This package contains the core services for audio file processing:

- ``audio_converter``: FFmpeg wrapper for preparing audio
- ``callbacks``: status callbacks to the sender of a job
- ``quality_assessor``: audio quality measurement
- ``dom_builder``: Docling DOM document generation
- ``transcript_formatter``: every transcript artifact (TXT, SRT, VTT, HTML, JSON)

Import from the module you need. Nothing is imported here, so that using one
service does not load the libraries of the others (the API must not load
Docling, and the quality check must not either).
"""
