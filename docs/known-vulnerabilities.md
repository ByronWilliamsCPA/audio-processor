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

One Python-dependency CVE with no patched release (`pillow` 13.0.0), and a
documented baseline of base-image transitive C library CVEs (catalogued in the
section "Base-image transitive library CVEs" below and suppressed in
`.trivyignore`).

The earlier `py` (CVE-2022-42969) and `torch` (PYSEC-2026-139, CVE-2025-3000)
entries were closed on 2026-12-25: OSV-Scanner reported every one of those
suppressions as unused against the current lock file.

Last reviewed: 2026-12-25 (Python dependencies only)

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

## CVE-2026-40393: libgbm1 / mesa-libgallium (Mesa GBM and Gallium driver)

| Field | Value |
| --- | --- |
| **ID** | CVE-2026-40393 |
| **Package** | `libgbm1`, `mesa-libgallium` (base image OS package, transitive via `libavcodec-extra`) |
| **CVE** | CVE-2026-40393 |
| **Severity** | Critical |
| **Patched version** | None. Debian classifies as `will_not_fix`. |
| **Status** | Deferred (compensating control in place) |
| **Discovered** | 2026-05-18 (Trivy scan on PR #29, audio-processor issue #33) |
| **Reassess-by** | 2026-07-17 (60-day cap) |
| **Suppressed in** | `.trivyignore` |

**Exploitation scenario**: The vulnerability is in Mesa's Generic Buffer
Management (GBM) and Gallium driver layer, which provides
hardware-accelerated graphics buffer allocation for GPU rendering. To
exploit it, an attacker would need a local process with access to a DRI
device node (`/dev/dri/*`) capable of submitting crafted graphics buffer
operations.

**Why deferred**: This is a headless server-side audio processing container.
It has no display server, no GPU access, no graphics rendering, and no
`/dev/dri` device mounts. The Mesa libraries are pulled in only as a
transitive dependency of `libavcodec-extra` (the ffmpeg codec extras
package) to support hardware video acceleration codepaths that this audio
service never exercises. The container runs as a non-root user (`appuser`,
UID 1000) without device access. Debian upstream has classified the CVE as
`will_not_fix` because the practical exposure surface is hardware-graphics
clients.

**Compensating control**: (1) Container has no `/dev/dri` access; runs in a
headless server context. (2) No graphics rendering paths are invoked from
application code. (3) Non-root user with no device-node permissions. (4)
The libavcodec-extra dependency is required for audio codec coverage but
the GPU codepaths in ffmpeg are never reached.

**Planned resolution**: Reassess at 2026-07-17. If `libavcodec-extra` ever
becomes droppable (audio codec needs covered by a slimmer ffmpeg package),
remove the transitive Mesa dependency and this entry.

---

## CVE-2026-5673: libtheoradec1 (Theora video decoder)

| Field | Value |
| --- | --- |
| **ID** | CVE-2026-5673 |
| **Package** | `libtheoradec1` (base image OS package, transitive via `libavcodec-extra`) |
| **CVE** | CVE-2026-5673 |
| **Severity** | High |
| **Patched version** | None. Debian classifies as `fix_deferred`. |
| **Status** | Deferred (compensating control in place) |
| **Discovered** | 2026-05-18 (Trivy scan on PR #29, audio-processor issue #33) |
| **Reassess-by** | 2026-07-17 (60-day cap) |
| **Suppressed in** | `.trivyignore` |

**Exploitation scenario**: `libtheoradec1` decodes Ogg Theora video
streams. To exploit it, an attacker must control a Theora-encoded video
stream that the application or its dependencies feed into a Theora decoder.

**Why deferred**: This is an audio processing service. It does not decode
video. `libtheoradec1` is pulled in transitively by `libavcodec-extra`
(ffmpeg's codec extras package) for completeness of codec coverage, but
the application never invokes Theora decoding via ffmpeg. Debian has
classified the CVE as `fix_deferred`, indicating low impact in typical
Debian deployments.

**Compensating control**: (1) The application's ffmpeg invocations are
audio-only (`-vn` flag where applicable, audio-only extraction paths). (2)
No Theora-encoded input is processed by design. (3) The container does not
expose ffmpeg as a service; it is invoked only on trusted local files.

**Planned resolution**: Reassess at 2026-07-17. If Debian backports a fix,
refresh the base image apt layer and remove this entry. If
`libavcodec-extra` becomes droppable in favor of a smaller ffmpeg variant,
removing it would also drop this dependency.

---

## Base-image transitive library CVEs

The remaining suppressions in `.trivyignore` cover CVEs in C libraries that
ship in the `python:3.12-slim` base image (Debian 13 trixie) as transitive
dependencies of build tools (`curl`, `git`), the `libavcodec-extra` ffmpeg
codec extras, and standard glibc-adjacent system libraries. Trivy reported
this set on the PR #29 scan (audio-processor issue #33). None of these
libraries are exercised by the application's request path:

- All outbound TLS in Python code goes through OpenSSL via the
  `cryptography` and `urllib3` packages, **not** GnuTLS, mbedTLS, libssh-4,
  or libssh2-1t64. The C-level TLS libraries are present only because
  `curl` and `ffmpeg` link them.
- `curl` is used only for image-build operations (downloading UV in the
  builder stage) and runtime healthchecks against `localhost`. It does not
  handle untrusted remote endpoints in the request path.
- `libexpat1` and `libxml2` are not invoked anywhere in `src/` (verified
  by `grep -rn "xml\|lxml\|expat" src/ --include="*.py"`). No Python code
  uses `xml.etree`, `lxml`, or any other XML parser.
- The ncurses family (`libncursesw6`, `libtinfo6`, `ncurses-base`) is a
  terminal capability library; this is a headless server with no TTY
  rendering.
- `libsndfile1` is declared as a Python dependency (via `soundfile>=0.12.1`)
  for future audio I/O, but no application code currently invokes it
  (verified by `grep -rn "soundfile\|librosa" src/ --include="*.py"`).
  CVE-2026-37555 is in the IMA ADPCM reader path; even when audio I/O is
  wired up, the application will not process untrusted IMA-encoded WAV
  inputs.

The container also runs as a non-root user (`appuser`, UID 1000) with no
privileged operations or device access. Each CVE family is listed below
with severity, status, and a CVE inventory. All entries share:

- **Discovered**: 2026-05-18 (Trivy scan on PR #29, issue #33)
- **Reassess-by**: 2026-07-17 (60-day cap per CLAUDE.md unfixed-CVE policy)
- **Status**: Deferred (compensating control in place)
- **Suppressed in**: `.trivyignore`
- **Compensating control**: package not invoked in the application request
  path; non-root, no-device container.
- **Planned resolution**: refresh base image apt layer when Debian backports
  fixes; reassess at the 60-day mark. If `libavcodec-extra` becomes droppable
  in favor of a smaller ffmpeg variant, several of these transitive deps
  fall out automatically.

### curl / libcurl4t64

| CVE | Severity | Status | Title |
| --- | --- | --- | --- |
| CVE-2026-5773 | HIGH | affected | wrong SMB file transfer |
| CVE-2026-6276 | HIGH | (Debian-flagged) | cookie information disclosure |

`curl` and `libcurl4t64` ship in the runtime image for build operations and
healthchecks. Application HTTP traffic goes through `urllib3` / `httpx` /
`aiohttp` (Python OpenSSL stack), not libcurl. SMB protocol support is
disabled in Debian's curl build; CVE-2026-5773 is not reachable.

### libexpat1

| CVE | Severity | Title |
| --- | --- | --- |
| CVE-2026-25210 | HIGH | information disclosure / data corruption |
| CVE-2026-45186 | HIGH | computational complexity DoS |
| CVE-2025-59375 | HIGH | DoS via large dynamic memory allocation on crafted XML (added 2026-05-31, surfaced on the PR #56 Trivy gate via other-vendor severity) |

No XML parsing in `src/`. `libexpat1` is present only because system tools
link it. Python's standard library `xml.etree` is not imported anywhere in
the application. The one residual reachability path is ffmpeg's XML-based
demuxers (TTML/SMIL), which a crafted upload could in principle exercise;
CVE-2025-59375 is a memory-amplification DoS only (no code execution),
bounded by the `/process` upload size cap, the ffmpeg subprocess timeout,
and container memory limits.

### libgnutls30t64

| CVE | Severity | Status | Title |
| --- | --- | --- | --- |
| CVE-2026-33845 | CRITICAL | (Debian-flagged) | DTLS zero-length DoS |
| CVE-2026-33846 | HIGH | affected | heap buffer overflow DoS |
| CVE-2026-42009 | HIGH | affected | DoS via DTLS packet reordering (added 2026-05-19, surfaced on PR #27 Trivy scan) |
| CVE-2026-42010 | HIGH | (Debian-flagged) | authentication bypass via NUL character |
| CVE-2026-3833 | HIGH | (Debian-flagged) | policy bypass due to case-sensitive comparison |
| CVE-2026-42011 | HIGH | (Debian-flagged) | security bypass via incorrect name validation |

GnuTLS is transitive via curl and ffmpeg. Application Python TLS uses
OpenSSL through `cryptography` / `urllib3`. No untrusted TLS endpoints
are processed via GnuTLS in the application request path.

### libmbedcrypto16

| CVE | Severity | Title |
| --- | --- | --- |
| CVE-2026-34873 | CRITICAL | client impersonation during TLS 1.3 |
| CVE-2026-34875 | HIGH | arbitrary code execution |
| CVE-2026-25835 | HIGH | improper API misuse |
| CVE-2026-34872 | HIGH | shared secret leak |

Mbed TLS is transitive via ffmpeg's TLS-capable codec backends. Application
code does not invoke any ffmpeg codepaths that perform TLS handshakes;
ffmpeg here operates on trusted on-disk audio inputs only.

### ncurses family

| CVE | Severity | Packages | Title |
| --- | --- | --- | --- |
| CVE-2025-69720 | HIGH | libncursesw6, libtinfo6, ncurses-base | buffer overflow in terminal capability parsing |

Terminal library; headless service, no TTY rendering. Not reachable from
application code.

### libsndfile1

| CVE | Severity | Status | Title |
| --- | --- | --- | --- |
| CVE-2026-37555 | HIGH | fix_deferred (Debian) | integer overflow in `ima_reader_init()` |

`libsndfile1` (via Python `soundfile`) is a declared dependency for future
audio I/O. No application code currently invokes it. CVE is specific to the
IMA ADPCM WAV decoder; the application's planned audio pipeline does not
ingest untrusted IMA-encoded inputs. Reassess once audio I/O is implemented.

### libssh-4 / libssh2-1t64

| CVE | Severity | Status | Package | Title |
| --- | --- | --- | --- | --- |
| CVE-2026-0966 | HIGH | affected | libssh-4 | DoS via zero-length input |
| CVE-2026-3731 | HIGH | (Debian-flagged) | libssh-4 | DoS via out-of-bounds read |
| CVE-2026-7598 | CRITICAL | affected | libssh2-1t64 | integer overflow via large username/password |

SSH client libraries pulled in transitively by `curl` (SSH protocol support
in libcurl) and `git`. The application does not initiate SSH connections.

### libxml2

| CVE | Severity | Title |
| --- | --- | --- |
| CVE-2026-6732 | HIGH | DoS via crafted XML input |

Same reachability story as `libexpat1`: no XML parsing in `src/`.

### perl-base

| CVE | Severity | Status | Title |
| --- | --- | --- | --- |
| CVE-2026-42496 | CRITICAL | affected | Archive::Tar < 3.08 symlink extraction path traversal |
| CVE-2026-8376 | CRITICAL | affected | Perl heap buffer overflow through version 5.43.10 |
| CVE-2026-42497 | HIGH | affected | Archive::Tar < 3.08 hardlink extraction path traversal |
| CVE-2026-9538 | HIGH | affected | Archive::Tar < 3.10 memory exposure |
| CVE-2026-48962 | HIGH | affected | IO::Compress < 2.220 arbitrary code execution via `eval STRING` on an attacker-controlled output glob (added 2026-05-31, surfaced on the PR #56 Trivy gate via other-vendor severity) |

`perl-base` ships in `python:3.12-slim` as a non-removable dependency of
`dpkg` (the Debian package manager itself). No application code invokes perl,
shells out to perl scripts, or calls any Perl module. The Archive::Tar CVEs
require calling `Archive::Tar->extract()` on a malicious tar archive; the
application never extracts archives via Perl. CVE-2026-8376 requires executing
a crafted Perl script; the container runs no Perl scripts and has no
attacker-controlled code execution path into the Perl interpreter.
CVE-2026-48962 requires a Perl caller passing an attacker-controlled output
glob to `IO::Compress`; this application is Python and has no such call path.
Non-root container (`appuser`, UID 1000) with no additional capabilities.

- **Reassess-by**: 2026-07-27 for the Archive::Tar family; 2026-07-30 for CVE-2026-48962 (60-day cap)
- **Suppressed in**: `.trivyignore`

---

## Base-image baseline refresh: 2026-07-02 (Trivy scan on PR #75)

Trivy reported 22 findings (21 HIGH, 1 CRITICAL) against the container image,
all with Debian status `affected` and **no fixed version available**, so there is nothing
to upgrade to. Thirteen unique CVEs were added to `.trivyignore` with per-family
justifications inline in that file. Shared metadata:

- **Discovered**: 2026-07-02 (Trivy scan on PR #75)
- **Reassess-by**: 2026-08-31 (60-day cap per CLAUDE.md unfixed-CVE policy)
- **Status**: Deferred (compensating controls documented per family)
- **Suppressed in**: `.trivyignore`

Family summary:

| Family | CVEs | Risk | Basis |
| --- | --- | --- | --- |
| ffmpeg stack | CVE-2026-58049 | **MEDIUM: request-path exposure** | ffmpeg processes user uploads; RASC is an obscure codec, subprocess is non-root/short-lived, ADR-003 adds hard timeouts. Consider a demuxer allowlist at reassess time. |
| glib | CVE-2026-58016 (CRITICAL), CVE-2026-58014, CVE-2026-58015 | Negligible | D-Bus/keyfile code paths; headless container runs no D-Bus, parses no keyfiles. |
| libaom (AV1) | CVE-2026-56208..56211 | Low | All encoder-side; service never encodes AV1. |
| acl/attr | CVE-2026-54369, CVE-2026-54371 | Low | Local priv-esc class; single non-root user, no untrusted local users. |
| gzip | CVE-2026-41992 | Low | LZH path never invoked on untrusted input. |
| libssh2 | CVE-2026-58050 | Low | Linked by curl; no SSH connections made. |
| libtiff | CVE-2026-12912 | Low | No TIFF decoding in any code path. |

The ffmpeg entry is deliberately **not** grouped with the "not exercised by
the request path" baseline above: it is the application's primary attack
surface and carries an elevated-priority reassessment.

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
