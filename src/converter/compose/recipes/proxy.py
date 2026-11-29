"""Attribute-aware Ren'Py adoption proxies for generated composites.

The generated declaration file never replaces a character image with a flat
``Image``: that would break later ``show eileen sad`` statements.  Instead it
registers a :class:`DynamicDisplayable` for the original image tag.  The proxy
selects a generated composite only when the scene's current attributes match a
resolved recipe; every other state falls back to the original displayable.
"""

from __future__ import annotations

import json
import re

from ..runtime_manifest.schema import RecipeRecord, RuntimeManifest

_RENDERED_RENDERERS = frozenset({"pillow", "renpy"})


def _quoted(value: str) -> str:
    """Return a double-quoted, cross-version Python string literal."""

    return json.dumps(value, ensure_ascii=True)


def _image_key(name: str) -> tuple[str, ...]:
    return tuple(token for token in re.split(r"[/\s]+", name.replace("\\", "/")) if token)


def _key_literal(key: tuple[str, ...]) -> str:
    return "(" + ", ".join(_quoted(item) for item in key) + ("," if len(key) == 1 else "") + ")"


def proxy_prelude() -> str:
    """Return the shared runtime helpers used by every generated proxy."""

    return """init 0 python:
    _compose_original_images = {}

    def _compose_capture_original(key):
        original = _compose_original_images.get(key)
        if original is None:
            original = renpy.display.image.images.get(key)
            _compose_original_images[key] = original
        return original

    def _compose_scene_attributes(tag):
        scene_lists = renpy.game.context().scene_lists
        if scene_lists is None:
            return ()
        layers = getattr(scene_lists, "layers", None) or {}
        for layer_name in sorted(layers):
            layer = layers[layer_name]
            for entry in getattr(layer, "inserts", ()) or ():
                if getattr(entry, "tag", None) == tag:
                    return tuple(getattr(entry, "attributes", ()) or ())
        return ()

    def _compose_adoption_provider(key, path):
        tag = key[0] if key else ""
        wanted = tuple(key[1:])

        def provider(st, at):
            original = _compose_capture_original(tuple(key))
            attributes = _compose_scene_attributes(tag)
            if path is not None and original is not None and attributes == wanted:
                return Image(path), 0
            fallback = _compose_capture_original((tag,))
            if fallback is None:
                return Null(), 0
            return fallback, 0

        return provider
"""


def proxy_statement(recipe: RecipeRecord) -> str:
    """Return the image statement that installs one proxy for a recipe."""

    raw_path = recipe.guards.get("output_image", "")
    path = raw_path if isinstance(raw_path, str) else ""
    if not path:
        return ""
    name = recipe.declaration_name
    if not name:
        return ""
    key = _image_key(name)
    return (
        "image "
        + " ".join(key)
        + " = DynamicDisplayable(_compose_adoption_provider("
        + _key_literal(key)
        + ", "
        + _quoted(path.replace("\\", "/"))
        + "))\n"
    )


def base_proxy_statement(image_name: str) -> str:
    """Return the fallback proxy for one original image tag."""

    key = _image_key(image_name)
    if not key:
        return ""
    return (
        "image "
        + " ".join(key)
        + " = DynamicDisplayable(_compose_adoption_provider("
        + _key_literal(key)
        + ", None))\n"
    )


def rendered_declaration_text(recipe: RecipeRecord) -> str:
    """Return the deterministic declaration block used for one recipe hash."""

    return proxy_prelude() + "\n" + proxy_statement(recipe)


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
    tags = sorted({recipe.image_name.split("/")[0] for recipe in recipes})
    blocks = [proxy_prelude().rstrip("\n")]
    blocks.extend(base_proxy_statement(tag).rstrip("\n") for tag in tags)
    blocks.extend(proxy_statement(recipe).rstrip("\n") for recipe in recipes)
    return "\n".join(block for block in blocks if block) + "\n"


__all__ = [
    "base_proxy_statement",
    "generated_declaration_text",
    "proxy_prelude",
    "proxy_statement",
    "rendered_declaration_text",
]
