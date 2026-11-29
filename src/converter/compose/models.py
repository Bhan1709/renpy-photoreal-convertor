"""Domain types for the runtime-backed compose pipeline.

This module deliberately contains no compatibility DTOs.  The immutable
runtime manifest schema is the only domain contract used by the pipeline.
"""

from __future__ import annotations

from .runtime_manifest.schema import (
    MANIFEST_SCHEMA,
    CandidateRecord,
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
    UsageRecord,
    canonical_hash,
)

RuntimeManifestModel = RuntimeManifest

__all__ = [
    "MANIFEST_SCHEMA",
    "CandidateRecord",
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
    "UsageRecord",
    "canonical_hash",
]
