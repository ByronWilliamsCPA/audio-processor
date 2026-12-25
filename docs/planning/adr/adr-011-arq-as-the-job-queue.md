---
title: "ADR-011: ARQ as the Job Queue"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Record after the fact that the service uses ARQ, and what its behaviour means for our jobs."
tags:
  - adr
  - architecture
  - decisions
component: Development-Tools
source: "ASR lessons review 2026-12-25"
---

> **Status**: Accepted (retrospective for the choice of ARQ only; decisions 2, 3, 5, 6 and 7 are not yet built)
> **Date**: 2026-12-25
> **Supersedes**: The Redis Queue (RQ) choice named in [ADR-001](./adr-001-initial-architecture.md)
> **Relates to**: [ADR-003](./adr-003-async-execution-model.md), [ADR-004](./adr-004-job-lifecycle-state-machine.md)

## Context

The plans name RQ as the job queue. The code uses ARQ, a queue for asynchronous Python that also keeps its jobs in
Redis. No record explains the change. `rq` was still listed as a dependency although nothing imported it. ADR-003 and
ADR-004 were later written around ARQ.

Reading and running version 0.28 showed behaviour that our documents had wrong or left out:

| Event | What ARQ 0.28 does |
| --- | --- |
| The job raises an ordinary error | The job fails. It is not run again. |
| The job passes its time limit | The job fails with `TimeoutError`. It is not run again. |
| The worker is asked to stop | The job is cancelled and run again later, unless `job_completion_wait` lets it finish. |
| The job raises `Retry` | The job is run again after the delay we choose. |
| Jobs are stored | They use Python's `pickle` format by default, which can run code when it is read. |

## Decision

1. **Keep ARQ.** It works in the live test up to the vendor call, it fits the asynchronous API, and two accepted ADRs
   depend on it.
2. **Our job id is also the ARQ job id**, so a job cannot be queued twice and logs can be matched.
3. **ARQ's time limit is only a safety net.** It is set 60 seconds above our own budget. Our own limit fires first and
   records the failure (ADR-003).
4. **Only the job code asks for a retry**, following the table in
   [ADR-007](./adr-007-raw-responses-and-billed-calls.md).
5. **`job_completion_wait` is set**, so a deployment does not cut off a paid call.
6. **Redis is private.** It is never published beyond the local machine in development, and has no published port in
   production. Anyone who can write to it could run code in the worker.
7. **`rq` is removed** from the dependencies, and live documents say ARQ.

## Alternatives considered

- **RQ, as first planned.** It runs each job in a separate process, which gives firm time limits. No code was ever
  written for it, and moving would mean rewriting the worker and ADR-003.
- **Celery.** More features and more to run. ADR-003 already rejected this kind of change at the current size.
- **Background tasks inside the API process.** No extra service, but a restart would lose the jobs.

## Consequences

- **ARQ is in maintenance-only mode**, according to its own package page. It still gets fixes but no new features. This
  is acceptable at the current size. The job logic therefore lives in plain functions outside the queue task, so a later
  move touches only a thin layer. The same split lets the command line run a file without Redis.
- The queue must be tested for real, with Redis and a worker. Replacing it with a fake object is how the earlier faults
  went unseen.

## Validation

- An integration test runs the API, Redis and a worker together, from upload to finished transcript.
- Four short jobs on one worker all finish. In the review, with a stand-in vendor, three reached the paid call and
  none finished.
- A stop signal during a vendor call leads to one billed call and a finished job.
- A search of live documents finds no statement that the service uses RQ.
