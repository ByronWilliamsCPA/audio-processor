# Audio Processor

## Quality & Security

[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/ByronWilliamsCPA/audio-processor/badge)](https://securityscorecards.dev/viewer/?uri=github.com/ByronWilliamsCPA/audio-processor)
[![codecov](https://codecov.io/gh/ByronWilliamsCPA/audio-processor/graph/badge.svg)](https://codecov.io/gh/ByronWilliamsCPA/audio-processor)
[![Quality Gate Status](https://sonarcloud.io/api/project_badges/measure?project=ByronWilliamsCPA_audio-processor&metric=alert_status)](https://sonarcloud.io/summary/new_code?id=ByronWilliamsCPA_audio-processor)
[![Security Rating](https://sonarcloud.io/api/project_badges/measure?project=ByronWilliamsCPA_audio-processor&metric=security_rating)](https://sonarcloud.io/summary/new_code?id=ByronWilliamsCPA_audio-processor)
[![Maintainability Rating](https://sonarcloud.io/api/project_badges/measure?project=ByronWilliamsCPA_audio-processor&metric=sqale_rating)](https://sonarcloud.io/summary/new_code?id=ByronWilliamsCPA_audio-processor)
[![REUSE Compliance](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/reuse.yml/badge.svg)](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/reuse.yml)

## CI/CD Status

[![CI Pipeline](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/ci.yml?query=branch%3Amain)
[![Security Analysis](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/security-analysis.yml/badge.svg?branch=main)](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/security-analysis.yml?query=branch%3Amain)
[![Documentation](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/docs.yml/badge.svg?branch=main)](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/docs.yml?query=branch%3Amain)
[![Fuzzing](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/cifuzzy.yml/badge.svg?branch=main)](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/cifuzzy.yml?query=branch%3Amain)
[![SBOM & Security Scan](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/sbom.yml/badge.svg?branch=main)](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/sbom.yml?query=branch%3Amain)
[![PR Validation](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/pr-validation.yml/badge.svg)](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/pr-validation.yml)
[![Release](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/release.yml/badge.svg)](https://github.com/ByronWilliamsCPA/audio-processor/actions/workflows/release.yml)

## Project Info

[![Python 3.11 to 3.13](https://img.shields.io/badge/python-3.11%20to%203.13-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Code style: Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Contributor Covenant](https://img.shields.io/badge/Contributor%20Covenant-2.1-4baaaa.svg)](https://github.com/ByronWilliamsCPA/.github/blob/main/CODE_OF_CONDUCT.md)

| | |
|---|---|
| **Author** | Byron Williams |
| **Created** | 2025-12-04 |
| **Repository** | [ByronWilliamsCPA/audio-processor](https://github.com/ByronWilliamsCPA/audio-processor) |

---

## Overview

Audio Processor is Prepare-Audio, the audio track of the Foundry RAG pipeline. It takes a recording of a meeting, as
audio or video, sends it to Deepgram (the default) or ElevenLabs, and writes a draft transcript with numbered speakers.

**How far it is proven.** The service and the command line have been run against a local stand-in vendor that answers
with recorded vendor responses. Both have also completed calls to Deepgram and ElevenLabs, but only for a synthetic
one-minute meeting with a known script ([ADR-005](docs/planning/adr/adr-005-asr-provider-strategy.md)). No real meeting
has been transcribed with it, and nothing is claimed about accuracy. The
[project plan](docs/planning/PROJECT-PLAN.md) records the state of each part.

## Where this fits in the Foundry pipeline

The pipeline runs Ingest, then Prepare-Doc or Prepare-Audio, then Unify, then Chunk, and ends at chunks.
Prepare-Audio writes `TranscriptMetadata.json` for Unify. Neither Ingest nor Unify has been connected to this service
yet. Embedding, vector storage and search belong to the application that consumes the chunks. See
[Pipeline Level 0 architecture](docs/architecture/pipeline-level-0.md) for the full picture.

## What it does

- **Command line**: `audio_processor process` transcribes one local file, without Redis or a server.
- **HTTP service**: upload with `POST /api/v1/process`, then read status, results and files. An ARQ worker does the work
  and Redis holds the job records.
- **Output files**: `transcript.txt`, `transcript_simple.txt`, `transcript.srt`, `transcript.vtt`, `transcript.html`,
  `docling_dom.json`, `review.json` and `TranscriptMetadata.json`.
- **Per upload**: speaker labels, key terms, language, a summary (Deepgram, English), a second-vendor cross-check and
  status callbacks.
- **Protection**: `X-API-Key` authentication and an upload rate limit (both off by default), size and length limits, and
  a fixed list of containers that FFmpeg may open.

## Quick Start

### Prerequisites

- Python 3.11, 3.12 or 3.13
- [UV](https://docs.astral.sh/uv/) for dependency management
- FFmpeg (`ffmpeg` and `ffprobe`)
- Redis, for the HTTP service only
- An API key for Deepgram or ElevenLabs

The package is not published on PyPI, so install it from a clone:

```bash
git clone https://github.com/ByronWilliamsCPA/audio-processor.git
cd audio-processor
uv sync --all-extras
cp .env.example .env    # then set DEEPGRAM_API_KEY, or ELEVENLABS_API_KEY with ASR_PROVIDER=elevenlabs
```

### One local file

```bash
uv run audio_processor process meeting.mp3 --output-dir meeting-transcript \
  --keyterm "Oakhurst" --language en
uv run audio_processor --help
```

A rerun into the same directory with the same file and options does not call the vendor again. `--cross-check` also asks
the second vendor, at a second fee, and lists the differences in `review.json`.

### The HTTP service

Set `JOB_STORE_BACKEND=redis` and `ENQUEUE_ENABLED=true` in `.env`, then run each of these in its own terminal:

```bash
redis-server
uv run uvicorn audio_processor.api:app --port 8000
uv run arq audio_processor.jobs.worker.WorkerSettings
```

Submit a recording, then poll for the result. Set `JOB_ID` to the `job_id` of the first answer. The `X-API-Key` header
is needed only when `AUTH_REQUIRED=true`.

```bash
curl -X POST http://localhost:8000/api/v1/process \
  -H "X-API-Key: $API_KEY" -F "file=@meeting.mp3"
curl -H "X-API-Key: $API_KEY" "http://localhost:8000/api/v1/status/${JOB_ID}"
curl -H "X-API-Key: $API_KEY" "http://localhost:8000/api/v1/results/${JOB_ID}"
```

[Usage](docs/guides/usage.md) covers Docker Compose, [Configuration](docs/guides/configuration.md) every setting, and
the [API reference](docs/api-reference.md) every field and error code.

## Supply chain

- All packages resolve from PyPI. `pyproject.toml` also declares two optional indexes (Google Assured OSS and an internal
  Artifact Registry); no package is directed to them. `scripts/setup-supply-chain.sh` sets up access for developers who
  have it.
- The application reads its keys from the environment and from `.env`.
- `.github/workflows/sbom.yml` produces a software bill of materials when `pyproject.toml` or `uv.lock` change, and
  weekly. To make one locally: `uv run cyclonedx-py environment -o sbom.json`.
- `uv run pip-audit` checks dependencies. It currently reports CVE-2026-137940 in `pillow`, which is deferred with its
  reasons in [known vulnerabilities](docs/known-vulnerabilities.md).

## Development

```bash
uv sync --all-extras
uv run pre-commit install

uv run pytest -v                 # all tests, with the 80 percent coverage gate
uv run ruff format src tests
uv run ruff check .
uv run basedpyright src/
uv run bandit -c pyproject.toml -r src -ll
```

| Tests | What they need |
| --- | --- |
| `tests/unit/` | Fast, isolated tests |
| `tests/integration/` | FFmpeg and `redis-server` installed (and `openssl` for two HTTPS tests); they run a real ARQ worker against local stand-ins |

A test whose FFmpeg or Redis is missing is skipped, unless `REQUIRE_SERVICES=1` is set, as it is in CI. `uv run pytest
-n auto` runs tests in parallel. Select a group by its directory: the `unit` and `integration` markers are not on every
test.

Code standards: Ruff formatting at 88 characters, PyStrict-aligned Ruff rules, BasedPyright strict mode, docstrings on
public APIs. [Qlty](https://qlty.sh) is configured in [`.qlty/qlty.toml`](.qlty/qlty.toml) to run Ruff, BasedPyright and
Bandit.

Guidance for Claude Code is in [CLAUDE.md](CLAUDE.md), with agents, commands and skills under `.claude/`.

## Project Structure

```text
audio-processor/
├── src/audio_processor/
│   ├── api/          # FastAPI routes, errors, authentication, upload guard
│   ├── asr/          # Deepgram and ElevenLabs, saved responses, key terms
│   ├── contracts/    # TranscriptMetadata model
│   ├── core/         # Settings, job store, models, errors, files
│   ├── jobs/         # Pipeline stages, ARQ worker, housekeeping, local runs
│   ├── services/     # Audio preparation, quality, transcript files, callbacks
│   ├── utils/        # Logging
│   └── cli.py        # Command line
├── tests/            # unit, integration, e2e helpers and vendor fixtures
├── docs/             # Guides, API reference, architecture, planning
├── scripts/          # Development and end-to-end scripts
├── docker-compose.yml, docker-compose.prod.yml, Dockerfile
└── pyproject.toml
```

## Documentation

- [Overview](docs/guides/overview.md), [usage](docs/guides/usage.md), [configuration](docs/guides/configuration.md)
- [API reference](docs/api-reference.md)
- [Level 1 architecture](docs/architecture/diagrams/level-1/index.md)
- [Project plan](docs/planning/PROJECT-PLAN.md), [technical specification](docs/planning/tech-spec.md) and
  [decision records](docs/planning/adr/README.md)
- [CONTRIBUTING.md](CONTRIBUTING.md)

## Security

Report vulnerabilities privately, as [SECURITY.md](SECURITY.md) describes. Do not use the public issue tracker.

The defaults suit a machine only you can reach: authentication is off, so anyone who can reach the API can spend your
vendor credit. The production compose file turns it on.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Before a pull request:

- [ ] Code is formatted and linted with Ruff
- [ ] All tests pass with at least 80 percent coverage
- [ ] BasedPyright passes
- [ ] New public APIs have docstrings
- [ ] CHANGELOG.md is updated for a significant change
- [ ] Commits follow the conventional commit format

## Versioning

The project uses [Semantic Versioning](https://semver.org/) and [Conventional
Commits](https://www.conventionalcommits.org/). `.github/workflows/release.yml` runs
[python-semantic-release](https://python-semantic-release.readthedocs.io/) after CI passes on `main`, and nothing is
published to PyPI by it. `pyproject.toml` still says `0.1.0` although later release tags exist, so take the tags,
not that number, as the record of releases.

## Template Maintenance

This project was generated from a cookiecutter template and is managed with cruft.

```bash
cruft diff                                   # preview template changes
./scripts/cruft-update.sh                    # apply them
python scripts/check_orphaned_files.py       # find files of features turned off
python scripts/cleanup_conditional_files.py --dry-run
```

Cruft copies file contents and does not re-run the hooks that remove files of disabled features, hence the two last
scripts.

## License

MIT License - see [LICENSE](LICENSE) for details.

## Support

- **Issues**: [GitHub Issues](https://github.com/ByronWilliamsCPA/audio-processor/issues)
- **Discussions**: [GitHub Discussions](https://github.com/ByronWilliamsCPA/audio-processor/discussions)
- **Email**: byron@williamshome.family

## Acknowledgments

Thank you to all contributors and the open-source community!

---

**Maintained by [Byron Williams](https://github.com/ByronWilliamsCPA)**
