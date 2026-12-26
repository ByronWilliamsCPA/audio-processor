---
title: "Usage"
schema_type: common
status: published
owner: core-maintainer
purpose: "How to transcribe a recording with the command line or the HTTP service."
tags:
  - guide
  - usage
---

There are two ways to use Audio Processor: a command for one local file, and an HTTP service with a worker. Both run
the same stages: prepare one audio file with FFmpeg, check its quality, send it to Deepgram or ElevenLabs, and write
the output files.

!!! warning "What has been seen working"
    Both ways were run against a local stand-in vendor that answers with responses recorded from Deepgram and
    ElevenLabs, and against both vendors themselves for a synthetic one-minute meeting only
    ([ADR-005](../planning/adr/adr-005-asr-provider-strategy.md)). No real meeting has been transcribed with it.

## Install

You need Python 3.11, 3.12 or 3.13, [UV](https://docs.astral.sh/uv/) and FFmpeg (`ffmpeg` and `ffprobe`). The service
also needs Redis. Install from a clone of the repository:

```bash
git clone https://github.com/ByronWilliamsCPA/audio-processor.git
cd audio-processor
uv sync --all-extras
cp .env.example .env    # then set DEEPGRAM_API_KEY, or ELEVENLABS_API_KEY with ASR_PROVIDER=elevenlabs
```

All commands on this page run from the repository root, where `.env` is read. See
[Configuration](configuration.md) for every setting.

## One local file

```bash
uv run audio_processor process meeting.mp3 --output-dir meeting-transcript \
  --keyterm "Oakhurst" --language en
```

It ends with a summary such as:

```text
Wrote 8 files to meeting-transcript
deepgram nova-3: 127 words, 2 speakers, 62 s of audio, cost $0.005804 (requests sent: 1)
```

The folder then holds the eight output files and `raw/`, with the vendor's response and `run.json`.

- **Running it again** with the same file and options reuses the saved response and sends nothing. Another file,
  vendor, language, key terms or summary choice is refused for that folder. Adding `--cross-check` to a rerun is
  accepted, and sends only the second vendor's request.
- **`--cross-check`** also asks the second vendor, at a second fee, and lists the differences in `review.json`. It
  needs both keys. If only the second vendor fails, the transcript is written and the exit status is 3.
- **A slow second vendor**, one that has not answered when its share of `JOB_TIMEOUT_SECONDS` ends (the time left, less
  up to 120 s for writing), is left out of the files. They are written, and the command says that it is waiting, for up
  to the rest of the limit. An answer that arrives in that time is saved, and the same command again uses it. A request
  that has been silent for `ASR_TIMEOUT_SECONDS`, or is unanswered at the job's time limit, is given up: it may be
  billed, nothing is saved, and a rerun reports `OUTCOME_UNKNOWN`. With the default settings a silent request usually
  reaches `ASR_TIMEOUT_SECONDS` first, and the files are written only then; if preparing the audio and the first vendor
  took long, the files come first. Stopping the command during the wait loses the answer too.
- **Without the second key**, a rerun with `--cross-check` still writes a saved first answer. It is refused if a second
  answer is saved too, because the new files would drop the comparison you paid for.
- **Without `--cross-check`**, a rerun is not refused and writes `review.json` without the comparison. Adding the option
  again brings it back from the saved answer and sends nothing.
- **`--summary`** asks Deepgram for a summary of English audio. ElevenLabs has none, so it is skipped there. A summary
  from a live Deepgram test stated something that was not said
  ([ADR-005](../planning/adr/adr-005-asr-provider-strategy.md)), so check it against the transcript.
- **A failure** prints `Error [CODE]: message` and exits with status 1. The
  [API reference](../api-reference.md#codes-of-a-recording-or-a-job) lists the codes.
- **`OUTCOME_UNKNOWN`** means an earlier call may have been billed and left no usable response. The command will not
  send it again until you delete the `*.call-started.json` file in `raw/`, or that vendor's `*.response.json` and
  `*.meta.json` files if the saved response is damaged. That allows one more call, which may be billed again. The same
  applies to the cross-check. Nothing locks the output folder, so a second command started while the first is still
  waiting on the vendor reports this too: delete nothing, wait for the first to end, then run the command again.

## The HTTP service

Three processes make up the service: Redis, the API and a worker. In `.env`, or in the environment, set:

```bash
JOB_STORE_BACKEND=redis
ENQUEUE_ENABLED=true
```

Then run each of these in its own terminal:

```bash
redis-server
uv run uvicorn audio_processor.api:app --port 8000
uv run arq audio_processor.jobs.worker.WorkerSettings
```

Submit a recording, then ask for its state and results. `JOB_ID` is the `job_id` of the first answer. Leave out the
header when authentication is off, which is the default.

```bash
curl -X POST http://localhost:8000/api/v1/process \
  -H "X-API-Key: $API_KEY" -F "file=@meeting.mp3" -F "keyterms=Oakhurst,Tamsin"
curl -H "X-API-Key: $API_KEY" "http://localhost:8000/api/v1/status/$JOB_ID"
curl -H "X-API-Key: $API_KEY" "http://localhost:8000/api/v1/results/$JOB_ID"
curl -H "X-API-Key: $API_KEY" -O "http://localhost:8000/api/v1/artifacts/$JOB_ID/transcript.txt"
```

The [API reference](../api-reference.md) lists every field, state and error code.

## With Docker Compose

```bash
cp .env.example .env    # then set a vendor key; for ElevenLabs also ASR_PROVIDER=elevenlabs
docker compose up -d --build --wait
docker compose logs -f app worker
docker compose down     # add -v to delete jobs and transcripts too
```

This is the development stack: it mounts `src/` and reloads the API on changes, and it publishes the API and Redis on
loopback only. For production use the separate file, which requires API keys and a Redis password:

```bash
export DEEPGRAM_API_KEY=...            # for ElevenLabs: ELEVENLABS_API_KEY and ASR_PROVIDER=elevenlabs
export REDIS_PASSWORD=$(openssl rand -hex 32)
export API_KEYS=$(openssl rand -hex 32)
docker compose -f docker-compose.prod.yml up -d --build --wait
```

The API is plain HTTP; put a TLS proxy in front of it. `scripts/compose_e2e.py` is the check for these stacks: it
starts each one with a stand-in vendor and runs jobs through it. No CI workflow runs it, and it was not run while this
page was written, so the stacks are not confirmed with the current code.

## Reading the output

Start with `review.json`: it lists the places to listen to first, within a listening budget. It is not an error rate,
and text outside the list has not been checked. Every transcript is a machine-generated draft, and speakers are
numbered, not named. [API reference](../api-reference.md#get-apiv1artifactsjob_idartifact_name) lists the files.
