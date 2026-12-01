"""Attribute-aware Ren'Py adoption proxies for generated composites.

The generated declaration file never replaces a character image with a flat
``Image``: that would break later ``show eileen sad`` statements.  Instead it
registers a :class:`DynamicDisplayable` for the original image tag.  Each proxy
is installed in an ``init 500 python`` block that snapshots the original image
immediately before overwriting its key, so the fallback can never resolve back
to a previously installed proxy.  The proxy selects a generated composite only
when the scene's current attributes match a resolved recipe and, when one image
name has several runtime-proven states, the recorded store projection also
matches.  Every other state falls back to the snapshotted original displayable.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import cast

from ..declaration_projection import common_projection, is_valid_projection
from ..render.guards import normalize_source_path
from ..runtime_manifest.schema import RecipeRecord, RuntimeManifest
from .adoption import image_name_tokens, registry_key_for

_RENDERED_RENDERERS = frozenset({"pillow", "renpy"})


def _quoted(value: str) -> str:
    """Return a double-quoted, cross-version Python string literal."""

    return json.dumps(value, ensure_ascii=True)


def _literal(value: object) -> str:
    """Return a deterministic Python literal for an exact JSON scalar."""

    if value is True:
        return "True"
    if value is False:
        return "False"
    if value is None:
        return "None"
    return json.dumps(value, ensure_ascii=True, sort_keys=True)


def image_key(name: str) -> tuple[str, ...]:
    """Return the image-name tokens for one asset path.

    ``xxx/alien/alien3Eye.png`` becomes ``("xxx", "alien", "alien3Eye", "png")``,
    which is the key a ``show xxx alien alien3Eye png`` statement looks up in
    Ren'Py's image registry.
    """

    return image_name_tokens(name)


def registry_key(
    recipe: RecipeRecord,
    manifest: RuntimeManifest | None,
) -> tuple[str, ...]:
    """Return the image-registry key under which one recipe is published.

    The key is what a live ``show`` statement has to name for the generated
    proxy to intercept it.  A composite of a registered image keeps the
    declaration name the recipe builder derived from that image; a composite of
    an asset file publishes under its synthetic adoption key, because the
    original ``show expression "path"`` statement loaded that file directly
    and never consulted the registry.
    """

    if not recipe.declaration_name:
        return ()
    if recipe.guards.get("merged_stack") is True:
        # A merged overlay composite publishes under its own registry key; the
        # key is a single identifier, so the merged sprite keeps the tag of
        # the first overlay it replaces.
        return image_key(recipe.declaration_name)
    if manifest is None:
        # Without the manifest there is no way to tell a registered image from
        # an asset file, so the declaration name is the only evidence.
        return image_key(recipe.declaration_name)
    registered = frozenset(image.name for image in manifest.images)
    return registry_key_for(recipe.declaration_name, recipe.image_name, registered)


def _key_literal(key: tuple[str, ...]) -> str:
    return "(" + ", ".join(_quoted(item) for item in key) + ("," if len(key) == 1 else "") + ")"


def _projection_literal(projection: Mapping[str, object]) -> str:
    items = ", ".join(
        f"{_quoted(key)}: {_literal(value)}"
        for key, value in sorted(projection.items())
    )
    return "{" + items + "}"


def proxy_prelude() -> str:
    """Return the shared runtime helpers used by every generated proxy.

    The snapshot is populated explicitly at init 500, before each generated
    proxy overwrites its image key.  Provider calls never read the live image
    registry, so they cannot accidentally capture a previously installed proxy.
    """

    return """init 0 python:
    _compose_original_images = {}

    def _compose_capture_original(key):
        key = tuple(key)
        if key not in _compose_original_images:
            _compose_original_images[key] = renpy.get_registered_image(key)
        return _compose_original_images[key]

    def _compose_scene_attributes(tag):
        return tuple(renpy.get_attributes(tag, None, ()) or ())

    def _compose_projection_matches(projection):
        for key, expected in projection.items():
            if not hasattr(renpy.store, key):
                return False
            if getattr(renpy.store, key) != expected:
                return False
        return True

    def _compose_adoption_provider(key, candidates, fallback_path=None):
        key = tuple(key)
        tag = key[0] if key else ""
        wanted = tuple(sorted(key[1:]))
        if isinstance(candidates, str):
            candidates = (({}, candidates),)
        if not candidates:
            candidates = ()

        def provider(st, at):
            original = _compose_original_images.get(key)
            attributes = tuple(sorted(_compose_scene_attributes(tag)))
            # A file-path composite has no registered original, so the file
            # fallback is what proves that this key is allowed to replace it.
            if (original is not None or fallback_path is not None) and attributes == wanted:
                for projection, path in candidates:
                    if _compose_projection_matches(projection):
                        return Image(path), None
            fallback = _compose_original_images.get((tag,))
            if fallback is not None:
                return fallback, None
            if fallback_path is not None:
                return renpy.easy.displayable(fallback_path), None
            return Null(), None

        return provider
"""


def _recipe_projection(
    recipe: RecipeRecord,
    manifest: RuntimeManifest | None,
) -> dict[str, object]:
    """Return the exact store binding recorded for one recipe."""

    guard = recipe.guards.get("declaration_projection")
    if is_valid_projection(guard):
        return dict(cast(Mapping[str, object], guard))
    if manifest is not None:
        projections = [
            proof.store_projection
            for proof in manifest.proofs
            if proof.proof_id in recipe.proof_ids
        ]
        return dict(common_projection(projections))
    return {}


def _group_recipes(
    recipe: RecipeRecord,
    manifest: RuntimeManifest | None,
) -> Sequence[RecipeRecord]:
    """Return every rendered recipe that shares one registry key."""

    if manifest is None or not recipe.declaration_name:
        return (recipe,)
    key = registry_key(recipe, manifest)
    group = [
        item
        for item in manifest.recipes
        if registry_key(item, manifest) == key
        and item.renderer in _RENDERED_RENDERERS
    ]
    return tuple(sorted(group, key=lambda item: item.recipe_id))


def _capture_block(
    key: tuple[str, ...],
    candidates: str,
    fallback_path: str | None = None,
) -> str:
    """Return an init-500 block that snapshots originals before overriding."""

    lines = ["init 500 python:"]
    lines.append("    _compose_capture_original(" + _key_literal(key) + ")")
    if len(key) > 1:
        lines.append("    _compose_capture_original(" + _key_literal((key[0],)) + ")")
    lines.append(
        "    renpy.image("
        + _key_literal(key)
        + ", DynamicDisplayable(_compose_adoption_provider("
        + _key_literal(key)
        + ", "
        + candidates
    )
    if fallback_path is not None:
        lines[-1] += ", " + _quoted(fallback_path)
    lines[-1] += ")))"
    return "\n".join(lines) + "\n"


def _file_fallback_path(
    recipes: Sequence[RecipeRecord],
    manifest: RuntimeManifest | None,
) -> str | None:
    """Return the original asset path of a file-loaded composite.

    A composite whose source is an asset file was never a registered Ren'Py
    image: the original ``show expression "path"`` statement loaded the file
    directly.  The proxy therefore keeps that file as its fallback so the
    overlay still renders when the composite is not adopted.

    A merged overlay composite has no single original file, so it falls back
    to the first overlay of the group.
    """

    if manifest is None:
        return None
    registered = {image.name for image in manifest.images}
    paths = {
        recipe.image_name
        for recipe in recipes
        if recipe.image_name and recipe.image_name not in registered
    }
    merged = [
        recipe.guards.get("fallback_image")
        for recipe in recipes
        if recipe.guards.get("merged_stack") is True
    ]
    fallback_path = next(
        (item for item in merged if isinstance(item, str) and item),
        None,
    )
    if fallback_path is not None:
        try:
            normalize_source_path(fallback_path, field_name="expression source")
        except ValueError:
            return None
        return fallback_path
    if len(paths) != 1:
        return None
    path = paths.pop()
    try:
        normalize_source_path(path, field_name="expression source")
    except ValueError:
        return None
    return path


def _declaration_statement(
    key: tuple[str, ...],
    recipes: Sequence[RecipeRecord],
    manifest: RuntimeManifest | None,
) -> str:
    if not key or not recipes:
        return ""
    candidates: list[str] = []
    for recipe in recipes:
        raw_path = recipe.guards.get("output_image", "")
        path = raw_path if isinstance(raw_path, str) else ""
        if not path:
            continue
        projection = _recipe_projection(recipe, manifest)
        candidates.append(
            "(" + _projection_literal(projection) + ", " + _quoted(path.replace("\\", "/")) + ")"
        )
    if not candidates:
        return ""
    return _capture_block(
        key,
        "(" + ", ".join(candidates) + ",)",
        _file_fallback_path(recipes, manifest),
    )


def proxy_statement(
    recipe: RecipeRecord,
    manifest: RuntimeManifest | None = None,
) -> str:
    """Return the init-500 block that snapshots and installs one proxy."""

    if not recipe.declaration_name:
        return ""
    return _declaration_statement(
        registry_key(recipe, manifest),
        _group_recipes(recipe, manifest),
        manifest,
    )


def base_proxy_statement(image_name: str) -> str:
    """Return the init-500 fallback proxy for one original image tag."""

    key = image_key(image_name)
    if not key:
        return ""
    return _capture_block(key, "None")


def rendered_declaration_text(
    recipe: RecipeRecord,
    manifest: RuntimeManifest | None = None,
) -> str:
    """Return the deterministic declaration block used for one recipe hash."""

    return proxy_prelude() + "\n" + proxy_statement(recipe, manifest)


def generated_declaration_text(manifest: RuntimeManifest) -> str:
    """Return the full generated declaration file in deterministic order."""

    recipes = sorted(
        (
            recipe
            for recipe in manifest.recipes
            if recipe.renderer in _RENDERED_RENDERERS
            and recipe.declaration_name
        ),
        key=lambda item: (registry_key(item, manifest), item.recipe_id),
    )
    if not recipes:
        return ""
    by_key: dict[tuple[str, ...], list[RecipeRecord]] = {}
    for recipe in recipes:
        by_key.setdefault(registry_key(recipe, manifest), []).append(recipe)
    registered = {image.name for image in manifest.images}
    # Only a registered image needs a tag-level fallback proxy: a file-loaded
    # composite publishes under its own synthetic key and falls back to the
    # original asset file instead.
    tags = sorted(
        {
            recipe.image_name
            for recipe in recipes
            if recipe.image_name in registered
        }
    )
    blocks = [proxy_prelude().rstrip("\n")]
    blocks.extend(base_proxy_statement(tag).rstrip("\n") for tag in tags)
    for key in sorted(by_key):
        blocks.append(
            _declaration_statement(key, by_key[key], manifest).rstrip("\n")
        )
    return "\n".join(block for block in blocks if block) + "\n"


__all__ = [
    "base_proxy_statement",
    "generated_declaration_text",
    "image_key",
    "proxy_prelude",
    "proxy_statement",
    "rendered_declaration_text",
]
