"""Centralized exception hierarchy for Audio Processor.

This module provides a structured exception hierarchy for consistent error handling
across the application. All project-specific exceptions inherit from ProjectBaseError.

Exception Hierarchy:
    ProjectBaseError (base for all project exceptions)
    ├── ConfigurationError (configuration/settings issues)
    ├── ValidationError (input/data validation failures)
    ├── ResourceNotFoundError (missing resources/entities)
    ├── AuthenticationError (authentication failures)
    ├── AuthorizationError (permission/access denied)
    ├── ExternalServiceError (third-party service failures)
    │   ├── APIError (external API errors)
    │   └── DatabaseError (database operation errors)
    └── BusinessLogicError (domain/business rule violations)

Usage:
    from audio_processor.core.exceptions import (
        ValidationError,
        ResourceNotFoundError,
        ConfigurationError,
    )

    # Raise with context
    raise ValidationError("Invalid email format", field="email", value=user_input)

    # Handle in API endpoints
    try:
        process_data(input_data)
    except ValidationError as e:
        return {"error": str(e), "details": e.details}
"""

from __future__ import annotations

from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

    # Type for exception details - allows common JSON-serializable types
    # Allows nesting for complex error contexts
    ErrorDetails = dict[
        str,
        str | int | float | bool | dict[str, str | int | float | bool | None] | None,
    ]
else:
    ErrorDetails = dict


class ErrorCode(StrEnum):
    """Machine-readable failure codes used in job records and API bodies."""

    INVALID_FILE_TYPE = "INVALID_FILE_TYPE"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    FILE_TOO_SHORT = "FILE_TOO_SHORT"
    QUALITY_TOO_LOW = "QUALITY_TOO_LOW"
    NO_SPEECH = "NO_SPEECH"
    ASR_NOT_CONFIGURED = "ASR_NOT_CONFIGURED"
    ASR_AUTH_ERROR = "ASR_AUTH_ERROR"
    ASR_ERROR = "ASR_ERROR"
    ASR_TIMEOUT = "ASR_TIMEOUT"
    TRANSCRIPT_PARSE_ERROR = "TRANSCRIPT_PARSE_ERROR"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    INTERNAL_ERROR = "INTERNAL_ERROR"


ERROR_HTTP_STATUS: Final[Mapping[ErrorCode, int]] = MappingProxyType(
    {
        ErrorCode.INVALID_FILE_TYPE: 400,
        ErrorCode.FILE_TOO_LARGE: 413,
        ErrorCode.FILE_TOO_SHORT: 422,
        ErrorCode.QUALITY_TOO_LOW: 422,
        ErrorCode.NO_SPEECH: 422,
        ErrorCode.ASR_NOT_CONFIGURED: 503,
        ErrorCode.ASR_AUTH_ERROR: 502,
        ErrorCode.ASR_ERROR: 502,
        ErrorCode.ASR_TIMEOUT: 504,
        ErrorCode.TRANSCRIPT_PARSE_ERROR: 502,
        ErrorCode.OUTCOME_UNKNOWN: 502,
        ErrorCode.INTERNAL_ERROR: 500,
    }
)


class ProjectBaseError(Exception):
    """Base exception for all Audio Processor errors.

    All custom exceptions in the project should inherit from this class
    to enable unified error handling and logging.

    Args:
        message (str): Human-readable error description.
        details (ErrorDetails | None): Additional context as key-value pairs.
        error_code (str | None): Machine-readable error code.

    Example:
        >>> raise ProjectBaseError("Something went wrong", error_code="ERR001")
    """

    def __init__(
        self,
        message: str,
        *,
        details: ErrorDetails | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}
        self.error_code = error_code

    def to_dict(self) -> dict[str, str | ErrorDetails]:
        """Convert exception to dictionary for API responses.

        Returns:
            dict[str, str | ErrorDetails]: Dictionary with error details suitable for JSON serialization.
        """
        result: dict[str, str | ErrorDetails] = {
            "error": self.__class__.__name__,
            "message": self.message,
        }
        if self.error_code:
            result["code"] = self.error_code
        if self.details:
            result["details"] = self.details
        return result


class ConfigurationError(ProjectBaseError):
    """Configuration-related errors.

    Raised when there are issues with application configuration,
    environment variables, or settings validation.

    Example:
        >>> raise ConfigurationError(
        ...     "Missing required configuration",
        ...     details={"missing_keys": ["DATABASE_URL", "SECRET_KEY"]},
        ... )
    """


class ValidationError(ProjectBaseError):
    """Input validation errors.

    Raised when user input or data fails validation rules.
    Includes field-level error details for form validation.

    Args:
        message (str): Description of the validation failure.
        field (str | None): Name of the field that failed validation.
        value (str | int | float | bool | None): The invalid value (will be sanitized in logs).
        details (ErrorDetails | None): Additional validation context.
        error_code (str | None): Machine-readable error code.

    Example:
        >>> raise ValidationError(
        ...     "Invalid email format",
        ...     field="email",
        ...     value="not-an-email",
        ... )
    """

    def __init__(
        self,
        message: str,
        *,
        field: str | None = None,
        value: str | int | float | bool | None = None,
        details: ErrorDetails | None = None,
        error_code: str | None = None,
    ) -> None:
        details = details or {}
        if field:
            details["field"] = field
        if value is not None:
            # Truncate long values to avoid log bloat
            str_value = str(value)
            details["value"] = (
                str_value[:100] + "..." if len(str_value) > 100 else str_value
            )
        super().__init__(
            message, details=details, error_code=error_code or "VALIDATION_ERROR"
        )


class ResourceNotFoundError(ProjectBaseError):
    """Resource not found errors.

    Raised when a requested resource (entity, file, record) cannot be found.

    Args:
        message (str): Description of what was not found.
        resource_type (str | None): Type of resource (e.g., "User", "Document").
        resource_id (str | None): Identifier of the missing resource.
        details (ErrorDetails | None): Additional context.
        error_code (str | None): Machine-readable error code.

    Example:
        >>> raise ResourceNotFoundError(
        ...     "User not found",
        ...     resource_type="User",
        ...     resource_id="user_123",
        ... )
    """

    def __init__(
        self,
        message: str,
        *,
        resource_type: str | None = None,
        resource_id: str | None = None,
        details: ErrorDetails | None = None,
        error_code: str | None = None,
    ) -> None:
        details = details or {}
        if resource_type:
            details["resource_type"] = resource_type
        if resource_id:
            details["resource_id"] = resource_id
        super().__init__(message, details=details, error_code=error_code or "NOT_FOUND")


class AuthenticationError(ProjectBaseError):
    """Authentication failures.

    Raised when authentication fails (invalid credentials, expired tokens, etc.).

    Args:
        message (str): Description of authentication failure.
        details (ErrorDetails | None): Additional context (avoid including sensitive data).
        error_code (str | None): Machine-readable error code.

    Example:
        >>> raise AuthenticationError("Invalid or expired token")
    """

    def __init__(
        self,
        message: str = "Authentication failed",
        *,
        details: ErrorDetails | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(
            message, details=details, error_code=error_code or "AUTH_FAILED"
        )


class AuthorizationError(ProjectBaseError):
    """Authorization/permission errors.

    Raised when a user lacks permission to perform an action.

    Args:
        message (str): Description of permission failure.
        required_permission (str | None): The permission that was required.
        resource (str | None): The resource access was denied to.
        details (ErrorDetails | None): Additional context.
        error_code (str | None): Machine-readable error code.

    Example:
        >>> raise AuthorizationError(
        ...     "Insufficient permissions",
        ...     required_permission="admin:write",
        ...     resource="settings",
        ... )
    """

    def __init__(
        self,
        message: str = "Permission denied",
        *,
        required_permission: str | None = None,
        resource: str | None = None,
        details: ErrorDetails | None = None,
        error_code: str | None = None,
    ) -> None:
        details = details or {}
        if required_permission:
            details["required_permission"] = required_permission
        if resource:
            details["resource"] = resource
        super().__init__(message, details=details, error_code=error_code or "FORBIDDEN")


class ExternalServiceError(ProjectBaseError):
    """External service/dependency errors.

    Base class for errors from external services (APIs, databases, etc.).

    Args:
        message (str): Description of the service error.
        service_name (str | None): Name of the external service.
        status_code (int | None): HTTP status code if applicable.
        details (ErrorDetails | None): Additional context.
        error_code (str | None): Machine-readable error code.

    Example:
        >>> raise ExternalServiceError(
        ...     "Payment gateway unavailable",
        ...     service_name="Stripe",
        ...     status_code=503,
        ... )
    """

    def __init__(
        self,
        message: str,
        *,
        service_name: str | None = None,
        status_code: int | None = None,
        details: ErrorDetails | None = None,
        error_code: str | None = None,
    ) -> None:
        details = details or {}
        if service_name:
            details["service_name"] = service_name
        if status_code:
            details["status_code"] = status_code
        super().__init__(
            message, details=details, error_code=error_code or "EXTERNAL_SERVICE_ERROR"
        )


class APIError(ExternalServiceError):
    """External API errors.

    Raised when calls to external APIs fail.

    Args:
        message (str): Description of the API error.
        service_name (str | None): Name of the external API.
        status_code (int | None): HTTP status code from the API.
        retry_after (int | None): Seconds to wait before retrying (for rate limits).
        details (ErrorDetails | None): Additional context.
        error_code (str | None): Machine-readable error code.

    Example:
        >>> raise APIError(
        ...     "GitHub API rate limit exceeded",
        ...     service_name="GitHub",
        ...     status_code=429,
        ...     retry_after=60,
        ... )
    """

    def __init__(
        self,
        message: str,
        *,
        service_name: str | None = None,
        status_code: int | None = None,
        retry_after: int | None = None,
        details: ErrorDetails | None = None,
        error_code: str | None = None,
    ) -> None:
        details = details or {}
        if retry_after:
            details["retry_after"] = retry_after
        super().__init__(
            message,
            service_name=service_name,
            status_code=status_code,
            details=details,
            error_code=error_code or "API_ERROR",
        )


class DatabaseError(ExternalServiceError):
    """Database operation errors.

    Raised when database operations fail (connection issues, constraint violations, etc.).

    Args:
        message (str): Description of the database error.
        operation (str | None): The database operation that failed.
        table (str | None): The table/collection involved.
        details (ErrorDetails | None): Additional context.
        error_code (str | None): Machine-readable error code.

    Example:
        >>> raise DatabaseError(
        ...     "Unique constraint violation",
        ...     operation="insert",
        ...     table="users",
        ... )
    """

    def __init__(
        self,
        message: str,
        *,
        operation: str | None = None,
        table: str | None = None,
        details: ErrorDetails | None = None,
        error_code: str | None = None,
    ) -> None:
        details = details or {}
        if operation:
            details["operation"] = operation
        if table:
            details["table"] = table
        super().__init__(
            message,
            service_name="database",
            details=details,
            error_code=error_code or "DATABASE_ERROR",
        )


class BusinessLogicError(ProjectBaseError):
    """Business logic/domain rule violations.

    Raised when operations violate business rules or domain constraints.

    Args:
        message (str): Description of the rule violation.
        rule (str | None): Name of the business rule violated.
        context (ErrorDetails | None): Business context for the violation.
        details (ErrorDetails | None): Additional context.
        error_code (str | None): Machine-readable error code.

    Example:
        >>> raise BusinessLogicError(
        ...     "Insufficient funds for transfer",
        ...     rule="minimum_balance",
        ...     context={"available": 100, "requested": 150},
        ... )
    """

    def __init__(
        self,
        message: str,
        *,
        rule: str | None = None,
        context: ErrorDetails | None = None,
        details: ErrorDetails | None = None,
        error_code: str | None = None,
    ) -> None:
        details = details or {}
        if rule:
            details["rule"] = rule
        if context:
            # Context is a nested dict - pyright struggles with dict invariance
            details["context"] = context  # pyright: ignore[reportArgumentType]
        super().__init__(
            message, details=details, error_code=error_code or "BUSINESS_RULE_VIOLATION"
        )


class AudioProcessorError(ProjectBaseError):
    """Audio processing specific errors.

    Raised when audio processing operations fail (FFmpeg errors, codec issues, etc.).

    Args:
        message (str): Description of the audio processing error.
        operation (str | None): The operation that failed (probe, convert, extract).
        input_format (str | None): Input file format.
        output_format (str | None): Output file format (for conversions).
        details (ErrorDetails | None): Additional context.
        error_code (str | None): Machine-readable error code.

    Example:
        >>> raise AudioProcessorError(
        ...     "FFmpeg conversion failed",
        ...     operation="convert",
        ...     input_format="mp4",
        ...     output_format="wav",
        ... )
    """

    def __init__(
        self,
        message: str,
        *,
        operation: str | None = None,
        input_format: str | None = None,
        output_format: str | None = None,
        details: ErrorDetails | None = None,
        error_code: str | None = None,
    ) -> None:
        details = details or {}
        if operation:
            details["operation"] = operation
        if input_format:
            details["input_format"] = input_format
        if output_format:
            details["output_format"] = output_format
        super().__init__(
            message, details=details, error_code=error_code or "AUDIO_PROCESSING_ERROR"
        )


class TranscriptionError(ExternalServiceError):
    """Speech-to-text errors.

    Raised when a vendor call fails or its response cannot be used. Messages
    must never contain credentials or a full vendor response body.

    Args:
        message (str): Description of the transcription error.
        service_name (str): Name of the transcription service.
        status_code (int | None): HTTP status code if applicable.
        job_id (str | None): Associated job ID.
        details (ErrorDetails | None): Additional context.
        error_code (str | None): Machine-readable error code.
        transient (bool): True only when sending the request again cannot
            repeat work the vendor may already have billed.

    Example:
        >>> raise TranscriptionError(
        ...     "Rate limit exceeded",
        ...     service_name="deepgram",
        ...     status_code=429,
        ...     transient=True,
        ... )
    """

    def __init__(
        self,
        message: str,
        *,
        service_name: str = "asr",
        status_code: int | None = None,
        job_id: str | None = None,
        details: ErrorDetails | None = None,
        error_code: str | None = None,
        transient: bool = False,
    ) -> None:
        details = details or {}
        if job_id:
            details["job_id"] = job_id
        super().__init__(
            message,
            service_name=service_name,
            status_code=status_code,
            details=details,
            error_code=error_code or ErrorCode.ASR_ERROR,
        )
        self.transient = transient


class JobTimeoutError(AudioProcessorError):
    """A job used up its processing time budget.

    Raised inside the job, before the queue's own limit, so that the job can be
    recorded as failed. It is never retried: a re-run would repeat the same
    work against the same budget.

    Args:
        message (str): What ran out of time.
        details (ErrorDetails | None): Additional context.
        error_code (str | None): Machine-readable error code.
    """

    def __init__(
        self,
        message: str = "The job did not finish within its time limit",
        *,
        details: ErrorDetails | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(
            message,
            details=details,
            error_code=error_code or ErrorCode.INTERNAL_ERROR,
        )


# Export all exceptions
__all__ = [
    "ERROR_HTTP_STATUS",
    "APIError",
    "AudioProcessorError",
    "AuthenticationError",
    "AuthorizationError",
    "BusinessLogicError",
    "ConfigurationError",
    "DatabaseError",
    "ErrorCode",
    "ExternalServiceError",
    "JobTimeoutError",
    "ProjectBaseError",
    "ResourceNotFoundError",
    "TranscriptionError",
    "ValidationError",
]
