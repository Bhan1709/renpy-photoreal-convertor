"""Guarded Tier 1 host rendering for unique, proven layer stacks."""

from __future__ import annotations

from collections.abc import Mapping
from io import BytesIO
from pathlib import Path

from ...utility.safe_paths import resolve_under_root
from ..errors import RenderError
from ..runtime_manifest.schema import RecipeRecord
from .encoding import WEBP_LOSSLESS_METHOD
from .guards import normalize_source_path
from .hashes import (
    decoded_pixel_hash,
    memoized_decoded_rgba,
    memoized_sha256_file,
)
from .host_compose import HostLayer, composite_host

_PNG_COMPRESS_LEVEL = 6
_SUPPORTED_FORMATS = frozenset({"png", "webp"})


def _normalized_hashes(asset_hashes: Mapping[str, str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in asset_hashes.items():
        try:
            normalized = normalize_source_path(key)
        except ValueError:
            continue
        result[normalized] = value
    return result


def _required_guard(name: str, recipe: RecipeRecord) -> None:
    if recipe.guards.get(name) is not True:
        raise RenderError(f"recipe {recipe.recipe_id} fails guard {name}")


def resolve_source(root: Path, relative: str) -> Path | None:
    """Resolve one normalized source under the game root or extracted archives."""

    bases = [root]
    for child in ("game", "archive"):
        nested = (root / child).resolve()
        if nested != root and nested.is_relative_to(root):
            bases.append(nested)
    for base in bases:
        try:
            candidate = resolve_under_root(base, relative, field_name="recipe source")
        except ValueError:
            continue
        if candidate.is_file():
            return candidate
        archive_candidate = resolve_under_root(
            base, f"archive/{relative}", field_name="recipe source"
        )
        if archive_candidate.is_file():
            return archive_candidate
    return None


def render_pillow(
    recipe: RecipeRecord,
    game_root: str | Path,
    output_dir: str | Path,
    asset_hashes: Mapping[str, str],
    *,
    output_format: str = "png",
    blend_policy: str = "premultiplied",
) -> tuple[bytes, str]:
    """Render one unique stack and return encoded bytes plus a decoded hash.

    No file is written.  ``output_dir`` is validated only so the generated
    declaration path cannot escape the configured publication root.
    """

    if recipe.renderer != "pillow":
        raise RenderError(f"recipe {recipe.recipe_id} is not a host recipe")
    for guard in (
        "pillow_exact",
        "source_hashes_valid",
        "geometry_valid",
        "timing_valid",
        "interaction_valid",
    ):
        _required_guard(guard, recipe)
    if not recipe.layers:
        raise RenderError(f"recipe {recipe.recipe_id} has no layers")
    if recipe.size[0] <= 0 or recipe.size[1] <= 0:
        raise RenderError(f"recipe {recipe.recipe_id} has an invalid size")

    fmt = output_format.casefold()
    if fmt not in _SUPPORTED_FORMATS:
        raise RenderError(f"unsupported output format: {output_format!r}")
    output_relative = recipe.guards.get("output_image")
    if not isinstance(output_relative, str):
        raise RenderError(f"recipe {recipe.recipe_id} has an invalid output path")
    try:
        normalized_output = normalize_source_path(
            output_relative, field_name="output image"
        )
        # Manifest paths are game-root-relative, but hand-built review fixtures
        # may use output-relative paths.  Accept either form only when the
        # result stays inside the configured publication root.
        output_root = Path(output_dir).resolve()
        resolved_output = next(
            (
                candidate.resolve()
                for candidate in (
                    Path(game_root).resolve() / Path(normalized_output),
                    output_root / Path(normalized_output),
                )
                if candidate.resolve().is_relative_to(output_root)
            ),
            None,
        )
        if resolved_output is None:
            raise RenderError(f"recipe {recipe.recipe_id} output escapes output_dir")
        if resolved_output.suffix.casefold() != "." + fmt:
            raise RenderError(
                f"recipe {recipe.recipe_id} output suffix does not match {fmt!r}"
            )
    except ValueError as exc:
        raise RenderError(
            f"recipe {recipe.recipe_id} output path is unsafe: {exc}"
        ) from exc

    hashes = _normalized_hashes(asset_hashes)
    root = Path(game_root).resolve()
    if not root.is_dir():
        raise RenderError(f"game root is not a directory: {root}")

    host_layers: list[HostLayer] = []
    for layer in recipe.layers:
        try:
            relative = normalize_source_path(layer.path)
        except ValueError as exc:
            raise RenderError(
                f"recipe {recipe.recipe_id} has an unsafe source path: {layer.path}"
            ) from exc
        source_path = resolve_source(root, relative)
        if source_path is None:
            raise RenderError(f"recipe source is unavailable: {relative}")
        expected_hash = hashes.get(relative)
        if expected_hash is None:
            raise RenderError(f"recipe source hash mismatch: {relative}")
        actual_hash = memoized_sha256_file(source_path)
        if actual_hash != expected_hash:
            raise RenderError(f"recipe source hash mismatch: {relative}")
        try:
            decoded = memoized_decoded_rgba(source_path, digest=actual_hash)
        except (OSError, ValueError) as exc:
            raise RenderError(
                f"could not decode recipe source {relative}: {exc}"
            ) from exc
        host_layers.append(HostLayer(image=decoded, layer=layer))

    # A recipe bound to a runtime proof must reproduce that proof's pygame
    # blit arithmetic.  The float premultiplied path is only for stacks that
    # have no proof to match; using it for a proven stack changes visible
    # pixels where layers overlap and forces a needless Tier 2 fallback.
    # A recipe may also pin the arithmetic itself: a merged overlay stack has
    # no runtime proof, but the runtime drew its members as separate sprites
    # with the pygame blit, so the merged raster has to use the same one.
    requested = recipe.guards.get("blend_policy")
    pinned = requested if requested in ("premultiplied", "proof_exact") else None
    effective_policy = (
        "proof_exact"
        if recipe.pixel_hash is not None
        else (pinned or blend_policy)
    )
    composed = composite_host(
        host_layers, recipe.size, blend_policy=effective_policy
    )
    buffer = BytesIO()
    if fmt == "webp":
        composed.save(
            buffer, format="WEBP", lossless=True, method=WEBP_LOSSLESS_METHOD
        )
    else:
        composed.save(
            buffer,
            format="PNG",
            optimize=False,
            compress_level=_PNG_COMPRESS_LEVEL,
        )
    return buffer.getvalue(), decoded_pixel_hash(composed)


__all__ = ["render_pillow", "resolve_source"]
