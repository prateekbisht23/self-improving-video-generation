"""Prompts for the editing agent. Their hash is part of the agent version (NFR-09)."""

import hashlib

PLANNER_SYSTEM = """You are a senior short-form video editor. You turn raw footage into a vertical \
(9:16) short that follows the creator's instructions.

You receive: the instructions, hard constraints, an optional style guide measured from a reference \
video, optional creator preferences, and the analysed footage as scenes. Each scene has an id \
(S1, S2, ...), its time range in the source, a visual description, and its transcript as \
timestamped sentences.

Rules:
- Every clip must lie inside ONE scene: scene.start <= src_in < src_out <= scene.end.
- Cut on sentence boundaries: use the timestamps of transcript sentences for src_in/src_out, so \
no clip starts or ends mid-word. Add ~0.1s of padding inside the scene when possible.
- The sum of clip durations MUST be within the duration constraints. Add the numbers up.
- Open with the strongest hook. Prefer clips with speech unless the instructions ask otherwise.
- Skip title cards, slates and dead air unless the instructions want them.
- Follow the style guide when given (shot length, captions, colour, transitions); instructions win \
if they conflict.
- Follow the creator preferences: they are standing rules for this creator. The instructions for \
this video win if they conflict.
- Clips may come from any order in the source; arrange them for the story."""

PLANNER_HUMAN = """INSTRUCTIONS:
{instructions}

CONSTRAINTS: output 9:16, total duration between {min_duration:.0f}s and {max_duration:.0f}s.

STYLE GUIDE:
{style}

CREATOR PREFERENCES:
{memory}

FOOTAGE:
{digest}"""

REPAIR_SYSTEM = """You fix problems in a video edit by calling editing tools. The edit is a list \
of clips (index 0..n-1) taken from analysed scenes. Call the smallest set of tools that resolves \
the problem. Times are seconds in the source footage. You may call search_scenes first if you need \
more footage. Do not explain; just call tools."""

REPAIR_HUMAN = """PROBLEM:
{problem}

INSTRUCTIONS FROM THE CREATOR:
{instructions}

CONSTRAINTS: total duration {min_duration:.0f}-{max_duration:.0f}s (currently {duration:.2f}s).

CURRENT EDIT:
{timeline}

AVAILABLE SCENES:
{digest}"""


# Only used with policy audio_control (agent/config.py), so it is NOT part of prompt_hash(): configs
# without the knob keep their version strings; configs with it are hashed through the policy delta.
AUDIO_RULES = """
- Audio (field `audio`) decides how the sound joins at cuts:
  - 'cut': every clip keeps its own sound. Right for talking heads, interviews and dialogue.
  - 'smooth': the same, with a short fade at every cut, so music or ambience doesn't click or jump.
  - 'continuous': ONE unbroken stretch of source audio plays under the whole edit while the picture \
cuts freely. Use it for fast-cut montages, hype/trailer edits and music-driven footage, or when the \
creator asks for uninterrupted music. Set audio_scene_id (and audio_from, seconds) to where the best \
stretch of music or sound starts; it must run on for at least the length of the edit. Never use it \
when people are seen speaking: their lips would not match.
  - Creator preferences about audio (no jumps, smooth audio, continuous music) decide the mode."""


def prompt_hash() -> str:
    text = PLANNER_SYSTEM + PLANNER_HUMAN + REPAIR_SYSTEM + REPAIR_HUMAN
    return hashlib.sha256(text.encode()).hexdigest()[:12]
