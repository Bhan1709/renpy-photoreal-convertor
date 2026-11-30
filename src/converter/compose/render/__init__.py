"""Guarded renderers and deterministic hashes for runtime-backed recipes."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from ..errors import RenderError
from ..runtime_manifest.schema import RecipeRecord
from .guards import evaluate_guards, normalize_source_path
from .hashes import (
    decoded_alpha_canonical_hash,
    decoded_pixel_hash,
    sha256_bytes,
    sha256_file,
)
from .pillow import render_pillow
from .premultiplied import (
    PREMULTIPLIED_PIPELINE_VERSION,
    composite_premultiplied,
    from_premultiplied,
    to_premultiplied,
)
from .pygame_blend import (
    BLEND_PIPELINE_VERSION,
    composite_pygame,
    composite_pygame_at,
)
from .renpy_renderer import render_renpy, validate_runtime_proof


def render_recipe(
    recipe: RecipeRecord,
    *,
    game_root: str | Path,
    output_dir: str | Path,
    asset_hashes: Mapping[str, str],
    proof_artifact: Path | None = None,
) -> tuple[bytes, str]:
    """Dispatch one recipe to its proven renderer, failing closed otherwise."""

    if recipe.renderer == "pillow":
        return render_pillow(recipe, game_root, output_dir, asset_hashes)
    if recipe.renderer == "renpy":
        return render_renpy(recipe, proof_artifact)
    raise RenderError(f"recipe {recipe.recipe_id} has no proven renderer")


__all__ = [
    "BLEND_PIPELINE_VERSION",
    "PREMULTIPLIED_PIPELINE_VERSION",
    "composite_premultiplied",
    "composite_pygame",
    "composite_pygame_at",
    "decoded_alpha_canonical_hash",
    "decoded_pixel_hash",
    "evaluate_guards",
    "from_premultiplied",
    "normalize_source_path",
    "render_pillow",
    "render_recipe",
    "render_renpy",
    "sha256_bytes",
    "sha256_file",
    "to_premultiplied",
    "validate_runtime_proof",
]
