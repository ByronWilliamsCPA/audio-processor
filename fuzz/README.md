# Fuzz testing

Fuzzing feeds generated input to the code and looks for crashes. This project
uses [Atheris](https://github.com/google/atheris), Google's Python fuzzing
engine built on libFuzzer.

## What is fuzzed

`fuzz_vendor_response.py` covers what happens to a vendor response after it has
been paid for:

1. `DeepgramProvider.parse` and `ElevenLabsProvider.parse` read the response.
2. `render_artifacts` builds every output file from the result, sometimes with
   a second vendor's result for the cross-check.
3. Each file is encoded as UTF-8, as the artifact store does.

The only accepted failures are `TRANSCRIPT_PARSE_ERROR` and `NO_SPEECH`. Any
other exception is a crash: the job would end with the wrong code and the paid
response would not be used.

Most inputs are responses with the right shape and some wrong values (huge or
non-finite numbers, odd types, lone surrogates, very long speaker labels). A few
are arbitrary bytes. No request is sent to a vendor.

## Running it

The command CI uses, with a shorter time limit:

```bash
uv run --python 3.12 --frozen --all-extras --with atheris==3.1.0 \
  python fuzz/fuzz_vendor_response.py -max_total_time=60 -timeout=30
```

A crash writes the input to a `crash-<hash>` file in the current directory (or
where `-artifact_prefix=` points). Run the same command with that file as its
only argument to reproduce it:

```bash
uv run --python 3.12 --frozen --all-extras --with atheris==3.1.0 \
  python fuzz/fuzz_vendor_response.py crash-<hash>
```

Fix the cause in `src/`, and add a unit test for it, as in
`tests/unit/test_asr_hostile_values.py`.

## In CI

`.github/workflows/cifuzzy.yml` runs the harness for 2 minutes on pull requests
that touch the service, the harness or the lock file, and for 15 minutes every
Sunday. A crash fails the job and uploads the input as a workflow artifact.

## Adding a harness

Add `fuzz/fuzz_<name>.py` with a `test_one_input(data: bytes)` function, import
the code under test inside `atheris.instrument_imports(...)`, and add a step for
it to the workflow. A harness that does not call this project's code tests
nothing.
