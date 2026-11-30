"""Read-only review report for runtime-derived compose manifests."""

from __future__ import annotations

from ...utility.immutability import JsonValue
from ..runtime_manifest.schema import RuntimeManifest


def manifest_review_report(manifest: RuntimeManifest) -> dict[str, JsonValue]:
    """Summarise the parts of a manifest a human must review."""
    unresolved = [item for item in manifest.candidates if not item.proven]
    proven = [item for item in manifest.candidates if item.proven]
    return {
        "counts": {
            "images": len(manifest.images),
            "screens": len(manifest.screens),
            "characters": len(manifest.characters),
            "character_aliases": len(manifest.character_aliases),
            "speaker_observations": len(manifest.speaker_observations),
            "usages": len(manifest.usages),
            "candidates": len(manifest.candidates),
            "proven_candidates": len(proven),
            "unresolved_candidates": len(unresolved),
            "proofs": len(manifest.proofs),
            "recipes": len(manifest.recipes),
            "rewrites": len(manifest.rewrites),
        },
        "unresolved_candidates": tuple(
            {
                "candidate_id": item.candidate_id,
                "source": item.source,
                "compositor": item.compositor,
                "image_name": item.image_name,
                "attributes": tuple(item.attributes),
                "diagnostics": tuple(item.diagnostics),
            }
            for item in unresolved
        ),
        "diagnostics": tuple(manifest.diagnostics),
        "generated_declarations": tuple(
            {
                "image_name": recipe.image_name,
                "declaration_name": recipe.declaration_name,
                "recipe_id": recipe.recipe_id,
                "renderer": recipe.renderer,
            }
            for recipe in manifest.recipes
            if recipe.declaration_name
        ),
    }


__all__ = ["manifest_review_report"]
