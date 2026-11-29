"""Audio at the cuts, measured on the rendered file (eval-1.4).

technical.audio_dropouts  digital silence at a splice that is not in the source: a render fault.
                          (Renderer 1.0 let each clip's audio come out a few ms shorter than its
                          frame-rounded picture, and concat filled the difference with silence.)
temporal.audio_jumps      hard cuts where the sound jumps to a different moment of the source while it
                          is still playing, away from speech. A jump at a natural pause in the SOURCE is
                          fine, and so is a speech jump cut (a normal talking-head style). A fade added at
                          the cut is not a pause: the music still jumps, only without a click. (eval-1.4's
                          first draft accepted fades; a listening test of a 'smooth' render said otherwise.)

Splice times come from the edit decision list, frame-aligned the way the renderer aligns them, and are
searched in a small window, so a render made by an older renderer (cuts a few frames off) is still
measured near the right place.
"""

import subprocess

import numpy as np
from pydantic import ValidationError

from editing.timeline.schema import Timeline
from evaluation.features import RenderFeatures
from evaluation.inputs import EvalInput
from evaluation.schemas import CheckResult, Evidence
from rendering.ffmpeg.render import segment_frames

SR = 48000
SILENT_DB = -60.0      # 1 ms frames below this are digital silence
MIN_GAP_MS = 3         # ...and a gap this long is audible as a dropout
DROP_SEARCH = 0.25     # seconds around a splice to look for a dropout (renderer 1.0 placed splices up to ~0.2 s late)
DIP_DB = 18.0          # a source "pauses" at a clip edge when its quietest 5 ms there is this far below
PAUSE_WINDOW = 0.06    # ...the level of the surrounding 0.5 s; looked for within this distance of the edge
JUMP_SHARE = 0.25      # audio_jumps fails above this share of hard cuts (and more than one jump)
SPEECH_NEAR = 0.3      # a cut edge this close to a spoken word is a speech jump cut, not judged here


def decode(path: str, start: float | None = None, dur: float | None = None) -> np.ndarray:
    seek = ["-ss", f"{max(start, 0):.3f}", "-t", f"{dur:.3f}"] if start is not None else []
    raw = subprocess.run(["ffmpeg", "-v", "error", *seek, "-i", path, "-vn", "-ac", "1", "-ar", str(SR),
                          "-f", "f32le", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.float32)


def frame_db(x: np.ndarray, ms: float) -> np.ndarray:
    n = max(1, int(SR * ms / 1000))
    k = len(x) // n
    if k == 0:
        return np.array([])
    return 20 * np.log10(np.sqrt(np.mean(x[:k * n].reshape(k, n) ** 2, axis=1)) + 1e-9)


def hard_cuts(tl: Timeline) -> list[tuple[int, float]]:
    """(clip index, output time) of every hard cut, placed where the renderer puts it."""
    fps, frames = tl.output.fps, segment_frames(tl)
    out, t = [], frames[0] / fps
    for i, c in enumerate(tl.video[1:], start=1):
        seg = frames[i] / fps
        if c.transition_in == "cut":
            out.append((i, t))
            t += seg
        else:
            t += seg - c.transition_duration
    return out


def _gaps(db: np.ndarray, offset: float) -> list[tuple[float, float]]:
    gaps, i = [], 0
    while i < len(db):
        if db[i] < SILENT_DB:
            j = i
            while j < len(db) and db[j] < SILENT_DB:
                j += 1
            if j - i >= MIN_GAP_MS:
                gaps.append((offset + i / 1000, offset + j / 1000))
            i = j
        else:
            i += 1
    return gaps


def _source_silent(tl: Timeline, prev: int, nxt: int) -> bool:
    """Is the source itself silent where the two clips meet (end of one, start of the other)?"""
    a, b = tl.video[prev], tl.video[nxt]
    for clip, start in ((a, a.src_out - 0.03), (b, b.src_in)):
        asset = tl.asset(clip.asset_id)
        if not asset.has_audio:
            return True
        db = frame_db(decode(asset.path, start, 0.03), 1)
        if db.size and db.min() < SILENT_DB:
            return True
    return False


def _source_pause(tl: Timeline, clip, edge: float) -> tuple[bool, float, float]:
    """Does the source sound pause at this clip edge? -> (pause, quietest dB near the edge, level around)."""
    asset = tl.asset(clip.asset_id)
    if not asset.has_audio:
        return True, -120.0, -120.0
    start = max(0.0, edge - 0.25)
    db = frame_db(decode(asset.path, start, 0.5), 5)
    if db.size == 0:
        return True, -120.0, -120.0
    i0 = max(0, int((edge - PAUSE_WINDOW - start) / 0.005))
    i1 = max(i0 + 1, int((edge + PAUSE_WINDOW - start) / 0.005))
    near, level = float(db[i0:i1].min()), float(np.median(db))
    return level <= SILENT_DB or near <= level - DIP_DB, near, level


def _speech_at(words: list, t: float) -> bool:
    return any(ws - SPEECH_NEAR <= t <= we + SPEECH_NEAR for ws, we, _ in words)


def run(f: RenderFeatures, x: EvalInput) -> list[CheckResult]:
    if not f.readable or not f.has_audio or not x.timeline or not x.timeline.get("video"):
        return []
    try:  # captions/titles don't matter here, and a bad overlay must not hide the audio checks
        tl = Timeline.model_validate({k: v for k, v in x.timeline.items()
                                      if not k.startswith("_") and k not in ("captions", "titles")})
    except (ValidationError, KeyError, TypeError):
        return []
    cuts = hard_cuts(tl)
    if not cuts:
        return []
    audio = decode(f.path)
    ms1 = frame_db(audio, 1)
    continuous = tl.audio.mode == "continuous"

    # dropouts: silence at a splice that the source doesn't have
    drops: list[Evidence] = []
    if not continuous:
        for i, t in cuts:
            lo = max(100, int((t - DROP_SEARCH) * 1000))  # the first 0.1 s may be the source's own lead-in
            for g0, g1 in _gaps(ms1[lo:int((t + DROP_SEARCH) * 1000)], lo / 1000):
                if not _source_silent(tl, i - 1, i):
                    drops.append(Evidence(start=g0, end=g1, detail=f"{(g1 - g0) * 1000:.0f} ms of silence at the "
                                                                   f"cut into clip {i}"))
                    break
    out = [CheckResult(
        id="technical.audio_dropouts", category="technical", kind="deterministic", passed=not drops,
        severity="major",
        message=(f"{len(drops)} dropout(s) at {len(cuts)} hard cuts" if drops else
                 "one continuous audio track" if continuous else f"no dropouts at {len(cuts)} hard cuts"),
        evidence=drops, measurements={"hard_cuts": len(cuts), "dropouts": len(drops)},
        explanation="Digital silence (< -60 dBFS for >= 3 ms) within 0.25 s of a splice, where the source "
                    "audio on both sides of the splice is not silent.")]

    # jumps: the heard audio moves to a non-adjacent source position while the sound keeps going
    jumps: list[Evidence] = []
    discontinuous = speech_cuts = 0
    for i, t in cuts:
        a, b = tl.video[i - 1], tl.video[i]
        if continuous or (a.asset_id == b.asset_id and abs(a.src_out - b.src_in) < 0.05):
            continue
        discontinuous += 1
        if (_speech_at(x.source_words.get(a.asset_id, []), a.src_out)
                or _speech_at(x.source_words.get(b.asset_id, []), b.src_in)):
            speech_cuts += 1
            continue
        out_pause, out_db, out_lvl = _source_pause(tl, a, a.src_out)
        in_pause, in_db, in_lvl = _source_pause(tl, b, b.src_in)
        if not (out_pause or in_pause):
            jumps.append(Evidence(start=t - 0.1, end=t + 0.1,
                                  detail=f"cut into clip {i}: sound jumps from {a.src_out:.2f}s to {b.src_in:.2f}s "
                                         f"of the source with no pause on either side (quietest {out_db:.0f} / "
                                         f"{in_db:.0f} dB vs {out_lvl:.0f} / {in_lvl:.0f} dB around)"))
    share = len(jumps) / len(cuts)
    out.append(CheckResult(
        id="temporal.audio_jumps", category="temporal", kind="deterministic",
        passed=not (len(jumps) > 1 and share > JUMP_SHARE), severity="minor", score=round(1 - share, 3),
        message=("one continuous audio track under the cuts" if continuous else
                 f"{len(jumps)} of {len(cuts)} hard cuts jump the sound without a pause"
                 + (f" ({speech_cuts} speech jump cut(s) not judged)" if speech_cuts else "")),
        evidence=jumps,
        measurements={"hard_cuts": len(cuts), "discontinuous_cuts": discontinuous, "speech_cuts": speech_cuts,
                      "jumps": len(jumps), "audio_mode": tl.audio.mode},
        explanation="A cut whose audio comes from a non-adjacent moment of the source, where the source has "
                    f"no natural pause ({DIP_DB:.0f} dB below its surroundings) at either clip edge. Fades "
                    "added at the cut don't count as pauses. Cuts over one continuous track pass; cuts next "
                    "to speech (source word timings) are speech jump cuts and are not judged."))
    return out
