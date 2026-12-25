---
schema_type: common
title: "Known Vulnerabilities"
status: published
owner: core-maintainer
purpose: >-
  Tracks CVEs that cannot be immediately resolved. No entry may age past
  60 days without reassessment; escalate or resolve.
tags:
  - security
  - dependencies
---

> Tracks CVEs that cannot be immediately resolved. No entry may age past 60 days
> without reassessment; escalate or resolve. See
> `docs/known-vulnerabilities-template.md` for the entry schema.

## Status

One Python-dependency CVE with no patched release (`pillow` 13.0.0), and 44
HIGH or CRITICAL findings in operating system packages of the container image
that have no fixed package in Debian 13 (see "Container image findings").

The earlier `py` (CVE-2022-42969) and `torch` (PYSEC-2026-139, CVE-2025-3000)
entries were closed on 2026-12-25: OSV-Scanner reported every one of those
suppressions as unused against the current lock file.

Last reviewed: 2026-12-25

---

## CVE-2026-137940: pillow 13.0.0 (ImageMath integer division crash)

| Field | Value |
| --- | --- |
| **ID** | CVE-2026-137940 |
| **Package** | `pillow` == 13.0.0 (transitive, via `docling-core`) |
| **CVE** | CVE-2026-137940 |
| **GHSA** | GHSA-rr9w-vmjp-9cg9 |
| **Patched version** | None. The advisory lists 13.0.0, the latest release, as the last affected version. |
| **Status** | Deferred (compensating control in place) |
| **Discovered** | 2026-12-25 (required CI checks on `main`) |
| **Reassess-by** | 2027-02-23 (60-day cap) |
| **Suppressed in** | `osv-scanner.toml` (with `ignoreUntil`), `pyproject.toml` `[tool.pip-audit]` |

**Exploitation scenario**: An application opens a crafted TIFF as a signed
32-bit image and then runs an `ImageMath` divide or modulo with a `-1` operand.
The process crashes with a hardware exception. The impact is denial of service.

**Why deferred**: There is no fixed release to upgrade to, and `pillow` is a
required dependency of `docling-core`, which builds this service's output document.

**Compensating control**: This service accepts audio and video only. It never
opens an image and never calls `PIL.ImageMath`. In the locked environment the
name `ImageMath` appears in no installed package other than `pillow` itself.

**Planned resolution**: Upgrade `pillow` as soon as a fixed release is published.
The `ignoreUntil` date makes the scan fail again on 2027-02-23 if that has not
happened, so this entry cannot be forgotten.

---

## Container image findings

| Field | Value |
| --- | --- |
| **Scope** | Debian packages of the image built from `Dockerfile` (base `python:3.12-slim`, Debian 13 trixie) |
| **Findings** | 44 advisories (3 CRITICAL), 76 package findings; none has a fixed version in trixie |
| **Status** | Deferred |
| **Discovered** | 2026-12-25 (Trivy 0.70.0, the version and options CI uses) |
| **Reassess-by** | 2027-02-23 (60-day cap) |
| **Suppressed in** | `.trivyignore`, one reason per package; each entry has an `exp:` date |

Checked on 2026-12-25: the Debian security tracker lists every advisory as
`open` for trixie (several are fixed in unstable only), and `apt-get upgrade`
in the built image has nothing to install.

The reasons are in `.trivyignore`, next to the entries. The ones that rest on
how the service behaves, and so need checking when it changes:

- **FFmpeg reads uploads with the `file` protocol and a fixed list of
  demuxers** (`services/audio_converter.py`, `INPUT_RESTRICTIONS`). This keeps
  uploads away from librist (Mbed TLS, cJSON), libssh and ZeroMQ (krb5), and
  the DASH and IMF demuxers (libxml2).
- **libxml2 is the weakest case.** It is also linked through librsvg, FFmpeg's
  SVG decoder. No allowed container was found to select that decoder, but this
  is not proven. Passing `-codec_whitelist` to FFmpeg would settle it.
- **No XML parser or database is used by the service** (expat, SQLite).
- **The container has no display, no setuid files and runs as an unprivileged
  user** (libX11, libXi, libXrender, util-linux, libacl).

### What the image no longer contains

The image build removes `curl`, `libavcodec-extra`, the Mesa GPU drivers with
LLVM, and the util-linux programs (`mount`, `su`, `nsenter`). This dropped
CVE-2026-12064 and CVE-2026-8458 (curl). The earlier entries for Mesa
(CVE-2026-40393) and libtheora (CVE-2026-5673), and 39 other stale entries in
`.trivyignore`, no longer matched anything and were removed.

The removal of Mesa and LLVM overrides Debian's declared dependencies
(`dpkg --force-depends`). The build fails if FFmpeg no longer loads or cannot
encode. Do not run `apt-get install` in an image built on top of this one.

---

## OSSF Scorecard Approved Deviations

This section tracks Scorecard check results where an approved deviation is in
place. Each entry names the compensating controls and the reassessment trigger.

### SCORECARD:Branch-Protection

Solo-dev exception. Required approving review count is 0 by org policy
(single maintainer). Compensating controls: require_code_owner_review=true,
required_signatures=true, copilot_code_review=true, dismiss_stale_reviews=true.
Reassess: when team size grows to 2+ active maintainers.

<!-- To add a new entry, copy the schema below and fill in the fields. -->
<!--
## CVE-YYYY-XXXXX: Package Name vX.Y

| Field | Value |
| --- | --- |
| **ID** | CVE-YYYY-XXXXX |
| **Package** | package-name >= X.Y, < X.Z |
| **CVE** | CVE-YYYY-XXXXX |
| **Severity** | Critical / High / Medium |
| **CVSS Score** | X.X |
| **Patched version** | X.Z (not yet released / available but breaks X) |
| **Status** | Deferred / In Progress / Resolved |
| **Discovered** | YYYY-MM-DD |
| **Reassess-by** | YYYY-MM-DD (60 days max) |

**Exploitation scenario**: Describe what an attacker needs to exploit this in your context.

**Why deferred**: Specific reason: upstream unpatched, breaking API change required, etc.

**Compensating control**: What reduces the risk while the CVE remains open.

**Planned resolution**: Target version, migration path, or timeline.
-->
