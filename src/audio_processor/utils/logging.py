"""Structured logging configuration using structlog and rich.

Provides JSON-formatted logs for production environments with rich console
output for development. All logs include contextual information for debugging
and monitoring.

Features:
- Rich console output for development
- JSON-formatted logs for production
- Correlation ID support for distributed tracing
- Performance logging helpers

Note: Module named "logging" intentionally shadows stdlib for project-specific
configuration.
"""

import json
import logging
import re
import sys
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

import structlog
from rich.console import Console
from rich.logging import RichHandler
from structlog.stdlib import BoundLogger
from typing_extensions import override

from audio_processor.core.redaction import configured_secrets, redact

if TYPE_CHECKING:
    from structlog.types import EventDict, Processor
else:
    # Type aliases for runtime - only used during static type checking, not at runtime
    # These provide fallback definitions when TYPE_CHECKING is False
    EventDict = dict
    Processor = object

# Global console for rich output (stderr for proper output separation)
console = Console(stderr=True)

# Marks the handler and record factory this module installed.
_OURS: Final = "audio_processor_logging"
# These log one line per request, with the query string. The query string of a
# transcription request holds the key terms, which may be people's names.
_QUIET_LOGGERS: Final = ("httpx", "httpcore")


def _name_directory(text: str, directory: str, label: str) -> str:
    """Replace a directory's path with a label, keeping what follows it.

    Args:
        text (str): Text about to be logged.
        directory (str): Configured directory.
        label (str): What to call it.

    Returns:
        str: The text without the path. A relative or root directory changes
            nothing, because its text would match ordinary words.
    """
    path = Path(directory)
    if not path.is_absolute() or len(path.parts) < 2:
        return text
    # Not "/data/temporary" for "/data/temp".
    return re.sub(rf"{re.escape(str(path))}(?![\w.-])", label, text)


def _clean(text: str) -> str:
    """Remove secrets and the server's data paths from a log line.

    Args:
        text (str): Text about to be logged.

    Returns:
        str: The text, unshortened.
    """
    from audio_processor.core.config import settings  # noqa: PLC0415

    # #CRITICAL: security: FFmpeg output, OS errors and file arguments name job
    # files by their full path.
    # #VERIFY: tests/integration/test_job_pipeline.py searches a job's log.
    directories = (
        (settings.audio_temp_dir, "[temp]"),
        (settings.artifact_dir, "[artifacts]"),
    )
    # Longest first, in case one holds the other.
    for directory, label in sorted(directories, key=lambda d: -len(d[0])):
        text = _name_directory(text, directory, label)
    return redact(text, *configured_secrets(settings), limit=None)


def _redact_record(record: logging.LogRecord) -> None:
    """Remove secrets from one log record, keeping its shape where possible.

    Args:
        record (logging.LogRecord): The record, changed in place.
    """
    try:
        message = record.getMessage()
    except (KeyError, TypeError, ValueError):
        record.msg, record.args = _clean(f"{record.msg} {record.args}"), ()
    else:
        if _clean(message) != message:
            # Some formatters (uvicorn's access log) read the arguments, so
            # try cleaning those before replacing the whole message.
            if isinstance(record.args, tuple):
                record.args = tuple(
                    _clean(value) if isinstance(value, str) else value
                    for value in record.args
                )
            message = record.getMessage()
            if _clean(message) != message:
                record.msg, record.args = _clean(message), ()
    if record.exc_info and record.exc_info[0] is not None:
        # Formatters print exc_text when it is set instead of formatting
        # exc_info again. The plain traceback holds no local variables.
        text = "".join(traceback.format_exception(*record.exc_info))
        record.exc_text = _clean(text.rstrip("\n"))


def _install_redaction() -> None:
    """Redact every log record of this process, whoever creates it.

    A record factory is used rather than a filter because it also covers
    handlers that others add, such as those of uvicorn and ARQ.
    """
    previous = logging.getLogRecordFactory()
    if getattr(previous, _OURS, False):
        return

    def factory(*args: object, **kwargs: object) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        _redact_record(record)
        return record

    setattr(factory, _OURS, True)
    logging.setLogRecordFactory(factory)


class _JsonLines(logging.Formatter):
    """Write every record as one JSON object on one line.

    Records from structlog arrive rendered. Those of the queue, the server and
    other libraries arrive as text and are given the same fields here.

    Args:
        include_timestamp (bool): Whether to add the time to those records.
    """

    def __init__(self, *, include_timestamp: bool) -> None:
        super().__init__()
        self._include_timestamp = include_timestamp

    @override
    def format(self, record: logging.LogRecord) -> str:
        """Render one record.

        Args:
            record (logging.LogRecord): The record, already redacted.

        Returns:
            str: A JSON object.
        """
        message = record.getMessage()
        try:
            rendered = cast("object", json.loads(message))
        except ValueError:
            rendered = None
        if isinstance(rendered, dict) and "event" in rendered:
            return message
        line = {
            "event": message,
            "logger": record.name,
            "level": record.levelname.lower(),
        }
        if self._include_timestamp:
            made = datetime.fromtimestamp(record.created, UTC)
            line["timestamp"] = made.isoformat().replace("+00:00", "Z")
        if record.exc_text:
            line["exception"] = record.exc_text
        return json.dumps(line)


def setup_logging(
    level: str = "INFO",
    json_logs: bool = False,
    include_timestamp: bool = True,
    include_correlation: bool = True,
) -> None:
    """Configure structured logging for the application.

    Sets up both standard logging and structlog with appropriate handlers
    for the environment (JSON for production, rich console for development).

    Args:
        level (str): Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL).
            Defaults to INFO.
        json_logs (bool): If True, output JSON logs (production mode). If False,
            use rich console formatting (development mode). Defaults to False.
        include_timestamp (bool): Whether to include timestamps in log output.
            Defaults to True.
        include_correlation (bool): Whether to include correlation IDs from request
            context in log output. Defaults to True. Requires API framework.

    Example:
        >>> # Development setup
        >>> setup_logging(level="DEBUG", json_logs=False)

        >>> # Production setup with correlation
        >>> setup_logging(level="INFO", json_logs=True, include_correlation=True)
    """
    log_level = getattr(logging, level.upper(), logging.INFO)

    # #CRITICAL: security: keys must never reach the logs. Rich tracebacks can
    # print local variables, and messages can quote headers or URLs.
    # #VERIFY: tests/unit/test_logging_setup.py and the vendor failure test in
    # tests/integration/test_job_pipeline.py search the output for the key.
    _install_redaction()

    handler: logging.Handler = (
        logging.StreamHandler(sys.stdout)
        if json_logs
        else RichHandler(
            console=console,
            rich_tracebacks=False,
            show_time=include_timestamp,
            show_level=True,
            show_path=True,
        )
    )
    handler.setFormatter(
        _JsonLines(include_timestamp=include_timestamp)
        if json_logs
        else logging.Formatter("%(message)s")
    )
    setattr(handler, _OURS, True)
    root = logging.getLogger()
    # Replace only the handler of an earlier call: others (a test runner's, a
    # host application's) stay, and see redacted records.
    for existing in list(root.handlers):
        if getattr(existing, _OURS, False):
            root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(log_level)
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    # Define a no-op processor for when timestamp is disabled
    def noop_processor(
        _logger: object,  # WrappedLogger from structlog - opaque type
        _method_name: str,
        event_dict: EventDict,
    ) -> EventDict:
        """No-op processor that passes through the event dict unchanged.

        Args:
            _logger (object): Structlog wrapped logger instance (unused).
            _method_name (str): Log method name (unused).
            event_dict (EventDict): Event dictionary to process.

        Returns:
            EventDict: Unmodified event dictionary.
        """
        return event_dict

    # Configure structlog processors
    processors: list[Processor] = [
        structlog.stdlib.filter_by_level,
        # Values bound for the current task or thread, such as the job id.
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        (
            structlog.processors.TimeStamper(fmt="iso")
            if include_timestamp
            else noop_processor
        ),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
    ]

    if json_logs:
        # Production: JSON logs for easy parsing and aggregation
        processors.append(structlog.processors.JSONRenderer())
    else:
        # Development: console output, in color on a terminal
        processors.append(
            structlog.dev.ConsoleRenderer(
                colors=sys.stderr.isatty(),
                exception_formatter=structlog.dev.plain_traceback,
            )
        )

    structlog.configure(
        processors=processors,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        # Off, so that a later call takes effect for loggers already used.
        cache_logger_on_first_use=False,
    )


def get_logger(name: str) -> BoundLogger:
    """Get a structured logger instance.

    Creates or retrieves a structlog logger with the given name. This should
    typically be called with __name__ to create module-specific loggers.

    Args:
        name (str): Logger name (typically __name__ of the module).

    Returns:
        BoundLogger: Configured structlog logger instance with methods like:
        - logger.info()
        - logger.debug()
        - logger.warning()
        - logger.error()
        - logger.exception()

    Example:
        >>> logger = get_logger(__name__)
        >>> logger.info("Processing started", document_id="doc_001")
        >>> logger.warning("Low confidence", confidence=0.45, threshold=0.5)
        >>> logger.error("Processing failed", error="file_not_found")
    """
    # Cast to BoundLogger for type checking - structlog.get_logger returns
    # a BoundLogger when configured with stdlib LoggerFactory
    return cast("BoundLogger", structlog.get_logger(name))


def log_performance(
    logger: BoundLogger,
    operation: str,
    duration_ms: float,
    success: bool = True,
    **context: object,
) -> None:
    """Log performance metrics for an operation.

    Provides a standardized way to log performance data with operation name,
    duration, success status, and additional context.

    Args:
        logger (BoundLogger): Structlog logger instance from get_logger().
        operation (str): Name of the operation being timed.
        duration_ms (float): Duration in milliseconds.
        success (bool): Whether the operation succeeded. Defaults to True.
        **context (object): Additional context key-value pairs to include in the log.

    Example:
        >>> logger = get_logger(__name__)
        >>> log_performance(
        ...     logger,
        ...     operation="image_processing",
        ...     duration_ms=42.5,
        ...     success=True,
        ...     image_count=10,
        ...     output_dir="/results",
        ... )
    """
    logger.info(
        "performance",
        operation=operation,
        duration_ms=round(duration_ms, 2),
        success=success,
        **context,
    )


# Example usage and testing
if __name__ == "__main__":
    # Setup for development (rich console)
    setup_logging(level="DEBUG", json_logs=False)

    logger = get_logger(__name__)

    logger.debug("Debug message", extra_field="debug_value")
    logger.info("Processing started", document_id="doc_001", pages=10)
    logger.warning("Low confidence detection", confidence=0.42, threshold=0.5)
    logger.error("Failed to process", error="file_not_found", path="./missing.pdf")

    log_performance(
        logger,
        operation="image_quality_assessment",
        duration_ms=15.3,
        success=True,
        model="resnet18",
    )

    # Example of structured error logging
    def _raise_example_error() -> None:
        """Helper function to demonstrate error logging.

        Raises:
            ValueError: Always raised with example error message.
        """
        error_msg = "Example error for demonstration"
        raise ValueError(error_msg)

    try:
        _raise_example_error()
    except ValueError:  # Narrow exception to expected type
        logger.exception("Unexpected error during processing")
