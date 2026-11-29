"""Literal-only resolution of runtime-proven screen `add` stacks."""

from __future__ import annotations

from collections.abc import Mapping

from ...utility.immutability import JsonValue
from ..runtime_manifest.schema import (
    ConditionDefinition,
    DisplayableDescriptor,
    ImageDefinition,
    RecipeLayer,
    RuntimeManifest,
    ScreenNodeDefinition,
)
from .conditions import evaluate_condition
from .expressions import _literal_text
from .layered import _has_flag, _normalize_source, _parse_size
from .types import ResolutionResult

_FORBIDDEN_DEPENDENCIES = frozenset(
    {
        "focus",
        "mouse",
        "mousex",
        "mousey",
        "timer",
        "time",
        "input",
        "interact",
        "ui",
        "st",
        "at",
        "hover",
        "selected",
        "transform",
    }
)
_GEOMETRY_KEYS = (
    "at",
    "transform",
    "pos",
    "position",
    "xpos",
    "ypos",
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
)
_INTERACTION_KEYS = ("focus", "mouse", "timer", "input", "interact", "hover", "selected")
_ACCEPTED_NODE_KINDS = frozenset({"add", "if", "elif", "else", "null", "pass"})
_ACCEPTED_DESCRIPTOR_KINDS = frozenset({"image", "image_name", "null"})


def _dependency_signal(values: tuple[str, ...]) -> bool:
    for value in values:
        token = value.strip().casefold()
        if token in _FORBIDDEN_DEPENDENCIES:
            return True
        if any(word in token for word in ("timer", "focus", "mouse", "input", "interact")):
            return True
    return False


def _size_for(image: ImageDefinition | None, descriptor: DisplayableDescriptor | None) -> tuple[int, int] | None:
    if descriptor is not None and descriptor.size is not None:
        return descriptor.size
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


def _provenance(node: ScreenNodeDefinition, source: str) -> str:
    return f"{node.source_file or '<unknown>'}:{node.source_line or 0}:{source}"


def resolve_screen(
    manifest: RuntimeManifest,
    screen_name: str,
    store_projection: Mapping[str, JsonValue],
) -> ResolutionResult:
    """Resolve one screen into literal ``add`` displayables in AST order."""

    diagnostics: list[str] = []
    guards: dict[str, JsonValue] = {
        "literal_adds": False,
        "no_dynamic_expressions": False,
        "no_interaction": False,
        "no_geometry": False,
        "sources_proven": False,
        "source_hashes_valid": False,
        "same_size": False,
        "canvas_known": False,
        "pillow_exact": False,
        "reasons": (),
        "source_provenance": (),
    }

    def finish(reasons: tuple[str, ...]) -> ResolutionResult:
        guards["reasons"] = reasons
        renderer = "pillow" if guards["pillow_exact"] is True else "unresolved"
        return ResolutionResult(
            layers=(),
            size=None,
            guards=guards,
            diagnostics=reasons,
            renderer="pillow" if renderer == "pillow" else "unresolved",
        )

    screen = next((item for item in manifest.screens if item.name == screen_name), None)
    if screen is None:
        diagnostics.append(f"unknown screen {screen_name!r}")
        return finish(tuple(diagnostics))

    failed = False
    if _dependency_signal(screen.dependencies):
        diagnostics.append(f"screen {screen_name} has forbidden dependencies")
        failed = True

    branch_taken: dict[str, bool] = {}
    layers: list[RecipeLayer] = []
    sizes: list[tuple[int, int]] = []
    provenance: list[str] = []
    screen_sources = set(screen.displayables)

    for node in screen.nodes:
        kind = node.kind.strip().casefold()
        if kind not in _ACCEPTED_NODE_KINDS:
            diagnostics.append(f"screen {screen_name} has unsupported node {node.kind!r}")
            failed = True
            continue

        active = True
        if kind in {"if", "elif", "else"}:
            chain = str(node.metadata.get("chain", node.metadata.get("block", "default")))
            expression = node.expression or ""
            condition = ConditionDefinition(condition=expression or None, image=DisplayableDescriptor(kind="null"))
            value = evaluate_condition(condition, (), store_projection) if expression else not branch_taken.get(chain, False)
            if value is None:
                diagnostics.append(f"unsupported screen condition on {node.node_id}")
                failed = True
                continue
            if kind == "if":
                branch_taken[chain] = value
                active = value
            elif kind == "elif":
                if branch_taken.get(chain, False):
                    active = False
                else:
                    branch_taken[chain] = value
                    active = value
            else:
                active = not branch_taken.get(chain, False)
                branch_taken[chain] = True
            if not active:
                continue

        if kind in {"null", "pass"}:
            continue
        if kind != "add":
            continue

        if _dependency_signal(node.dependencies):
            diagnostics.append(f"screen node {node.node_id} has forbidden dependencies")
            failed = True
        if _has_flag(node.metadata, _INTERACTION_KEYS):
            diagnostics.append(f"screen node {node.node_id} has interaction metadata")
            failed = True
        if _has_flag(node.metadata, _GEOMETRY_KEYS):
            diagnostics.append(f"screen node {node.node_id} changes geometry")
            failed = True

        descriptor = node.displayable
        expression_source = node.expression
        if descriptor is None and expression_source is not None:
            literal = _literal_text(expression_source)
            if literal is None:
                diagnostics.append(f"screen node {node.node_id} has a dynamic add expression")
                failed = True
                continue
            descriptor = DisplayableDescriptor(kind="image", value=literal)

        if descriptor is None:
            diagnostics.append(f"screen node {node.node_id} has no displayable")
            failed = True
            continue
        if descriptor.kind not in _ACCEPTED_DESCRIPTOR_KINDS:
            diagnostics.append(
                f"screen node {node.node_id} uses opaque displayable kind {descriptor.kind!r}"
            )
            failed = True
            continue
        if descriptor.kind == "null":
            continue
        if _has_flag(descriptor.metadata, _GEOMETRY_KEYS):
            diagnostics.append(f"screen node {node.node_id} displayable changes geometry")
            failed = True
        if _has_flag(descriptor.metadata, _INTERACTION_KEYS):
            diagnostics.append(f"screen node {node.node_id} displayable is interactive")
            failed = True

        image = next(
            (item for item in manifest.images if item.name == descriptor.value),
            None,
        )
        image_id: str | None = None
        raw_source: str
        if image is not None:
            image_id = image.name
            if not image.asset_paths:
                diagnostics.append(f"image {image.name!r} has no asset path")
                failed = True
                continue
            raw_source = image.asset_paths[0]
        else:
            raw_source = descriptor.value
        try:
            source = _normalize_source(raw_source, label="screen source")
        except ValueError as exc:
            diagnostics.append(f"unsafe screen source {raw_source!r}: {exc}")
            failed = True
            continue

        if image_id is None and source not in screen_sources and source not in manifest.game.asset_hashes:
            diagnostics.append(f"screen source is not manifest-proven: {source}")
            failed = True
            continue

        size = _size_for(image, descriptor)
        if size is not None:
            sizes.append(size)
        layers.append(
            RecipeLayer(
                path=source,
                pos=(0.0, 0.0),
                crop=None,
                alpha=1.0,
                blend=None,
                image_id=image_id,
                layer_id=node.node_id,
            )
        )
        provenance.append(_provenance(node, source))

    if not layers and not failed:
        diagnostics.append(f"screen {screen_name} has no literal add displayables")
        failed = True

    guards["literal_adds"] = not failed and bool(layers)
    guards["no_dynamic_expressions"] = not failed
    guards["no_interaction"] = not any(
        "interaction" in reason or "dependencies" in reason for reason in diagnostics
    )
    guards["no_geometry"] = not any("geometry" in reason for reason in diagnostics)
    guards["sources_proven"] = not failed
    guards["source_hashes_valid"] = bool(layers) and all(
        layer.path in manifest.game.asset_hashes for layer in layers
    )
    guards["same_size"] = bool(sizes) and len(set(sizes)) == 1
    guards["canvas_known"] = guards["same_size"] is True
    guards["source_provenance"] = tuple(provenance)
    guards["pillow_exact"] = all(
        bool(guards[name])
        for name in (
            "literal_adds",
            "no_dynamic_expressions",
            "no_interaction",
            "no_geometry",
            "sources_proven",
            "source_hashes_valid",
            "same_size",
        )
    )
    final_reasons = tuple(diagnostics)
    guards["reasons"] = final_reasons
    return ResolutionResult(
        layers=tuple(layers),
        size=sizes[0] if guards["same_size"] is True else None,
        guards=guards,
        diagnostics=final_reasons,
        renderer="pillow" if guards["pillow_exact"] is True else "unresolved",
    )


__all__ = ["resolve_screen"]
