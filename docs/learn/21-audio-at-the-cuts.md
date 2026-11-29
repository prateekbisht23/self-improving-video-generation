# 21 — Audio at the cuts: a dropout bug, three audio modes, and two new checks

A fast-cut test on anime footage (0.7 s scenes, music and effects under everything) sounded choppy. The creator's
feedback was "the audio is getting cut like the video". The agent couldn't act on it: each clip carried its own
slice of audio, and nothing in the action space could change that. Measuring the render showed two separate
problems, and only one of them was a missing feature.

## 1. The bug: silence at nearly every cut (renderer 1.0)
Searching the render for digital silence (< -60 dBFS for >= 3 ms) found gaps of **3-66 ms at 8 of 9 cuts**, and
the cuts drifted later and later against the timeline (+15 ms ... +205 ms).

Cause: each clip's picture goes through `fps=30`, so it becomes a whole number of frames, slightly longer than
the clip. Its audio was exactly `-t duration` long. The `concat` filter starts the next segment only when every
stream of the current one has ended, so it padded the shorter audio with silence. That produced a dropout at every
cut and an extra frame of drift each time.

Fix (`rendering/ffmpeg/render.py`, renderer 1.1):
- `segment_frames()` rounds the **cumulative** clip ends to frames, so every cut stays within half a frame of
  the timeline. Rounding each clip on its own would let the errors add up.
- video: `tpad` (clone the last frame if `fps` produced one too few) then `trim=end_frame=N`;
- audio: read 0.1 s past the clip, then `apad` + `atrim` to exactly N/fps. Without the extra read, a segment that
  rounded *up* would still be padded with silence.

Result on the same edit: 0 dropouts in every mode. The only silence left is the source's own first 66 ms.
Lesson: listen with numbers. "Choppy" was partly a render fault that no editing decision could have fixed.

## 2. The feature: how audio joins at cuts
`Timeline.audio` (`AudioSpec`) has three modes:

| mode | what you hear | for |
|---|---|---|
| `cut` | each clip's own audio, butted together | talking heads, dialogue (default, 1.0 behaviour) |
| `smooth` | the same, with a 60 ms fade out/in at each hard cut | music or ambience under cuts |
| `continuous` | ONE unbroken source range (the *bed*) under the whole edit; the picture is joined with `concat ...:a=0` | montages, hype/trailer edits |

- `bed_range()` keeps the bed inside its asset: if the edit grows past the audio that's left, the start moves back.
- Captions follow what is heard: with a bed, `timeline_words` takes words from the bed, not from the clips.
- The default spec stays out of `content_hash()`, so every older timeline keeps its hash.

The `set_audio` operation sets the mode and goes through the same validation as every other operation.

## 3. Behind a policy knob (`audio_control`)
Changing the planner prompt or the plan schema for everyone would change every agent version's hash and invalidate
the registry. So the new behaviour is a knob, off by default:
- **on:** the planner gets `AUDIO_RULES` and the `EditPlanAudio` schema (`audio`, `audio_scene_id`, `audio_from`).
  `compile_plan` queues `set_audio` before captions, and the repair step is offered `set_audio`.
- **off:** byte-identical to v0.3. The schema, the prompt and the repair tool list are all unchanged; a test pins this.

`editing-agent-0.3+b998fcb67079` = active v0.3 + `audio_control`. It is registered as a **candidate**
(`improvement.cli register`). It can be tried in the app through the *Agent version* field, because an edit can pin
an agent version. Promotion still needs an experiment.

**First real run: the planner had the option and didn't use it.** Given the same hype instruction (which says
nothing about audio), the planner kept `audio: cut`, and `temporal.audio_jumps` failed. Prompt rules alone weren't
enough.

**Second run: the planner chose `smooth`**, and the rule respected it. The listening verdict: "still cuts in the
audio, but more continuous". Fades remove the click, not the jump: the music still lands on a different moment at
every cut. So `_audio_args()` now decides in this order:
1. the creator asks for continuous audio (instructions or remembered preferences), or the plan is a fast-cut montage
   (median planned clip < 2 s, at most 30% speech): one continuous track, starting under the opening shot;
2. a creator asking for smooth audio / no jumps (and a planner that said `cut`): fades;
3. else the planner's choice.

Replayed on both real plans (`cut`, then `smooth`), the rule picks `continuous`.

Also fixed: `AUDIO_RULES` was not part of the version hash, so editing the prompt would have silently changed what a
version means. It is hashed now, when the knob is on. The first candidate (`…424137149b1b`) was marked
`abandoned`; the candidate is `editing-agent-0.3+b998fcb67079`.

Memory: `audio_mode` (cut/smooth/continuous) is now a named attribute in preference extraction, so "always keep the
music continuous" becomes a standing preference the planner sees.

## 4. Measuring it (eval-1.4)
`evaluation/evaluators/audio.py`:
- **`technical.audio_dropouts`** (major): digital silence within 0.25 s of a splice where the source on both sides
  isn't silent. The wide window also catches renderer-1.0 renders, whose splices drifted.
- **`temporal.audio_jumps`** (minor): a hard cut whose audio comes from a non-adjacent source moment *and* where the
  SOURCE has no natural pause (18 dB below its surroundings) at either clip edge.

Two signals that didn't work, and why:
- the spectral distance across a cut: the anime soundtrack is already full of changes, so cuts looked like
  everything else;
- clicks (2nd-difference energy): loudnorm and AAC smooth them out.

What does separate the modes is **source adjacency (from the EDL) + "is there a natural pause in the source?"**.

The first draft asked "did the sound dip in the *render*?". That counted the renderer's own fades as pauses, so a
`smooth` render passed while it still sounded choppy. A check that grades the system's own trick as a fix is the
same trap as frozen_frames in round 3: the measuring stick has to measure the thing the viewer experiences.

One false alarm, caught before shipping: a talking-head edit "failed" because tight jump cuts between sentences
don't pause. That's a normal creator style, not a fault. Cuts next to speech (source word timings) are now counted
as `speech_cuts` and not judged.

| render (same timeline) | dropouts | jumps |
|---|---|---|
| renderer 1.0, `cut` | 8 of 9 cuts | 6 of 9 |
| 1.1 `cut` | 0 | 6 of 9: fails |
| 1.1 `smooth` | 0 | 6 of 9: fails (first draft: 0, wrongly) |
| 1.1 `continuous` | 0 | 0 |

Evaluator results from eval-1.3 and eval-1.4 aren't comparable (`comparable()` refuses). The next experiment
needs a fresh baseline run. That is right anyway: stored renders came from renderer 1.0, with its dropouts, and
`rescore` only knows `technical.frozen_frames`.
