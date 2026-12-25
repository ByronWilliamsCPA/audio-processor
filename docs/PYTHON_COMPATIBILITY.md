---
title: "Python Version Compatibility Guide"
schema_type: common
status: published
owner: core-maintainer
purpose: "Which Python versions Audio Processor supports, and how they are tested."
tags:
  - guide
  - development
  - requirements
---

Audio Processor supports **Python 3.11, 3.12 and 3.13**. `pyproject.toml` requires `>=3.11,<3.14`, so it does not
install on 3.10 or 3.14.

## What Is Tested

| Python | Where |
| --- | --- |
| 3.11 | `.github/workflows/python-compatibility.yml` |
| 3.12 | The same matrix, and `.github/workflows/ci.yml`, including its job with real FFmpeg and Redis. The container image uses it |
| 3.13 | `.github/workflows/python-compatibility.yml` |

The compatibility workflow asks for Linux, Windows and macOS. It leaves out `tests/integration`, which drives real
programs and runs on 3.12 only in CI.

## Testing One Version Locally

Give each version its own environment, so that the project's `.venv` is left alone:

```bash
UV_PROJECT_ENVIRONMENT=.venv-3.11 uv run --all-extras --python 3.11 pytest
UV_PROJECT_ENVIRONMENT=.venv-3.13 uv run --all-extras --python 3.13 pytest
```

The integration tests need the programs listed in [Testing](development/testing.md).

`noxfile.py` still lists 3.10 and 3.14 for its `test` session. Those two are outside `requires-python`, so use the
commands above.

## Writing Code for All Three

- The oldest version, 3.11, sets the limit on syntax and standard library. Ruff targets it
  (`target-version = "py311"`).
- `typing.override` arrived in 3.12. Import it from `typing_extensions`, which the project depends on.
- BasedPyright checks `src/` as Python 3.12 (`pythonVersion` in `pyproject.toml`), so it accepts a name that exists
  only from 3.12. The 3.11 test run is what catches it.
- Python 3.13 removed several old standard library modules ([PEP 594](https://peps.python.org/pep-0594/)). Do not add
  imports of them.
