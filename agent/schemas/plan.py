"""Structured output of the planner node (PRD FR-05)."""

from typing import Literal

from pydantic import BaseModel, Field

from editing.timeline.schema import AudioMode, ColorPreset, Position


class PlannedClip(BaseModel):
    scene_id: str = Field(description="scene id from the footage list, e.g. 'S4'")
    src_in: float = Field(description="start time in seconds; inside the scene, ideally where a sentence starts")
    src_out: float = Field(description="end time in seconds; inside the scene, ideally where a sentence ends")
    purpose: str = Field(description="why this clip, e.g. 'hook: launch is tomorrow'")


class EditPlan(BaseModel):
    understanding: str = Field(description="one sentence: what the creator wants")
    hook: str = Field(description="what the first 3 seconds show/say and why it grabs attention")
    clips: list[PlannedClip] = Field(description="clips in playback order")
    transition: Literal["cut", "fade", "dissolve"] = Field(description="transition between clips")
    captions: bool = Field(description="burn in word-synced captions of the speech")
    caption_position: Position
    caption_uppercase: bool = Field(default=False, description="captions in ALL CAPS")
    title: str | None = Field(default=None, description="short on-screen title for the opening, or null")
    color: ColorPreset = Field(description="overall colour look")
    estimated_duration: float = Field(description="sum of clip durations in seconds")


class EditPlanAudio(EditPlan):
    """EditPlan for configs with policy audio_control: the planner also decides how audio joins."""
    audio: AudioMode = Field(default="cut", description="how audio joins at cuts: cut | smooth | continuous")
    audio_scene_id: str | None = Field(default=None, description="continuous: scene where the unbroken audio "
                                                                 "starts, e.g. 'S12'")
    audio_from: float | None = Field(default=None, description="continuous: source second the audio starts at "
                                                               "(inside audio_scene_id); default its start")
