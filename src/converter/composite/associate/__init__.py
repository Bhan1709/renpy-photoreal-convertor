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
from .derive import DerivationStats, derive_character_associations
from .dialogues import (
    DialogueInput,
    SceneInput,
    add_dialogue,
    create_scene_instance,
    select_scene_dialogues,
)
from .ingest import AssociationIngestStats, ingest_association_shard
from .scenes import SceneEvent, SceneTimeline, apply_scene_events

__all__ = [
    "AssociateDefinitionInput",
    "AssociationIngestStats",
    "CharacterInput",
    "DerivationStats",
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
    "derive_character_associations",
    "ingest_association_shard",
    "normalize_alias",
    "register_character",
    "resolve_speaker",
    "select_scene_dialogues",
]
