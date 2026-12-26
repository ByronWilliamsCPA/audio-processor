# Security Policy

## Reporting a Vulnerability

Do not open a public issue for security problems. Use one of these private
channels:

1. **GitHub Security Advisory** (preferred): use the
   [Private Vulnerability Reporting](https://github.com/ByronWilliamsCPA/audio-processor/security/advisories/new)
   form. Do not open a public issue.
2. **Email**: send details to **<byronawilliams@gmail.com>**. Use the subject
   line `SECURITY:` followed by a short summary.

Both channels are monitored by the maintainer. Reports remain confidential
until a fix is published.

## What to Include in a Report

A useful report contains, at minimum:

- A clear description of the issue and the security impact (what an attacker
  can do).
- The affected file path, component, or commit SHA.
- Steps to reproduce, including any inputs, environment, or configuration
  needed.
- A proof of concept if you have one (snippet, log, or test case).
- Suggested fix or mitigation, if known.
- Your contact details and whether you want public credit in the advisory.

## Supported Versions

| Version            | Supported |
|--------------------|-----------|
| `main` (latest)    | Yes       |
| Most recent tag    | Yes       |
| Older tags / SHAs  | No        |

## Response Timeline

| Stage                                  | Target                                        |
|----------------------------------------|-----------------------------------------------|
| Acknowledgement of report              | within 14 days (target: 5 business days)      |
| Triage and severity (non-critical)     | 10 business days from acknowledgement         |
| Triage and severity (critical)         | 2 business days from acknowledgement          |
| Fix or mitigation for critical reports | 14 calendar days from acknowledgement         |
| Fix released for other severities      | 30 calendar days from acknowledgement         |

These are targets, not guarantees. All windows run from acknowledgement of
the report. The maintainer will keep the reporter updated if a fix needs
longer.

## Security Surface

Audio Processor reads untrusted media files and sends their audio to an outside
speech-to-text vendor. The key risk areas are:

### Untrusted Media Files

An upload is attacker-controlled. `ffprobe` and FFmpeg read it, and the audio
that FFmpeg prepares from it is read with `soundfile` and `numpy`.

**Controls applied**: the HTTP service stores an upload under a name made from
the job id, and keeps the client's extension only when it names an accepted
media type. FFmpeg and `ffprobe` may open local files only, in a fixed list of
containers, so a playlist that names other files is refused. Both are started
from an argument list, never through a shell. Uploads over the size or length
limit are refused. Temporary files are removed when a job ends, and the worker
removes what jobs left behind. A removal can fail: a job logs that, and the
command line ignores it. The worker does not remove the command line's `cli-*`
folders in `AUDIO_TEMP_DIR`. They can keep the prepared audio if removal fails
or the command is killed, and on Windows also if it stops or ends while the
second vendor has not answered. The command line reads whatever path its user
names.

### Dependency CVEs

The service depends on FFmpeg, libsndfile (through `soundfile`), `numpy`,
`docling-core` and FastAPI among others. Libraries that decode media have carried
CVEs for malformed input, FFmpeg above all.

**Controls applied**: `pip-audit` runs in CI; known unfixed CVEs are tracked in
`docs/known-vulnerabilities.md`. FFmpeg comes from the operating system, and no
version of it is pinned: the container image installs the Debian package and
upgrades packages when it is built. The `urllib3>=2.6.0` pin in `pyproject.toml`
addresses CVE-2025-66418 and CVE-2025-66471. Dependency updates are automated
with Renovate.

### Text from Outside

Media metadata, file names and vendor responses can hold attacker-controlled
strings.

**Controls applied**: only typed fields are taken from the `ffprobe` report, the
HTML transcript is rendered with autoescaping, and credential-shaped values and
known secrets of four characters or more are redacted from log lines.

### API Access and Callbacks

Authentication (`AUTH_REQUIRED`) and the upload rate limit
(`RATE_LIMIT_ENABLED`) are **off by default**; the production compose file turns
authentication on. The API serves plain HTTP, so put a TLS proxy in front of it.
A `callback_url` makes the service send requests, so callbacks are off until the
operator lists the hosts they may go to.

### External API Key Exposure

Vendor keys, the service's own API keys and the callback secret are credentials.

**Controls applied**: they are read from environment variables or a `.env` file
through Pydantic Settings; `.env` is listed in `.gitignore`; secret scanning
runs as `detect-secrets` and TruffleHog pre-commit hooks.

## Security Practices

- Static analysis: Bandit, Ruff security rules (`S` category) (CodeQL removed 2026-09: GitHub now bills Advanced Security / Code Security; see CHANGELOG)
- Dependency scanning: `pip-audit` in CI
- Container scanning: Trivy on Docker images in CI
- SBOM generation (CycloneDX format) when dependencies change, and weekly
- Secret scanning: `detect-secrets` and TruffleHog as pre-commit hooks
- Least-privilege workflow tokens in GitHub Actions
- SHA-pinned third-party actions

## CVE and Advisory Workflow

For confirmed vulnerabilities rated Moderate or higher:

1. Request a CVE through GitHub.
2. Draft and publish a GitHub Security Advisory on the repository.
3. Record remediation in the advisory and in `CHANGELOG.md`.
4. Update or remove the entry in `docs/known-vulnerabilities.md`.

## Disclosure

This project follows coordinated disclosure. Public details are published in
the advisory once a fix or mitigation is available. Reporters who want credit
should say so in the report; otherwise credit is anonymous.

Last updated: 2026-12-25
