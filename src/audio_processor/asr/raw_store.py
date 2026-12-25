"""Keep paid vendor responses on disk, so no call is paid for twice.

For each request a job makes, the directory holds the response exactly as it
arrived and a sidecar describing it. The sidecar is written last, so a crash
between the two reads as "no saved response". A third file marks a call that
has started and whose outcome is not yet known.

The response holds the full transcript, so files are readable by their owner
only.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final, cast

from audio_processor.asr.base import RawTranscription, RequestParams
from audio_processor.core.files import sync_directory as _sync_directory
from audio_processor.core.files import write_atomic as _write_atomic

_SIDECAR_VERSION: Final = 1
_NAME_DIGEST_CHARS: Final = 16
# Deepgram and ElevenLabs name the repeated parameter differently.
_KEYTERM_PARAMS: Final = ("keyterm", "keyterms")


class DamagedResponseError(Exception):
    """A sidecar exists, but the response it describes cannot be trusted."""


def keyterms_digest(request_params: RequestParams) -> str:
    """Hash the key terms a request sends.

    Args:
        request_params (RequestParams): Parameters of one vendor.

    Returns:
        str: Hex SHA-256 of the sorted terms.
    """
    terms: list[str] = []
    for name in _KEYTERM_PARAMS:
        value = request_params.get(name, [])
        terms += [value] if isinstance(value, str) else value
    return hashlib.sha256("\n".join(sorted(terms)).encode()).hexdigest()


def request_fingerprint(
    *, provider: str, model: str, audio_sha256: str, request_params: RequestParams
) -> str:
    """Identify what one vendor call would send.

    Two calls with the same fingerprint would be billed for the same work. The
    order of repeated parameters does not matter.

    Args:
        provider (str): Vendor name.
        model (str): Model requested.
        audio_sha256 (str): Hex digest of the audio.
        request_params (RequestParams): Parameters without credentials.

    Returns:
        str: Hex SHA-256.
    """
    params = {
        name: sorted(value) if isinstance(value, list) else value
        for name, value in request_params.items()
    }
    canonical = json.dumps(
        {
            "provider": provider,
            "model": model,
            "audio_sha256": audio_sha256,
            "request_params": params,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


class RawStore:
    """Saved responses and call markers of one job.

    Args:
        directory (Path): The job's own folder; created when first written to.
    """

    def __init__(self, directory: Path) -> None:
        self._directory: Path = Path(directory)

    @property
    def directory(self) -> Path:
        """Folder the files are kept in.

        Returns:
            Path: The job's folder.
        """
        return self._directory

    def response_path(self, provider: str, fingerprint: str) -> Path:
        """Where the response of a request is kept.

        Args:
            provider (str): Vendor name.
            fingerprint (str): Value of ``request_fingerprint``.

        Returns:
            Path: File holding the response body, whether or not it exists.
        """
        return self._directory / self._stem(provider, fingerprint, "response")

    def save(self, raw: RawTranscription) -> Path:
        """Write a response and then its sidecar.

        Args:
            raw (RawTranscription): Response as received.

        Returns:
            Path: File holding the response body.
        """
        fingerprint = request_fingerprint(
            provider=raw.provider,
            model=raw.model,
            audio_sha256=raw.audio_sha256,
            request_params=raw.request_params,
        )
        sidecar = {
            "version": _SIDECAR_VERSION,
            "fingerprint": fingerprint,
            "provider": raw.provider,
            "model": raw.model,
            "audio_sha256": raw.audio_sha256,
            "request_params": raw.request_params,
            "keyterms_sha256": keyterms_digest(raw.request_params),
            "response_sha256": hashlib.sha256(raw.body).hexdigest(),
            "received_at": raw.received_at.isoformat(),
            "elapsed_seconds": raw.elapsed_seconds,
            "vendor_cost_usd": (
                None if raw.vendor_cost_usd is None else str(raw.vendor_cost_usd)
            ),
            "request_id": raw.request_id,
        }
        self._make_directory()
        response = self.response_path(raw.provider, fingerprint)
        # #CRITICAL: data-integrity: the response is paid for. It is flushed to
        # disk and renamed into place before the sidecar announces it.
        # #VERIFY: tests/unit/test_asr_raw_store.py interrupts between the two.
        _write_atomic(response, raw.body)
        _write_atomic(
            self._sidecar_path(raw.provider, fingerprint),
            json.dumps(sidecar, indent=2).encode(),
        )
        return response

    def load(self, provider: str, fingerprint: str) -> RawTranscription | None:
        """Read the saved response of a request.

        Args:
            provider (str): Vendor name.
            fingerprint (str): Value of ``request_fingerprint``.

        Returns:
            RawTranscription | None: None when nothing complete was saved.

        Raises:
            DamagedResponseError: If a sidecar exists but it, or the response,
                is unreadable or has changed.
        """
        sidecar = self._sidecar_path(provider, fingerprint)
        if not sidecar.exists():
            return None
        try:
            fields = cast("dict[str, object]", json.loads(sidecar.read_bytes()))
            body = self.response_path(provider, fingerprint).read_bytes()
            if (
                fields["fingerprint"] != fingerprint
                or fields["response_sha256"] != hashlib.sha256(body).hexdigest()
            ):
                msg = "the saved response does not match its sidecar"
                raise DamagedResponseError(msg)
            cost = fields["vendor_cost_usd"]
            request_id = fields["request_id"]
            return RawTranscription(
                provider=str(fields["provider"]),
                model=str(fields["model"]),
                body=body,
                request_params=cast("RequestParams", fields["request_params"]),
                audio_sha256=str(fields["audio_sha256"]),
                received_at=datetime.fromisoformat(str(fields["received_at"])),
                elapsed_seconds=float(cast("float", fields["elapsed_seconds"])),
                vendor_cost_usd=None if cost is None else Decimal(str(cost)),
                request_id=None if request_id is None else str(request_id),
            )
        except (OSError, ValueError, KeyError, TypeError, InvalidOperation) as exc:
            msg = f"the saved response cannot be read ({type(exc).__name__})"
            raise DamagedResponseError(msg) from None

    def load_latest(self, provider: str) -> RawTranscription | None:
        """Read the newest saved response of a vendor, whatever was asked for.

        Args:
            provider (str): Vendor name.

        Returns:
            RawTranscription | None: None when nothing complete was saved.

        Raises:
            DamagedResponseError: If any sidecar of this vendor, or the response
                it describes, is unreadable or has changed.
        """
        found: list[RawTranscription] = []
        for sidecar in self._directory.glob(f"{provider}.*.meta.json"):
            try:
                fields = cast("dict[str, object]", json.loads(sidecar.read_bytes()))
                fingerprint = str(fields["fingerprint"])
            except (OSError, ValueError, KeyError, TypeError) as exc:
                msg = f"the saved response cannot be read ({type(exc).__name__})"
                raise DamagedResponseError(msg) from None
            saved = self.load(provider, fingerprint)
            if saved is None:
                msg = "the saved response does not match its sidecar"
                raise DamagedResponseError(msg)
            found.append(saved)
        return max(found, key=lambda raw: raw.received_at, default=None)

    def begin_call(self, provider: str, fingerprint: str) -> bool:
        """Record, durably, that a billed call is about to start.

        Args:
            provider (str): Vendor name.
            fingerprint (str): Value of ``request_fingerprint``.

        Returns:
            bool: False, and nothing is written, if a call of this vendor is
                already marked as started.

        Raises:
            OSError: If the mark cannot be written. No marker is left.
        """
        self._make_directory()
        marker = self._marker_path(provider)
        record = {
            "fingerprint": fingerprint,
            "started_at": datetime.now(UTC).isoformat(),
        }
        # #CRITICAL: concurrency: exclusive creation means two runs of one job
        # cannot both claim the call.
        # #VERIFY: tests/unit/test_asr_raw_store.py claims twice.
        try:
            descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return False
        try:
            with os.fdopen(descriptor, "wb") as handle:
                _ = handle.write(json.dumps(record).encode())
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            # Nothing is sent when the claim fails (a full disk, say), so the
            # marker must not stay and report a call that never happened.
            marker.unlink(missing_ok=True)
            raise
        _sync_directory(self._directory)
        return True

    def pending_call(self, provider: str) -> str | None:
        """Look for a call that started and has no known outcome.

        Args:
            provider (str): Vendor name.

        Returns:
            str | None: Its fingerprint (empty if the marker is unreadable), or
                None when no call is pending.
        """
        marker = self._marker_path(provider)
        if not marker.exists():
            return None
        try:
            record = cast("dict[str, object]", json.loads(marker.read_bytes()))
            return str(record["fingerprint"])
        except (OSError, ValueError, KeyError, TypeError):
            return ""

    def clear_call(self, provider: str) -> None:
        """Remove the marker once the outcome of a call is known.

        A person can also call this to allow another, possibly billed, attempt
        after ``OUTCOME_UNKNOWN``.

        Args:
            provider (str): Vendor name.
        """
        self._marker_path(provider).unlink(missing_ok=True)
        _sync_directory(self._directory)

    def _make_directory(self) -> None:
        """Create the job folder if it does not exist."""
        if not self._directory.is_dir():
            self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            _sync_directory(self._directory.parent)

    def _stem(self, provider: str, fingerprint: str, kind: str) -> str:
        """Name a file of one request.

        Args:
            provider (str): Vendor name.
            fingerprint (str): Request fingerprint.
            kind (str): ``response`` or ``meta``.

        Returns:
            str: File name.
        """
        return f"{provider}.{fingerprint[:_NAME_DIGEST_CHARS]}.{kind}.json"

    def _sidecar_path(self, provider: str, fingerprint: str) -> Path:
        """Where the sidecar of a request is kept.

        Args:
            provider (str): Vendor name.
            fingerprint (str): Request fingerprint.

        Returns:
            Path: Sidecar file.
        """
        return self._directory / self._stem(provider, fingerprint, "meta")

    def _marker_path(self, provider: str) -> Path:
        """Where the started-call marker of a vendor is kept.

        Args:
            provider (str): Vendor name.

        Returns:
            Path: Marker file.
        """
        return self._directory / f"{provider}.call-started.json"
