"""Fail-closed Ren'Py proof renderer fallback."""

from __future__ import annotations

import os
from io import BytesIO
from pathlib import Path

from PIL import Image

from ..errors import RenderError
from ..runtime_manifest.schema import RecipeRecord
from .hashes import decoded_pixel_hash, sha256_bytes


def validate_runtime_proof(
    recipe: RecipeRecord,
    proof_artifact: Path | None,
) -> tuple[bytes, str]:
    """Validate one existing runtime PNG proof without launching Ren'Py.

    A concrete runtime-produced PNG artifact must be supplied; its bytes are
    hashed and its decoded pixels are validated against the recipe size and
    manifest pixel hash.
    """

    if recipe.renderer != "renpy":
        raise RenderError(f"recipe {recipe.recipe_id} is not a Ren'Py recipe")
    if proof_artifact is None:
        raise RenderError(f"recipe {recipe.recipe_id} has no runtime PNG proof artifact")
    artifact = Path(proof_artifact)
    if artifact.suffix.casefold() != ".png":
        raise RenderError(f"runtime proof artifact is not a PNG: {artifact}")
    if artifact.is_symlink() or getattr(artifact, "is_junction", lambda: False)():
        raise RenderError(f"runtime proof artifact is link-like: {artifact}")
    if not artifact.is_file():
        raise RenderError(f"runtime proof artifact is unavailable: {artifact}")

    try:
        payload = artifact.read_bytes()
    except OSError as exc:
        raise RenderError(f"could not read runtime proof artifact {artifact}: {exc}") from exc
    byte_hash = sha256_bytes(payload)

    expected_hash = recipe.guards.get("proof_sha256")
    if expected_hash is not None and expected_hash != byte_hash:
        raise RenderError(
            f"runtime proof artifact hash mismatch for recipe {recipe.recipe_id}"
        )

    try:
        with Image.open(BytesIO(payload)) as opened:
            opened.load()
            image = opened.convert("RGBA")
    except (OSError, ValueError) as exc:
        raise RenderError(f"could not decode runtime proof artifact {artifact}: {exc}") from exc
    if (image.width, image.height) != recipe.size:
        raise RenderError(
            f"runtime proof artifact size {image.size} != recipe size {recipe.size}"
        )
    pixel_hash = decoded_pixel_hash(image)
    if recipe.pixel_hash is not None and pixel_hash != recipe.pixel_hash:
        raise RenderError(
            f"runtime proof artifact pixel hash mismatch for recipe {recipe.recipe_id}"
        )

    return payload, pixel_hash


def render_renpy(
    recipe: RecipeRecord,
    proof_artifact: Path | None = None,
) -> tuple[bytes, str]:
    """Return an existing deterministic runtime PNG proof for one recipe.

    This function never launches Ren'Py and never accepts a dummy SDL driver.
    A concrete runtime-produced PNG artifact must be supplied; its bytes are
    hashed and its decoded pixels are validated against the recipe size.
    """

    if os.environ.get("SDL_VIDEODRIVER", "").strip().casefold() == "dummy":
        raise RenderError("SDL_VIDEODRIVER=dummy cannot produce a runtime proof")
    return validate_runtime_proof(recipe, proof_artifact)


__all__ = ["render_renpy", "validate_runtime_proof"]
