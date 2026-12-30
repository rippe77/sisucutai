---
name: camera-director
description: Plan a virtual camera for X4 shots and safe framing for ordinary video on a shared SisuCutAI timeline.
---

# Choose and verify the framing

Read the selected shots and `examples/plan.example.json`. Inspect permitted evidence only.

- Read the X4 setup recorded at import in the private project report. Carry confirmed profiles into `lens_profiles` for both native film scripts. For unknown setups, follow the comparison steps in `EDITING-TOOLS.md`.
- Keep native X4 and MAX shots in `world` by default. A helmet mount alone does not call for FPV. Use [another camera mode](../../../EDITING.md#choose-a-camera-mode-for-360-video) sparingly, for a specific movement or at the editor's request. Skip routine comparisons. If a change adds little or obscures the subject, keep the steady view.
- For X4, compare at least two directions at the same instant. Check the horizon, stitch line, pole or hand, subject position and lead room. Prefer a held view when the action supplies enough movement. Preview the entry, keyframes, intermediate positions and exit.
- Keep shot-relative offsets in the plan. Add source in-time once and convert to seconds for reframe360. The sample middle keyframe is 7.5 seconds on the recording clock. Test the short path across ±180° before accepting a pan.
- For a flat shot, bypass the spherical adapter. Apply source orientation once. Compare fit with a crop that preserves the subject at all sampled times. Document intentional padding. Never stretch portrait video.
- Hand the editor a plan with one framing method per shot. Attach local preview references, unresolved issues and the source of visual evidence. Ask for a review of a doubtful view through the local report if images are unavailable.
