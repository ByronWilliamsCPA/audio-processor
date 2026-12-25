"""The integration job must fail when a test is skipped.

Each case runs a real pytest on a few generated test files that load the same
guard as ``tests/integration/conftest.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

_ROOT = Path(__file__).resolve().parents[2]
_GUARD = """
from tests.skip_guard import pytest_make_collect_report, pytest_runtest_makereport
"""
_MARKED = """
import pytest

pytestmark = pytest.mark.skipif(True, reason="ffmpeg is not installed")

def test_needs_ffmpeg():
    raise AssertionError("never runs")
"""
_IN_THE_TEST = """
import pytest

def test_gives_up():
    pytest.skip("no server")
"""
_IN_A_FIXTURE = """
import pytest

@pytest.fixture
def server():
    pytest.skip("redis-server is not installed")

def test_needs_redis(server):
    raise AssertionError("never runs")
"""
_WHOLE_MODULE = """
import pytest

pytest.importorskip("a_module_that_does_not_exist")

def test_never_collected():
    raise AssertionError("never runs")
"""
_NEVER_RUN = """
import pytest

@pytest.mark.xfail(run=False, reason="ffmpeg is not installed")
def test_never_runs():
    raise AssertionError("never runs")
"""
_EXPECTED_FAILURE = """
import pytest

@pytest.mark.xfail(reason="known defect", strict=True)
def test_known_defect():
    raise AssertionError("expected")

def test_passes():
    pass
"""


def _run(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    *,
    required: bool,
) -> pytest.RunResult:
    if required:
        monkeypatch.setenv("REQUIRE_SERVICES", "1")
    else:
        monkeypatch.delenv("REQUIRE_SERVICES", raising=False)
    monkeypatch.setenv("PYTHONPATH", str(_ROOT))
    pytester.makeconftest(_GUARD)
    pytester.makepyfile(test_sample=source)
    return pytester.runpytest_subprocess("-p", "no:cacheprovider")


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        (_MARKED, "ffmpeg is not installed"),
        (_IN_THE_TEST, "no server"),
        (_IN_A_FIXTURE, "redis-server is not installed"),
        (_WHOLE_MODULE, "a_module_that_does_not_exist"),
        (_NEVER_RUN, "ffmpeg is not installed"),
    ],
    ids=["skipif", "skip", "fixture", "module", "xfail-not-run"],
)
def test_a_skip_fails_the_run_where_services_are_required(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    reason: str,
) -> None:
    result = _run(pytester, monkeypatch, source, required=True)

    assert result.ret != pytest.ExitCode.OK
    result.stdout.fnmatch_lines([f"*REQUIRE_SERVICES*{reason}*"])


@pytest.mark.parametrize(
    "source", [_MARKED, _IN_THE_TEST, _IN_A_FIXTURE], ids=["skipif", "skip", "fixture"]
)
def test_a_skip_stays_a_skip_on_a_developer_machine(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    result = _run(pytester, monkeypatch, source, required=False)

    assert result.ret == pytest.ExitCode.OK
    result.assert_outcomes(skipped=1)


def test_an_expected_failure_is_not_a_skip(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(pytester, monkeypatch, _EXPECTED_FAILURE, required=True)

    assert result.ret == pytest.ExitCode.OK
    result.assert_outcomes(passed=1, xfailed=1)


def test_the_integration_folder_uses_the_guard() -> None:
    conftest = (_ROOT / "tests" / "integration" / "conftest.py").read_text("utf-8")

    assert "pytest_make_collect_report" in conftest
    assert "pytest_runtest_makereport" in conftest
