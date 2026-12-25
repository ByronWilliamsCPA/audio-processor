# One image for both processes of Audio Processor.
#
#   API:    the default command (uvicorn on port 8000)
#   Worker: arq audio_processor.jobs.worker.WorkerSettings
#
# The image holds FFmpeg and the service's Python dependencies. Speech-to-text
# runs at the vendor, so there are no machine-learning or GPU packages.

# =============================================================================
# Stage 1: build the virtual environment
# =============================================================================
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS builder

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.11.16@sha256:440fd6477af86a2f1b38080c539f1672cd22acb1b1a47e321dba5158ab08864d /uv /usr/local/bin/uv

# Use the image's own Python; never download another one.
ENV UV_PYTHON_DOWNLOADS=never

# The extras are what the API and the worker import at run time: "audio" is the
# web framework and the processing pipeline, "jobs" is the ARQ queue.
# Every dependency has a wheel, so no compiler or -dev package is needed.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra audio --extra jobs --no-install-project

COPY src ./src
# #EDGE: security: COPY keeps the file modes of the build host. With a umask of
# 027 or 077 there, the service user could not read the code. The runtime stage
# therefore takes the code from here, after the modes are set.
# #VERIFY: tests/unit/test_deployment_config.py.
RUN chmod -R u=rwX,go=rX src \
    && uv sync --frozen --no-dev --extra audio --extra jobs

# =============================================================================
# Stage 2: runtime
# =============================================================================
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS runtime

ARG BUILD_ENV=production
ENV ENVIRONMENT=${BUILD_ENV}

LABEL org.opencontainers.image.title="Audio Processor"
LABEL org.opencontainers.image.description="Audio transcription API and worker for RAG content pipelines"
LABEL org.opencontainers.image.version="0.1.0"
LABEL org.opencontainers.image.authors="Byron Williams <byron@williamshome.family>"
LABEL org.opencontainers.image.url="https://github.com/ByronWilliamsCPA/audio-processor"
LABEL org.opencontainers.image.source="https://github.com/ByronWilliamsCPA/audio-processor"
LABEL org.opencontainers.image.licenses="MIT"

# FFmpeg is the only package the service adds. TLS roots come with the base
# image, soundfile ships its own libsndfile, and Python does the healthcheck,
# so curl, libsndfile1 and libavcodec-extra are not installed.
#
# Then three things are taken out again:
#  1. The Mesa GPU drivers and the LLVM they pull in (about 190 MB). Debian's
#     FFmpeg depends on them for on-screen rendering through SDL, which a
#     server never does; no FFmpeg program links them.
#  2. mount, su, nsenter and the other util-linux programs, which are never run
#     here and are what the current util-linux advisories describe. (The
#     libraries of that source package have to stay.)
#  3. Every setuid and setgid bit.
#
# #ASSUME: external-resource: FFmpeg loads and decodes without the Mesa drivers,
# and nothing at run time calls a util-linux program. dpkg now records unmet
# dependencies, so run "apt-get install" in this stage before the removal, not
# in an image built on top of this one.
# #VERIFY: the ldd and ffmpeg checks below fail the build if a library is
# missing; scripts/compose_e2e.py runs a job through both stacks on this image.
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
    ca-certificates \
    ffmpeg \
    && apt-get purge -y --allow-remove-essential bsdutils login mount util-linux \
    && dpkg --purge --force-depends \
    libgl1-mesa-dri libglx-mesa0 mesa-libgallium libllvm19 libz3-4 \
    && find / -xdev -perm /6000 -type f -exec chmod a-s {} + \
    && rm -rf /var/lib/apt/lists/* \
    && ldd /usr/bin/ffmpeg /usr/bin/ffprobe > /tmp/check.ldd \
    && ! grep "not found" /tmp/check.ldd \
    && ffmpeg -v error -f lavfi -i sine=duration=1 -c:a flac -f flac /tmp/check.flac \
    && ffprobe -v error /tmp/check.flac \
    && rm /tmp/check.ldd /tmp/check.flac

# Non-root user. It owns only the two data directories; the code and the
# virtual environment stay read-only to it.
RUN groupadd -r appuser && useradd -r -m -g appuser -u 1000 appuser

# Both directories are mount points of volumes shared by the API and the worker.
# A new named volume copies their owner and mode from the image.
RUN mkdir -p /app/temp /app/artifacts \
    && chown appuser:appuser /app/temp /app/artifacts \
    && chmod 0700 /app/temp /app/artifacts

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/src /app/src

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/src \
    AUDIO_TEMP_DIR=/app/temp \
    ARTIFACT_DIR=/app/artifacts

EXPOSE 8000

USER appuser

# The API. The worker runs the same image with:
#   arq audio_processor.jobs.worker.WorkerSettings
CMD ["uvicorn", "audio_processor.api:app", "--host", "0.0.0.0", "--port", "8000"]
