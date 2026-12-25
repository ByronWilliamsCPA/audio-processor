---
title: "ADR-006: Minimal Audio Conditioning"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Send one lossless copy of the full recording to the vendor, measure its quality, and never alter it."
tags:
  - adr
  - architecture
  - performance
component: Development-Tools
source: "ASR lessons review 2026-12-25"
---

> **Status**: Accepted
> **Date**: 2026-12-25
> **Supersedes**: [ADR-002](./adr-002-audio-preprocessing-pipeline.md)
> **Relates to**: [ADR-003](./adr-003-async-execution-model.md) (memory amendment),
> [ADR-005](./adr-005-asr-provider-strategy.md)

## Context

ADR-002 made two steps mandatory before transcription: cutting silence, using voice activity detection (VAD), and
changing the loudness. It promised 10 to 20 percent fewer word errors. Neither step was ever connected to the pipeline,
and the promised gain was never measured in this repository or in the asr-transcription study.

The review found reasons not to connect them:

- **Cutting silence moves every timestamp.** On a 60 second speech clip, times were off by 6.6 seconds at the end. On a
  203 second clip with long pauses, they were off by 42.4 seconds. Playback links and subtitles depend on those times.
- **The study did not need it.** It sent plain mono audio with no silence cutting and no loudness change. Neither
  Deepgram nor ElevenLabs was found to repeat text or to write text over silence.
- **The code was expensive to carry.** The VAD package pulled in about 5.4 GB of machine-learning and GPU libraries, and
  every process loaded them at start. It was also written to download code from the internet and run it on first use.

The review also found faults in the conversion that did run:

- When a video's sound starts later than its picture, the converted audio lost that offset. A tone at 6.0 seconds in the
  video came out at about 1.0 second.
- An uploaded playlist file (`.m3u8`) made FFmpeg open and convert a different audio file on the server's disk.
- The quality check used about 5 GB of memory for a two-hour recording.
- Digital silence was rated "good" and would have been sent to the paid service.

## Decision

1. **Make one prepared file per recording**: FLAC, 16 kHz, mono, 16 bit. FLAC is lossless, so it holds the same samples
   as today's WAV. The same file is measured and sent to the vendor.
2. **Keep the full timeline.** The filter `aresample=async=1:first_pts=0` makes time zero in the prepared file equal
   time zero in the source and fills gaps with silence.
3. **No silence cutting, no loudness change, no other processing.** `VADProcessor` and `AudioConditioner` are deleted,
   with their settings and packages.
4. **Quality is measured, never altered.** Signal-to-noise ratio, silence and clipping are reported as warnings. Low
   quality alone never blocks a job.
5. **One hard stop.** If the loudest sample is below 0.001 of full scale, there is nothing to transcribe. The job fails
   before any vendor call.
6. **Measure in small blocks.** The quality check reads the file piece by piece and must stay under 150 MB for any
   length.
7. **Restrict what FFmpeg may open.** Every FFmpeg and ffprobe call gets a list of allowed container formats and may
   read local files only. Playlist formats are not on the list. A call that reads an upload also gets a list of the
   decoders that may be handed its packets: every audio decoder, and every video decoder except the picture formats
   that only a file name can select (SVG among them). The list is made from the installed build, once per process,
   because decoder names differ between builds and FFmpeg takes no list of refused ones. `ffprobe` still starts a
   decoder for every stream, because it gives up on the file otherwise, so the header of a subtitle track does reach
   its decoder.
8. **Duration comes from ffprobe.** The file's SHA-256 hash is recorded and used to recognise a saved response
   (ADR-007).

## Alternatives considered

- **Allow audio decoders only.** `ffprobe` then refuses videos and files with cover art, because it opens a decoder for
  every stream. With a second list for that step, a Matroska file with H.264 video still lost the position of a late
  audio track: FFmpeg uses the video decoder to place the frames, and without it the file seemed to start where its
  audio starts.
- **Send a 48 kbps MP3.** The study proved this on a real two-hour file, and it is much smaller (43 MB). It is lossy, so
  a second file would be needed for measuring. FLAC allows one file with no codec question to argue about, and its size
  is well inside Deepgram's 2 GB limit. MP3 can be reconsidered if upload time becomes a problem.
- **Send the original file unchanged.** Smallest effort, but the late-audio fault would stay, and we would measure
  something other than what we sent.
- **Keep WAV.** A two-hour WAV is about 230 MB. On ten minutes of real speech, FLAC was about half the size.
- **Keep the VAD code but leave it off.** It would keep the 5.4 GB of packages for code nobody calls.

## Consequences

- Vendor timestamps can be used directly against the source recording.
- `speech_ratio`, a field in the Prepare-Audio to Unify contract, came only from the VAD code. It will be worked out
  from
  the word timings the vendor returns, and the output will say which method was used (ADR-009).
- Silence in a recording is billed at the normal rate. We accept that cost to keep the timestamps correct.
- A stereo recording whose channels cancel out becomes silent when mixed to mono. The hard stop turns that into a clear
  error with no charge. Choosing the louder channel instead is deferred.

## Validation

- Tests run real FFmpeg on small generated files: late-starting audio, playlist files, video without audio, silence, and
  a truncated file.
- A tone at 6.0 seconds in a video with late audio appears within 50 milliseconds of 6.0 seconds in the prepared file.
- A playlist that names another file is refused, and that file is never read.
- A test shows that the quality check reads in blocks and does not load the whole file.
- Importing the API does not load any machine-learning library.
