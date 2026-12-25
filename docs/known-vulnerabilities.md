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
- **FFmpeg is told which decoders may be handed the packets of an upload**
  (`-codec_whitelist`, `services/audio_converter.py`): every audio decoder, and
  every video decoder except the picture formats that only a file name can
  select, SVG among them. No subtitle or data decoder is on the list, so none is
  handed a packet. This keeps upload data away from librsvg (libxml2). See
  "libxml2 and the SVG decoder", which also says what still reaches a decoder
  that is not on the list.
- **No XML parser or database is used by the service** (expat, SQLite).
- **The container has no display, no setuid files and runs as an unprivileged
  user** (libX11, libXi, libXrender, util-linux, libacl).

### libxml2 and the SVG decoder

libxml2 (CVE-2026-6653, CRITICAL, and six more advisories) is also linked
through librsvg, FFmpeg's SVG decoder. This file used to say that no allowed
container had been found to select that decoder. **That was wrong.** An AAC
upload with an APE tag at its end adds a picture whose format FFmpeg takes from
a file name inside the tag. With a name ending in `.svg`, `ffprobe` (run by the
API to validate) and `ffmpeg` (run by the worker) handed the picture to
librsvg, which parsed it with libxml2. The same route reached many other picture
decoders, and a Matroska file could reach the PGS subtitle decoder. Seen with
FFmpeg 6.1.1 (Ubuntu) and 7.1.6 (this image) before decoders were limited.

What is now shown, on both builds, by
`tests/integration/test_audio_decoders.py` and by tracing the decoder calls over
crafted files:

- No command of the service hands a packet to librsvg, to another picture format
  that only a file name selects, or to a subtitle decoder. librsvg is given no
  byte of the upload and parses nothing.
- For generated files of every accepted type, with common audio codecs, cover
  art, subtitles and a range of video codecs, the verdict, the properties and
  the prepared audio are the same with and without the lists.
- One difference is known. For an AAC file whose APE tag holds a picture in a
  refused format (WebP or PPM, say), the duration estimated for the upload
  changes: by under 1 percent with a small picture, by much more with a large
  uncompressed one, where the estimate is far too long either way. The prepared
  audio is the same.

What is not shown, and why the `.trivyignore` entries stay:

- librsvg is still **started**, without data. `ffprobe` opens a decoder for
  every stream to describe it and refuses the whole file if it cannot. With
  FFmpeg 6.1.1, `avformat_find_stream_info` also opens one without any list for a
  stream that is still unknown at the end of a file; no such open was seen with
  7.1.6. FFmpeg's librsvg wrapper does nothing until it gets data; that comes
  from reading the FFmpeg 7.1.6 source.
- **Subtitle track headers still reach their decoders**, as they did before.
  Because `ffprobe` must start a decoder for every stream, it has a second,
  complete list, and starting a subtitle decoder reads the header stored with
  the track (an ASS script header, an MP4 `tx3g` entry, a VobSub palette and
  size). A video with subtitles has to stay accepted, so this was not closed.
- This closes the route through FFmpeg's decoders. It is not a proof that no
  other code path in FFmpeg reaches libxml2.
- Whether the flaw in CVE-2026-6653 itself could be triggered through librsvg
  was not examined.
- Upload data still reaches the video decoders, and the picture decoders that a
  container can name (for example PNG, JPEG, TIFF, EXR and JPEG 2000). They
  stay because a real video or cover picture may use them, and without the video
  decoder a late audio track can lose its place.
- Other FFmpeg builds than the two above were not examined.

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
