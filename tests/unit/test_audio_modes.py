"""Audio at the cuts: timeline audio modes, the set_audio operation, frame-aligned rendering (no dropouts),
the eval-1.4 audio checks, and the audio_control policy knob."""

import json

import numpy as np
import pytest

import agent.graphs.editing_graph as eg
from agent.config import DEFAULT_CONFIG, AgentConfig, AgentPolicy
from agent.prompts.editing import AUDIO_RULES
from agent.runtime import EditDeps, InMemoryRecorder
from agent.schemas.plan import EditPlanAudio, PlannedClip
from editing.captions import timeline_words
from editing.operations import apply_action
from editing.timeline.schema import AudioSpec, OutputSpec, Timeline
from evaluation.evaluators import audio as audio_checks
from evaluation.features import RenderFeatures
from evaluation.inputs import EvalInput
from rendering.ffmpeg.render import compile_timeline, render, segment_frames
from tests.fakes import FakeModel, synthetic_context


@pytest.fixture
def ctx(synthetic):
    return synthetic_context(synthetic)


def build(ctx, clips, mode=None, **audio_args):
    """clips from cuts.mp4 (a steady 1 kHz tone): non-adjacent ranges make audible jumps at hard cuts.
    Lengths are deliberately not whole frames (renderer 1.0 inserted silence at such cuts)."""
    t = Timeline(assets=ctx.assets, output=OutputSpec(min_duration=3, max_duration=20))
    for sid, a, b in clips:
        r = apply_action(t, "select_clip", {"scene_id": sid, "src_in": a, "src_out": b}, ctx)
        assert r.ok, r.error
        t = r.timeline
    if mode:
        r = apply_action(t, "set_audio", {"mode": mode, **audio_args}, ctx)
        assert r.ok, r.error
        t = r.timeline
    return t


JUMPY = [("S2", 0.0, 1.71), ("S4", 9.13, 10.41), ("S3", 5.27, 6.98), ("S2", 2.2, 3.57)]


# ------------------------------------------------------------------ schema
def test_default_audio_keeps_old_timeline_hashes(ctx):
    t = build(ctx, JUMPY)
    old = t.model_dump(mode="json")
    old.pop("audio")
    assert Timeline.model_validate(old).content_hash() == t.content_hash()
    assert build(ctx, JUMPY, "smooth").content_hash() != t.content_hash()


def test_continuous_needs_a_bed_and_it_always_fits_its_asset(ctx):
    with pytest.raises(ValueError, match="bed_asset_id"):
        AudioSpec(mode="continuous")
    t = build(ctx, JUMPY, "continuous", src_in=11.0)  # 11s into a 12s source, edit is ~6s long
    b_in, b_out = t.bed_range()
    assert b_out == pytest.approx(12.0, abs=1e-3) and b_out - b_in == pytest.approx(t.duration, abs=1e-3)


def test_bed_shorter_than_the_edit_is_a_render_problem(ctx):
    t = build(ctx, [("S2", 0, 4), ("S3", 4, 8), ("S4", 8, 12)])
    long_edit = t.model_copy(update={"audio": AudioSpec(mode="continuous", bed_asset_id="speech", bed_src_in=0)})
    long_edit = Timeline.model_validate(long_edit.model_dump())  # speech.mp4 is 9.9s, the edit 12s
    assert any("shorter than" in p for p in long_edit.render_problems())


# ------------------------------------------------------------------ operation
def test_set_audio_continuous_defaults_to_the_first_clip(ctx):
    t = build(ctx, JUMPY, "continuous")
    assert (t.audio.mode, t.audio.bed_asset_id, t.audio.bed_src_in) == ("continuous", "cuts", 0.0)


@pytest.mark.parametrize("args, err", [
    ({"mode": "continuous"}, "needs clips first"),
    ({"mode": "continuous", "scene_id": "S9"}, "unknown scene"),
    ({"mode": "loud"}, "invalid arguments"),
])
def test_set_audio_errors(ctx, args, err):
    r = apply_action(Timeline(assets=ctx.assets), "set_audio", args, ctx)
    assert not r.ok and err in r.error


def test_captions_follow_the_bed_under_continuous_audio(ctx):
    t = build(ctx, [("S2", 0, 3), ("S3", 4, 7)], "continuous", scene_id="S1")  # picture: bars; sound: narrator
    words = [w.text for w in timeline_words(t, ctx)]
    assert words[:3] == ["Welcome", "to", "the"]  # the narrator's words, though no clip comes from speech.mp4
    assert not timeline_words(build(ctx, [("S2", 0, 3), ("S3", 4, 7)]), ctx)  # cut mode: clips have no speech


# ------------------------------------------------------------------ renderer
def test_segment_frames_track_the_timeline(ctx):
    t = build(ctx, JUMPY)
    frames, fps = segment_frames(t), t.output.fps
    ends = np.cumsum(frames) / fps
    starts = t.clip_starts()[1:] + [t.duration]
    assert all(abs(e - s) <= 0.5 / fps + 1e-9 for e, s in zip(ends, starts, strict=True))


def test_cut_mode_graph_frame_aligns_audio_and_video(ctx):
    g = compile_timeline(build(ctx, JUMPY)).filtergraph
    assert g.count("apad=whole_dur=") == len(JUMPY) and g.count("trim=end_frame=") == len(JUMPY)
    assert "afade" not in g and "[abed]" not in g


def test_smooth_and_continuous_graphs(ctx):
    smooth = compile_timeline(build(ctx, JUMPY, "smooth")).filtergraph
    assert smooth.count("afade=t=in") == len(JUMPY) - 1 and smooth.count("afade=t=out") == len(JUMPY) - 1
    cont = compile_timeline(build(ctx, JUMPY, "continuous"))
    assert "concat=n=2:v=1:a=0" in cont.filtergraph and "[abed]loudnorm" in cont.filtergraph
    assert "anullsrc" not in cont.filtergraph and ":a]asetpts" in cont.filtergraph  # only the bed's audio


def _silent_gaps_ms(path) -> list[int]:
    x = audio_checks.decode(str(path))
    db = audio_checks.frame_db(x, 1)
    return [round((b - a) * 1000) for a, b in audio_checks._gaps(db, 0)]


@pytest.mark.parametrize("mode", ["cut", "smooth", "continuous"])
def test_renders_have_no_dropouts_at_cuts(ctx, tmp_path, mode):
    t = build(ctx, JUMPY, None if mode == "cut" else mode)
    r = render(t, tmp_path)
    assert r.probe["has_audio"] and r.duration == pytest.approx(t.duration, abs=0.05)
    assert _silent_gaps_ms(r.path) == []  # the source tone never stops, so the render must not either


# ------------------------------------------------------------------ evaluation (eval-1.4)
def _evaluate(t: Timeline, path, words=None):
    x = EvalInput(render_path=str(path), instructions="", min_duration=1, max_duration=60,
                  timeline=json.loads(json.dumps(t.model_dump(mode="json"))), source_words=words or {})
    f = RenderFeatures(path=str(path), readable=True, has_audio=True, duration=t.duration)
    return {c.id: c for c in audio_checks.run(f, x)}


@pytest.mark.parametrize("mode, jumps_pass", [("cut", False), ("smooth", False), ("continuous", True)])
def test_audio_jumps_tell_the_modes_apart(ctx, tmp_path, mode, jumps_pass):
    t = build(ctx, JUMPY, None if mode == "cut" else mode)
    checks = _evaluate(t, render(t, tmp_path).path)
    assert checks["technical.audio_dropouts"].passed is True
    assert checks["temporal.audio_jumps"].passed is jumps_pass


def test_speech_jump_cuts_are_not_judged(ctx, tmp_path):
    t = build(ctx, JUMPY)
    words = {"cuts": [(0.0, 12.0, "talking")]}  # pretend someone speaks over every edge
    c = _evaluate(t, render(t, tmp_path).path, words)["temporal.audio_jumps"]
    assert c.passed and c.measurements["speech_cuts"] == len(JUMPY) - 1 and c.measurements["jumps"] == 0


def test_adjacent_clips_are_not_jumps(ctx, tmp_path):
    t = build(ctx, [("S2", 0.0, 1.71), ("S2", 1.71, 3.4), ("S3", 4.0, 5.33)])  # one cut is continuous source
    c = _evaluate(t, render(t, tmp_path).path)["temporal.audio_jumps"]
    assert c.measurements["discontinuous_cuts"] == 1


def test_dropouts_are_found_in_a_render_that_has_them(ctx, tmp_path):
    """Splice a 30 ms hole into a cut-mode render: the check must report it (and only there)."""
    import subprocess

    t = build(ctx, JUMPY)
    r = render(t, tmp_path / "ok")
    cut_at = sum(segment_frames(t)[:2]) / t.output.fps
    holed = tmp_path / "holed.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", r.path, "-c:v", "copy", "-af",
                    f"volume=enable='between(t,{cut_at - 0.03:.3f},{cut_at:.3f})':volume=0", str(holed)], check=True)
    c = _evaluate(t, holed)["technical.audio_dropouts"]
    assert c.passed is False and len(c.evidence) == 1
    assert c.evidence[0].start == pytest.approx(cut_at - 0.03, abs=0.03)


# ------------------------------------------------------------------ agent policy knob
def test_audio_control_is_a_new_version_and_default_versions_are_unchanged():
    assert DEFAULT_CONFIG.version == "editing-agent-0.2+d43dbd596cae"
    on = AgentConfig(policy=AgentPolicy(audio_control=True))
    assert on.version != DEFAULT_CONFIG.version and on.policy_delta() == {"audio_control": True}
    assert AUDIO_RULES in on.planner_system() and AUDIO_RULES not in DEFAULT_CONFIG.planner_system()
    assert on.scope() is None  # changes the planner prompt, so any task may be affected


def test_set_audio_is_only_offered_to_repair_with_the_knob():
    assert "set_audio" not in {t.name for t in eg._tools(DEFAULT_CONFIG)}
    assert "set_audio" in {t.name for t in eg._tools(AgentConfig(policy=AgentPolicy(audio_control=True)))}


def _audio_plan(**kw):
    return EditPlanAudio(understanding="u", hook="h", transition="cut", captions=False, caption_position="bottom",
                         color="none", estimated_duration=10,
                         clips=[PlannedClip(scene_id=s, src_in=a, src_out=b, purpose="p")
                                for s, a, b in [("S2", 0, 4), ("S4", 8, 12), ("S3", 4, 7)]], **kw)


@pytest.mark.parametrize("knob, expect_mode", [(False, "cut"), (True, "continuous")])
def test_planned_audio_mode_is_applied_only_with_the_knob(monkeypatch, synthetic, tmp_path, knob, expect_mode):
    fake = FakeModel(_audio_plan(audio="continuous", audio_scene_id="S2"))
    monkeypatch.setattr(eg, "get_chat_model", lambda role, **_: fake)
    rec = InMemoryRecorder(out_dir=tmp_path, do_render=False)
    deps = EditDeps(ctx=synthetic_context(synthetic), recorder=rec,
                    config=AgentConfig(policy=AgentPolicy(audio_control=knob)))
    final = eg.run_edit("hype montage", deps, min_duration=8, max_duration=15)
    assert final["status"] == "rendered"
    assert ("set_audio" in [a["name"] for a in rec.actions]) is knob
    assert rec.versions[final["version"]].audio.mode == expect_mode


def _run_audio(monkeypatch, synthetic, tmp_path, plan, instructions="hype montage", memory=None):
    fake = FakeModel(plan)
    monkeypatch.setattr(eg, "get_chat_model", lambda role, **_: fake)
    rec = InMemoryRecorder(out_dir=tmp_path, do_render=False)
    deps = EditDeps(ctx=synthetic_context(synthetic), recorder=rec, memory=memory or [],
                    config=AgentConfig(policy=AgentPolicy(audio_control=True)))
    final = eg.run_edit(instructions, deps, min_duration=3, max_duration=15)
    return final, rec, rec.versions[final["version"]].audio


FAST_BROLL = [("S2", 0, 1.2), ("S4", 8, 9.5), ("S3", 4, 5.1), ("S2", 2, 3.4), ("S4", 10, 11.3)]  # no speech
FAST_SPEECH = [("S1", 0, 1.6), ("S1", 2.0, 3.9), ("S1", 5.0, 6.6), ("S1", 7.0, 8.5)]          # all talking


def _plan(clips, **kw):
    return EditPlanAudio(understanding="u", hook="h", transition="cut", captions=False, caption_position="bottom",
                         color="none", estimated_duration=6,
                         clips=[PlannedClip(scene_id=s, src_in=a, src_out=b, purpose="p") for s, a, b in clips], **kw)


def test_fast_montage_gets_continuous_audio_even_when_the_planner_says_cut(monkeypatch, synthetic, tmp_path):
    final, rec, audio = _run_audio(monkeypatch, synthetic, tmp_path, _plan(FAST_BROLL, audio="cut"))
    assert final["status"] == "rendered"
    assert (audio.mode, audio.bed_asset_id, audio.bed_src_in) == ("continuous", "cuts", 0.0)  # under the opening


def test_fast_talking_cuts_keep_their_own_audio(monkeypatch, synthetic, tmp_path):
    _, rec, audio = _run_audio(monkeypatch, synthetic, tmp_path, _plan(FAST_SPEECH, audio="cut"))
    assert audio.mode == "cut" and "set_audio" not in [a["name"] for a in rec.actions]


@pytest.mark.parametrize("instructions, memory, planned, expect", [
    ("talking teaser, smooth audio please", [], "cut", "smooth"),
    ("talking teaser", ["Keep the music continuous under fast cuts. (confidence 0.85; generic)"], "cut", "continuous"),
    ("talking teaser", [], "smooth", "smooth"),            # the planner's own choice stands
])
def test_creator_words_decide_the_audio_mode(monkeypatch, synthetic, tmp_path, instructions, memory, planned, expect):
    _, _, audio = _run_audio(monkeypatch, synthetic, tmp_path, _plan(FAST_SPEECH, audio=planned),
                             instructions=instructions, memory=memory)
    assert audio.mode == expect


def test_audio_rules_are_part_of_the_version(monkeypatch):
    import agent.config as ac

    before = AgentConfig(policy=AgentPolicy(audio_control=True)).version
    monkeypatch.setattr(ac, "AUDIO_RULES", ac.AUDIO_RULES + "\n- something else")
    assert AgentConfig(policy=AgentPolicy(audio_control=True)).version != before
    assert AgentConfig().version == DEFAULT_CONFIG.version  # configs without the knob don't see the text


def test_planner_smooth_on_a_fast_montage_becomes_continuous(monkeypatch, synthetic, tmp_path):
    _, _, audio = _run_audio(monkeypatch, synthetic, tmp_path, _plan(FAST_BROLL, audio="smooth"))
    assert audio.mode == "continuous"


@pytest.mark.parametrize("first_out, expect_jumps", [(2.05, 0), (1.5, 1)])
def test_a_natural_pause_in_the_source_is_not_a_jump(synthetic, tmp_path, first_out, expect_jumps):
    """silence.mp4: tone 0-2s, silence 2-5s, tone 5-7s. Ending the first clip as the tone stops is a pause."""
    from editing.timeline.schema import AssetRef, VideoClip

    asset = AssetRef(id="silence", path=str(synthetic / "silence.mp4"), duration=7.0)
    t = Timeline(assets=[asset], output=OutputSpec(min_duration=1, max_duration=20),
                 video=[VideoClip(asset_id="silence", src_in=0.5, src_out=first_out),
                        VideoClip(asset_id="silence", src_in=5.5, src_out=6.6)])
    c = _evaluate(t, render(t, tmp_path).path)["temporal.audio_jumps"]
    assert c.measurements["discontinuous_cuts"] == 1 and c.measurements["jumps"] == expect_jumps
