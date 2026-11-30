"""Domain types for the runtime-backed compose pipeline.

This module deliberately contains no compatibility DTOs.  The immutable
runtime manifest schema is the only domain contract used by the pipeline.
"""

from __future__ import annotations

from .runtime_manifest.schema import (
    CandidateRecord,
    CharacterAliasRecord,
    CharacterRecord,
    ConditionDefinition,
    DisplayableDescriptor,
    GameInfo,
    ImageDefinition,
    LayerDefinition,
    ProofRecord,
    RecipeLayer,
    RecipeRecord,
    RewriteRecord,
    RuntimeInfo,
    RuntimeManifest,
    ScreenDefinition,
    ScreenNodeDefinition,
    SpeakerObservationRecord,
    UsageRecord,
    canonical_hash,
)

RuntimeManifestModel = RuntimeManifest

__all__ = [
    "CandidateRecord",
    "CharacterAliasRecord",
    "CharacterRecord",
    "ConditionDefinition",
    "DisplayableDescriptor",
    "GameInfo",
    "ImageDefinition",
    "LayerDefinition",
    "ProofRecord",
    "RecipeLayer",
    "RecipeRecord",
    "RewriteRecord",
    "RuntimeInfo",
    "RuntimeManifest",
    "RuntimeManifestModel",
    "ScreenDefinition",
    "ScreenNodeDefinition",
    "SpeakerObservationRecord",
    "UsageRecord",
    "canonical_hash",
]
