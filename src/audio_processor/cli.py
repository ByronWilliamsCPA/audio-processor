"""Command-line interface for Audio Processor.

``process`` transcribes one local file with the service's own stages; ``hello``
and ``config`` demonstrate Click with structured logging.
"""

import math
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, NoReturn

import click
from structlog.stdlib import BoundLogger

from audio_processor.core.config import settings
from audio_processor.core.exceptions import (
    ErrorCode,
    ProjectBaseError,
    ValidationError,
)
from audio_processor.core.failures import describe_failure
from audio_processor.utils.logging import get_logger, setup_logging

if TYPE_CHECKING:
    from audio_processor.core.models import JobResult

logger: BoundLogger = get_logger(__name__)

# The transcript was written, but the cross-check that was asked for was not done.
EXIT_CROSS_CHECK_FAILED: Final = 3
# Click would otherwise show the docstring, with its argument list.
_PROCESS_HELP: Final = """Transcribe one local FILE and write the output files.

No Redis or server is needed. The vendor keys and every other setting come from
the environment or .env, as for the service. Exit status 3 means the transcript
was written but the cross-check could not be done.
"""
# #EDGE: payment: a second command started while the first still waits on the
# vendor finds the same mark as a crashed call, so the advice to delete it must
# not come first.
# #VERIFY: tests/integration/test_cli_process.py reads the advice.
_AFTER_UNKNOWN: Final = (
    "If another run is still working in this output directory, delete nothing: "
    "wait for it to end, then run the command again. Otherwise see raw/ there. "
    "Deleting the vendor's *.call-started.json file, or its *.response.json and "
    "*.meta.json if the saved response is damaged, allows one more call, which "
    "may be billed again."
)


@dataclass
class CLIContext:
    """Typed context object for Click commands."""

    debug: bool = False


@click.group()
@click.version_option(package_name="audio-processor", prog_name="audio_processor")
@click.option(
    "--debug",
    is_flag=True,
    help="Enable debug logging",
)
@click.pass_context
def cli(ctx: click.Context, debug: bool) -> None:
    """Audio Processor - Audio file conversion and processing for RAG content pipelines.

    Args:
        ctx (click.Context): Click context object for sharing data between commands.
        debug (bool): Enable debug logging output.
    """
    # Store typed context object for subcommands
    ctx.obj = CLIContext(debug=debug)

    if debug:
        logger.debug("Debug mode enabled")


@cli.command()
@click.option(
    "--name",
    "-n",
    type=str,
    default="World",
    help="Name to greet",
)
@click.pass_context
def hello(ctx: click.Context, name: str) -> None:
    """Greet the user with a personalized message.

    Args:
        ctx (click.Context): Click context object.
        name (str): Name to include in greeting.
    """
    try:
        # Click's ctx.obj is typed as Any - this is expected
        assert isinstance(ctx.obj, CLIContext)  # pyright: ignore[reportAny]
        cli_ctx: CLIContext = ctx.obj

        logger.info(
            "Processing hello command",
            name=name,
            debug=cli_ctx.debug,
        )

        message = f"Hello, {name}!"
        click.echo(message)

        logger.info("Command completed successfully", result=message)

    except Exception as e:
        logger.exception("Command failed", error=str(e))
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.pass_context
def config(ctx: click.Context) -> None:
    """Display current configuration settings.

    Shows configuration values from environment variables or defaults.

    Args:
        ctx (click.Context): Click context object.
    """
    try:
        # Click's ctx.obj is typed as Any - this is expected
        assert isinstance(ctx.obj, CLIContext)  # pyright: ignore[reportAny]
        cli_ctx: CLIContext = ctx.obj

        logger.info("Retrieving configuration")

        click.echo("Current Configuration:")
        click.echo("  Project: Audio Processor")
        click.echo("  Version: 0.1.0")
        click.echo(f"  Debug: {cli_ctx.debug}")
        click.echo(f"  Log Level: {settings.log_level}")

        logger.info("Configuration displayed successfully")

    except Exception as e:
        logger.exception("Failed to display configuration", error=str(e))
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)


def _refuse(code: str, message: str, *hints: str) -> NoReturn:
    """Print why the command failed and exit with status 1.

    Args:
        code (str): The agreed code of the failure.
        message (str): What happened, already safe to show.
        *hints (str): What the user can do about it.
    """
    click.echo(f"Error [{code}]: {message}", err=True)
    for hint in hints:
        click.echo(hint, err=True)
    sys.exit(1)


def _say_waiting(seconds: float) -> None:
    """Explain why the command has not ended yet.

    Args:
        seconds (float): The most it may still wait.
    """
    wait = math.ceil(seconds)
    click.echo(f"Waiting up to {wait} s for the second vendor's answer.", err=True)
    click.echo("It may be billed already, and stopping now loses it.", err=True)


def _sent(reused: bool | None, requests: int | None) -> str:
    """Say whether a vendor was sent anything by this run.

    Args:
        reused (bool | None): Whether a saved response was used.
        requests (int | None): Requests sent.

    Returns:
        str: In words.
    """
    return (
        "saved response reused, nothing sent"
        if reused
        else f"requests sent: {requests}"
    )


def _summary(result: "JobResult", output_dir: Path) -> list[str]:
    """Say what was done and what it cost.

    Args:
        result (JobResult): What the run reports.
        output_dir (Path): Where the files went.

    Returns:
        list[str]: Lines for the terminal.
    """
    heard = result.transcription
    sent = _sent(heard.reused_saved_response, heard.vendor_requests)
    main = (
        f"{heard.provider} {heard.model}: {heard.word_count} words, "
        f"{heard.speaker_count} speakers, {heard.duration_seconds:.0f} s of audio, "
        f"cost ${heard.cost_usd} ({sent})"
    )
    lines = [f"Wrote {len(result.artifacts)} files to {output_dir}", main]
    check = result.cross_check
    if check is not None and check.transcribed:
        sent = _sent(check.reused_saved_response, check.vendor_requests)
        second = (
            f"cross-check: {check.provider} {check.model}, cost ${check.cost_usd} "
            f"({sent}); differences are in review.json"
        )
        lines.append(second)
    return lines


@cli.command(help=_PROCESS_HELP)
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "--output-dir",
    "-o",
    required=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="Folder for the output files. A rerun into it does not pay again.",
)
@click.option("--provider", help="Speech-to-text vendor: deepgram or elevenlabs.")
@click.option(
    "--keyterm",
    "keyterms",
    multiple=True,
    help="Name or term to expect; repeat or separate by commas.",
)
@click.option("--language", help="Language code such as en or pt-BR, or multi.")
@click.option("--summary", is_flag=True, help="Ask for a summary (English only).")
@click.option(
    "--cross-check",
    is_flag=True,
    help="Also ask the other vendor, at a second fee; see review.json.",
)
@click.pass_context
def process(
    ctx: click.Context,
    *,
    file: Path,
    output_dir: Path,
    provider: str | None,
    keyterms: tuple[str, ...],
    language: str | None,
    summary: bool,
    cross_check: bool,
) -> None:
    """Transcribe one local FILE and write the output files.

    No Redis or server is needed. The vendor keys and every other setting come
    from the environment or .env, as for the service. Exit status 3 means the
    transcript was written but the cross-check could not be done.

    Args:
        ctx (click.Context): Click context object.
        file (Path): Audio or video file.
        output_dir (Path): Folder for the output files.
        provider (str | None): Speech-to-text vendor.
        keyterms (tuple[str, ...]): Names and terms to expect.
        language (str | None): Language of the recording.
        summary (bool): Whether to ask for a summary.
        cross_check (bool): Whether to also ask the second vendor.
    """
    # Click's ctx.obj is typed as Any - this is expected
    assert isinstance(ctx.obj, CLIContext)  # pyright: ignore[reportAny]
    debug = ctx.obj.debug
    # Installs the redaction of keys before anything can log.
    setup_logging(level="DEBUG" if debug else "WARNING")
    try:
        # The pipeline needs the audio extra; the other commands do not.
        from audio_processor.jobs.local import (  # noqa: PLC0415
            process_file,
            resolve_options,
        )
    except ImportError as exc:
        _refuse(
            ErrorCode.INTERNAL_ERROR,
            f"This command needs the audio extra; {exc.name} is not installed",
            "Install it with: pip install 'audio-processor[audio]'",
        )

    try:
        options = resolve_options(
            provider=provider,
            language=language,
            keyterms=keyterms,
            summarize=summary,
            cross_check=cross_check,
        )
        result = process_file(file, output_dir, options, on_wait=_say_waiting)
    except ProjectBaseError as exc:
        code, message = describe_failure(exc, stage="processing")
        hints = [_AFTER_UNKNOWN] if code is ErrorCode.OUTCOME_UNKNOWN else []
        # A refused option or folder has no job code; the API names it this way.
        refused = isinstance(exc, ValidationError) and code is ErrorCode.INTERNAL_ERROR
        _refuse("INVALID_REQUEST" if refused else code, message, *hints)
    except OSError as exc:
        # strerror only: the full message of an OSError names server paths.
        _refuse(ErrorCode.INTERNAL_ERROR, f"{type(exc).__name__}: {exc.strerror}")
    except Exception as exc:  # noqa: BLE001 - never print an unknown message
        logger.debug(
            "command_failed",
            error_type=type(exc).__name__,
            traceback="".join(traceback.format_tb(exc.__traceback__)),
        )
        _, message = describe_failure(exc, stage="processing")
        _refuse(ErrorCode.INTERNAL_ERROR, f"{message} ({type(exc).__name__})")

    for line in _summary(result, output_dir):
        click.echo(line)
    check = result.cross_check
    if check is not None and not check.transcribed:
        click.echo(
            f"Cross-check not done [{check.error_code}]: {check.error}", err=True
        )
        if check.error_code == ErrorCode.OUTCOME_UNKNOWN:
            click.echo(_AFTER_UNKNOWN, err=True)
        sys.exit(EXIT_CROSS_CHECK_FAILED)


if __name__ == "__main__":
    cli()
