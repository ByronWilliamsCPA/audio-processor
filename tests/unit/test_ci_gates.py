"""The merge gates must be able to fail.

Each test takes a shell script out of the workflow file and runs it with bash,
so the script that is tested is the script CI runs. The four gate jobs report
the checks that branch protection requires, under exactly these names.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gates run bash on Linux runners"
)

_WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"

# Workflow file, job id, required check name, step that decides the result.
_GATES = [
    ("ci.yml", "gate", "CI Gate", "Aggregate CI result"),
    (
        "security-analysis.yml",
        "security-gate-validation",
        "Security Gate Validation",
        "Check security scan results",
    ),
    (
        "pr-validation.yml",
        "validation-summary",
        "Dependency & Standards Validation",
        "Check validation results",
    ),
    ("reuse.yml", "gate", "Check REUSE Compliance", "Aggregate REUSE result"),
]
_GATE_IDS = [name for _, _, name, _ in _GATES]


def _job(workflow: str, job: str) -> dict[str, Any]:
    document = YAML(typ="safe").load((_WORKFLOWS / workflow).read_text("utf-8"))
    return document["jobs"][job]


def _step(job: dict[str, Any], name: str) -> dict[str, Any]:
    return next(step for step in job["steps"] if step.get("name") == name)


def _bash(script: str, cwd: Path, env: dict[str, str]) -> int:
    path = cwd / "step.sh"
    path.write_text(script, encoding="utf-8")
    # The flags GitHub uses for a step that names no shell.
    return subprocess.run(  # noqa: S603 - the script is the workflow's own
        ["/usr/bin/env", "bash", "-e", str(path)],
        cwd=cwd,
        # Only PATH is passed on: a gate must not depend on the test run.
        env={"PATH": os.environ.get("PATH", os.defpath), **env},
        check=False,
    ).returncode


def _run_gate(
    job: dict[str, Any], step_name: str, results: dict[str, str], cwd: Path
) -> int:
    def fill(text: str) -> str:
        return re.sub(
            r"\$\{\{\s*needs\.([\w-]+)\.result\s*\}\}",
            lambda match: results[match.group(1)],
            text,
        )

    step = _step(job, step_name)
    env = {key: fill(value) for key, value in step.get("env", {}).items()}
    env["GITHUB_STEP_SUMMARY"] = str(cwd / "summary.md")
    return _bash(fill(step["run"]), cwd, env)


@pytest.mark.parametrize(("workflow", "job_id", "name", "step"), _GATES, ids=_GATE_IDS)
def test_a_gate_keeps_its_required_name_and_always_runs(
    workflow: str, job_id: str, name: str, step: str
) -> None:
    job = _job(workflow, job_id)

    assert job["name"] == name
    # A skipped required check counts as passed, so the gate must not be skipped
    # when a job it needs fails.
    assert job["if"] == "always()"


@pytest.mark.parametrize(
    ("workflow", "job_id", "needed"),
    [
        ("ci.yml", "gate", ["ci", "media"]),
        ("security-analysis.yml", "security-gate-validation", ["security"]),
        ("pr-validation.yml", "validation-summary", ["dead-code", "link-check"]),
        ("reuse.yml", "gate", ["reuse"]),
    ],
    ids=_GATE_IDS,
)
def test_a_gate_waits_for_its_jobs_and_cannot_ignore_a_failure(
    workflow: str, job_id: str, needed: list[str]
) -> None:
    job = _job(workflow, job_id)

    # The other tests run over whatever a gate needs, so dropping a job from
    # the list would pass them all.
    assert job["needs"] == needed
    assert "continue-on-error" not in job
    for step in job["steps"]:
        assert "continue-on-error" not in step
        if "run" in step:
            assert "if" not in step


def test_the_integration_job_always_runs_and_allows_no_skip() -> None:
    job = _job("ci.yml", "media")
    run = _step(job, "Run tests that need FFmpeg and Redis")

    assert "if" not in job
    assert "continue-on-error" not in job
    assert all("continue-on-error" not in step for step in job["steps"])
    assert run["env"]["REQUIRE_SERVICES"] == "1"
    assert "pytest tests/integration " in run["run"]


@pytest.mark.parametrize(("workflow", "job_id", "name", "step"), _GATES, ids=_GATE_IDS)
def test_a_gate_passes_when_everything_it_needs_passed(
    workflow: str, job_id: str, name: str, step: str, tmp_path: Path
) -> None:
    job = _job(workflow, job_id)

    assert _run_gate(job, step, dict.fromkeys(job["needs"], "success"), tmp_path) == 0


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped"])
@pytest.mark.parametrize(("workflow", "job_id", "name", "step"), _GATES, ids=_GATE_IDS)
def test_a_gate_fails_when_any_job_it_needs_did_not_succeed(
    workflow: str, job_id: str, name: str, step: str, result: str, tmp_path: Path
) -> None:
    job = _job(workflow, job_id)

    for needed in job["needs"]:
        results = dict.fromkeys(job["needs"], "success") | {needed: result}
        assert _run_gate(job, step, results, tmp_path) != 0, f"{needed}={result}"


@pytest.mark.parametrize(
    ("report", "passes"),
    [
        ("| Status | Count |\n|---|---|\n| 🔍 Total       | 276   |\n", True),
        ("| 🔍 Total       | 0     |\n", False),
        # What the action leaves behind when lychee itself could not start.
        ("[Full Github Actions output](https://example.invalid/run)\n", False),
    ],
    ids=["checked", "nothing-checked", "no-report"],
)
def test_the_link_job_fails_unless_links_were_checked(
    report: str, passes: bool, tmp_path: Path
) -> None:
    job = _job("pr-validation.yml", "link-check")
    (tmp_path / "lychee").mkdir()
    (tmp_path / "lychee" / "out.md").write_text(report, encoding="utf-8")

    status = _bash(_step(job, "Check that links were checked")["run"], tmp_path, {})

    assert (status == 0) is passes


def _blocked_runners() -> list[tuple[str, str, list[str]]]:
    """List every job step that blocks network access, with what it allows."""
    found = []
    for path in sorted(_WORKFLOWS.glob("*.yml")):
        document = YAML(typ="safe").load(path.read_text("utf-8"))
        for job_id, job in document["jobs"].items():
            for step in job.get("steps", []):
                options = step.get("with", {})
                if options.get("egress-policy") == "block":
                    allowed = str(options.get("allowed-endpoints", "")).split()
                    found.append((path.name, job_id, allowed))
    return found


def test_no_job_blocks_the_network_without_an_allow_list() -> None:
    # harden-runner with an empty list left a gate job that ran every step and
    # never reported, so the required check stayed pending.
    empty = [(path, job) for path, job, allowed in _blocked_runners() if not allowed]

    assert empty == []


@pytest.mark.parametrize(("workflow", "job_id", "name", "step"), _GATES, ids=_GATE_IDS)
def test_a_required_gate_can_always_report(
    workflow: str, job_id: str, name: str, step: str
) -> None:
    # A gate that blocked the network passed every step and was cancelled: the
    # runner's connection to GitHub's results service was among those dropped.
    policies = [
        entry.get("with", {}).get("egress-policy")
        for entry in _job(workflow, job_id)["steps"]
    ]

    assert "block" not in policies, name


@pytest.mark.parametrize(("workflow", "job_id", "name", "step"), _GATES, ids=_GATE_IDS)
def test_a_required_gate_holds_nothing_worth_sending_out(
    workflow: str, job_id: str, name: str, step: str
) -> None:
    # What makes an open network acceptable for these jobs.
    job = _job(workflow, job_id)
    actions = [entry["uses"].split("@")[0] for entry in job["steps"] if "uses" in entry]

    assert job["permissions"] == {}, name
    assert actions == ["step-security/harden-runner"], name


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is on GitHub runners")
@pytest.mark.parametrize(
    ("changes", "threshold", "passes"),
    [
        ({}, "80", True),
        ({"killed": 75, "survived": 20}, "80", True),  # 5 timeouts count.
        ({"killed": 75, "survived": 20}, "81", False),
        ({"killed": 0, "survived": 0, "timeout": 0, "total": 0}, "0", False),
        ({"check_was_interrupted_by_user": 1}, "80", False),
        ({}, "eighty", False),
    ],
    ids=["good", "at-limit", "below", "nothing-tested", "interrupted", "bad-limit"],
)
def test_the_mutation_job_fails_below_its_score(
    changes: dict[str, int], threshold: str, passes: bool, tmp_path: Path
) -> None:
    stats = {
        "killed": 85,
        "survived": 10,
        "total": 100,
        "no_tests": 0,
        "skipped": 0,
        "suspicious": 0,
        "timeout": 5,
        "check_was_interrupted_by_user": 0,
        "segfault": 0,
    } | changes
    (tmp_path / "mutants").mkdir()
    (tmp_path / "mutants" / "mutmut-cicd-stats.json").write_text(json.dumps(stats))
    step = _step(_job("mutation-testing.yml", "mutation"), "Check the mutation score")

    status = _bash(
        step["run"],
        tmp_path,
        {"THRESHOLD": threshold, "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md")},
    )

    assert (status == 0) is passes


def test_the_mutation_job_mutates_files_that_exist() -> None:
    root = _WORKFLOWS.parents[1]
    config = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))
    mutmut = config["tool"]["mutmut"]

    named = mutmut["only_mutate"] + mutmut["pytest_add_cli_args_test_selection"]

    # A renamed module would otherwise drop out of the score without a word.
    assert [path for path in named if not (root / path).is_file()] == []
