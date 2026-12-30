# SisuCutAI | Editing and framing

Use this guide for any activity and camera. The current brief and the editor's latest decisions take priority. Keep names, locations, exact trims, music choices and exceptions in the relevant project report. A memorable shot in one film does not set the shot list for the next one.

## Resume an edit

1. Read the brief and the latest project report. Look for the project ID in the workspace Markdown files. Find the last cut the editor saw, requested changes, protected moments and delivery formats. The highest revision number can belong to an experiment. Check the actual filenames and revision IDs.
2. Open that revision's plan and review evidence. Match the editor's playback time to a shot, asset and source time. A source number in an edit can differ from the camera's file counter. Verify the asset ID before trimming.
3. Use the existing catalogue, recording summaries, reduced frames and motion measurements first. For a missed moment, inspect neighbouring times and other angles locally. Request new analysis only for a remaining gap within scope. A different crop, aspect ratio or cut usually needs no new observations.
4. Follow [the project roles](AGENTS.md#role-handoffs) in order. Luna describes what is visible in reduced samples. The directing agent chooses subjects, story, timing and camera moves, then checks the result. Scores and suggested angles are starting points.

## Choose the moment

- Identify what the viewer should understand or feel. Build a short sequence around a specific action, a change and its consequence. A strong opening can show the payoff first. Use place, people and preparation to give it context.
- Compare the approach, peak and recovery of each candidate. Look beyond the highest-scoring still. A quiet reaction, a hard climb or a pause before a move can explain more than another similar action shot.
- Prefer moments that visibly support the brief. A cyclist choosing a line, a cook handing over a dish and a diner's response each reveal something different. For deep powder, look for fresh terrain, a ski sinking, a raised knee breaking trail, a rider disappearing in spray and the first clear turn afterwards. Treat apparent depth as an observation, never a measurement.
- For a fall or surprise, show enough of the setup to read what went wrong. Keep the impact and the revealing aftermath. Trim the wait before recovery. Use separate incidents as separate beats. Verify timing before presenting two recordings as simultaneous angles.
- Vary viewpoint when it changes what the audience learns. A forward view shows the route, an external view shows technique or effort, and a close view can carry a reaction. Remove repeated action, camera handling and filler. Let a complete action run through a musical beat when it needs the time.

## Choose the frame

Decide **what is happening**, **where the camera is** and **what must stay visible** separately. Reassess whenever the action, subject or mount changes. A rider can stop to talk while the camera remains on the helmet. At that point the conversation takes priority over the trail.

Infer placement from several frames. Compare camera height, parallax, persistent hands or equipment, distance to the body and how the background moves. A visible helmet or pole alone is weak evidence. Record uncertainty about the rig separately from uncertainty about the subject.

| Situation | What to keep in view | What to check in motion |
|---|---|---|
| Helmet, chest, handlebar or vehicle moving forward | The line of travel, the next turn or obstacle, and enough foreground to feel the movement. | Follow the route through the turn. Smooth brief head checks. On a bike, keep the trail readable above the bars. |
| Skier's forward view | A wide downhill view with both ski tips near the lower edge whenever exposed. | Widen and pitch down together until the tips and the next turn fit. Check both edges as the skis swing. Accept skis buried in snow. Fix tips lost to the crop. |
| Low mount on a ski, wheel or other equipment | The working edge or contact point plus enough terrain ahead to explain the movement. | Balance the equipment against the horizon. Avoid a frame filled by the ground or the mount. |
| Handheld selfie pole during action | The person using it, normally head to feet with the relevant equipment and room to move. | Check the widest stance and closest approach. Leave space for hands, poles and skis. A tighter view is useful for a deliberate reaction or detail. |
| Rear pole on a backpack or other trailing mount | Normally show all or nearly all of the person from behind, with room along the route. A closer crop can highlight a turn or a specific detail. | Adjust width and tilt together. Check the nearest body position, widest stance, visible skis or other equipment and room into the next turn. If snow or the body hides the legs, further widening may only add distortion. Check both aspect ratios in motion. |
| Travelling behind someone else | The person ahead and their line through the environment. | Follow them across turns, hold through brief occlusion and reacquire smoothly. Keep foreground gear secondary. Clothing is a search cue. Keep identity uncertain unless confirmed. |
| Climbing, ski touring or other sustained effort | A side or front angle showing posture, stride, hands and contact with the terrain. | For skinning uphill, prefer a pole view showing the face and effort when available. Use overhead views when they clarify the route or movement. |
| Handheld walkthrough or a change of scene | The place, the person leading the way or the feature being revealed. | Establish where the action happens. Let the viewer see the destination before cutting to a detail. |
| People talking, eating or working together | Faces, eye lines and the exchange. Move to hands, an object or a dish when that is the action. | At a table, hold a readable group view through a response. Avoid following every small head turn. |
| Observer, tripod or stationary camera | The actual performer, interaction or setting. | Allow room for entry, movement and exit. A held composition often suffices. |
| Unfamiliar rig or uncertain mount | The clearest subject supported by the sequence. | Compare plausible views, try a stable wider frame and mark uncertainty. Describe the physical relationship even if no category fits. |

When several rows apply, prioritise the action the shot is meant to explain. A helmet camera following another person should keep that person and their route visible. If they stop to fix a bike, the hands and the mechanism may become the subject. Use reviewed manual camera keys when automatic tracking loses the subject or follows the wrong thing.

## Choose a camera mode for 360 video

**Keep `world` as the default.** An entire film can stay in this mode. Preserve approved framing. Leave the mode fields out of routine edits and avoid rotating through modes for variety. Choose the subject and direction first. A helmet mount alone tells you little about which movements the viewer should feel.

For native Insta360 X4 and GoPro MAX shots, [override the mode on an individual shot](docs/FINISHING.md#camera-motion-on-native-360-shots) when the editor asks or when a particular movement helps tell the story. For stitched 360° MP4s, SisuCutAI uses the orientation already rendered into the panorama.

| reframe360 `reference_frame` | What the viewer sees | When to consider it |
|---|---|---|
| `world` | A level horizon and a direction fixed relative to the start of the recording. Use yaw keys to follow a bend. | A landscape, a rider seen from a pole or backpack, or a subject that should stay in view when the wearer turns away. |
| `camera_heading` | The view turns smoothly with the front lens while the horizon stays level. | A forward route view when the camera points along the trail. Check for sideways glances or a swinging pole. |
| `fpv` | Smoothed motion on all three axes. The view retains sustained lean and pitch. | A short helmet or body-mounted turn where the lean conveys speed. Check that the exit stays visible through the deepest lean and any head dip. |
| `camera` | Every movement of the physical camera, including vibration. | Mainly for diagnosis. Reserve raw motion in a finished cut for an explicit creative request. |

For example, one short FPV shot can convey the lean into a tight turn. Start with a held angle relative to the helmet. If the helmet turns 45° with the trail, replaying a 45° `world` pan in FPV can turn the view roughly 90°. Keep the ski tips, the line ahead and the exit readable.

When the choice is genuinely uncertain, compare `world` with one alternative on a representative shot. Watch at normal speed with the adjacent cuts in mind. Check each requested aspect ratio for distracting head checks, a tilted horizon that carries into the cut or a lost subject. If the benefit is unclear, stay with `world`. Explain any deliberate change in the shot's editorial reason.

## Direct the camera through time

For new spherical films, start with [natural framing](docs/FINISHING.md) unless the brief or an earlier approved composition calls for a particular look. Adjust aim and pitch before adding width. Compare narrower alternatives for `wide_angle` warnings. Check the nearest pass, widest pose and first and last frames. Keep an extreme angle where the action needs the space or the editor wants the effect.

Choose the projection once the rough cut identifies the subject and direction. Compare two or more lenses on representative moves before spending time on precise camera keys. Start with the same width, then try the best framing for each lens. Consider how the edges move across a pan, whether a face or a tree bends, and how the cut feels alongside the preceding shot. A dramatic lens can emphasise a jump or a reveal. Let it serve that moment. Write the choice in `shot_projections` and the reason in the cut. Review each format independently.

1. For 360° footage, compare at least two directions at the same instant, then follow each through the action. Use an overhead reference to understand placement. Choose the final angle for the viewer. For ordinary footage, apply orientation once and work inside the recorded frame. Use a reviewed crop where supported or fit with deliberate padding. Never stretch.
2. Start with a steady horizon and a held frame. Add the smallest smooth move that keeps the subject, lead room and action readable. Check yaw across ±180°, the projection seam, edge distortion, supports and obstructions. If a pan feels forced, try a different angle or a cut.
3. Inspect the start, every key, the frames between keys, the fastest movement and the last usable frame. Re-centre a drifting subject, then widen as needed. If that makes the subject too small, adjust timing or consider another take.
4. A brief whiteout, splash or passing obstruction can be the peak. Check the frames before and after it. Hold the last reliable direction through the obstruction and show the reveal, or cut on the impact to a clear consequence. Trim persistent lens blockage, fog, seam artefacts or tracking jumps that obscure the story.
5. Frame landscape and portrait independently. Reuse source timing and motion evidence. Choose yaw, pitch, field of view and title placement for each format. Check side clearance in portrait and headroom and foreground in landscape. A centre crop can lose the action.

## Cut, mix and check

Plan a few [musical accents](docs/FINISHING.md#time-the-action) after the story works at normal speed. Listen to the score and compare its section changes with the best moments. Decide what should land on the beat. It could be the arrival of a new shot, contact with the ground, the onset of a shout or the first clear view after a cloud of spray. Check the frames and original sound around sensor estimates. Adjust the source time by hand when the visible contact is later. Save the choice in the shot reason.

Give an approach time to build. Slow the part of a movement that would otherwise pass too quickly. Return to real time to feel the landing. Leave a breath after a surprise, carry a laugh across a beat or delay a cut to see the rider emerge. Resume the pulse on a later accent. Avoid repeating a ramp or zoom on every jump. Check a normal-speed version if the effect changes how impressive the action seems.

Use a gradual push to draw attention to a face or a detail. Pull back to make room for a jump or reveal the terrain. A short change of scale can accent a hit. Review the edges, ski tips, faces and poles at the tightest point in both formats. Compare the sound and picture at normal viewing speed, especially if a zoom and a speed change coincide.

Use the [colour and sound reports](docs/FINISHING.md) when finishing a requested film. Compare neighbouring shots before accepting a correction. Preserve the light of the scene and detail in the snow. Listen to the approach, impact and aftermath before choosing wind or noise reduction. Check shifted audio cuts against source permissions and the editor's decisions. Copy the same approved sound choices into both shapes.

Recommend a palette based on the story, light and people in the actual footage. Put a short English description in `colour_intent`. Pick one representative shot for `colour_reference` and set its balance first. Compare other shots against that reference and against their neighbours. A snow film might keep bright textured snow, cool wooded shade, warm sun and recognisable jacket colours. A night sequence or sunset may call for a deliberate departure. Check the shared look with and without a LUT before choosing a strength. Keep the editor's preferred colour treatment across versions.

- Preserve the editor's favourite shots and lines across revisions. Leave enough time for a spoken ending and the reaction after it. Keep useful camera sound such as movement, breathing, conversation and laughter. Lower music around these moments. Use suitable music with its source and credit recorded in the project.
- For paired full cuts, keep story, duration, cut points and audio aligned unless the brief asks for a shorter or different version. Default to 4K in both formats. Keep pilots and previews separate.
- Deliver the 9:16 version **under 2 GB** (strictly fewer than 2,000,000,000 bytes). Preserve 2160 × 3840 resolution and the full edit by adjusting video bitrate. [Measure the completed MP4](TRIP-EDITS.md#portrait-delivery) and record its size in the project report.
- Review the decoded file for each aspect ratio. Check both sides of cuts, fast moves, impacts, occlusions, reveals and the ending. Sample extra frames around short events that fall between sheet images. Verify duration, sync, sound levels, freezes and black frames. Record what was measured, seen, heard and approved separately.
- Fix the cause. Change the angle for a missed subject, the trim for a late impact, the take for weak action or the mix for a masked line. Keep prior versions. Save corrections under a new revision, reuse unchanged work and recheck affected shots and their neighbours in both formats.

## Leave a handoff

Update the project report when the editor changes direction or a new cut is delivered. Reuse an existing report. For a new project, a Markdown file named after the project ID in the workspace root is easy to find. Link to evidence and record only the context another session needs.

| Record | Include |
|---|---|
| Current cut | Brief, edit IDs, revision per aspect, actual duration, output paths and links to the script, plan and QA. Distinguish the delivered cut from experiments. |
| Editor feedback | What to keep, replace or avoid, with timeline times and reasons. Separate explicit requests from the agent's judgement. |
| Shot decisions | Shot ID, asset ID and source range or a plan link. Note the activity, placement evidence, subject, framing choice, deliberate occlusion and any uncertainty that affects the next edit. |
| Next session | Changes against the previous cut, checks performed, open issues and the latest human decision. Record pending listening or viewing explicitly. |

Update this guide only for reusable preferences.
