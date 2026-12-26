# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Security

- fix(security): a crafted upload could make FFmpeg hand part of itself to a picture or subtitle decoder that no
  recording needs, the SVG parser (libxml2) among them. FFmpeg and FFprobe now pass upload data only to audio and
  video decoders. No CVE or advisory ID has been assigned
- fix(security): uploaded playlists (HLS, ffconcat), even when named like a media file, could make FFmpeg read other
  audio or video files on the server and pass their audio on to transcription. FFmpeg and ffprobe are now limited to
  local files and a fixed list of container formats. No CVE or advisory ID has been assigned
- fix(security): resolve CVE-2026-126190 (soupsieve) and CVE-2026-126347 (tornado) by removing the unused `jupyter`
  and `ipykernel` development dependencies that pulled them in
- fix(security): resolve CVE-2026-144333, CVE-2026-144334, CVE-2026-144335, CVE-2026-144336, CVE-2026-144338,
  CVE-2026-144339, CVE-2026-144340, CVE-2026-144342, CVE-2026-144349, CVE-2026-144350, CVE-2026-144351,
  CVE-2026-144352, CVE-2026-144353, CVE-2026-144381, CVE-2026-144382, CVE-2026-144383, CVE-2026-144384,
  CVE-2026-144385, CVE-2026-144386, CVE-2026-144387, CVE-2026-144388, CVE-2026-144389, CVE-2026-144391,
  CVE-2026-144392, CVE-2026-144393, CVE-2026-144394, CVE-2026-144395, CVE-2026-144403, CVE-2026-144404,
  CVE-2026-144405 (`filelock`) by upgrading to 4.7.0
- fix(security): defer CVE-2026-137940 (`pillow`, GHSA-rr9w-vmjp-9cg9): no patched release exists and the affected
  `ImageMath` code is unreachable here; documented in `docs/known-vulnerabilities.md` with a reassess-by of
  2027-02-23. The seven earlier OSV suppressions for `py` and `torch` are removed because none still applied
- fix(security): uploads with a bad API key or an excess size are refused before the body is read. No CVE or advisory
  ID has been assigned to this or the two entries below
- fix(security): job records, logs, error bodies and startup errors no longer hold API keys, vendor error bodies or
  server paths, and a non-ASCII API key header returns 401 instead of 500
- fix(security): with authentication off, an arbitrary `X-API-Key` header no longer resets the rate limit
- fix(security): resolve CVE-2026-12064 and CVE-2026-8458 (`curl`) by no longer installing curl in the container image
- fix(security): the production compose stack requires a Redis password, publishes no Redis port and requires API keys;
  the development stack publishes its ports on loopback only. No CVE or advisory ID has been assigned
- fix(security): defer 44 base-image advisories that have no fixed package in Debian 13, including CRITICAL
  CVE-2026-6653 (libxml2), CVE-2026-115490 and CVE-2026-116375 (Mbed TLS). Each has a reason in `.trivyignore` and
  `docs/known-vulnerabilities.md` with a reassess-by of 2027-02-23; 41 stale suppressions are removed

### Changed

- **Breaking**: a `callback_url` is refused with 422 unless its host is allowed. It was accepted and never called
- Audio is prepared as 16 kHz mono FLAC that keeps the source timeline
- ci: the four required gate jobs hold no token permissions, and none blocks network access any more. In block mode
  a gate job could drop the runner's own connection to GitHub, pass every step and never report. An earlier change
  to the `Check REUSE Compliance` allow list did not cure this
- Only AAC, ASF/WMA, AVI, FLAC, Matroska/WebM, MOV/MP4/M4A, MP3, Ogg/Opus and WAV input is accepted
- Silent recordings fail the job and are never sent to the transcription vendor
- Silence and clipping are measured differently: silence is judged against typical loud frames rather than the single
  peak, and clipped audio is rated fair at best
- **BREAKING:** transcripts and raw vendor responses are kept under `ARTIFACT_DIR`, not in Redis. The API and the
  worker must share that directory and `AUDIO_TEMP_DIR`
- **BREAKING:** queued jobs are encoded as JSON instead of pickle. Drain the queue before upgrading
- **BREAKING:** the `result` object of `/results` holds the transcription facts, quality and file names; the transcript
  is downloaded from the artifact URLs
- **BREAKING:** `DOMBuilder`, `TranscriptFormatter`, `ArtifactGenerator` and `DeepgramTranscriptionClient` are replaced
  by `render_artifacts` and `audio_processor.asr`
- **BREAKING:** the Docling document is in time order (10 minute headings, one group per speaker turn). Timing is in
  `TrackSource`, and text items no longer carry custom fields
- A job without a vendor key fails with `ASR_NOT_CONFIGURED` instead of completing without a transcript
- The default Deepgram model is `nova-3`, the Deepgram model-training opt-out is on, and summaries are off unless
  requested
- A recording that is too short is refused with 422 (was 400)
- Text transcripts have one line per speaker turn. Subtitles are cut into cues of at most 2 lines, 42 characters and
  7 seconds
- Worker concurrency is set by `WORKER_MAX_JOBS` (default 2), and the worker waits for running jobs when it is stopped
- `docling-core` must be 2.70.0 or newer; `jinja2` is a new dependency of the `audio` extra
- **BREAKING:** `docker-compose.prod.yml` is complete on its own and needs `REDIS_PASSWORD` (only A-Z, a-z, 0-9 and
  `. _ ~ -`), `API_KEYS` and Docker Compose 2.24.4 or later. It turns API key checking on, so every client must send
  `X-API-Key`. It runs one API and one worker by default with a 2 GiB worker memory limit, and lets running jobs finish
  on stop
- The container image no longer contains curl, libavcodec-extra, the Mesa GPU drivers, LLVM, the util-linux programs or
  any setuid file
- ci: an integration test that is skipped, or kept from running, fails the test job
- ci: "Dependency & Standards Validation" fails when a job it summarizes fails or `uv.lock` is out of date, and
  "Security Gate Validation" fails when the shared security workflow is skipped as a whole. Single scans inside it can
  still be skipped, and the gate still passes, on a pull request that changes none of the files they watch
- ci: the placeholder fuzzing setup is replaced by an Atheris harness for the vendor response parsers and output files,
  and the weekly mutation job runs mutmut on those modules with a minimum score of 80%
- Documentation: the README, API reference, guides, architecture page and policy pages now describe the service as it
  is built, and say how far it is proven. `SECURITY.md` no longer names libraries and controls the code does not have;
  this corrects the description and is not a security fix

### Fixed

- A cross-check refused with a retryable status when no time is left to ask again reports the vendor's refusal, not
  that the vendor did not answer
- Stopping `audio_processor process` with Ctrl-C while it writes its files no longer waits for a late second answer
  first. On Windows the prepared audio can then stay in its `cli-*` folder in `AUDIO_TEMP_DIR`
- `audio_processor process --cross-check` no longer cuts off a second vendor that answers after its share of the time.
  The request listens until the job's time limit, or until the vendor is silent for `ASR_TIMEOUT_SECONDS`, so a late
  answer is saved for a rerun. The command says that it is
  waiting and then whether the answer was saved, and waits also when a file cannot be written
- The test suite runs on Windows again. It had assumed POSIX file modes. On Windows, files that an abandoned vendor
  call still has open are not removed at once. The worker's periodic sweep removes the service's. The command line
  tries again after waiting for the call, and what is still open then stays in its `cli-*` folder in `AUDIO_TEMP_DIR`,
  which the sweep does not cover
- Audio tracks that start late, have gaps or change format part way through no longer shift timestamps
- WebM recordings with no stated duration are accepted
- Unreadable uploads return HTTP 400 instead of 500, without server paths or FFmpeg output
- Cover art no longer makes an audio file count as video
- Quality assessment no longer needs gigabytes of memory for long recordings
- Converted audio is deleted when a later step fails
- `/results` returns the quality report instead of null
- A recording with only a fraction of a second of sound is reported as mostly silent instead of being rated
  excellent
- Jobs no longer report "completed" without a transcript, stay unfinished after a timeout, restart or lost worker, or
  pay a second time for one recording after a worker stops or a setting changes
- Long jobs no longer block the event loop or `/health`
- Uploads, prepared audio and half-written output files are deleted when a job ends
- Turning on INFO logging no longer makes uploads fail
- Internal ids, millisecond values, confidence and links no longer leak into chunked text, and outputs are produced
  when speaker labels are off or a speaker is unknown
- Text in WebVTT is escaped, vendor text cannot break subtitle timing, and a vendor value that is out of range or
  unreadable no longer fails the job
- The container image installs the `audio` and `jobs` extras, so the API and the worker can start
- Both compose stacks process uploaded jobs, and `.env.example` and the compose files match the settings
- A vendor response holding a number too large for a float, an enormous speaker label or a language that is not a
  language code no longer fails the job

### Removed

- The unused `DEEPGRAM_DIARIZE`, `DEEPGRAM_SMART_FORMAT`, `DEEPGRAM_SUMMARIZE` and `SENTRY_*` variables in the compose
  files and `.env.example`
- build(deps): remove librosa and the packages only it needed, including numba, scipy and scikit-learn
- refactor: remove the VAD processor, audio conditioner and Redis cache helpers, which nothing called, together with the
  `ml` and `caching` extras and the `silero-vad`, `pydub`, `ffmpeg-python`, `scipy` and `rq` dependencies. The
  `VAD_*` and `AUDIO_TARGET_RMS_DB` settings are gone and are ignored if still set
- ci(security): remove `codeql.yml` and `dependency-review.yml`; GitHub now bills Advanced Security (Code
  Security), so CodeQL code scanning, the dependency-review action, and SARIF ingestion into the Security tab no
  longer function. `cifuzzy.yml` no longer uploads its ClusterFuzzLite SARIF via
  `github/codeql-action/upload-sarif`; the results are now published as a plain workflow artifact instead.
  `security-analysis.yml` still passes `run-codeql: true` and `run-dependency-review: true` to the shared org
  reusable workflow; removing those inputs is a coordinated follow-up so the shared workflow's `true` defaults do
  not silently re-enable a job that cannot succeed.

### Added
- `audio_processor process FILE -o DIR` runs the pipeline on one local file, with no Redis, API or worker, and reuses
  the saved vendor responses on a rerun
- `cross_check=true` on `/process` also asks the second speech vendor for the words and lists where the two differ in
  `review.json`. It is billed twice. If the second vendor fails, the job still completes and says so
- Status callbacks: each state change is POSTed to a `callback_url` whose host is in `CALLBACK_ALLOWED_HOSTS`, with
  `CALLBACK_SECRET` in `X-Callback-Secret`. Delivery is best effort; the status endpoint stays the record of a job
- `/process` accepts `document_id` and `trace_id`, returns them with status and results, and writes them into
  `TranscriptMetadata.json`
- `scripts/compose_e2e.py`, which finishes jobs through both compose stacks against a fake vendor, and a test that keeps
  `.env.example`, the compose files, the Dockerfile and the settings in step
- A vendor-neutral speech-to-text layer for Deepgram Nova-3 and ElevenLabs Scribe over plain HTTP. Each vendor
  response is saved before it is read and reused on a rerun; only errors that should not have been billed are retried,
  and a call that started and saved nothing fails with `OUTCOME_UNKNOWN` instead of being sent again
- `/process` accepts `provider` and `keyterms` (at most 20,000 characters of terms in all)
- Every error response and failed job carries an `error_code`
- `TranscriptMetadata.json` (schema 1.1) with the Docling document inside it, a self-contained accessible
  `transcript.html`, and `review.json`, a list of passages to check within a listening budget
- A machine-draft notice on every transcript a person reads
- Settings are read from `.env`; environment variables take precedence
- docs(planning): add the ASR lessons review, rewrite `docs/planning/PROJECT-PLAN.md` as the single live plan, and add ADR-005 to ADR-011; ADR-001 and ADR-002 are superseded, ADR-003 and ADR-004 are amended, and older plans and drafts are marked as superseded
- CI: Claude Tier 0 baseline PR review caller (`.github/workflows/claude-baseline-review.yml`), a thin caller of the org reusable in `ByronWilliamsCPA/.github`. Part of the org-wide tiered-pr-review rollout.
- Initial project setup and structure
- feat(preprocessing): audio preprocessing pipeline phases 1-4: FFmpeg-based format conversion and video audio extraction (`AudioConverter`), signal conditioning with resampling/normalization/DC-offset removal (`AudioConditioner`), SNR-based quality assessment (`QualityAssessor`), Silero VAD voice activity detection (`VADProcessor`), Deepgram Nova-2 transcription with diarization and summarization (`DeepgramTranscriptionClient`), multi-format transcript output (`ArtifactGenerator`), and ARQ background job orchestration (`process_audio_job`) with Redis-backed status tracking
- feat(api): REST endpoints for audio upload, job status polling, and result retrieval; job processing delegated to ARQ worker
- feat(security): optional API-key authentication (`SecretStr` keys, constant-time comparison) and per-client rate limiting on `/api/v1` (both default-off); streaming uploads with a hard size cap enforced on bytes read and guaranteed temp-file cleanup; fail-fast config validators (`auth_required` requires keys; `enqueue_enabled` requires the Redis backend)
- feat(ci): add a qlty PR diff gate (`qlty-gate`, fail-level medium) as a required status check, plus a weekly informational full-codebase qlty health scan (`qlty-health`, Mondays 07:00 UTC); the workflow concurrency group now isolates runs by event type and head repository

### Fixed
- fix(security): upgrade vulnerable dependencies flagged by pip-audit/OSV: cryptography 48.0.1 (GHSA-537c-gmf6-5ccf), jupyter-server 2.20.0 (PYSEC-2026-366), jupyterlab 4.5.9 (GHSA-vmhf-c436-hxj4), msgpack 1.2.1 (GHSA-6v7p-g79w-8964), pydantic-settings 2.14.2 (GHSA-4xgf-cpjx-pc3j), starlette 1.3.1 (PYSEC-2026-248, PYSEC-2026-249), tornado 6.5.7 (GHSA-pw6j-qg29-8w7f); defer torch CVE-2025-3000 (no patched release, local-only, excluded from the production image) with documented suppressions and a 2026-08-31 reassess-by in `docs/known-vulnerabilities.md`
- fix(jobs): correct field paths for `duration_ms` and `language` in `process_audio_job` result assembly; both now read from `TranscriptionResult.metadata` where they actually live, preventing `AttributeError` at runtime
- fix(api): guard `content-length` header parsing against malformed values; `int()` conversion is now wrapped in a `ValueError` handler so a non-numeric header no longer raises an unhandled exception
- fix(tests): restore `tmp_path` fixture in `test_custom_initialization` for `AudioConverter`, `AudioConditioner`, and `VADProcessor`; hardcoded `/custom/temp` caused `PermissionError` on systems without root access
- fix(core): harden the shared job store. `RedisJobStore._decode_hash` now converts a corrupt or legacy (non-JSON) field value into a typed, logged `DatabaseError` instead of letting a raw `JSONDecodeError` propagate and 500 a `GET` route or wedge the worker decode loop. `InMemoryJobStore.get`/`update`/`create` deep-copy records so callers cannot mutate stored state out of band (including nested `progress`/`input`/`result` dicts), matching `RedisJobStore`. `RedisJobStore` now rejects a non-positive `ttl_seconds` with `ConfigurationError` rather than letting Redis `EXPIRE` delete newly written jobs immediately
- fix(ci): the required `Security Gate Validation` check never reported on pull requests; `security-analysis.yml`'s only job (`security`) calls the org-level `python-security-analysis.yml` reusable workflow via `uses:`, and a reusable-workflow-caller job can only ever emit a `<caller job name> / <inner job name>` context, never the bare inner job name. The check therefore always reported as `Security Analysis / Security Gate Validation`, which never matches the bare context the `ByronWilliamsCPA-default-branch-baseline` org ruleset requires, so it sat "Expected" forever. Added a normal job (`security-gate-validation`, `name: Security Gate Validation`) that re-emits the bare context based on the reusable call's own result

### Fixed

- fix(renovate): switch Renovate manager from poetry to pep621 for uv-managed project; poetry manager was silently producing zero dependency PRs
- fix(renovate): correct pep621 matchDepTypes to project.dependencies / dependency-groups / tool.uv.dev-dependencies
- fix(renovate): add "regex" to enabledManagers; omitting it silently disabled customManagers and broke CI version-pin regex tracking
- fix(renovate): add project.optional-dependencies packageRule to group extras deps; ungrouped extras would have generated one PR per package
- fix(renovate): add "pin" to github-actions matchUpdateTypes so SHA digest-pin PRs are also auto-merged
- fix(renovate): replace no-op postUpdateOptions with uvUpdatePreciseVersion so lockFileMaintenance correctly regenerates uv.lock
- fix(ci): switch release workflow trigger from push to workflow_run so releases are gated behind CI success; add job-level if guard for workflow_run conclusion; disable PyPI publishing (private repo); remove unsupported attestations and environment inputs

### Security
- fix(security): resolve CVE-2026-26007, CVE-2026-34073, CVE-2026-39892: bump cryptography to 48.0.0
- fix(security): resolve CVE-2025-68146, CVE-2026-22701: bump filelock to 3.20.3
- fix(security): resolve CVE-2026-42215, CVE-2026-42284, CVE-2026-44244, GHSA-mv93-w799-cj2w: bump gitpython to 3.1.50
- fix(security): resolve CVE-2026-23949: bump jaraco-context to 6.1.0
- fix(security): resolve CVE-2025-61669, CVE-2026-40110, CVE-2026-35397, CVE-2026-40934: bump jupyter-server to 2.18.0
- fix(security): resolve CVE-2026-42266, CVE-2026-42557: bump jupyterlab to 4.5.7
- fix(security): resolve CVE-2026-41066: bump lxml to 6.1.0
- fix(security): resolve CVE-2026-33079, CVE-2026-44708, CVE-2026-44896, CVE-2026-44897: bump mistune to 3.2.1
- fix(security): resolve CVE-2025-53000, CVE-2026-39378, CVE-2026-39377: bump nbconvert to 7.17.1
- fix(security): resolve CVE-2026-40171: bump notebook to 7.5.6
- fix(security): resolve CVE-2026-25990, CVE-2026-40192, CVE-2026-42308, CVE-2026-42309, CVE-2026-42310, CVE-2026-42311: bump pillow to 12.2.0
- fix(security): resolve CVE-2026-1703, CVE-2026-6357: bump pip to 26.1
- fix(security): resolve CVE-2026-0994: bump protobuf to 6.33.5
- fix(security): resolve CVE-2026-23490, CVE-2026-30922: bump pyasn1 to 0.6.3
- fix(security): resolve CVE-2026-4539: bump pygments to 2.20.0
- fix(security): resolve CVE-2025-71176: bump pytest to 9.0.3
- fix(security): resolve CVE-2026-28684: bump python-dotenv to 1.2.2
- fix(security): resolve CVE-2026-24486, CVE-2026-40347, CVE-2026-42561: bump python-multipart to 0.0.27
- fix(security): resolve CVE-2026-25645: bump requests to 2.33.0
- fix(security): resolve GHSA-78cv-mqj4-43f7, CVE-2026-31958, CVE-2026-35536: bump tornado to 6.5.5
- fix(security): resolve CVE-2026-21441, CVE-2026-44431, CVE-2026-44432: bump urllib3 to 2.7.0
- fix(security): resolve CVE-2026-22702: bump virtualenv to 21.3.3
- fix(security): resolve CVE-2026-21860, CVE-2026-27199: bump werkzeug to 3.1.8
- Documented PYSEC-2022-42969 (py 1.11.0, transitive via interrogate) as a deferred known vulnerability; vulnerable code path unused, no upstream fix available
- fix(security): resolve PYSEC-2026-161 (CVE in starlette < 1.1.0): bump fastapi to >=0.133.0, resolves starlette to 1.1.0
- Documented CVE-2026-4538 / PYSEC-2026-139 (torch 2.9.1, CVSS 7.8 AV:L HIGH) as a deferred known vulnerability; no upstream fix; torch absent from production container (Dockerfile installs no optional extras); reassess-by 2026-07-26

## [0.1.0] - TBD

### Added
- Initial project structure with Poetry package management
- Pydantic v2 JSON schema validation
- Structured logging with structlog and rich console output
- Pre-commit hooks (Ruff format, Ruff lint, BasedPyright, Bandit, Safety)
- Comprehensive test suite with pytest
- GitHub Actions CI/CD pipeline with quality gates
- CLI tool foundation
- License

### Documentation
- README with project overview and quick start
- CONTRIBUTING guidelines with development workflow
- References to ByronWilliamsCPA org-level Security Policy
- References to ByronWilliamsCPA org-level Code of Conduct

### Infrastructure
- Poetry dependency management with lock file
- pytest test framework with coverage reporting
- GitHub issue tracking and templates
- Automated dependency security scanning (Safety, Bandit)
- Code quality enforcement (Ruff, BasedPyright)
- CI/CD pipeline with multiple quality gates

### Security
- Bandit security linting
- Safety dependency vulnerability scanning
- Pre-commit hooks for security validation

[Unreleased]: https://github.com/ByronWilliamsCPA/audio_processor/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/ByronWilliamsCPA/audio_processor/releases/tag/v0.1.0
