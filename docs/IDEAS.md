# Development ideas

Keep ideas here until a real edit calls for them. For each idea, describe the shot, what the current tools can do and the smallest test that would help decide whether to build it.

## Graphics anchored to a surface

**Deferred.** Revisit when an editor wants a graphic to look painted onto a slope, a wall or a sign as the camera moves past it.

Imagine skiing over the words **HOKKAIDO 2026** in the snow. The far edge of the lettering should appear narrower than the near edge. As the camera turns, the letters should stay aligned with the same ski tracks.

### What works today

[Subject tracking](GRAPHICS.md#follow-a-subject) already moves and scales a camera-facing label with a helmet, tree or landmark. That is usually enough for a rider name. [Object masks](SUBJECT-MASKING.md) can hide the lettering behind a passing skier. Neither step determines the orientation of the surface.

### First experiment

1. Pick two short, already reframed shots with camera movement. Try a textured sign as a control and a snowy slope with visible tracks as the harder case.
2. Mark four corners of a roughly flat patch in the first frame. Reuse the existing OpenCV optical flow checks to follow features spread across the patch. Exclude moving riders if an existing mask is available.
3. Use RANSAC to fit a homography, a perspective mapping between views of the same plane. Map a transparent test grid and title onto the patch. Hide the graphic when too few well-spaced points agree.
4. Compare the result with the current position and scale tracker. Check whether grid corners stay on visible landmarks during a turn, a zoom and a brief obstruction. Record drift, missing frames and manual corrections.

Pursue the feature if the perspective change is visible and the graphic stays in place without frequent corrections. Smooth snow, spray and uneven terrain may defeat a single planar mapping. A gate between trees at different depths or a route over a rolling slope would need a separate test of 3D camera tracking.
