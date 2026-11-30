"""Exact host resolution of runtime-proven layered-image proofs."""

from __future__ import annotations

from collections.abc import Collection, Mapping

from ...utility.immutability import JsonValue
from ...utility.safe_paths import safe_relative_path
from ..runtime_manifest.schema import (
    ConditionDefinition,
    ImageDefinition,
    LayerDefinition,
    ProofRecord,
    RecipeLayer,
    Renderer,
    RuntimeManifest,
)
from .attribute_state import compute_banned, inject_defaults
from .conditions import evaluate_condition
from .types import ResolutionResult

_ANIMATION_KEYS = (
    "animation",
    "animated",
    "frame",
    "frames",
    "loop",
    "st",
    "at_time",
)
_FILTER_KEYS = ("filter", "filters", "blur", "colorize", "matrixcolor")
_GEOMETRY_KEYS = (
    "at",
    "transform",
    "pos",
    "position",
    "xpos",
    "ypos",
    "xalign",
    "yalign",
    "xanchor",
    "yanchor",
    "xoffset",
    "yoffset",
    "crop",
    "zoom",
    "zoom_x",
    "zoom_y",
    "rotate",
    "scale",
    "subpixel",
    "xfill",
    "yfill",
    "xfit",
    "yfit",
)


def _normalize_source(value: str, *, label: str) -> str:
    raw = value.replace("\\", "/").strip()
    for prefix in ("game/", "../game/"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :]
            break
    return safe_relative_path(raw, field_name=label).as_posix()


def _parse_size(value: object) -> tuple[int, int] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    width, height = value
    if (
        isinstance(width, bool)
        or isinstance(height, bool)
        or not isinstance(width, int)
        or not isinstance(height, int)
        or width <= 0
        or height <= 0
    ):
        return None
    return width, height


def _truthy(value: JsonValue) -> bool:
    if isinstance(value, (str, bool, int, float)):
        return bool(value)
    if isinstance(value, Mapping):
        return bool(value)
    return bool(value)


def _has_flag(metadata: Mapping[str, JsonValue], names: tuple[str, ...]) -> bool:
    return any(name in metadata and _truthy(metadata[name]) for name in names)


def _layer_is_plain(layer: LayerDefinition) -> bool:
    """Return whether one layer is drawn at its own origin, untransformed.

    A layered image layer may carry an ``at`` list, transform properties, or
    group properties.  Any of those moves or rescales the layer inside the
    layered image's canvas, so the host can no longer reproduce the stack by
    drawing every layer at the canvas origin.  The runtime proof then is the
    only faithful description of the composite.
    """

    if layer.at:
        return False
    if layer.transform_args or layer.group_args:
        return False
    for condition in layer.conditions:
        if condition.at:
            return False
        if condition.transform_args or condition.group_args:
            return False
    return True


def _layer_geometry_keys(layer: LayerDefinition) -> tuple[str, ...]:
    """Return the geometry-bearing property names of one layer."""

    names: list[str] = []
    for mapping in (layer.transform_args, layer.group_args):
        for key in mapping:
            if str(key).casefold() in _GEOMETRY_KEYS:
                names.append(str(key))
    for condition in layer.conditions:
        for mapping in (condition.transform_args, condition.group_args):
            for key in mapping:
                if str(key).casefold() in _GEOMETRY_KEYS:
                    names.append(str(key))
    return tuple(sorted(set(names)))


def _layer_size(
    layer: LayerDefinition | None,
    proven_size: tuple[int, int] | None = None,
) -> tuple[int, int] | None:
    if layer is None:
        return None
    if proven_size is not None:
        return proven_size
    if layer.size is not None:
        return layer.size
    for condition in layer.conditions:
        if condition.image.size is not None:
            return condition.image.size
    return _parse_size(layer.metadata.get("size"))


def _provenance(layer: LayerDefinition | None, source: str) -> str:
    if layer is None:
        return source
    location = f"{layer.source_file or '<unknown>'}:{layer.source_line or 0}"
    return f"{location}:{source}"


def _condition_source(condition: ConditionDefinition) -> str | None:
    """Return the asset path one condition arm displays."""

    value = condition.image.value
    if not isinstance(value, str) or not value:
        return None
    try:
        return _normalize_source(value, label="condition source")
    except ValueError:
        return None


def _attribute_gates_agree(
    layer: LayerDefinition,
    attributes: Collection[str],
) -> bool | None:
    """Return whether a layer's attribute gates hold for the shown attributes.

    The gate rules mirror the runtime's own ``Layer.check``.  ``None`` means
    the layer carries no gate the host can judge.
    """

    if not (layer.if_all or layer.if_any or layer.if_not):
        return None
    if layer.if_all and not all(item in attributes for item in layer.if_all):
        return False
    if layer.if_any and not any(item in attributes for item in layer.if_any):
        return False
    return not (layer.if_not and any(item in attributes for item in layer.if_not))


def _conditions_agree(
    layer: LayerDefinition,
    selected_source: str,
    attributes: Collection[str],
    store: Mapping[str, JsonValue],
) -> bool | None:
    """Cross-check one selected layer against the host's own reading.

    The runtime has already resolved which layers a layered image shows, so
    this check never decides anything.  It only reports a contradiction when
    the host can evaluate a condition and reaches a different conclusion.
    ``None`` means the host could not judge the layer.
    """

    if (
        layer.layer_type == "Attribute"
        and layer.attribute
        and layer.attribute not in attributes
    ):
        # The runtime only shows an attribute layer when its attribute is
        # part of the resolved attribute set.
        return False
    gates = _attribute_gates_agree(layer, attributes)
    if gates is False:
        return False
    if not layer.conditions:
        return None
    if layer.layer_type == "ConditionGroup":
        first_true = None
        for condition in layer.conditions:
            value = evaluate_condition(condition, attributes, store)
            if value is None:
                # The host cannot judge this arm, so it cannot judge which arm
                # the runtime picked.
                return None
            if value and first_true is None:
                first_true = condition
        if first_true is None:
            # Every arm is false, so the runtime should have shown nothing.
            return False
        expected = _condition_source(first_true)
        if expected is not None and selected_source and expected != selected_source:
            return False
        return None
    value = evaluate_condition(layer.conditions[0], attributes, store)
    if value is None:
        return None
    return value


def resolve_layered_proof(
    manifest: RuntimeManifest,
    proof: ProofRecord,
    *,
    images_by_name: Mapping[str, ImageDefinition] | None = None,
) -> ResolutionResult:
    """Resolve one runtime proof into an immutable, ordered source stack.

    The proof's ``selected_layer_ids`` and ``selected_sources`` are authoritative
    for output order.  Host-side attribute, condition, and guard evaluation
    supplies evidence only; it never silently replaces the runtime selection.
    """

    diagnostics: list[str] = []
    guards: dict[str, JsonValue] = {
        "pure_stack": False,
        "full_canvas": False,
        "same_size": False,
        "canvas_known": False,
        "no_at": False,
        "no_transform_args": False,
        "no_group_args": False,
        "selection_resolved": False,
        "conditions_agree": False,
        "no_animations": False,
        "no_filters": False,
        "no_unresolved_sources": False,
        "source_hashes_valid": False,
        "attribute_function_proven": False,
        "proof_pixels": False,
        "pillow_exact": False,
        "reasons": (),
        "source_provenance": (),
    }
    image = (
        images_by_name.get(proof.image_name)
        if images_by_name is not None
        else next((item for item in manifest.images if item.name == proof.image_name), None)
    )
    if image is None:
        guards["reasons"] = (f"proof {proof.proof_id} references unknown image",)
        diagnostics.append(f"proof {proof.proof_id} references unknown image {proof.image_name!r}")
        return ResolutionResult(
            layers=(),
            size=None,
            guards=guards,
            diagnostics=tuple(diagnostics),
            renderer="unresolved",
        )

    layers_by_id = {layer.layer_id: layer for layer in image.layers}
    selected_ids = tuple(proof.selected_layer_ids)
    sources = tuple(proof.selected_sources)
    if not sources:
        diagnostics.append(f"proof {proof.proof_id} has no selected sources")
    if len(selected_ids) != len(sources):
        diagnostics.append(
            f"proof {proof.proof_id} layer/source counts differ "
            f"({len(selected_ids)} layers, {len(sources)} sources)"
        )

    resolved_layers: list[RecipeLayer] = []
    sizes: list[tuple[int, int]] = []
    provenance: list[str] = []
    unresolved_source = len(selected_ids) != len(sources)

    for index, source in enumerate(sources):
        layer_id = selected_ids[index] if index < len(selected_ids) else None
        layer = layers_by_id.get(layer_id) if layer_id is not None else None
        try:
            normalized = _normalize_source(source, label=f"proof {proof.proof_id} source")
        except ValueError as exc:
            diagnostics.append(f"unsafe source in proof {proof.proof_id}: {source!r} ({exc})")
            unresolved_source = True
            normalized = ""
        resolved_layers.append(
            RecipeLayer(
                path=normalized,
                pos=(0.0, 0.0),
                crop=None,
                alpha=1.0,
                blend=None,
                image_id=image.name,
                layer_id=layer_id,
            )
        )
        provenance.append(_provenance(layer, normalized))
        layer_size = _layer_size(
            layer,
            proof.layer_sizes.get(layer_id) if layer_id is not None else None,
        )
        if layer_size is not None:
            sizes.append(layer_size)

    # The runtime owns the canvas.  A layered image is composited inside a
    # ``Fixed`` whose size the runtime computes from the selected layers and
    # their placement, so the host never derives the canvas itself: it reads
    # the size the runtime actually rendered at.
    size: tuple[int, int] | None = proof.output_size
    canvas_known = size is not None
    natural: tuple[int, int] | None = None
    if sizes:
        natural = (
            max(width for width, _ in sizes),
            max(height for _, height in sizes),
        )
    if size is None and natural is not None:
        size = natural
        diagnostics.append(
            f"proof {proof.proof_id} has no runtime output size; the layer extent "
            "is used instead"
        )
    elif size is not None and natural is not None and size != natural:
        diagnostics.append(
            f"proof {proof.proof_id} canvas {size} differs from the layer extent "
            f"{natural}"
        )
    if not sizes:
        diagnostics.append(f"proof {proof.proof_id} has no layer size metadata")

    selected_layers = [
        layers_by_id[layer_id]
        for layer_id in selected_ids
        if layer_id in layers_by_id
    ]
    # A layer id the host cannot match belongs to a nested layered image.
    # Such a layer may be placed and sized on its own, so the stack is never
    # a plain origin stack that the host could reproduce.
    layers_matched = len(selected_layers) == len(selected_ids)
    has_at = bool(image.at) or any(layer.at for layer in selected_layers)
    has_transform_args = bool(image.transform_args) or any(
        layer.transform_args for layer in selected_layers
    )
    has_group_args = any(layer.group_args for layer in selected_layers)
    has_animation = _has_flag(image.metadata, _ANIMATION_KEYS) or any(
        _has_flag(layer.metadata, _ANIMATION_KEYS) for layer in selected_layers
    )
    has_filter = _has_flag(image.metadata, _FILTER_KEYS) or any(
        _has_flag(layer.metadata, _FILTER_KEYS) for layer in selected_layers
    )
    geometry_keys = tuple(
        sorted(
            {
                key
                for layer in selected_layers
                for key in _layer_geometry_keys(layer)
            }
        )
    )
    has_geometry = bool(geometry_keys)
    has_attribute_function = bool(image.attribute_function) or any(
        bool(layer.attribute_function) for layer in selected_layers
    )
    origin_stack = (
        bool(selected_layers)
        and layers_matched
        and all(_layer_is_plain(layer) for layer in selected_layers)
        and not has_at
        and not has_transform_args
        and not has_group_args
        and natural is not None
        and size == natural
    )

    # The runtime resolved the layer selection.  The host only cross-checks it
    # where the host can evaluate a condition on its own; a disagreement is a
    # contradiction, while an expression outside the supported literal subset
    # is simply not judged.
    attributes = proof.resolved_attributes or proof.attributes
    conditions_agree = True
    for index, layer_id in enumerate(selected_ids):
        layer = layers_by_id.get(layer_id)
        if layer is None:
            continue
        selected_source = sources[index] if index < len(sources) else ""
        verdict = _conditions_agree(layer, selected_source, attributes, proof.store_projection)
        if verdict is False:
            conditions_agree = False
            diagnostics.append(
                f"proof {proof.proof_id} contradicts the host reading of {layer.layer_id}"
            )

    masks: tuple[tuple[str, bool], ...] = (
        ("no_at", not has_at),
        ("no_transform_args", not has_transform_args),
        ("no_group_args", not has_group_args),
        ("selection_resolved", proof.selection_resolved),
        ("conditions_agree", conditions_agree),
        ("no_animations", not has_animation),
        ("no_filters", not has_filter),
        ("full_canvas", origin_stack),
        ("same_size", bool(sizes) and len(set(sizes)) == 1),
        ("canvas_known", canvas_known),
        ("no_unresolved_sources", not unresolved_source and bool(resolved_layers)),
        (
            "source_hashes_valid",
            bool(resolved_layers)
            and all(layer.path in manifest.game.asset_hashes for layer in resolved_layers),
        ),
        (
            "attribute_function_proven",
            not has_attribute_function or bool(proof.resolved_attributes),
        ),
    )
    for name, passed in masks:
        guards[name] = passed
        if not passed and name != "same_size":
            # ``same_size`` only records whether the layers happened to share
            # one size; a layered image may legitimately mix sizes.
            diagnostics.append(f"guard {name} failed for proof {proof.proof_id}")

    guards["geometry_keys"] = geometry_keys
    guards["positioned_layers"] = has_geometry

    if has_attribute_function:
        expected = frozenset(proof.resolved_attributes) if proof.resolved_attributes else None
        observed = inject_defaults(image, proof.attributes)
        banned = compute_banned(image, observed)
        if expected is None:
            diagnostics.append(
                f"proof {proof.proof_id} lacks runtime-resolved attributes for attribute_function"
            )
        elif expected & banned:
            diagnostics.append(
                f"proof {proof.proof_id} resolved attributes contain banned attributes"
            )

    guards["proof_pixels"] = proof.pixel_hash is not None
    guards["pure_stack"] = all(
        bool(guards[name])
        for name in (
            "no_at",
            "no_transform_args",
            "no_group_args",
            "selection_resolved",
            "conditions_agree",
            "full_canvas",
            "canvas_known",
        )
    )
    guards["pillow_exact"] = all(
        bool(guards[name])
        for name in (
            "pure_stack",
            "no_animations",
            "no_filters",
            "no_unresolved_sources",
            "source_hashes_valid",
            "attribute_function_proven",
            "proof_pixels",
        )
    )
    guards["source_provenance"] = tuple(provenance)
    guards["layer_count"] = len(resolved_layers)

    renderer: Renderer = "unresolved"
    if guards["pillow_exact"] is True:
        renderer = "pillow"
    elif guards["proof_pixels"] is True:
        renderer = "renpy"
    if renderer == "unresolved":
        diagnostics.append(f"proof {proof.proof_id} has no proven renderer")

    guards["reasons"] = tuple(diagnostics)
    return ResolutionResult(
        layers=tuple(resolved_layers),
        size=size,
        guards=guards,
        diagnostics=tuple(diagnostics),
        renderer=renderer,
    )


__all__ = ["resolve_layered_proof"]
