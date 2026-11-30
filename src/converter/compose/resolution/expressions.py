"""Literal-only resolution of manifest-proven Ren'Py expressions."""

from __future__ import annotations

import ast
from functools import lru_cache

from ...utility.immutability import JsonValue
from ...utility.safe_paths import safe_relative_path
from ..runtime_manifest.schema import ImageDefinition, RecipeLayer, RuntimeManifest
from .layered import _has_flag, _parse_size, _truthy
from .types import ResolutionResult

_FORBIDDEN_NODES: tuple[type[ast.AST], ...] = (
    ast.Call,
    ast.Attribute,
    ast.Subscript,
    ast.Lambda,
    ast.NamedExpr,
    ast.JoinedStr,
    ast.FormattedValue,
    ast.BinOp,
)
_ANIMATION_KEYS = ("animation", "animated", "frames", "loop")


@lru_cache(maxsize=32768)
def _normalize_source(value: str) -> str:
    """Normalize one manifest path once; validation rules are deterministic."""

    raw = value.replace("\\", "/").strip()
    for prefix in ("game/", "../game/"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :]
            break
    return safe_relative_path(raw, field_name="expression source").as_posix()


def _literal_text(value: str) -> str | None:
    raw = value.strip()
    if not raw or "[" in raw or "]" in raw or "{" in raw or "}" in raw or "$" in raw:
        return None
    try:
        tree = ast.parse(raw, mode="eval")
    except SyntaxError:
        # An unquoted image name is still a valid literal token.
        return raw
    if any(isinstance(node, _FORBIDDEN_NODES) for node in ast.walk(tree)):
        return None
    if isinstance(tree.body, ast.Constant) and isinstance(tree.body.value, str):
        return tree.body.value
    if isinstance(tree.body, ast.Name):
        return tree.body.id
    return None


def _size_for_image(image: ImageDefinition | None) -> tuple[int, int] | None:
    if image is None:
        return None
    parsed = _parse_size(image.metadata.get("size"))
    if parsed is not None:
        return parsed
    for layer in image.layers:
        parsed = _parse_size(layer.metadata.get("size"))
        if parsed is not None:
            return parsed
    return None


def _is_animation(image: ImageDefinition | None, token: str) -> bool:
    if image is None:
        return False
    if "Animation" in image.class_name or _has_flag(image.metadata, _ANIMATION_KEYS):
        return "frame" not in token.casefold()
    return False


def _result(
    *,
    layers: tuple[RecipeLayer, ...],
    size: tuple[int, int] | None,
    guards: dict[str, JsonValue],
    reasons: tuple[str, ...],
) -> ResolutionResult:
    guards["reasons"] = reasons
    renderer: str = "pillow" if guards.get("pillow_exact") is True else "unresolved"
    return ResolutionResult(
        layers=layers,
        size=size,
        guards=guards,
        diagnostics=reasons,
        renderer="pillow" if renderer == "pillow" else "unresolved",
    )


def resolve_expression(
    value: str,
    manifest: RuntimeManifest,
    *,
    size: tuple[int, int] | None = None,
) -> ResolutionResult:
    """Resolve one expression only when it is literal and manifest-proven.

    ``size`` is the canvas the runtime actually rendered at.  When the
    runtime proved the expression, that size is the authority, exactly as it
    is for a layered image.
    """

    reasons: list[str] = []
    proven_candidates = (
        *manifest.game.asset_hashes.keys(),
        *(source for item in manifest.images for source in item.asset_paths),
        *(source for screen in manifest.screens for source in screen.displayables),
    )
    proven_paths: set[str] = set()
    for candidate in proven_candidates:
        try:
            proven_paths.add(_normalize_source(candidate))
        except ValueError:
            continue

    guards: dict[str, JsonValue] = {
        "literal": False,
        "proven": False,
        "no_call": False,
        "no_interpolation": False,
        "no_dynamic_lookup": False,
        "animation_framed": False,
        "source_hashes_valid": False,
        "canvas_known": False,
        "pillow_exact": False,
        "reasons": (),
        "provenance": (),
    }

    def fail(reason: str) -> ResolutionResult:
        reasons.append(reason)
        return _result(layers=(), size=None, guards=guards, reasons=tuple(reasons))

    if "[" in value or "]" in value or "{" in value or "}" in value:
        return fail("expression interpolation is unsupported")

    token = _literal_text(value)
    if token is None:
        # An unquoted asset path like ``bgs/forest/shadow.png`` parses as
        # Python division, but the runtime can still show it as a literal
        # image name.  Accept it only when the manifest already proved that
        # exact path, never as a general expression.
        try:
            normalized_value = _normalize_source(value)
        except ValueError:
            normalized_value = ""
        if normalized_value and normalized_value in proven_paths:
            token = value
    if token is None:
        return fail("expression is not a safe literal")

    guards["literal"] = True
    guards["no_call"] = True
    guards["no_interpolation"] = True
    guards["no_dynamic_lookup"] = True

    images_by_name = {image.name: image for image in manifest.images}
    image = images_by_name.get(token)
    image_id: str | None = None

    if image is not None:
        image_id = image.name
        source = image.asset_paths[0] if image.asset_paths else ""
        if not source:
            return fail(f"image {token!r} has no asset path")
    else:
        try:
            source = _normalize_source(token)
        except ValueError as exc:
            return fail(f"unsafe expression source {token!r}: {exc}")
        image = next(
            (item for item in manifest.images if source in item.asset_paths),
            None,
        )

    normalized_source = ""
    try:
        normalized_source = _normalize_source(source)
    except ValueError as exc:
        return fail(f"unsafe expression source {source!r}: {exc}")

    if image_id is None and normalized_source not in proven_paths:
        return fail(f"expression source is not proven by the manifest: {source!r}")
    if image_id is not None and any(
        _truthy(node.metadata.get("focus")) or _truthy(node.metadata.get("mouse"))
        for screen in manifest.screens
        for node in screen.nodes
    ):
        # A literal image name is independent of screens; this guard is only a
        # conservative check against manifest records that mix screen state.
        reasons.append("manifest contains interactive screen metadata")

    if _is_animation(image, token):
        return fail(f"animation without a proven frame: {token!r}")
    guards["animation_framed"] = True

    resolved = RecipeLayer(
        path=normalized_source,
        pos=(0.0, 0.0),
        crop=None,
        alpha=1.0,
        blend=None,
        image_id=image_id,
        layer_id=None,
    )
    size = size if size is not None else _size_for_image(image)
    guards["proven"] = True
    guards["source_hashes_valid"] = normalized_source in manifest.game.asset_hashes
    guards["canvas_known"] = size is not None
    guards["pillow_exact"] = bool(
        guards["proven"]
        and guards["source_hashes_valid"]
        and guards["animation_framed"]
        and size is not None
    )
    guards["provenance"] = (
        f"{image.source_file or '<unknown>'}:{image.source_line or 0}:{normalized_source}"
        if image is not None
        else normalized_source,
    )
    if not guards["source_hashes_valid"]:
        reasons.append(f"expression source has no manifest hash: {normalized_source}")
    if size is None:
        reasons.append("expression has no size metadata")
    return _result(layers=(resolved,), size=size, guards=guards, reasons=tuple(reasons))


__all__ = ["resolve_expression"]
