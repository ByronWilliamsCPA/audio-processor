"""The service reads a ``.env`` file, and the environment wins over it."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_SCRIPT = (
    "from audio_processor.core.config import settings; "
    "print(settings.deepgram_api_key.get_secret_value(), settings.log_level)"
)
_SOURCES = str(Path(__file__).resolve().parents[2] / "src")


def test_the_env_file_is_read_and_the_environment_wins(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "DEEPGRAM_API_KEY=from-the-file\nLOG_LEVEL=WARNING\nNOT_A_SETTING=1\n"  # pragma: allowlist secret
    )
    env = {k: v for k, v in os.environ.items() if k != "DEEPGRAM_API_KEY"}

    result = subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, "-c", _SCRIPT],
        cwd=tmp_path,
        env=env | {"LOG_LEVEL": "ERROR", "PYTHONPATH": _SOURCES},
        check=True,
        capture_output=True,
        text=True,
    )

    assert result.stdout.split() == ["from-the-file", "ERROR"]
