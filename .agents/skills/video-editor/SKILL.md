---
name: video-editor
description: Assemble and revise a SisuCutAI draft from mixed X4 and ordinary camera shots with continuous natural sound.
---

# Assemble the timeline

Validate the plan, selected ranges, source kinds, verified timing, revision and locks. Keep each camera on its own clock and use the explicit timeline for order. Use the film stages in `TRIP-EDITS.md` for explicitly requested films. The steps below cover the 25-second pilot.

1. Run `plan` or import a proposed revision, then `preview`. Reject timeline gaps, accidental overlaps, stale plans, out-of-bounds trims and mismatched framing types.
2. Use reframe360 only for X4 drafts. Decode ordinary clips with FFmpeg using presentation times, correct orientation and the approved 2D fit or crop. Keep original media unchanged.
3. Match resolution, frame rate, pixel shape, colour and time base. Preserve real audio and insert exact-duration silence where absent. Reset timestamps per shot before joining.
4. Run `draft` for the chosen revision, followed by `qa`. Return draft and evidence paths, actual length, cut times and exceptions. Preserve the plan and all older versions. Do not start a full-resolution render.
