"""Configuration settings for Audio Processor.

Settings are loaded from environment variables.
Pydantic-settings handles the parsing and validation.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final, Literal
from urllib.parse import urlsplit

import platformdirs
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# A shared secret is sent as a header value and has to resist guessing.
_CALLBACK_SECRET: Final = re.compile(r"[\x21-\x7e]{16,}")
_HOST_ENTRY_FORM: Final = (
    "CALLBACK_ALLOWED_HOSTS is a comma-separated list of host or host:port "
    "entries, without a scheme, a path or a wildcard; write an international "
    "name in its xn-- form"
)


def parse_callback_hosts(value: str) -> frozenset[tuple[str, int | None]]:
    """Read the list of hosts a callback may be sent to.

    Args:
        value (str): Comma-separated ``host`` or ``host:port`` entries.

    Returns:
        frozenset[tuple[str, int | None]]: Lower-case ASCII host names with the
        port, or None for the default port of the URL's scheme.

    Raises:
        ValueError: If an entry is anything but a host with an optional port.
    """
    hosts: set[tuple[str, int | None]] = set()
    for entry in (part.strip() for part in value.split(",")):
        if not entry:
            continue
        # #CRITICAL: security: this list is what stops a caller from having the
        # service post to any address it can reach, so an entry that could be
        # read two ways is refused rather than guessed at.
        # #VERIFY: tests/unit/test_callback_rules.py.
        parts = urlsplit(f"//{entry}")
        host, port = parts.hostname, parts.port
        if (
            not host
            # Encoded here and in the sender by different rules otherwise: one
            # written with a sharp s would allow the domain with "ss".
            or not entry.isascii()
            or parts.netloc != entry
            or "@" in entry
            or "*" in entry
            or any(c.isspace() for c in entry)
        ):
            raise ValueError(_HOST_ENTRY_FORM)
        hosts.add((host.encode("idna").decode("ascii"), port))
    return frozenset(hosts)


class Settings(BaseSettings):
    """Configuration settings for the application.

    Settings are loaded from environment variables. Audio processing settings
    include speech-to-text vendors, Redis for the job queue, and audio
    preparation parameters. Each field is documented via its ``Field``
    description; see the field definitions below for details.
    """

    model_config = SettingsConfigDict(
        # Read from the working directory if present; the environment wins.
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="",  # No prefix - use exact env var names
        case_sensitive=False,
        extra="ignore",
        # #CRITICAL: security: a failed check names no input. The input is every
        # setting read, API keys included, and an uncaught error at startup
        # prints it before logging and its redaction are set up.
        # #VERIFY: tests/unit/test_config_errors.py.
        hide_input_in_errors=True,
    )

    # ==========================================================================
    # General Settings
    # ==========================================================================
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    json_logs: bool = False
    include_timestamp: bool = True
    environment: Literal["development", "staging", "production"] = "development"

    # ==========================================================================
    # Speech-to-text Configuration
    # ==========================================================================
    asr_provider: Literal["deepgram", "elevenlabs"] = Field(
        default="deepgram",
        description="Vendor used when a request does not name one",
    )
    asr_language: str = Field(
        default="en",
        description="Language assumed when a request does not give one",
    )
    asr_keyterms: str = Field(
        default="",
        description="Comma-separated names and terms sent with every request",
    )
    asr_timeout_seconds: float = Field(
        default=900.0,
        gt=0,
        description="Longest wait for one vendor response, in seconds",
    )
    asr_max_attempts: int = Field(
        default=3,
        ge=1,
        le=5,
        description="Attempts for errors that cannot have been billed",
    )
    deepgram_api_key: SecretStr | None = Field(
        default=None,
        description="Deepgram API key",
    )
    deepgram_base_url: str = Field(
        default="https://api.deepgram.com",
        description="Deepgram API origin",
    )
    deepgram_model: str = Field(
        default="nova-3",
        description="Deepgram model",
    )
    deepgram_mip_opt_out: bool = Field(
        default=True,
        description="Opt out of Deepgram's model improvement program",
    )
    elevenlabs_api_key: SecretStr | None = Field(
        default=None,
        description="ElevenLabs API key",
    )
    elevenlabs_base_url: str = Field(
        default="https://api.elevenlabs.io",
        description="ElevenLabs API origin",
    )
    elevenlabs_model: str = Field(
        default="scribe_v3",
        description="ElevenLabs speech-to-text model",
    )

    # ==========================================================================
    # Output Configuration
    # ==========================================================================
    artifact_dir: str = Field(
        default_factory=lambda: str(
            Path(platformdirs.user_data_dir("audio_processor")) / "artifacts"
        ),
        description="Directory holding saved vendor responses and output files",
    )
    review_budget_minutes: float = Field(
        default=10.0,
        ge=0.0,
        description="Listening time the review queue of each transcript targets",
    )

    # ==========================================================================
    # Redis Configuration
    # ==========================================================================
    redis_url: str = Field(
        default="redis://localhost:6379/0",
        description="Redis connection URL for job queue and caching",
    )

    # ==========================================================================
    # Audio Processing Configuration
    # ==========================================================================
    audio_temp_dir: str = Field(
        default=platformdirs.user_cache_dir("audio_processor"),
        description="Temporary directory for audio file processing",
    )
    audio_max_file_size_mb: int = Field(
        default=500,
        ge=1,
        le=2000,
        description="Maximum audio file size in megabytes",
    )
    audio_max_duration_hours: float = Field(
        default=4.0,
        ge=0.1,
        le=24.0,
        description="Maximum audio duration in hours",
    )
    audio_target_sample_rate: int = Field(
        default=16000,
        description="Target sample rate for preprocessing (Hz)",
    )
    audio_target_channels: int = Field(
        default=1,
        description="Target number of channels (1=mono, 2=stereo)",
    )

    # ==========================================================================
    # Quality Assessment Configuration
    # ==========================================================================
    quality_snr_excellent_db: float = Field(
        default=25.0,
        description="SNR threshold for excellent quality (dB)",
    )
    quality_snr_good_db: float = Field(
        default=15.0,
        description="SNR threshold for good quality (dB)",
    )
    quality_snr_fair_db: float = Field(
        default=10.0,
        description="SNR threshold for fair quality (dB)",
    )
    quality_max_silence_ratio: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="Maximum acceptable silence ratio before warning",
    )
    quality_max_clipping_ratio: float = Field(
        default=0.01,
        ge=0.0,
        le=1.0,
        description="Maximum acceptable clipping ratio before warning",
    )

    # ==========================================================================
    # Job Processing Configuration
    # ==========================================================================
    job_max_retries: int = Field(
        default=3,
        ge=1,
        le=10,
        description=(
            "Most times one job is run: redelivery after a stopped worker, and "
            "retries after vendor errors that cannot have been billed. Input and "
            "time-limit failures are never retried."
        ),
    )
    job_timeout_seconds: int = Field(
        default=1800,
        gt=0,
        description="Processing time budget of one job, in seconds",
    )
    worker_max_jobs: int = Field(
        default=2,
        ge=1,
        le=32,
        description="Jobs one worker process runs at the same time",
    )
    job_result_ttl_seconds: int = Field(
        default=86400,
        description="Time to keep job results in Redis (seconds)",
    )
    job_store_backend: Literal["memory", "redis"] = Field(
        default="memory",
        description=(
            "Backend for job state. 'memory' is process-local (dev/single "
            "process); 'redis' shares state between the API and the worker."
        ),
    )
    enqueue_enabled: bool = Field(
        default=False,
        description=(
            "Enqueue submitted jobs to the ARQ worker. Requires the 'redis' "
            "job store backend so the worker and API share job state."
        ),
    )

    # ==========================================================================
    # API Configuration
    # ==========================================================================
    public_base_url: str = Field(
        default="",
        description=(
            "Address clients reach the API at, such as https://audio.example. "
            "Completion callbacks link to results under it; without it the "
            "link is a path."
        ),
    )
    api_host: str = Field(
        default="0.0.0.0",  # noqa: S104
        description="API server host",
    )
    api_port: int = Field(
        default=8000,
        description="API server port",
    )

    # ==========================================================================
    # API Security
    # ==========================================================================
    auth_required: bool = Field(
        default=False,
        description="Require a valid X-API-Key header on /api/v1 endpoints",
    )
    api_keys: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "Comma-separated API keys accepted when auth_required is true. "
            "Provide via the API_KEYS environment variable / secret."
        ),
    )
    rate_limit_enabled: bool = Field(
        default=False,
        description="Enable per-client rate limiting on expensive endpoints",
    )
    rate_limit_requests: int = Field(
        default=60,
        ge=1,
        description="Maximum requests allowed per rate-limit window",
    )
    rate_limit_window_seconds: int = Field(
        default=60,
        ge=1,
        description="Length of the rate-limit window in seconds",
    )

    # ==========================================================================
    # Status callbacks
    # ==========================================================================
    callback_allowed_hosts: str = Field(
        default="",
        description=(
            "Comma-separated host or host:port entries that callback_url may "
            "name. Empty turns callbacks off. An entry without a port allows "
            "only the default port of the URL's scheme."
        ),
    )
    callback_secret: SecretStr | None = Field(
        default=None,
        description=(
            "Sent in the X-Callback-Secret header of every callback so the "
            "receiver can check the sender. Required with allowed hosts."
        ),
    )
    callback_allow_http: bool = Field(
        default=False,
        description="Allow callbacks over http, which sends the secret unencrypted",
    )
    callback_timeout_seconds: float = Field(
        default=10.0,
        ge=0.1,
        le=60.0,
        description="Longest one callback request may take",
    )
    callback_max_attempts: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Most times one callback is sent before it is given up",
    )

    @field_validator(
        "deepgram_api_key", "elevenlabs_api_key", "callback_secret", mode="before"
    )
    @classmethod
    def _blank_key_is_unset(cls, value: object) -> object:
        """Treat an empty or whitespace-only key or secret as not configured.

        Args:
            value (object): Raw value from the environment or caller.

        Returns:
            object: None for a blank string, otherwise the value unchanged.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("callback_secret")
    @classmethod
    def _check_callback_secret(cls, value: SecretStr | None) -> SecretStr | None:
        """Refuse a secret that is too weak or cannot be a header value.

        Args:
            value (SecretStr | None): Configured secret.

        Returns:
            SecretStr | None: The value unchanged.

        Raises:
            ValueError: If it is short or holds more than visible ASCII.
        """
        if value is not None and not _CALLBACK_SECRET.fullmatch(
            value.get_secret_value()
        ):
            msg = "CALLBACK_SECRET needs 16 or more visible ASCII characters"
            raise ValueError(msg)
        return value

    @field_validator("callback_allowed_hosts")
    @classmethod
    def _check_callback_hosts(cls, value: str) -> str:
        """Refuse a list of hosts that cannot be read, at startup.

        Args:
            value (str): Configured entries.

        Returns:
            str: The value unchanged.
        """
        _ = parse_callback_hosts(value)
        return value

    @field_validator("public_base_url")
    @classmethod
    def _check_public_base_url(cls, value: str) -> str:
        """Refuse a base address that could not be joined to a path.

        Args:
            value (str): Configured address.

        Returns:
            str: The address without a trailing slash.

        Raises:
            ValueError: If it is not a plain http or https address.
        """
        address = value.strip().rstrip("/")
        if not address:
            return ""
        parts = urlsplit(address)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or "@" in parts.netloc
            # A bare "?" or "#" parses as an empty part and would still swallow
            # the path joined after it.
            or "?" in address
            or "#" in address
        ):
            msg = "PUBLIC_BASE_URL must be an http or https address without a query"
            raise ValueError(msg)
        return address

    @field_validator("redis_url")
    @classmethod
    def _check_redis_url(cls, value: str) -> str:
        """Refuse a URL that would later fail with the password in the message.

        Args:
            value (str): Configured Redis URL.

        Returns:
            str: The value unchanged.

        Raises:
            ValueError: If the URL cannot be split as written.
        """
        # #CRITICAL: security: an unencoded "/", "#", "?" or "[" in a password
        # splits the URL in the wrong place, and the queue library's error then
        # quotes a piece of the password as a port or database number.
        # #VERIFY: tests/unit/test_config_errors.py.
        try:
            parts = urlsplit(value)
            split_wrong = False
            if parts.scheme != "unix":
                _ = parts.port, int(parts.path.lstrip("/") or 0)
                split_wrong = "@" in parts.query + parts.fragment
        except ValueError:
            split_wrong = True
        if split_wrong:
            msg = (
                "REDIS_URL cannot be read; percent-encode reserved characters "
                "such as # ? / [ in the password"
            )
            raise ValueError(msg)
        return value

    @property
    def max_file_size_bytes(self) -> int:
        """Maximum file size in bytes.

        Returns:
            int: File size limit converted from megabytes to bytes.
        """
        return self.audio_max_file_size_mb * 1024 * 1024

    @property
    def max_duration_seconds(self) -> float:
        """Maximum audio duration in seconds.

        Returns:
            float: Duration limit converted from hours to seconds.
        """
        return self.audio_max_duration_hours * 3600

    @property
    def callback_host_set(self) -> frozenset[tuple[str, int | None]]:
        """Hosts a callback may be sent to.

        Returns:
            frozenset[tuple[str, int | None]]: Parsed
            ``callback_allowed_hosts``; empty when callbacks are off.
        """
        return parse_callback_hosts(self.callback_allowed_hosts)

    @property
    def api_key_set(self) -> frozenset[str]:
        """Configured API keys as a set.

        Returns:
            frozenset[str]: Frozenset of non-empty, stripped API keys parsed from ``api_keys``.
        """
        raw = self.api_keys.get_secret_value()
        return frozenset(key.strip() for key in raw.split(",") if key.strip())

    @model_validator(mode="after")
    def _check_callbacks_have_secret(self) -> Settings:
        """Ensure no callback is ever sent without the shared secret.

        Returns:
            Settings: The validated settings instance.

        Raises:
            ValueError: If hosts are allowed and no secret is set.
        """
        if self.callback_host_set and self.callback_secret is None:
            msg = "CALLBACK_ALLOWED_HOSTS requires CALLBACK_SECRET"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _check_auth_has_keys(self) -> Settings:
        """Ensure authentication is configured with at least one key.

        Returns:
            Settings: The validated settings instance.

        Raises:
            ValueError: If ``auth_required`` is set with no API keys, which
                would reject every request at runtime.
        """
        if self.auth_required and not self.api_key_set:
            msg = "auth_required=True requires at least one key in api_keys"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _check_enqueue_requires_redis(self) -> Settings:
        """Ensure enqueueing is only enabled with a shared Redis store.

        Returns:
            Settings: The validated settings instance.

        Raises:
            ValueError: If ``enqueue_enabled`` is set without the Redis backend
                (jobs would otherwise be enqueued where the worker cannot see
                them, and never processed).
        """
        if self.enqueue_enabled and self.job_store_backend != "redis":
            msg = "enqueue_enabled requires job_store_backend='redis'"
            raise ValueError(msg)
        return self


# A single, global instance of the settings
settings = Settings()
