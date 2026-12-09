"""Character, alias, scene, and dialogue association helpers."""

from __future__ import annotations

from .characters import (
    AssociateDefinitionInput,
    CharacterInput,
    SpeakerResolution,
    associate_definition_characters,
    association_coverage,
    normalize_alias,
    register_character,
    resolve_speaker,
)
from .dialogues import (
    DialogueInput,
    SceneInput,
    add_dialogue,
    create_scene_instance,
    select_scene_dialogues,
)
from .scenes import SceneEvent, SceneTimeline, apply_scene_events

__all__ = [
    "AssociateDefinitionInput",
    "CharacterInput",
    "DialogueInput",
    "SceneEvent",
    "SceneInput",
    "SceneTimeline",
    "SpeakerResolution",
    "add_dialogue",
    "apply_scene_events",
    "associate_definition_characters",
    "association_coverage",
    "create_scene_instance",
    "normalize_alias",
    "register_character",
    "resolve_speaker",
    "select_scene_dialogues",
]
