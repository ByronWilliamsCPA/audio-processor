"""Turn skipped tests into failures where the real services must be present.

A skip is right on a developer machine that has no FFmpeg or Redis. In the CI
job that installs them it means a test did not run, and pytest would still exit
with success. ``tests/integration/conftest.py`` imports these two hooks, which
cover a ``skipif`` or ``skip`` marker, ``pytest.skip`` in a test or a fixture,
``importorskip`` while a module is collected, and ``xfail(run=False)``, which
pytest reports as an expected failure although nothing ran.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Generator


def _fail_a_skip(report: pytest.CollectReport | pytest.TestReport) -> None:
    """Mark a skipped report as failed when ``REQUIRE_SERVICES=1``.

    Args:
        report (pytest.CollectReport | pytest.TestReport): Report to change.
    """
    # An expected failure is also reported as "skipped". The test did run,
    # unless pytest marks the reason with [NOTRUN].
    expected = getattr(report, "wasxfail", None)
    if not report.skipped or (expected is not None and "[NOTRUN]" not in expected):
        return
    if os.environ.get("REQUIRE_SERVICES") != "1":
        return
    detail = report.longrepr
    reason = detail[2] if isinstance(detail, tuple) else str(expected or detail)
    report.outcome = "failed"
    report.longrepr = f"REQUIRE_SERVICES=1 allows no skipped test. {reason}"
    if expected is not None:
        # pytest does not count a failed report that still carries this.
        del report.wasxfail


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport() -> Generator[
    None, pytest.TestReport, pytest.TestReport
]:
    """Check each phase of each test.

    Yields:
        None: Once, to receive the report.

    Returns:
        pytest.TestReport: The report, failed if it was a forbidden skip.
    """
    report = yield
    _fail_a_skip(report)
    return report


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report() -> Generator[
    None, pytest.CollectReport, pytest.CollectReport
]:
    """Check the collection of each module.

    Yields:
        None: Once, to receive the report.

    Returns:
        pytest.CollectReport: The report, failed if it was a forbidden skip.
    """
    report = yield
    _fail_a_skip(report)
    return report
