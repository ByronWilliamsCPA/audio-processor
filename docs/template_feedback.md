---
title: "Template Feedback"
schema_type: common
status: published
owner: core-maintainer
purpose: "Document template issues for upstream fixes."
tags:
  - documentation
---
<!--
SPDX-FileCopyrightText: 2025 Byron Williams <byron@williamshome.family>
SPDX-License-Identifier: CC-BY-4.0
-->

> **Purpose**: Document issues discovered in this project that should be addressed in the [cookiecutter-python-template](https://github.com/ByronWilliamsCPA/cookiecutter-python-template).
>
> **Generated From**: cookiecutter-python-template v0.1.0
> **Project Created**: __PROJECT_CREATION_DATE__

---

## How to Use This File

When working on this project, if you discover any issue that originates from the template itself (not project-specific), add it here with the following format:

```markdown
### [Short Title]

- **Priority**: Critical / High / Medium / Low
- **Category**: [Configuration / Documentation / Tooling / Structure / CI/CD / Security / Other]
- **Discovered**: YYYY-MM-DD

**Issue**: [Clear description of what's wrong or missing]

**Context**: [How was this discovered? What were you trying to do?]

**Suggested Fix**: [What should the template do differently?]

**Affected Files**: [List template files that need changes]
```

---

## Feedback Items

<!-- Add your feedback below this line -->

### Several workflows missing harden-runner step

- **Priority**: Medium
- **Category**: CI/CD
- **Discovered**: 2026-05-15

**Issue**: Several workflow jobs that `runs-on: ubuntu-latest` are missing the `step-security/harden-runner` step. OpenSSF Scorecard "Pinned-Dependencies" and "Token-Permissions" checks expect every runner-executing job to start with `harden-runner` (with at minimum `egress-policy: audit`).

**Context**: Discovered during a security review of the workflows. The CodeQL, fuzzing, SLSA provenance, release-sign, and dead-code/link-check jobs already use harden-runner, but several jobs do not:

- `dependency-review.yml` -> `dependency-review` job
- `codecov.yml` -> `report-failure` job
- `fips-compatibility.yml` -> `fips-check` and `fips-runtime-test` jobs
- `sonarcloud.yml` -> `check-secrets` and `sonarcloud` jobs
- `pr-validation.yml` -> `validation-summary` job

**Suggested Fix**: Add `harden-runner` (SHA-pinned) as the first step of every job that has `runs-on:` and `steps:`. Reusable-workflow "thin caller" jobs (only `uses:`) cannot host steps, so harden-runner must be added inside the called reusable workflow instead.

```yaml
steps:
  - name: Harden the runner
    uses: step-security/harden-runner@ab7a9404c0f3da075243ca237b5fac12c98deaa5 # v2.19.3
    with:
      egress-policy: audit
```

**Affected Files**: Templates for the listed workflows under `{{cookiecutter.project_slug}}/.github/workflows/`.

---

### Unpinned third-party action in dependency-review.yml

- **Priority**: High
- **Category**: Security / Supply Chain
- **Discovered**: 2026-05-15

**Issue**: `dependency-review.yml` uses `actions/dependency-review-action@v4` (a floating tag), while every other workflow in the template SHA-pins its actions. Floating tags allow upstream tag re-points and undermine the SHA-pin policy.

**Context**: Caught by `grep -rn 'uses:' .github/workflows/ | grep -vE '@[0-9a-f]{40}'`. Only the dependency-review action is unpinned.

**Suggested Fix**: Pin to a specific commit SHA with version comment:

```yaml
uses: actions/dependency-review-action@2031cfc080254a8a887f58cffee85186f0e49e48 # v4.9.0
```

**Affected Files**: `{{cookiecutter.project_slug}}/.github/workflows/dependency-review.yml`

---

### Workflows checkout without `persist-credentials: false`

- **Priority**: Medium
- **Category**: Security / CI/CD
- **Discovered**: 2026-05-15

**Issue**: Several `actions/checkout` invocations omit `persist-credentials: false`. The default behavior leaves `GITHUB_TOKEN` available in the runner's git config, which any subsequent step (including untrusted dependencies installed by `uv sync`) can use to push to the repo.

**Context**: Discovered during security review. Workflows like `dependency-review.yml`, `fips-compatibility.yml`, `sonarcloud.yml`, `slsa-provenance.yml`, `release-sign.yml`, and `cifuzzy.yml` either omit it or only sometimes include it. `codeql.yml` already does this correctly.

**Suggested Fix**: Add `persist-credentials: false` to every `actions/checkout` that does not need to push:

```yaml
- name: Checkout repository
  uses: actions/checkout@<sha> # vX.Y.Z
  with:
    persist-credentials: false
```

**Affected Files**: All template workflows that perform `actions/checkout` without requiring git push.

---

### No path-traversal / file-validation helpers shipped for audio pipelines

- **Priority**: Medium
- **Category**: Security / Structure
- **Discovered**: 2026-05-15

**Issue**: The "audio" optional-dependency group declares an audio pipeline stack (`fastapi`, `python-multipart`, `librosa`, `pydub`, `ffmpeg-python`, `soundfile`, `silero-vad`, `deepgram-sdk`) but the template ships no reference implementation or helper utilities for the security-critical primitives every audio pipeline needs:

1. Path-traversal-safe upload landing (`Path.resolve()` containment check inside a configured upload root).
2. Content-based file-type detection (magic bytes via `python-magic` or `filetype`), not extension-based.
3. Streaming size limits during upload (DoS via large files / decompression bombs).
4. Safe external-process invocation patterns for `ffmpeg` (argument lists, absolute binary path, validated input paths, timeout, resource limits).

When developers reach for this extras group they tend to introduce these primitives ad-hoc, often insecurely.

**Context**: Discovered during a security review where the request was to audit "file upload, path construction, file format detection, ffmpeg invocation". The codebase had no such code yet, but the extras group invites it.

**Suggested Fix**: Ship a `src/{{cookiecutter.package_name}}/audio/` reference module with:

- `paths.py` -- `safe_resolve_under(root: Path, candidate: Path) -> Path` that raises on traversal.
- `detection.py` -- `detect_audio_format(path: Path) -> AudioFormat` using magic bytes with a strict allow-list.
- `processing.py` -- `run_ffmpeg(input_path, output_path, *, timeout, max_output_size)` that constructs an argument list, never `shell=True`, validates both paths are under the configured roots, and enforces a wall-clock + output-size budget.
- `uploads.py` -- FastAPI dependency that streams to disk with a hard byte cap.

Plus matching unit tests in `tests/unit/audio/` covering traversal, size-bomb, and bad-magic-bytes cases.

**Affected Files**:

- New: `{{cookiecutter.project_slug}}/src/{{cookiecutter.package_name}}/audio/*.py` (gated on `audio` extra being selected).
- New: `{{cookiecutter.project_slug}}/tests/unit/audio/*.py`.

---

### Python Syntax Error in sentry.py

- **Priority**: Critical
- **Category**: Tooling
- **Discovered**: 2025-12-04

**Issue**: `src/{package_name}/core/sentry.py` has a Python syntax error at line 71 that prevents code from parsing. The `except ImportError:` statement has incorrect indentation, appearing outside the `try:` block.

**Context**: Discovered during CI pipeline execution. Ruff formatter fails with "Expected a statement" error, and mkdocs build fails because griffe cannot parse the file for API documentation generation.

**Current Code** (lines 68-75):
```python
    try:
        import sentry_sdk
        from sentry_sdk.integrations.logging import LoggingIntegration
        except ImportError:  # ❌ Wrong indentation - outside try block
        logger.warning(
            "Sentry SDK not installed. Install with: uv add sentry-sdk[fastapi]"
        )
        return
```

**Suggested Fix**: Correct the indentation of `except` to align with `try:`:

```python
    try:
        import sentry_sdk
        from sentry_sdk.integrations.logging import LoggingIntegration
    except ImportError:  # ✅ Correct indentation
        logger.warning(
            "Sentry SDK not installed. Install with: uv add sentry-sdk[fastapi]"
        )
        return
```

**Affected Files**:
- `{{cookiecutter.project_slug}}/src/{{cookiecutter.package_name}}/core/sentry.py` (line 71)

**Impact**: Blocks CI pipeline, prevents documentation builds, fails Ruff formatting. This is a critical blocker for any project generated from the template.

---

### Dependency Review Workflow Configuration Error

- **Priority**: High
- **Category**: CI/CD
- **Discovered**: 2025-12-04

**Issue**: `.github/workflows/dependency-review.yml` contains conflicting configuration parameters that cause the GitHub Actions dependency review check to fail.

**Context**: Discovered during PR CI checks. The workflow fails with error: "You cannot specify both allow-licenses and deny-licenses"

**Current Configuration**:
```yaml
# The workflow appears to have both:
allow-licenses: [...]
deny-licenses: [...]
```

**Suggested Fix**: Choose one approach (either allow-list OR deny-list, not both):

**Option A - Allow-list approach (recommended for permissive projects)**:
```yaml
with:
  allow-licenses: MIT, Apache-2.0, BSD-3-Clause, BSD-2-Clause, ISC, GPL-3.0-or-later
  # Remove deny-licenses parameter
```

**Option B - Deny-list approach (recommended for restrictive policies)**:
```yaml
with:
  deny-licenses: AGPL-3.0, GPL-2.0-only, LGPL-3.0
  # Remove allow-licenses parameter
```

**Affected Files**:
- `{{cookiecutter.project_slug}}/.github/workflows/dependency-review.yml`

**Impact**: Prevents dependency security reviews from running, which is a critical security check for detecting vulnerable dependencies in PRs.

---

### REUSE Compliance: GPL-3.0 Deprecated License Warning

- **Priority**: Medium
- **Category**: Configuration
- **Discovered**: 2025-12-04

**Issue**: REUSE compliance check reports "Deprecated licenses: GPL-3.0" because the license identifier format has changed in SPDX 3.x specification.

**Context**: The REUSE 3.2 specification uses `GPL-3.0-or-later` or `GPL-3.0-only` instead of the deprecated `GPL-3.0` identifier.

**Current**: Template likely uses GPL-3.0 in LICENSES/ directory or REUSE.toml

**Suggested Fix**: Update license identifier format:

<!-- REUSE-IgnoreStart -->
```toml
# REUSE.toml (if GPL-3.0 is used)
[[annotations]]
path = "**"
SPDX-FileCopyrightText = "..."
SPDX-License-Identifier = "GPL-3.0-or-later"  # ✅ Not GPL-3.0
```

Or if using LICENSES/ directory:
- Rename `LICENSES/GPL-3.0.txt` → `LICENSES/GPL-3.0-or-later.txt`
- Update all file headers from `GPL-3.0` → `GPL-3.0-or-later`
<!-- REUSE-IgnoreEnd -->

**Affected Files**:
<!-- REUSE-IgnoreStart -->
- `{{cookiecutter.project_slug}}/LICENSES/` (license files)
- `{{cookiecutter.project_slug}}/REUSE.toml` (if using bulk annotations)
- Any files with inline `SPDX-License-Identifier: GPL-3.0` headers
<!-- REUSE-IgnoreEnd -->

**Impact**: REUSE compliance check fails, preventing PR merges if this check is required. This affects legal compliance and open-source licensing clarity.

---

### ClusterFuzzLite Action Not Found

- **Priority**: Medium
- **Category**: CI/CD
- **Discovered**: 2025-12-04

**Issue**: The ClusterFuzzLite continuous fuzzing workflow fails with "An action could not be found at the URI" error, suggesting the action SHA reference is invalid or the repository is inaccessible.

**Context**: GitHub Actions cannot download the ClusterFuzzLite action from `google/clusterfuzzlite@f090cc7d581f82fb0e0b04f0c9e56ff7f4a24e76`

**Error**:
```
An action could not be found at the URI 'https://api.github.com/repos/google/clusterfuzzlite/tarball/f090cc7d581f82fb0e0b04f0c9e56ff7f4a24e76'
```

**Suggested Fix**:

**Option A - Update to latest stable version**:
```yaml
# Use latest stable tag instead of specific SHA
- uses: google/clusterfuzzlite@v1
```

**Option B - Verify SHA is valid**:
- Check if the SHA `f090cc7d581f82fb0e0b04f0c9e56ff7f4a24e76` exists in google/clusterfuzzlite
- If not, update to a valid commit SHA from the main branch

**Option C - Make fuzzing optional**:
```yaml
# Add continue-on-error for non-critical fuzzing
- uses: google/clusterfuzzlite@v1
  continue-on-error: true  # Don't block PR on fuzzing failures
```

**Affected Files**:
- `{{cookiecutter.project_slug}}/.github/workflows/fuzzing.yml` (or similar)

**Impact**: Prevents continuous fuzzing from running. While fuzzing is valuable for security, this shouldn't block documentation-only PRs. Consider making fuzzing non-blocking or conditional on code changes.

---

### Missing REUSE Copyright Headers in Generated Planning Documents

- **Priority**: Low
- **Category**: Documentation
- **Discovered**: 2025-12-04

**Issue**: Planning document placeholders in `docs/planning/` don't include REUSE-compliant copyright headers, causing REUSE compliance failures when files are first generated.

**Context**: Template includes placeholder files like `docs/planning/project-vision.md`, `docs/planning/tech-spec.md`, etc. with YAML front matter but no REUSE headers. When these are generated, they fail REUSE compliance checks showing "14 files missing copyright/licensing information."

**Current**: Placeholder files have only YAML front matter, no REUSE headers

**Suggested Fix**: Add REUSE headers to all planning document templates:

<!-- REUSE-IgnoreStart -->
```markdown
---
title: "Audio Processor - Project Vision & Scope"
schema_type: planning
status: draft
# SPDX-FileCopyrightText: {{cookiecutter.author_name}} <{{cookiecutter.author_email}}>
# SPDX-License-Identifier: {{cookiecutter.license}}
---
```

Or use bulk annotations in `.reuse/dep5`:
```
Files: docs/planning/*.md docs/planning/adr/*.md
Copyright: {{cookiecutter.author_name}} <{{cookiecutter.author_email}}>
License: {{cookiecutter.license}}
```
<!-- REUSE-IgnoreEnd -->

**Affected Files**:
- All files in `{{cookiecutter.project_slug}}/docs/planning/`
- `{{cookiecutter.project_slug}}/.reuse/dep5` (bulk annotation alternative)

**Impact**: Low severity (doesn't block development), but causes REUSE compliance failures on first PR. Adding headers or dep5 annotations would make initial project setup cleaner.

---

### Invalid setup-uv Action SHA in FIPS Workflow

- **Priority**: High
- **Category**: CI/CD
- **Discovered**: 2025-12-04

**Issue**: FIPS compliance workflow fails because the `astral-sh/setup-uv` action SHA reference is invalid or outdated.

**Context**: GitHub Actions cannot download the setup-uv action from the specified SHA `582b2d78a0f5913301dcc87c4e93301fdd2b6711`

**Error**:
```
An action could not be found at the URI 'https://api.github.com/repos/astral-sh/setup-uv/tarball/582b2d78a0f5913301dcc87c4e93301fdd2b6711'
```

**Suggested Fix**:
```yaml
# Use latest stable version tag instead of SHA
- uses: astral-sh/setup-uv@v5  # or current latest version
```

**Affected Files**:
- `{{cookiecutter.project_slug}}/.github/workflows/fips-compliance.yml`

**Impact**: Blocks FIPS compliance checks which are important for government/healthcare deployments. This affects projects that need to validate FIPS 140-2/140-3 compatibility.

---

### Python Compatibility Matrix Output Format Error

- **Priority**: High
- **Category**: CI/CD (Reusable Workflow)
- **Discovered**: 2025-12-04
- **Updated**: 2025-12-06

**Issue**: Python compatibility matrix workflow fails in the "Build Test Matrix" step with malformed JSON output from the reusable workflow.

**Context**: The local workflow calls `ByronWilliamsCPA/.github/.github/workflows/python-compatibility.yml@main` which produces invalid JSON in the matrix output step.

**Error**:
```
##[error]Unable to process file command 'output' successfully.
##[error]Invalid format '  "python": ['
jq: parse error: Unfinished JSON term at EOF at line 2, column 0
```

**Root Cause**: Issue is in the **org-level reusable workflow** (`ByronWilliamsCPA/.github`), not the project-level template. The matrix generation logic in the reusable workflow has malformed JSON output.

**Suggested Fix**: Fix the reusable workflow at `ByronWilliamsCPA/.github/.github/workflows/python-compatibility.yml`:

```yaml
# Ensure proper JSON array formatting in GITHUB_OUTPUT
- id: set-matrix
  run: |
    # Generate valid JSON without line breaks or invalid formatting
    MATRIX=$(jq -nc --arg pythons "${{ inputs.python-versions }}" \
                     --arg oses "${{ inputs.operating-systems }}" \
      '{
        python: ($pythons | fromjson),
        os: ($oses | fromjson)
      }')
    echo "matrix=$MATRIX" >> $GITHUB_OUTPUT
```

### Affected Files

- `ByronWilliamsCPA/.github/.github/workflows/python-compatibility.yml` (org-level reusable workflow)
- Projects calling this workflow will fail until fixed upstream

**Impact**: Prevents multi-Python version testing for ALL projects using the org-level reusable workflow. This is a critical blocker affecting the entire organization's CI infrastructure, not just template-generated projects.

**Workaround**: Until fixed, disable or skip python-compatibility workflow in project CI.

---

### Pre-existing Ruff Linting Errors in Template Files

- **Priority**: High
- **Category**: Code Quality
- **Discovered**: 2025-12-04

**Issue**: Multiple template-generated Python files contain Ruff linting violations that block CI, including unused imports, commented code, timezone issues, and PyStrict rule violations.

**Context**: Discovered during CI pipeline execution. Ruff check fails with 38+ linting errors across cache.py, sentry.py, and worker.py files that are generated from the template.

**Errors in Template Files:**

**src/{package_name}/core/sentry.py** (13 errors):
- `F401`: Unused import `collections.abc.Callable`
- `PLC0415` (multiple): Import statements inside functions (6 occurrences)
- `S607`: Partial executable path in subprocess
- `TRY300` (2x): Statements should be in else blocks
- `S110`: try-except-pass without logging
- `BLE001`: Blind except catching `Exception`
- `RUF059`: Unpacked variable never used
- `ARG001`: Unused function argument
- `SIM102`: Nested if statements should be combined

**src/{package_name}/core/cache.py** (1 error):
- `TRY400`: Should use `logging.exception` instead of `logging.error`

**src/{package_name}/jobs/worker.py** (24 errors):
- `ARG001` (8x): Unused function arguments (ctx, body, data)
- `DTZ003` (3x): `datetime.datetime.utcnow()` without timezone
- `ERA001` (7x): Commented-out code
- `TRY400`: Should use `logging.exception`
- `RUF012` (2x): Mutable class attributes need `ClassVar` annotation

**Suggested Fix**: Clean up all template files to pass Ruff checks with PyStrict-aligned rules:

1. Remove unused imports
2. Move imports to module top-level (or suppress PLC0415 for optional dependencies)
3. Replace `datetime.utcnow()` with `datetime.now(timezone.utc)`
4. Remove commented-out code or use proper # noqa comments
5. Add `ClassVar` annotations to mutable class attributes
6. Use `logging.exception()` for logging in except blocks
7. Prefix unused args with underscore: `_ctx`, `_body`, `_data`

**Affected Files**:
- `{{cookiecutter.project_slug}}/src/{{cookiecutter.package_name}}/core/sentry.py`
- `{{cookiecutter.project_slug}}/src/{{cookiecutter.package_name}}/core/cache.py`
- `{{cookiecutter.project_slug}}/src/{{cookiecutter.package_name}}/jobs/worker.py`

**Impact**: Blocks CI pipeline on ALL projects generated from template. Code Quality Checks fail immediately, preventing merges and blocking development workflow. This is a critical blocker affecting template usability.

---

### Organization Reusable Workflows Experiencing startup_failure

- **Priority**: Critical
- **Category**: CI/CD (Organization Workflows)
- **Discovered**: 2025-12-06

**Issue**: Multiple organization-level reusable workflows are experiencing `startup_failure` errors, preventing CI checks from running on ALL projects that use them.

**Context**: During PR CI pipeline execution, three critical org-level workflows fail with `startup_failure` status before any jobs can start:

1. **Security Analysis** (`python-security-analysis.yml@main`) - ID: 19984575923
2. **SBOM & Security Scan** (`python-sbom.yml@main`) - ID: 19984575931
3. **PR Validation** (`python-pr-validation.yml@main`) - ID: 19984575936

**Error Symptoms**:

- Workflow status: `startup_failure`
- No logs available (`gh run view <id> --log` returns "log not found")
- Workflows fail before any jobs execute
- All recent runs show same failure pattern

**Affected Workflows in ByronWilliamsCPA/.github**:
- `.github/workflows/python-security-analysis.yml`
- `.github/workflows/python-sbom.yml`
- `.github/workflows/python-pr-validation.yml`

**Calling Pattern** (from project workflows):

```yaml
jobs:
  security:
    uses: ByronWilliamsCPA/.github/.github/workflows/python-security-analysis.yml@main
    with:
      source-directory: 'src'
      python-version: '3.12'
      # ... other inputs
```

**Possible Causes**:

1. **Syntax error** in the reusable workflow YAML
2. **Invalid action reference** within the workflow
3. **Missing required secrets/inputs** not properly defined
4. **Recent breaking change** to workflow syntax or GitHub Actions runtime

**Suggested Investigation Steps**:

1. Validate YAML syntax in all three org workflows
2. Check for invalid action references (wrong SHAs, deprecated actions)
3. Verify `workflow_call` input definitions match what callers provide
4. Check GitHub Actions status page for platform issues
5. Review recent commits to org workflows for breaking changes

**Impact**: CRITICAL - Blocks all security scanning, SBOM generation, and PR validation for ALL projects in the organization. This affects:

- Security vulnerability detection
- Dependency scanning
- License compliance
- PR quality checks
- Conventional commit enforcement

**Workaround**: Projects cannot fix this locally as the issue is in org-level reusable workflows. Must be fixed in `ByronWilliamsCPA/.github` repository.

---

### Invalid `$schema` URL in `.claude/settings.json` and `.claude/settings.local.json.example`

- **Priority**: High
- **Category**: Configuration
- **Discovered**: 2026-05-18

**Issue**: The Claude Code settings files generated by the template point `$schema` at `https://json.schemastore.org/claude-code-config.json`, which is not a valid SchemaStore catalog entry. Claude Code rejects the entire file with the error: `Invalid value. Expected one of: "https://json.schemastore.org/claude-code-settings.json"`. When the file is rejected, none of the configured permission rules apply, so every Bash/Read/Write call falls back to the global default and prompts the user.

**Context**: Re-encountered while opening this project in Claude Code. The toast banner reads `Settings file failed to parse: /home/byron/dev/audio_processor/.claude/settings.json. Invalid value. Expected one of: "https://json.schemastore.org/claude-code-settings.json". Permission rules and other settings from this file are not in effect.` This is the second time the issue has surfaced in this project, which means the template is the source.

**Additional finding**: Both files also include an empty `hooks` block whose event keys are camelCase (`preToolUse`, `postToolUse`) instead of the schema-required PascalCase (`PreToolUse`, `PostToolUse`). The block is empty so it is functionally dead, but if a user copies the example and adds hook handlers, those handlers will silently never fire.

**Suggested Fix**:

1. Update the `$schema` URL in both `.claude/settings.json` and `.claude/settings.local.json.example` to `https://json.schemastore.org/claude-code-settings.json`.
2. Remove the empty `hooks: { preToolUse: [], postToolUse: [] }` placeholder from both files. If the template wants to retain a stub for discoverability, use the correct PascalCase event names (`PreToolUse`, `PostToolUse`) and add a comment showing the documented matcher/hooks shape.
3. Consider adding a pre-commit or CI step that validates `.claude/*.json` against the SchemaStore URL so future template drift is caught automatically.

**Affected Files**:

- `{{cookiecutter.project_slug}}/.claude/settings.json`
- `{{cookiecutter.project_slug}}/.claude/settings.local.json.example`

---

### Renovate digest updates of shared org workflows can silently break consumers via removed inputs

- **Priority**: High
- **Category**: CI/CD
- **Discovered**: 2026-05-19

**Issue**: When the shared `ByronWilliamsCPA/.github` org-level reusable workflows drop or rename a `workflow_call` input between SHAs, every downstream consumer's `*-security-analysis.yml` (or equivalent caller) that still passes the removed input gets a GitHub Actions `startup_failure` on the next Renovate digest update. The failed startup never reports a check-run result for the required status `Security Analysis / Security Gate Validation`, so the strict-policy ruleset blocks merge with no actionable error visible in `gh pr checks` (the check name simply does not appear). Renovate's digest strategy cannot detect this class of break because it only diffs SHAs, not reusable-workflow input signatures.

**Context**: Encountered on `audio-processor#38` when bumping `ByronWilliamsCPA/.github` from `799ebd63` to `1b2d33c`. The new SHA removed the `run-safety` input from `python-security-analysis.yml` (safety was decommissioned upstream). The template-generated `.github/workflows/security-analysis.yml` still passed `run-safety: false`, causing `startup_failure`. Symptom presented as "failing the security gate" with no failing check visible in standard tooling; root cause required inspecting `commits/{sha}/check-runs` and noting `conclusion: startup_failure` on the Security Analysis run.

**Suggested Fix**:

1. In the template's `.github/workflows/security-analysis.yml`, do not pass `run-safety` (the upstream reusable workflow no longer accepts it). Pass only inputs that are guaranteed-present and document each one in a comment.
2. Add an upstream policy note to the org-workflow repo recommending a deprecation cycle (mark input as deprecated for one minor version before removing) when removing reusable-workflow inputs.
3. Consider a template CI smoke test that statically validates: for every `uses:` reference to `ByronWilliamsCPA/.github/.github/workflows/*.yml@<sha>`, every key under `with:` is present in the target workflow's `workflow_call.inputs` at that SHA. This catches the failure mode at template-generation time rather than at Renovate-digest-update time.

**Affected Files**:

- `{{cookiecutter.project_slug}}/.github/workflows/security-analysis.yml`

---

### Renovate `commitMessageTopic` produces title-cased subjects that fail `amannn/action-semantic-pull-request`

- **Priority**: Medium
- **Category**: CI/CD
- **Discovered**: 2026-05-19

**Issue**: The template's `renovate.json` enables semantic commits via `:semanticCommits` but does not set `"commitMessageLowerCase": "auto"`. Renovate then emits PR titles like `chore(deps): Update GitHub Actions to 1b2d33c` (capitalized subject), which fails the default `amannn/action-semantic-pull-request` subjectPattern regex `^(?![A-Z]).+$`. Every Renovate PR becomes a Critical CI failure that the user must rename by hand. The same template ships the `Validate PR Title` check, so the conflict is template-internal.

**Context**: Discovered on `audio-processor#38` when `Validate PR Title` failed with `The subject "Update GitHub Actions to 1b2d33c" found in the pull request title "chore(deps): Update GitHub Actions to 1b2d33c"`. Renaming the title via `gh pr edit` cleared the check immediately.

**Suggested Fix**:

1. Add `"commitMessageLowerCase": "auto"` to the template's `renovate.json` next to `"semanticCommits": "enabled"`. Documentation: <https://docs.renovatebot.com/configuration-options/#commitmessagelowercase>.
2. Optionally, in the template's PR-title-validation workflow, document the conflict so future template consumers do not rediscover it.

**Affected Files**:

- `{{cookiecutter.project_slug}}/renovate.json`

---

### Production image installs no optional dependencies, so a generated service cannot start

- **Priority**: Critical
- **Category**: Docker
- **Discovered**: 2026-12-25

**Issue**: The template's `Dockerfile` runs `uv sync --frozen --no-dev` with no `--extra` flag. Projects that keep their web framework, queue and API clients in `[project.optional-dependencies]` get an image without any of them. The build succeeds and nothing warns about it.

**Context**: Found during the ASR lessons review of this repository. Repeating the same sync installed 16 packages. Importing the API failed with `No module named 'fastapi'`, and importing the worker failed with `No module named 'anyio'`. The compose files start both from this image. The software bill of materials and the package scan use the same kind of sync, so they reported on a package list that is not the real one.

**Suggested Fix**:

1. Put everything a service needs at run time in `[project.dependencies]`, and say so in a comment in the template's `pyproject.toml`. Keep extras for optional features.
2. If extras stay, make the list of extras a build argument in the `Dockerfile`, with a value the generator fills in.
3. Add a CI step that runs the same sync in an empty environment and imports the API and worker modules.

**Affected Files**:

- `{{cookiecutter.project_slug}}/Dockerfile`
- `{{cookiecutter.project_slug}}/pyproject.toml`
- `{{cookiecutter.project_slug}}/.github/workflows/ci.yml`

---

### Validation summary check passes when its jobs fail

- **Priority**: High
- **Category**: CI/CD
- **Discovered**: 2026-12-25

**Issue**: The generated job fails only when `core-validation` fails. A failed `dead-code` or `link-check` job prints
a warning, followed by "All validation checks passed!". The dead-code step also ends in `|| true`, and the link check
sets `fail: false`.

**Context**: Found while listing which checks protect `main` in this repository. This repository later removed the
duplicate `core-validation` job (PR #80), which left this required check with no way to fail.

**Suggested Fix**:

1. In `validation-summary`, exit with an error when the result of `dead-code` or `link-check` is not `success`.
2. Keep the findings of those tools advisory if wanted, so that only a crashed job blocks a merge. Say so in the summary text.
3. Print "All validation checks passed!" only when that is true.
4. Drop `--exclude-mail` from the link check. The lychee version that `lychee-action` installs rejects it with exit 2
   and `fail: false` reports success, so no link was ever checked. Fail when the report counts no links.
5. Use `uv sync --locked` in one job, so that a lock file that no longer matches `pyproject.toml` fails.
6. Do not let the inline gate in `security-analysis.yml` accept a "skipped" result.

**Affected Files**:

- `{{cookiecutter.project_slug}}/.github/workflows/pr-validation.yml`
- `{{cookiecutter.project_slug}}/.github/workflows/security-analysis.yml`

---

### Test guidance encourages mocking interfaces that do not exist, and suppressed type errors hide it

- **Priority**: High
- **Category**: Testing
- **Discovered**: 2026-12-25

**Issue**: The generated `.claude/context/testing-patterns.md` shows external services mocked by patching, and a
folder guide added here later asks for all external calls mocked. Neither says to check the mocked interface against
the real package. A plain `MagicMock` accepts any call, so a test can pass against a function that has never existed.
Coverage goes up, and the code does not work.

**Context**: In this repository, six tests mocked `listen.rest` on the Deepgram package. That attribute does not exist in the installed version or in the first version locked. The type checker reported it, and a `# pyright: ignore` comment on the same line silenced the report. All 475 tests passed with 93 percent coverage while every real transcription would have failed. The guidance in `src/audio_processor/services/CLAUDE.md` still asks for mocks, while `tests/CLAUDE.md` warns against a suppression on a mocked line.

**Suggested Fix**:

1. Change the guidance: replace outside services at the network level, with a fake HTTP transport or a small local server, and run the real client code against recorded responses.
2. If a mock is needed, require `autospec=True` or `create_autospec`, so that a missing function fails the test.
3. Add a check that lists type-checker suppressions on lines that call another package, and asks for a reason next to each one.
4. Clear real API key variables at the top of the generated `tests/conftest.py`, and add a `live` marker, not selected by default, for tests that cost money.

**Affected Files**:

- `{{cookiecutter.project_slug}}/.claude/context/testing-patterns.md`
- `{{cookiecutter.project_slug}}/tests/conftest.py`
- `{{cookiecutter.project_slug}}/pyproject.toml`

---

### `.dockerignore` removes `fuzz/`, so the weekly fuzzing job always fails

- **Priority**: Low
- **Category**: CI/CD
- **Discovered**: 2026-12-25

**Issue**: `.dockerignore` lists `fuzz/`. The fuzzing image in `.clusterfuzzlite/Dockerfile` copies the whole repository and then looks for that folder. The folder is never there, so the job ends with "No fuzz targets were copied". The generated example harness also tests nothing: it reads random bytes and calls no project code.

**Context**: The weekly ClusterFuzzLite run on this repository fails for this reason. A comment in the workflow blames a missing folder under `src/`, which is not the cause.

**Suggested Fix**:

1. Remove the `fuzz/` line from `.dockerignore`, or add `.clusterfuzzlite/Dockerfile.dockerignore` without it.
2. Correct the comment in the fuzzing workflow.
3. Do not generate the weekly schedule until the project has a harness that calls its own code.

**Affected Files**:

- `{{cookiecutter.project_slug}}/.dockerignore`
- `{{cookiecutter.project_slug}}/.clusterfuzzlite/Dockerfile`
- `{{cookiecutter.project_slug}}/.github/workflows/cifuzzy.yml`
- `{{cookiecutter.project_slug}}/fuzz/fuzz_input_validation.py`

---

### Gate jobs that block egress can finish without reporting

- **Priority**: High
- **Category**: CI/CD
- **Discovered**: 2026-12-25

**Issue**: The `gate` jobs run harden-runner with `egress-policy: block`. GitHub's results service answers on several
addresses. harden-runner allows the address its own DNS proxy resolved, so a connection the runner opens to another one
is dropped. The job passes every step, GitHub never hears the result, and the job is cancelled at its time limit.

**Context**: The required check `Check REUSE Compliance` did this repeatedly and held up the merge queue, first with
`allowed-endpoints: ''` and again with an allow list that named `*.actions.githubusercontent.com`. The log of the second
case shows the step passing and `ip address dropped: 140.82.114.21`, while `results-receiver` had resolved to
`140.82.113.21`. That the dropped address is the results service is inferred from the range, not proven.

**Suggested Fix**: Use `egress-policy: audit` in gate jobs, which run no repository code, and give them
`permissions: {}`. An allow list by domain name cannot make `block` reliable here.

**Affected Files**:

- `{{cookiecutter.project_slug}}/.github/workflows/reuse.yml`
- `{{cookiecutter.project_slug}}/.github/workflows/ci.yml`
- `{{cookiecutter.project_slug}}/.github/workflows/pr-validation.yml`

---

### Logging setup is never called, and its tracebacks can print secrets

- **Priority**: High
- **Category**: Security
- **Discovered**: 2026-12-25

**Issue**: The generated `utils/logging.py` defines `setup_logging`, but neither the API nor the worker calls it. Its
rich tracebacks can print local variables, which include API keys, and standard library loggers are called with
structlog keyword arguments, which raises once logging is turned on.

**Context**: Turning on INFO logging made every upload fail, and a failed settings check printed a client API key.

**Suggested Fix**: Call the setup function from each entry point, turn local variables off in tracebacks, redact every
record, set `hide_input_in_errors=True` on the settings model, and add a test that starts the app at INFO level.

**Affected Files**:

- `{{cookiecutter.project_slug}}/src/{{cookiecutter.project_slug}}/utils/logging.py`
- `{{cookiecutter.project_slug}}/src/{{cookiecutter.project_slug}}/core/config.py`

---

### Template container files cannot start a FastAPI and ARQ project

- **Priority**: High
- **Category**: Configuration
- **Discovered**: 2026-12-25

**Issue**: Three defects in the generated container setup:

1. The `Dockerfile` runs `uv sync` with no `--extra`, so a project that keeps its web framework and queue in optional extras builds an image that cannot import them.
2. `docker-compose.prod.yml` sets `volumes: []` to drop development mounts. Compose appends lists when files are layered, so the mounts remain; only `!override` or `!reset` removes them.
3. The same overlay sets `deploy.replicas: 2` for a service that has `container_name` and a fixed host port, which Compose rejects.

**Context**: Found while making both compose stacks finish a job end to end. The API and worker could not start, and the production overlay failed to come up.

**Suggested Fix**:

1. Pass the runtime extras to `uv sync` in the template `Dockerfile`, and add an image smoke test that imports the application.
2. Ship a production compose file that is complete on its own, or use `!override` and `!reset`.
3. Remove `container_name` from services that the template scales.

**Affected Files**:

- `{{cookiecutter.project_slug}}/Dockerfile`
- `{{cookiecutter.project_slug}}/docker-compose.yml`
- `{{cookiecutter.project_slug}}/docker-compose.prod.yml`

---

### The fuzzing setup fuzzes nothing and cannot build

- **Priority**: Medium
- **Category**: CI/CD, Testing
- **Discovered**: 2026-12-25

**Issue**: The generated `fuzz/fuzz_input_validation.py` never imports the project, so it tests nothing.
`.dockerignore` excludes `fuzz/`, which `.clusterfuzzlite/Dockerfile` copies, so the ClusterFuzzLite build fails.

**Context**: The weekly fuzzing run failed at the build step.

**Suggested Fix**: Do not generate a placeholder harness. Either leave fuzzing out until a project has a target, or
generate a harness that imports the package and runs it with `uv run --with atheris`, which needs no container.

**Affected Files**:

- `{{cookiecutter.project_slug}}/fuzz/`
- `{{cookiecutter.project_slug}}/.clusterfuzzlite/`
- `{{cookiecutter.project_slug}}/.dockerignore`
- `{{cookiecutter.project_slug}}/.github/workflows/cifuzzy.yml`

---

### The mutation testing job cannot test anything and reports 100%

- **Priority**: High
- **Category**: CI/CD, Testing
- **Discovered**: 2026-12-25

**Issue**: The org `python-mutation.yml` passes `--paths-to-mutate`, `--tests-dir` and `--no-progress`, which mutmut 3
rejects, hides that with `|| true`, and reports a score of 100 when the total is 0. The template's `[tool.mutmut]`
(`paths_to_mutate` and `tests_dir` as strings) also crashes mutmut 3 with a `TypeError`.

**Context**: Running the job's command locally with mutmut 3.8.1.

**Suggested Fix**: In the reusable workflow, configure mutmut only through `pyproject.toml`, drop `|| true`, and fail
when no mutant was tested. In the template, write `source_paths` and `pytest_add_cli_args_test_selection` as arrays.

**Affected Files**:

- `ByronWilliamsCPA/.github/.github/workflows/python-mutation.yml`
- `{{cookiecutter.project_slug}}/.github/workflows/mutation-testing.yml`
- `{{cookiecutter.project_slug}}/pyproject.toml`
- `{{cookiecutter.project_slug}}/noxfile.py`
- `{{cookiecutter.project_slug}}/.mutmut_config`

---

### Type errors and FIPS errors cannot fail CI

- **Priority**: Medium
- **Category**: CI/CD
- **Discovered**: 2026-12-25

**Issue**: The org `python-ci.yml` turns a BasedPyright failure into a warning. In `fips-compatibility.yml`,
`EXIT_CODE=$?` after a pipe into `tee` reads the status of `tee`, so the "Check result" step never fails. The checker
also reports `difflib`'s `get_opcodes` as a DES cipher.

**Context**: Search for swallowed failures. The checker reports one error here, from that false match, while the
workflow would pass.

**Suggested Fix**: Let BasedPyright errors fail. Use `EXIT_CODE=${PIPESTATUS[0]}`, and match cipher names as whole
words. Fix the false match first, or the job starts failing.

**Affected Files**:

- `ByronWilliamsCPA/.github/.github/workflows/python-ci.yml`
- `{{cookiecutter.project_slug}}/.github/workflows/fips-compatibility.yml`
- `{{cookiecutter.project_slug}}/scripts/check_fips_compatibility.py`

---

### FIPS checker matches cipher names inside other words

- **Priority**: Low
- **Category**: Tooling
- **Discovered**: 2026-12-25

**Issue**: `scripts/check_fips_compatibility.py` tests whether a cipher name such as `des` occurs anywhere in a function
name, so the standard library's `SequenceMatcher.get_opcodes` is reported as a non-FIPS cipher.

**Context**: The FIPS bot comment on a pull request reported that it introduced incompatible code. No cipher is involved.
The workflow also cannot fail, because it reads the exit status of `tee`.

**Suggested Fix**: Match names on word boundaries, add `arc4` and `des3` to the list, test both, and read
`PIPESTATUS[0]` in the workflow once the false match is gone.

**Affected Files**:

- `{{cookiecutter.project_slug}}/scripts/check_fips_compatibility.py`
- `{{cookiecutter.project_slug}}/.github/workflows/fips-compatibility.yml`

---

### The example CLI prints its argument documentation as help text

- **Priority**: Low
- **Category**: Tooling
- **Discovered**: 2026-12-25

**Issue**: The template's Click commands keep Google-style `Args:` sections in their docstrings, and Click shows the whole
docstring as `--help`. `audio_processor hello --help` tells a user about `ctx (click.Context)`, on one reflowed line.

**Context**: Found while adding the `process` command, which passes `help=` to avoid it.

**Suggested Fix**: End the help text of each example command with a form feed (`\f`), or pass `help=` to
`@cli.command`, and add a test that `--help` output holds no `Args:`.

**Affected Files**:

- `{{cookiecutter.project_slug}}/src/{{cookiecutter.project_slug}}/cli.py`

---

### The front matter hook checks every document, not the ones being committed

- **Priority**: Medium
- **Category**: Tooling
- **Discovered**: 2026-12-25

**Issue**: The `validate-front-matter` hook runs `validate_front_matter.py docs` with `pass_filenames: false`, so one old
document with a bad tag or a repeated H1 fails the hook for every later change to any file under `docs/`.

**Context**: Committing a new ADR failed the hook on twelve documents that the change did not touch.

**Suggested Fix**: Pass the changed file names to the script and let it accept files as well as a directory. Ship the
template's own documents passing it, and add the tags its pages use (such as `pipeline`) to the allowed list.

**Affected Files**:

- `{{cookiecutter.project_slug}}/.pre-commit-config.yaml`
- `{{cookiecutter.project_slug}}/tools/validate_front_matter.py`

---

### Generated documentation describes the template, not the project

- **Priority**: High
- **Category**: Documentation
- **Discovered**: 2026-12-25

**Issue**: The home page, changelog page, roadmap, testing and architecture pages ship with example content that nothing
keeps true. The home page told readers to `pip install` a package name that is not registered on PyPI, which anyone could
register.

**Context**: A documentation truth pass found the example `hello` command, an install line for an unpublished package,
`pytest -m unit` for markers that are not applied, and a README that describes a `.claude/standard/` subtree and an
Infisical setup the project does not have. README badge links used the underscore slug while the repository name has a
hyphen.

**Suggested Fix**: Ship no install line unless publishing is enabled. Generate only sections whose files exist. Build
badge links from the repository name. Include the root changelog in the docs page instead of copying it.

**Affected Files**:

- `{{cookiecutter.project_slug}}/README.md`
- `{{cookiecutter.project_slug}}/docs/index.md`, `docs/project/`, `docs/development/`

---

### Nox test sessions cannot run a project with optional dependencies

- **Priority**: Medium
- **Category**: Tooling
- **Discovered**: 2026-12-25

**Issue**: The `test`, `unit` and `integration` sessions install only the `dev` extra, and `test` lists Python 3.10 and
3.14 whatever `requires-python` says. The `unit` session selects by a marker that generated tests do not all carry.

**Context**: Checking the commands in the testing guide.

**Suggested Fix**: Install all extras, take the version list from `requires-python`, and select tests by directory.

**Affected Files**:

- `{{cookiecutter.project_slug}}/noxfile.py`

---

### Contributor and security pages state facts that nothing checks

- **Priority**: Medium
- **Category**: Documentation
- **Discovered**: 2026-12-25

**Issue**: The compatibility guide claimed Python 3.10 to 3.14 whatever `requires-python` said, and told readers to run
`nox` sessions that cover those versions. `CONTRIBUTING.md` gave an install line that uv rejects, a minimum uv version
that does not exist, and `-m unit` and single-file test commands that fail the coverage gate. The setup guide put uv in
`~/.cargo/bin`. `SECURITY.md` named libraries and input controls the project did not have.

**Context**: Running every command on those pages against the project.

**Suggested Fix**: Take version lists from `requires-python`, select tests by directory with `--no-cov`, run the
documented commands in the template's own CI, and leave the list of a project's libraries and controls for the project
to fill in.

**Affected Files**:

- `{{cookiecutter.project_slug}}/CONTRIBUTING.md`, `SECURITY.md`
- `{{cookiecutter.project_slug}}/docs/PYTHON_COMPATIBILITY.md`, `docs/development/setup.md`

---

## Submitting Feedback

Once you've collected feedback, you can:

1. **Create an issue** in the [cookiecutter-python-template repository](https://github.com/ByronWilliamsCPA/cookiecutter-python-template/issues)
2. **Submit a PR** if you have fixes for the template
3. **Share this file** with the template maintainers

When submitting, reference this project as the source of the feedback.
