---
title: "Testing"
schema_type: common
status: published
owner: core-maintainer
purpose: "Testing guide for Audio Processor."
tags:
  - development
  - testing
---

This guide covers how the tests of Audio Processor are laid out and run.

## Running Tests

```bash
# All tests, with the 80 percent coverage gate from pyproject.toml
uv run pytest -v

# Run in parallel
uv run pytest -n auto

# Fast, isolated tests only
uv run pytest tests/unit --no-cov

# Tests that drive the real programs
uv run pytest tests/integration --no-cov
```

The integration tests need `ffmpeg`, `ffprobe` and `redis-server` on the `PATH`. They start their own Redis on a free
port, run a real ARQ worker and use local HTTP servers in place of the vendors and of the callback receiver. No test
calls a real vendor. A test whose FFmpeg or Redis is missing is skipped, unless `REQUIRE_SERVICES=1` is set, which
turns the skip into a failure. The two HTTPS callback tests also need `openssl`, and fail without it.

Select tests by directory. The `unit` and `integration` markers exist but are not on every test, so `-m unit` runs only
part of `tests/unit`.

## Test Structure

```text
tests/
├── conftest.py          # Shared fixtures
├── unit/                # test_<area>.py
├── integration/         # Real FFmpeg, Redis and ARQ worker
├── e2e/                 # Fake vendor for scripts/compose_e2e.py
├── fixtures/asr/        # Recorded vendor responses
├── fake_vendor.py       # Local stand-in for both vendors
└── callback_receiver.py # Local stand-in for a callback receiver
```

## Coverage Requirements

`uv run pytest` fails below 80 percent coverage (lines and branches). Add `--no-cov` when running a single file, which
cannot reach that on its own. The targets per flag are in `.codecov.yml`.

## Continuous Integration

`.github/workflows/ci.yml` runs on pushes and pull requests for `main`, `master` and `develop`, and in the merge queue.
Its "Media Tests" job installs FFmpeg and Redis and runs `tests/integration` with `REQUIRE_SERVICES=1`.
