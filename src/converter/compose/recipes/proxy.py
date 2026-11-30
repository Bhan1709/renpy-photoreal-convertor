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
import re
from collections.abc import Mapping, Sequence
from typing import cast

from ..declaration_projection import common_projection, is_valid_projection
from ..runtime_manifest.schema import RecipeRecord, RuntimeManifest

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

    return tuple(token for token in re.split(r"[/\s]+", name.replace("\\", "/")) if token)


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

    def _compose_adoption_provider(key, candidates):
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
            if original is not None and attributes == wanted:
                for projection, path in candidates:
                    if _compose_projection_matches(projection):
                        return Image(path), None
            fallback = _compose_original_images.get((tag,))
            if fallback is None:
                return Null(), None
            return fallback, None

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
    """Return every rendered recipe that shares one declaration name."""

    if manifest is None or not recipe.declaration_name:
        return (recipe,)
    group = [
        item
        for item in manifest.recipes
        if item.declaration_name == recipe.declaration_name
        and item.renderer in _RENDERED_RENDERERS
    ]
    return tuple(sorted(group, key=lambda item: item.recipe_id))


def _capture_block(key: tuple[str, ...], candidates: str) -> str:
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
        + ")))"
    )
    return "\n".join(lines) + "\n"


def _declaration_statement(
    name: str,
    recipes: Sequence[RecipeRecord],
    manifest: RuntimeManifest | None,
) -> str:
    key = image_key(name)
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
    return _capture_block(key, "(" + ", ".join(candidates) + ",)")


def proxy_statement(
    recipe: RecipeRecord,
    manifest: RuntimeManifest | None = None,
) -> str:
    """Return the init-500 block that snapshots and installs one proxy."""

    if not recipe.declaration_name:
        return ""
    return _declaration_statement(
        recipe.declaration_name,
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
        key=lambda item: (item.declaration_name, item.recipe_id),
    )
    if not recipes:
        return ""
    by_name: dict[str, list[RecipeRecord]] = {}
    for recipe in recipes:
        by_name.setdefault(recipe.declaration_name, []).append(recipe)
    tags = sorted({recipe.image_name.split("/")[0] for recipe in recipes})
    blocks = [proxy_prelude().rstrip("\n")]
    blocks.extend(base_proxy_statement(tag).rstrip("\n") for tag in tags)
    for name in sorted(by_name):
        blocks.append(
            _declaration_statement(name, by_name[name], manifest).rstrip("\n")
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
