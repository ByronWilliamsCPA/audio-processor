"""Audio Processor FastAPI Application.

Provides REST API endpoints for audio file processing, transcription,
and job management.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from typing import TYPE_CHECKING

from fastapi import FastAPI

from audio_processor.api.errors import register_error_handlers
from audio_processor.api.routes import router as audio_router
from audio_processor.api.upload_guard import UploadGuardMiddleware
from audio_processor.core.config import settings
from audio_processor.jobs.queue import deserialize_job, serialize_job
from audio_processor.services.callbacks import CallbackSender
from audio_processor.utils.logging import get_logger, setup_logging

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

logger = get_logger(__name__)


# basedpyright 1.39 typeshed wrongly flags stdlib asynccontextmanager as deprecated
@asynccontextmanager  # pyright: ignore[reportDeprecated]
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage application-scoped resources.

    Logging is set up first, so that nothing later can print a credential. When the Redis job-store backend is configured, opens an ARQ pool and
    attaches a shared :class:`RedisJobStore` to ``app.state`` so the API and the
    worker observe the same job state, then enqueues submitted jobs through it.
    For the default in-memory backend no Redis connection is made. Callbacks
    still being sent are given a moment to finish when the application stops.

    Args:
        app (FastAPI): The FastAPI application.

    Yields:
        None: Control to the running application.
    """
    setup_logging(
        level=settings.log_level,
        json_logs=settings.json_logs,
        include_timestamp=settings.include_timestamp,
    )
    arq_pool = None
    if settings.job_store_backend == "redis":
        from arq import create_pool  # noqa: PLC0415
        from arq.connections import RedisSettings  # noqa: PLC0415

        from audio_processor.core.job_store import RedisJobStore  # noqa: PLC0415

        arq_pool = await create_pool(
            RedisSettings.from_dsn(settings.redis_url),
            job_serializer=serialize_job,
            job_deserializer=deserialize_job,
        )
        app.state.arq_pool = arq_pool
        app.state.job_store = RedisJobStore(arq_pool)
        logger.info("redis_job_store_initialized")
    callbacks = CallbackSender()
    app.state.callbacks = callbacks
    try:
        yield
    finally:
        await callbacks.drain()
        if arq_pool is not None:
            await arq_pool.aclose()
            logger.info("redis_job_store_closed")


# Application metadata
APP_TITLE = "Audio Processor API"
APP_DESCRIPTION = """
Audio file conversion and processing for RAG content pipelines.

## Features

- **Audio Processing**: Submit audio/video files for transcription
- **Speaker Diarization**: Identify and label different speakers
- **Summarization**: Generate AI-powered summaries
- **Quality Assessment**: Analyze audio quality metrics

## Workflow

1. **Submit**: POST /api/v1/process with audio file
2. **Track**: GET /api/v1/status/{job_id} to check progress
3. **Retrieve**: GET /api/v1/results/{job_id} when complete
"""
try:
    _app_version = _pkg_version("audio-processor")
except PackageNotFoundError:
    _app_version = "unknown"
APP_VERSION: str = _app_version

# Create FastAPI application
app = FastAPI(
    title=APP_TITLE,
    description=APP_DESCRIPTION,
    version=APP_VERSION,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_tags=[
        {
            "name": "Audio Processing",
            "description": "Audio file submission, status tracking, and results retrieval",
        },
        {
            "name": "Health",
            "description": "Service health monitoring",
        },
    ],
)

# Include API routes
app.include_router(audio_router)
# The key and the size of an upload are checked before its body is read.
app.add_middleware(UploadGuardMiddleware, path="/api/v1/process")
register_error_handlers(app)


@app.get("/health", tags=["Health"])
async def health_check() -> dict[str, str]:
    """Health check endpoint for container orchestration.

    Returns:
        dict[str, str]: Dictionary with status indicating service health.
    """
    return {"status": "healthy"}


@app.get("/", tags=["Root"])
async def root() -> dict[str, str]:
    """Root endpoint with API information.

    Returns:
        dict[str, str]: Dictionary with API title and version.
    """
    return {
        "title": APP_TITLE,
        "version": APP_VERSION,
        "docs": "/docs",
    }
