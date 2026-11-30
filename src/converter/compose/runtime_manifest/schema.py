"""Immutable schema for the runtime-derived compose manifest.

This is the only wire contract between the Ren'Py probe, host renderer, review,
and apply.  It intentionally has no compatibility fields: a manifest that does
not validate against this schema is rejected.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal, cast

from ...utility.immutability import JsonValue

Compositor = Literal["layeredimage", "screen", "expression", "passthrough"]
Renderer = Literal["pillow", "renpy", "unresolved"]
CharacterStatus = Literal["runtime", "curated", "ambiguous", "unbound"]
CharacterAliasKind = Literal[
    "store_variable",
    "namespaced_variable",
    "image_tag",
    "display_name",
    "curated",
]
SpeakerResolution = Literal["character", "quoted_name", "expression", "narration"]

_COMPOSITORS = frozenset({"layeredimage", "screen", "expression", "passthrough"})
_RENDERERS = frozenset({"pillow", "renpy", "unresolved"})
_CHARACTER_STATUSES = frozenset({"runtime", "curated", "ambiguous", "unbound"})
_CHARACTER_ALIAS_KINDS = frozenset(
    {
        "store_variable",
        "namespaced_variable",
        "image_tag",
        "display_name",
        "curated",
    }
)
_SPEAKER_RESOLUTIONS = frozenset(
    {"character", "quoted_name", "expression", "narration"}
)
_DISPLAYABLE_KINDS = frozenset(
    {"image", "image_name", "null", "displayable", "unknown"}
)


def _require_mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{label} must be an object")
    if not all(isinstance(key, str) for key in value):
        raise TypeError(f"{label} keys must be strings")
    return cast(Mapping[str, object], value)


def _require_str(value: object, label: str, *, nonempty: bool = True) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string")
    if nonempty and not value.strip():
        raise ValueError(f"{label} cannot be empty")
    return value


def _optional_str(value: object, label: str) -> str | None:
    if value is None:
        return None
    return _require_str(value, label, nonempty=False)


def _require_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    return value


def _optional_int(value: object, label: str) -> int | None:
    if value is None:
        return None
    return _require_int(value, label)


def _optional_size(value: object, label: str) -> tuple[int, int] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise TypeError(f"{label} must be a two-item array")
    width = _require_int(value[0], f"{label} width")
    height = _require_int(value[1], f"{label} height")
    if width < 0 or height < 0:
        raise ValueError(f"{label} cannot be negative")
    return width, height


def _size_mapping(value: object, label: str) -> Mapping[str, tuple[int, int]]:
    if value is None:
        return MappingProxyType({})
    raw = _require_mapping(value, label)
    result: dict[str, tuple[int, int]] = {}
    for key, item in raw.items():
        name = _require_str(key, f"{label} key", nonempty=False)
        size = _optional_size(item, f"{label}[{name!r}]")
        if size is None:
            raise TypeError(f"{label}[{name!r}] must be a two-item array")
        result[name] = size
    return MappingProxyType(result)


def _require_bool(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{label} must be a boolean")
    return value


def _require_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be a number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{label} must be finite")
    return result


def _require_tuple_str(
    value: object,
    label: str,
    *,
    nonempty: bool = False,
) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{label} must be a list of strings")
    result = tuple(_require_str(item, f"{label} entry") for item in value)
    if nonempty and not result:
        raise ValueError(f"{label} cannot be empty")
    return result


def _require_compositor(value: object, label: str) -> Compositor:
    raw = _require_str(value, label)
    if raw not in _COMPOSITORS:
        raise ValueError(f"unknown compositor {raw!r} in {label}")
    return cast(Compositor, raw)


def _require_renderer(value: object, label: str) -> Renderer:
    raw = _require_str(value, label)
    if raw not in _RENDERERS:
        raise ValueError(f"unknown renderer {raw!r} in {label}")
    return cast(Renderer, raw)


def _require_choice(value: object, choices: frozenset[str], label: str) -> str:
    raw = _require_str(value, label)
    if raw not in choices:
        raise ValueError(f"unknown {label}: {raw!r}")
    return raw


def _freeze_json(value: object, label: str) -> JsonValue:
    if value is None or isinstance(value, (str, bool)):
        return cast(JsonValue, value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{label} must be finite")
        return value
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json(item, f"{label} entry") for item in value)
    if isinstance(value, Mapping):
        data = _require_mapping(value, label)
        return {
            key: _freeze_json(item, f"{label}.{key}") for key, item in data.items()
        }
    raise TypeError(f"{label} is not JSON-compatible")


def _freeze_json_mapping(value: object, label: str) -> Mapping[str, JsonValue]:
    data = _require_mapping(value, label)
    return MappingProxyType(
        {
            key: _freeze_json(item, f"{label}.{key}") for key, item in data.items()
        }
    )


def _freeze_str_mapping(value: object, label: str) -> Mapping[str, str]:
    data = _require_mapping(value, label)
    return MappingProxyType(
        {
            key: _require_str(item, f"{label}.{key}")
            for key, item in data.items()
        }
    )


def _freeze_tuple_mapping(value: object, label: str) -> Mapping[str, tuple[str, ...]]:
    data = _require_mapping(value, label)
    return MappingProxyType(
        {
            key: _require_tuple_str(item, f"{label}.{key}")
            for key, item in data.items()
        }
    )


def _canonical_hash(payload: object) -> str:
    encoded = json.dumps(
        _freeze_json(payload, "payload"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class RuntimeInfo:
    version: str
    executable: str
    runtime_hashes: Mapping[str, str] = field(default_factory=dict)
    capabilities: Mapping[str, JsonValue] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: object) -> RuntimeInfo:
        raw = _require_mapping(data, "runtime")
        return cls(
            version=_require_str(raw.get("version"), "runtime.version"),
            executable=_require_str(raw.get("executable"), "runtime.executable"),
            runtime_hashes=_freeze_str_mapping(
                raw.get("runtime_hashes", {}), "runtime.runtime_hashes"
            ),
            capabilities=_freeze_json_mapping(
                raw.get("capabilities", {}), "runtime.capabilities"
            ),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "version": self.version,
            "executable": self.executable,
            "runtime_hashes": dict(self.runtime_hashes),
            "capabilities": dict(self.capabilities),
        }


@dataclass(frozen=True)
class GameInfo:
    root: str
    game_dir: str
    script_hashes: Mapping[str, str] = field(default_factory=dict)
    asset_hashes: Mapping[str, str] = field(default_factory=dict)
    active_script_set: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: object) -> GameInfo:
        raw = _require_mapping(data, "game")
        return cls(
            root=_require_str(raw.get("root"), "game.root", nonempty=False),
            game_dir=_require_str(
                raw.get("game_dir"), "game.game_dir", nonempty=False
            ),
            script_hashes=_freeze_str_mapping(
                raw.get("script_hashes", {}), "game.script_hashes"
            ),
            asset_hashes=_freeze_str_mapping(
                raw.get("asset_hashes", {}), "game.asset_hashes"
            ),
            active_script_set=_require_tuple_str(
                raw.get("active_script_set", []), "game.active_script_set"
            ),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "root": self.root,
            "game_dir": self.game_dir,
            "script_hashes": dict(self.script_hashes),
            "asset_hashes": dict(self.asset_hashes),
            "active_script_set": tuple(self.active_script_set),
        }


@dataclass(frozen=True)
class DisplayableDescriptor:
    kind: str
    value: str = ""
    identity: str = ""
    size: tuple[int, int] | None = None
    class_name: str = ""
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: object) -> DisplayableDescriptor:
        raw = _require_mapping(data, "displayable descriptor")
        kind = _require_str(raw.get("kind"), "displayable descriptor kind")
        if kind not in _DISPLAYABLE_KINDS:
            raise ValueError(f"unknown displayable kind {kind!r}")
        raw_size = raw.get("size")
        size: tuple[int, int] | None = None
        if raw_size is not None:
            if not isinstance(raw_size, (list, tuple)) or len(raw_size) != 2:
                raise TypeError("displayable size must contain two integers")
            size = (
                _require_int(raw_size[0], "displayable width"),
                _require_int(raw_size[1], "displayable height"),
            )
        return cls(
            kind=kind,
            value=_require_str(
                raw.get("value", ""), "displayable value", nonempty=False
            ),
            identity=_require_str(
                raw.get("identity", ""), "displayable identity", nonempty=False
            ),
            size=size,
            class_name=_require_str(
                raw.get("class_name", ""), "displayable class_name", nonempty=False
            ),
            metadata=_freeze_json_mapping(
                raw.get("metadata", {}), "displayable metadata"
            ),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "kind": self.kind,
            "value": self.value,
            "identity": self.identity,
            "size": None if self.size is None else tuple(self.size),
            "class_name": self.class_name,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ConditionDefinition:
    condition: str | None
    image: DisplayableDescriptor
    if_all: tuple[str, ...] = ()
    if_any: tuple[str, ...] = ()
    if_not: tuple[str, ...] = ()
    at: tuple[str, ...] = ()
    transform_args: Mapping[str, JsonValue] = field(default_factory=dict)
    group_args: Mapping[str, JsonValue] = field(default_factory=dict)
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: object) -> ConditionDefinition:
        raw = _require_mapping(data, "condition definition")
        return cls(
            condition=_optional_str(raw.get("condition"), "condition text"),
            image=DisplayableDescriptor.from_dict(raw.get("image")),
            if_all=_require_tuple_str(raw.get("if_all", []), "condition if_all"),
            if_any=_require_tuple_str(raw.get("if_any", []), "condition if_any"),
            if_not=_require_tuple_str(raw.get("if_not", []), "condition if_not"),
            at=_require_tuple_str(raw.get("at", []), "condition at"),
            transform_args=_freeze_json_mapping(
                raw.get("transform_args", {}), "condition transform_args"
            ),
            group_args=_freeze_json_mapping(
                raw.get("group_args", {}), "condition group_args"
            ),
            metadata=_freeze_json_mapping(raw.get("metadata", {}), "condition metadata"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "condition": self.condition,
            "image": self.image.to_dict(),
            "if_all": tuple(self.if_all),
            "if_any": tuple(self.if_any),
            "if_not": tuple(self.if_not),
            "at": tuple(self.at),
            "transform_args": dict(self.transform_args),
            "group_args": dict(self.group_args),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class LayerDefinition:
    layer_id: str
    layer_type: str
    source: str | None = None
    group: str | None = None
    attribute: str | None = None
    raw_attribute: str | None = None
    variant: str | None = None
    default: bool = False
    conditions: tuple[ConditionDefinition, ...] = ()
    defaults: tuple[str, ...] = ()
    banned: tuple[str, ...] = ()
    attribute_function: str | None = None
    at: tuple[str, ...] = ()
    transform_args: Mapping[str, JsonValue] = field(default_factory=dict)
    group_args: Mapping[str, JsonValue] = field(default_factory=dict)
    fixed_args: Mapping[str, JsonValue] = field(default_factory=dict)
    if_all: tuple[str, ...] = ()
    if_any: tuple[str, ...] = ()
    if_not: tuple[str, ...] = ()
    size: tuple[int, int] | None = None
    source_file: str | None = None
    source_line: int | None = None
    identity: str = ""
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: object) -> LayerDefinition:
        raw = _require_mapping(data, "layer definition")
        raw_size = raw.get("size")
        size: tuple[int, int] | None = None
        if raw_size is not None:
            if not isinstance(raw_size, (list, tuple)) or len(raw_size) != 2:
                raise TypeError("layer size must contain two integers")
            size = (
                _require_int(raw_size[0], "layer width"),
                _require_int(raw_size[1], "layer height"),
            )
        return cls(
            layer_id=_require_str(raw.get("layer_id"), "layer layer_id"),
            layer_type=_require_str(raw.get("layer_type", "unknown"), "layer type"),
            source=_optional_str(raw.get("source"), "layer source"),
            group=_optional_str(raw.get("group"), "layer group"),
            attribute=_optional_str(raw.get("attribute"), "layer attribute"),
            raw_attribute=_optional_str(raw.get("raw_attribute"), "layer raw_attribute"),
            variant=_optional_str(raw.get("variant"), "layer variant"),
            default=_require_bool(raw.get("default", False), "layer default"),
            conditions=tuple(
                ConditionDefinition.from_dict(item)
                for item in cast(Sequence[object], raw.get("conditions", []))
            ),
            defaults=_require_tuple_str(raw.get("defaults", []), "layer defaults"),
            banned=_require_tuple_str(raw.get("banned", []), "layer banned"),
            attribute_function=_optional_str(
                raw.get("attribute_function"), "layer attribute_function"
            ),
            at=_require_tuple_str(raw.get("at", []), "layer at"),
            transform_args=_freeze_json_mapping(
                raw.get("transform_args", {}), "layer transform_args"
            ),
            group_args=_freeze_json_mapping(
                raw.get("group_args", {}), "layer group_args"
            ),
            fixed_args=_freeze_json_mapping(
                raw.get("fixed_args", {}), "layer fixed_args"
            ),
            if_all=_require_tuple_str(raw.get("if_all", []), "layer if_all"),
            if_any=_require_tuple_str(raw.get("if_any", []), "layer if_any"),
            if_not=_require_tuple_str(raw.get("if_not", []), "layer if_not"),
            size=size,
            source_file=_optional_str(raw.get("source_file"), "layer source_file"),
            source_line=_optional_int(raw.get("source_line"), "layer source_line"),
            identity=_require_str(
                raw.get("identity", ""), "layer identity", nonempty=False
            ),
            metadata=_freeze_json_mapping(raw.get("metadata", {}), "layer metadata"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "layer_id": self.layer_id,
            "layer_type": self.layer_type,
            "source": self.source,
            "group": self.group,
            "attribute": self.attribute,
            "raw_attribute": self.raw_attribute,
            "variant": self.variant,
            "default": self.default,
            "conditions": tuple(condition.to_dict() for condition in self.conditions),
            "defaults": tuple(self.defaults),
            "banned": tuple(self.banned),
            "attribute_function": self.attribute_function,
            "at": tuple(self.at),
            "transform_args": dict(self.transform_args),
            "group_args": dict(self.group_args),
            "fixed_args": dict(self.fixed_args),
            "if_all": tuple(self.if_all),
            "if_any": tuple(self.if_any),
            "if_not": tuple(self.if_not),
            "size": None if self.size is None else tuple(self.size),
            "source_file": self.source_file,
            "source_line": self.source_line,
            "identity": self.identity,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ImageDefinition:
    name: str
    kind: Compositor
    class_name: str = ""
    source_file: str | None = None
    source_line: int | None = None
    attributes: tuple[str, ...] = ()
    groups: tuple[str, ...] = ()
    layers: tuple[LayerDefinition, ...] = ()
    asset_paths: tuple[str, ...] = ()
    attribute_to_groups: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    group_to_attributes: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    at: tuple[str, ...] = ()
    transform_args: Mapping[str, JsonValue] = field(default_factory=dict)
    fixed_args: Mapping[str, JsonValue] = field(default_factory=dict)
    offer_screen: bool | None = None
    image_format: str | None = None
    format_function: str | None = None
    attribute_function: str | None = None
    identity: str = ""
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: object) -> ImageDefinition:
        raw = _require_mapping(data, "image definition")
        groups = _freeze_tuple_mapping(
            raw.get("attribute_to_groups", {}), "image attribute_to_groups"
        )
        by_group = _freeze_tuple_mapping(
            raw.get("group_to_attributes", {}), "image group_to_attributes"
        )
        offer_screen = raw.get("offer_screen")
        if offer_screen is not None and not isinstance(offer_screen, bool):
            raise TypeError("image offer_screen must be a boolean or null")
        return cls(
            name=_require_str(raw.get("name"), "image name"),
            kind=_require_compositor(raw.get("kind"), "image kind"),
            class_name=_require_str(
                raw.get("class_name", ""), "image class_name", nonempty=False
            ),
            source_file=_optional_str(raw.get("source_file"), "image source_file"),
            source_line=_optional_int(raw.get("source_line"), "image source_line"),
            attributes=_require_tuple_str(raw.get("attributes", []), "image attributes"),
            groups=_require_tuple_str(raw.get("groups", []), "image groups"),
            layers=tuple(
                LayerDefinition.from_dict(item)
                for item in cast(Sequence[object], raw.get("layers", []))
            ),
            asset_paths=_require_tuple_str(
                raw.get("asset_paths", []), "image asset_paths"
            ),
            attribute_to_groups=groups,
            group_to_attributes=by_group,
            at=_require_tuple_str(raw.get("at", []), "image at"),
            transform_args=_freeze_json_mapping(
                raw.get("transform_args", {}), "image transform_args"
            ),
            fixed_args=_freeze_json_mapping(
                raw.get("fixed_args", {}), "image fixed_args"
            ),
            offer_screen=cast(bool | None, offer_screen),
            image_format=_optional_str(raw.get("image_format"), "image image_format"),
            format_function=_optional_str(
                raw.get("format_function"), "image format_function"
            ),
            attribute_function=_optional_str(
                raw.get("attribute_function"), "image attribute_function"
            ),
            identity=_require_str(
                raw.get("identity", ""), "image identity", nonempty=False
            ),
            metadata=_freeze_json_mapping(raw.get("metadata", {}), "image metadata"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "name": self.name,
            "kind": self.kind,
            "class_name": self.class_name,
            "source_file": self.source_file,
            "source_line": self.source_line,
            "attributes": tuple(self.attributes),
            "groups": tuple(self.groups),
            "layers": tuple(layer.to_dict() for layer in self.layers),
            "asset_paths": tuple(self.asset_paths),
            "attribute_to_groups": {
                key: tuple(value) for key, value in self.attribute_to_groups.items()
            },
            "group_to_attributes": {
                key: tuple(value) for key, value in self.group_to_attributes.items()
            },
            "at": tuple(self.at),
            "transform_args": dict(self.transform_args),
            "fixed_args": dict(self.fixed_args),
            "offer_screen": self.offer_screen,
            "image_format": self.image_format,
            "format_function": self.format_function,
            "attribute_function": self.attribute_function,
            "identity": self.identity,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ScreenNodeDefinition:
    node_id: str
    kind: str
    source_file: str | None = None
    source_line: int | None = None
    displayable: DisplayableDescriptor | None = None
    expression: str | None = None
    dependencies: tuple[str, ...] = ()
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: object) -> ScreenNodeDefinition:
        raw = _require_mapping(data, "screen node")
        raw_displayable = raw.get("displayable")
        displayable = (
            None
            if raw_displayable is None
            else DisplayableDescriptor.from_dict(raw_displayable)
        )
        return cls(
            node_id=_require_str(raw.get("node_id"), "screen node_id"),
            kind=_require_str(raw.get("kind"), "screen node kind"),
            source_file=_optional_str(raw.get("source_file"), "screen node source_file"),
            source_line=_optional_int(raw.get("source_line"), "screen node source_line"),
            displayable=displayable,
            expression=_optional_str(raw.get("expression"), "screen node expression"),
            dependencies=_require_tuple_str(
                raw.get("dependencies", []), "screen node dependencies"
            ),
            metadata=_freeze_json_mapping(raw.get("metadata", {}), "screen node metadata"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "node_id": self.node_id,
            "kind": self.kind,
            "source_file": self.source_file,
            "source_line": self.source_line,
            "displayable": None if self.displayable is None else self.displayable.to_dict(),
            "expression": self.expression,
            "dependencies": tuple(self.dependencies),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ScreenDefinition:
    name: str
    source_file: str | None = None
    source_line: int | None = None
    arguments: tuple[str, ...] = ()
    add_count: int = 0
    displayables: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    nodes: tuple[ScreenNodeDefinition, ...] = ()
    identity: str = ""
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: object) -> ScreenDefinition:
        raw = _require_mapping(data, "screen definition")
        return cls(
            name=_require_str(raw.get("name"), "screen name"),
            source_file=_optional_str(raw.get("source_file"), "screen source_file"),
            source_line=_optional_int(raw.get("source_line"), "screen source_line"),
            arguments=_require_tuple_str(raw.get("arguments", []), "screen arguments"),
            add_count=_require_int(raw.get("add_count", 0), "screen add_count"),
            displayables=_require_tuple_str(
                raw.get("displayables", []), "screen displayables"
            ),
            dependencies=_require_tuple_str(
                raw.get("dependencies", []), "screen dependencies"
            ),
            nodes=tuple(
                ScreenNodeDefinition.from_dict(item)
                for item in cast(Sequence[object], raw.get("nodes", []))
            ),
            identity=_require_str(
                raw.get("identity", ""), "screen identity", nonempty=False
            ),
            metadata=_freeze_json_mapping(raw.get("metadata", {}), "screen metadata"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "name": self.name,
            "source_file": self.source_file,
            "source_line": self.source_line,
            "arguments": tuple(self.arguments),
            "add_count": self.add_count,
            "displayables": tuple(self.displayables),
            "dependencies": tuple(self.dependencies),
            "nodes": tuple(node.to_dict() for node in self.nodes),
            "identity": self.identity,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ProofRecord:
    proof_id: str
    candidate_id: str
    compositor: Compositor
    image_name: str
    attributes: tuple[str, ...] = ()
    store_projection: Mapping[str, JsonValue] = field(default_factory=dict)
    resolved_attributes: tuple[str, ...] = ()
    selected_layer_ids: tuple[str, ...] = ()
    selected_sources: tuple[str, ...] = ()
    displayable_identity: str = ""
    output_size: tuple[int, int] | None = None
    layer_sizes: Mapping[str, tuple[int, int]] = field(default_factory=dict)
    selection_resolved: bool = False
    stack_hash: str = ""
    resolved_stack: Mapping[str, JsonValue] = field(default_factory=dict)
    pixel_hash: str | None = None
    proof_image: str | None = None
    proof_sha256: str | None = None
    diagnostics: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: object) -> ProofRecord:
        raw = _require_mapping(data, "proof record")
        return cls(
            proof_id=_require_str(raw.get("proof_id"), "proof proof_id"),
            candidate_id=_require_str(raw.get("candidate_id"), "proof candidate_id"),
            compositor=_require_compositor(raw.get("compositor"), "proof compositor"),
            image_name=_require_str(raw.get("image_name"), "proof image_name"),
            attributes=_require_tuple_str(raw.get("attributes", []), "proof attributes"),
            store_projection=_freeze_json_mapping(
                raw.get("store_projection", {}), "proof store_projection"
            ),
            resolved_attributes=_require_tuple_str(
                raw.get("resolved_attributes", []), "proof resolved_attributes"
            ),
            selected_layer_ids=_require_tuple_str(
                raw.get("selected_layer_ids", []), "proof selected_layer_ids"
            ),
            selected_sources=_require_tuple_str(
                raw.get("selected_sources", []), "proof selected_sources"
            ),
            displayable_identity=_require_str(
                raw.get("displayable_identity", ""),
                "proof displayable_identity",
                nonempty=False,
            ),
            output_size=_optional_size(raw.get("output_size"), "proof output_size"),
            layer_sizes=_size_mapping(raw.get("layer_sizes", {}), "proof layer_sizes"),
            selection_resolved=bool(raw.get("selection_resolved", False)),
            stack_hash=_require_str(
                raw.get("stack_hash", ""), "proof stack_hash", nonempty=False
            ),
            resolved_stack=_freeze_json_mapping(
                raw.get("resolved_stack", {}), "proof resolved_stack"
            ),
            pixel_hash=_optional_str(raw.get("pixel_hash"), "proof pixel_hash"),
            proof_image=_optional_str(raw.get("proof_image"), "proof proof_image"),
            proof_sha256=_optional_str(raw.get("proof_sha256"), "proof proof_sha256"),
            diagnostics=_require_tuple_str(raw.get("diagnostics", []), "proof diagnostics"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "proof_id": self.proof_id,
            "candidate_id": self.candidate_id,
            "compositor": self.compositor,
            "image_name": self.image_name,
            "attributes": tuple(self.attributes),
            "store_projection": dict(self.store_projection),
            "resolved_attributes": tuple(self.resolved_attributes),
            "selected_layer_ids": tuple(self.selected_layer_ids),
            "selected_sources": tuple(self.selected_sources),
            "displayable_identity": self.displayable_identity,
            "output_size": self.output_size,
            "layer_sizes": {
                key: tuple(value) for key, value in self.layer_sizes.items()
            },
            "selection_resolved": self.selection_resolved,
            "stack_hash": self.stack_hash,
            "resolved_stack": dict(self.resolved_stack),
            "pixel_hash": self.pixel_hash,
            "proof_image": self.proof_image,
            "proof_sha256": self.proof_sha256,
            "diagnostics": tuple(self.diagnostics),
        }


@dataclass(frozen=True)
class UsageRecord:
    statement_id: str
    script: str
    line: int
    kind: str
    image_name: str | None = None
    tag: str | None = None
    attributes: tuple[str, ...] = ()
    layer: str | None = None
    zorder: int | None = None
    at_list: tuple[str, ...] = ()
    visible_tags: tuple[str, ...] = ()
    visible_stack: tuple[str, ...] = ()
    store_fingerprint: str = ""
    determinism_context: str = ""
    compositor: Compositor = "passthrough"
    proof_id: str | None = None
    character_ids: tuple[str, ...] = ()
    store: Mapping[str, JsonValue] = field(default_factory=dict)
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: object) -> UsageRecord:
        raw = _require_mapping(data, "usage")
        zorder = raw.get("zorder")
        return cls(
            statement_id=_require_str(raw.get("statement_id"), "usage statement_id"),
            script=_require_str(raw.get("script", ""), "usage script", nonempty=False),
            line=_require_int(raw.get("line", 0), "usage line"),
            kind=_require_str(raw.get("kind"), "usage kind"),
            image_name=_optional_str(raw.get("image_name"), "usage image_name"),
            tag=_optional_str(raw.get("tag"), "usage tag"),
            attributes=_require_tuple_str(raw.get("attributes", []), "usage attributes"),
            layer=_optional_str(raw.get("layer"), "usage layer"),
            zorder=None if zorder is None else _require_int(zorder, "usage zorder"),
            at_list=_require_tuple_str(raw.get("at_list", []), "usage at_list"),
            visible_tags=_require_tuple_str(
                raw.get("visible_tags", []), "usage visible_tags"
            ),
            visible_stack=_require_tuple_str(
                raw.get("visible_stack", []), "usage visible_stack"
            ),
            store_fingerprint=_require_str(
                raw.get("store_fingerprint", ""), "usage store_fingerprint", nonempty=False
            ),
            determinism_context=_require_str(
                raw.get("determinism_context", ""),
                "usage determinism_context",
                nonempty=False,
            ),
            compositor=_require_compositor(
                raw.get("compositor", "passthrough"), "usage compositor"
            ),
            proof_id=_optional_str(raw.get("proof_id"), "usage proof_id"),
            character_ids=_require_tuple_str(
                raw.get("character_ids", []), "usage character_ids"
            ),
            store=_freeze_json_mapping(raw.get("store", {}), "usage store"),
            metadata=_freeze_json_mapping(raw.get("metadata", {}), "usage metadata"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "statement_id": self.statement_id,
            "script": self.script,
            "line": self.line,
            "kind": self.kind,
            "image_name": self.image_name,
            "tag": self.tag,
            "attributes": tuple(self.attributes),
            "layer": self.layer,
            "zorder": self.zorder,
            "at_list": tuple(self.at_list),
            "visible_tags": tuple(self.visible_tags),
            "visible_stack": tuple(self.visible_stack),
            "store_fingerprint": self.store_fingerprint,
            "determinism_context": self.determinism_context,
            "compositor": self.compositor,
            "proof_id": self.proof_id,
            "character_ids": tuple(self.character_ids),
            "store": dict(self.store),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class RecipeLayer:
    path: str
    pos: tuple[float, float] = (0.0, 0.0)
    crop: tuple[int, int, int, int] | None = None
    alpha: float = 1.0
    zoom: float = 1.0
    matrixcolor: str | None = None
    blend: str | None = None
    image_id: str | None = None
    layer_id: str | None = None

    @classmethod
    def from_dict(cls, data: object) -> RecipeLayer:
        raw = _require_mapping(data, "recipe layer")
        raw_pos = raw.get("pos", [0, 0])
        if not isinstance(raw_pos, (list, tuple)) or len(raw_pos) != 2:
            raise TypeError("recipe layer pos must contain two numbers")
        pos = (
            _require_number(raw_pos[0], "recipe layer x"),
            _require_number(raw_pos[1], "recipe layer y"),
        )
        raw_crop = raw.get("crop")
        crop: tuple[int, int, int, int] | None = None
        if raw_crop is not None:
            if not isinstance(raw_crop, (list, tuple)) or len(raw_crop) != 4:
                raise TypeError("recipe layer crop must contain four integers")
            crop = (
                _require_int(raw_crop[0], "recipe crop left"),
                _require_int(raw_crop[1], "recipe crop top"),
                _require_int(raw_crop[2], "recipe crop right"),
                _require_int(raw_crop[3], "recipe crop bottom"),
            )
        return cls(
            path=_require_str(raw.get("path"), "recipe layer path"),
            pos=pos,
            crop=crop,
            alpha=_require_number(raw.get("alpha", 1), "recipe layer alpha"),
            zoom=_require_number(raw.get("zoom", 1), "recipe layer zoom"),
            matrixcolor=_optional_str(
                raw.get("matrixcolor"), "recipe layer matrixcolor"
            ),
            blend=_optional_str(raw.get("blend"), "recipe layer blend"),
            image_id=_optional_str(raw.get("image_id"), "recipe layer image_id"),
            layer_id=_optional_str(raw.get("layer_id"), "recipe layer layer_id"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "path": self.path,
            "pos": tuple(self.pos),
            "crop": None if self.crop is None else tuple(self.crop),
            "alpha": self.alpha,
            "zoom": self.zoom,
            "matrixcolor": self.matrixcolor,
            "blend": self.blend,
            "image_id": self.image_id,
            "layer_id": self.layer_id,
        }


@dataclass(frozen=True)
class RecipeRecord:
    recipe_id: str
    renderer: Renderer
    size: tuple[int, int]
    layers: tuple[RecipeLayer, ...]
    compositor: Compositor = "passthrough"
    image_name: str = ""
    declaration_name: str = ""
    usage_ids: tuple[str, ...] = ()
    proof_ids: tuple[str, ...] = ()
    source_hashes: Mapping[str, str] = field(default_factory=dict)
    guards: Mapping[str, JsonValue] = field(default_factory=dict)
    stack_hash: str = ""
    pixel_hash: str | None = None
    character_ids: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: object) -> RecipeRecord:
        raw = _require_mapping(data, "recipe")
        raw_size = raw.get("size")
        if not isinstance(raw_size, (list, tuple)) or len(raw_size) != 2:
            raise TypeError("recipe size must contain two integers")
        return cls(
            recipe_id=_require_str(raw.get("recipe_id"), "recipe recipe_id"),
            renderer=_require_renderer(raw.get("renderer"), "recipe renderer"),
            size=(
                _require_int(raw_size[0], "recipe width"),
                _require_int(raw_size[1], "recipe height"),
            ),
            layers=tuple(
                RecipeLayer.from_dict(item)
                for item in cast(Sequence[object], raw.get("layers", []))
            ),
            compositor=_require_compositor(
                raw.get("compositor", "passthrough"), "recipe compositor"
            ),
            image_name=_require_str(
                raw.get("image_name", ""), "recipe image_name", nonempty=False
            ),
            declaration_name=_require_str(
                raw.get("declaration_name", ""),
                "recipe declaration_name",
                nonempty=False,
            ),
            usage_ids=_require_tuple_str(raw.get("usage_ids", []), "recipe usage_ids"),
            proof_ids=_require_tuple_str(raw.get("proof_ids", []), "recipe proof_ids"),
            source_hashes=_freeze_str_mapping(
                raw.get("source_hashes", {}), "recipe source_hashes"
            ),
            guards=_freeze_json_mapping(raw.get("guards", {}), "recipe guards"),
            stack_hash=_require_str(
                raw.get("stack_hash", ""), "recipe stack_hash", nonempty=False
            ),
            pixel_hash=_optional_str(raw.get("pixel_hash"), "recipe pixel_hash"),
            character_ids=_require_tuple_str(
                raw.get("character_ids", []), "recipe character_ids"
            ),
            diagnostics=_require_tuple_str(raw.get("diagnostics", []), "recipe diagnostics"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "recipe_id": self.recipe_id,
            "renderer": self.renderer,
            "size": tuple(self.size),
            "layers": tuple(layer.to_dict() for layer in self.layers),
            "compositor": self.compositor,
            "image_name": self.image_name,
            "declaration_name": self.declaration_name,
            "usage_ids": tuple(self.usage_ids),
            "proof_ids": tuple(self.proof_ids),
            "source_hashes": dict(self.source_hashes),
            "guards": dict(self.guards),
            "stack_hash": self.stack_hash,
            "pixel_hash": self.pixel_hash,
            "character_ids": tuple(self.character_ids),
            "diagnostics": tuple(self.diagnostics),
        }

    @property
    def visual_hash(self) -> str:
        return _canonical_hash(
            {
                "size": tuple(self.size),
                "layers": tuple(layer.to_dict() for layer in self.layers),
            }
        )


@dataclass(frozen=True)
class CandidateRecord:
    candidate_id: str
    source: str
    compositor: Compositor
    image_name: str | None = None
    attributes: tuple[str, ...] = ()
    store_projection: Mapping[str, JsonValue] = field(default_factory=dict)
    proof_id: str | None = None
    proven: bool = False
    diagnostics: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: object) -> CandidateRecord:
        raw = _require_mapping(data, "candidate")
        return cls(
            candidate_id=_require_str(raw.get("candidate_id"), "candidate candidate_id"),
            source=_require_str(raw.get("source"), "candidate source"),
            compositor=_require_compositor(raw.get("compositor"), "candidate compositor"),
            image_name=_optional_str(raw.get("image_name"), "candidate image_name"),
            attributes=_require_tuple_str(raw.get("attributes", []), "candidate attributes"),
            store_projection=_freeze_json_mapping(
                raw.get("store_projection", {}), "candidate store_projection"
            ),
            proof_id=_optional_str(raw.get("proof_id"), "candidate proof_id"),
            proven=_require_bool(raw.get("proven", False), "candidate proven"),
            diagnostics=_require_tuple_str(raw.get("diagnostics", []), "candidate diagnostics"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "candidate_id": self.candidate_id,
            "source": self.source,
            "compositor": self.compositor,
            "image_name": self.image_name,
            "attributes": tuple(self.attributes),
            "store_projection": dict(self.store_projection),
            "proof_id": self.proof_id,
            "proven": self.proven,
            "diagnostics": tuple(self.diagnostics),
        }


@dataclass(frozen=True)
class RewriteRecord:
    statement_id: str
    image_name: str
    declaration_name: str
    recipe_id: str
    source_script: str = ""
    source_line: int = 0
    attributes: tuple[str, ...] = ()
    guard: str | None = None
    kind: str = "override"
    declaration_hash: str = ""
    character_ids: tuple[str, ...] = ()
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: object) -> RewriteRecord:
        raw = _require_mapping(data, "rewrite")
        return cls(
            statement_id=_require_str(raw.get("statement_id"), "rewrite statement_id"),
            image_name=_require_str(raw.get("image_name"), "rewrite image_name"),
            declaration_name=_require_str(
                raw.get("declaration_name"), "rewrite declaration_name"
            ),
            recipe_id=_require_str(raw.get("recipe_id"), "rewrite recipe_id"),
            source_script=_require_str(
                raw.get("source_script", ""), "rewrite source_script", nonempty=False
            ),
            source_line=_require_int(raw.get("source_line", 0), "rewrite source_line"),
            attributes=_require_tuple_str(raw.get("attributes", []), "rewrite attributes"),
            guard=_optional_str(raw.get("guard"), "rewrite guard"),
            kind=_require_str(raw.get("kind", "override"), "rewrite kind"),
            declaration_hash=_require_str(
                raw.get("declaration_hash", ""),
                "rewrite declaration_hash",
                nonempty=False,
            ),
            character_ids=_require_tuple_str(
                raw.get("character_ids", []), "rewrite character_ids"
            ),
            metadata=_freeze_json_mapping(raw.get("metadata", {}), "rewrite metadata"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "statement_id": self.statement_id,
            "image_name": self.image_name,
            "declaration_name": self.declaration_name,
            "recipe_id": self.recipe_id,
            "source_script": self.source_script,
            "source_line": self.source_line,
            "attributes": tuple(self.attributes),
            "guard": self.guard,
            "kind": self.kind,
            "declaration_hash": self.declaration_hash,
            "character_ids": tuple(self.character_ids),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class CharacterRecord:
    """A runtime-observed or curated character identity."""

    character_id: str
    slug: str
    display_name: str
    status: CharacterStatus
    aliases: tuple[str, ...] = ()
    image_tags: tuple[str, ...] = ()
    say_count: int = 0
    say_with_image_count: int = 0
    source_file: str = ""
    source_line: int = 0
    class_name: str = ""
    primary_alias: str = ""
    provenance: str = ""
    diagnostics: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: object) -> CharacterRecord:
        raw = _require_mapping(data, "character")
        status = _require_choice(
            raw.get("status"), _CHARACTER_STATUSES, "character status"
        )
        return cls(
            character_id=_require_str(raw.get("character_id"), "character id"),
            slug=_require_str(raw.get("slug"), "character slug"),
            display_name=_require_str(
                raw.get("display_name", ""), "character display_name", nonempty=False
            ),
            status=cast(CharacterStatus, status),
            aliases=_require_tuple_str(raw.get("aliases", []), "character aliases"),
            image_tags=_require_tuple_str(
                raw.get("image_tags", []), "character image_tags"
            ),
            say_count=_require_int(raw.get("say_count", 0), "character say_count"),
            say_with_image_count=_require_int(
                raw.get("say_with_image_count", 0), "character say_with_image_count"
            ),
            source_file=_require_str(
                raw.get("source_file", ""), "character source_file", nonempty=False
            ),
            source_line=_require_int(
                raw.get("source_line", 0), "character source_line"
            ),
            class_name=_require_str(
                raw.get("class_name", ""), "character class_name", nonempty=False
            ),
            primary_alias=_require_str(
                raw.get("primary_alias", ""), "character primary_alias", nonempty=False
            ),
            provenance=_require_str(
                raw.get("provenance", ""), "character provenance", nonempty=False
            ),
            diagnostics=_require_tuple_str(
                raw.get("diagnostics", []), "character diagnostics"
            ),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "character_id": self.character_id,
            "slug": self.slug,
            "display_name": self.display_name,
            "status": self.status,
            "aliases": tuple(self.aliases),
            "image_tags": tuple(self.image_tags),
            "say_count": self.say_count,
            "say_with_image_count": self.say_with_image_count,
            "source_file": self.source_file,
            "source_line": self.source_line,
            "class_name": self.class_name,
            "primary_alias": self.primary_alias,
            "provenance": self.provenance,
            "diagnostics": tuple(self.diagnostics),
        }


@dataclass(frozen=True)
class CharacterAliasRecord:
    """One runtime, syntactic, or curated alias to a character identity."""

    alias: str
    alias_kind: CharacterAliasKind
    character_id: str
    confidence: str
    source: str
    script: str = ""
    line: int = 0

    @classmethod
    def from_dict(cls, data: object) -> CharacterAliasRecord:
        raw = _require_mapping(data, "character alias")
        alias_kind = _require_choice(
            raw.get("alias_kind"), _CHARACTER_ALIAS_KINDS, "character alias kind"
        )
        return cls(
            alias=_require_str(raw.get("alias"), "character alias"),
            alias_kind=cast(CharacterAliasKind, alias_kind),
            character_id=_require_str(
                raw.get("character_id"), "character alias character_id"
            ),
            confidence=_require_str(
                raw.get("confidence"), "character alias confidence"
            ),
            source=_require_str(raw.get("source"), "character alias source"),
            script=_require_str(
                raw.get("script", ""), "character alias script", nonempty=False
            ),
            line=_require_int(raw.get("line", 0), "character alias line"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "alias": self.alias,
            "alias_kind": self.alias_kind,
            "character_id": self.character_id,
            "confidence": self.confidence,
            "source": self.source,
            "script": self.script,
            "line": self.line,
        }


@dataclass(frozen=True)
class SpeakerObservationRecord:
    """An aggregated say-statement speaker token with runtime provenance."""

    alias: str
    count: int
    script: str
    line: int
    resolution: SpeakerResolution
    matched_character_id: str | None = None
    say_with_image_count: int = 0

    @classmethod
    def from_dict(cls, data: object) -> SpeakerObservationRecord:
        raw = _require_mapping(data, "speaker observation")
        resolution = _require_choice(
            raw.get("resolution"), _SPEAKER_RESOLUTIONS, "speaker resolution"
        )
        return cls(
            alias=_require_str(raw.get("alias"), "speaker observation alias"),
            count=_require_int(raw.get("count"), "speaker observation count"),
            script=_require_str(
                raw.get("script", ""), "speaker observation script", nonempty=False
            ),
            line=_require_int(raw.get("line", 0), "speaker observation line"),
            resolution=cast(SpeakerResolution, resolution),
            matched_character_id=_optional_str(
                raw.get("matched_character_id"), "speaker observation character id"
            ),
            say_with_image_count=_require_int(
                raw.get("say_with_image_count", 0),
                "speaker observation say_with_image_count",
            ),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "alias": self.alias,
            "count": self.count,
            "script": self.script,
            "line": self.line,
            "resolution": self.resolution,
            "matched_character_id": self.matched_character_id,
            "say_with_image_count": self.say_with_image_count,
        }


@dataclass(frozen=True)
class RuntimeManifest:
    runtime: RuntimeInfo
    game: GameInfo
    probe_inputs: Mapping[str, JsonValue]
    determinism: Mapping[str, JsonValue]
    guards: Mapping[str, JsonValue]
    images: tuple[ImageDefinition, ...]
    screens: tuple[ScreenDefinition, ...]
    characters: tuple[CharacterRecord, ...]
    character_aliases: tuple[CharacterAliasRecord, ...]
    speaker_observations: tuple[SpeakerObservationRecord, ...]
    usages: tuple[UsageRecord, ...]
    candidates: tuple[CandidateRecord, ...]
    proofs: tuple[ProofRecord, ...]
    recipes: tuple[RecipeRecord, ...]
    rewrites: tuple[RewriteRecord, ...]
    diagnostics: tuple[str, ...]
    stats: Mapping[str, JsonValue]

    @classmethod
    def from_dict(cls, data: object) -> RuntimeManifest:
        raw = _require_mapping(data, "runtime manifest")
        return cls(
            runtime=RuntimeInfo.from_dict(raw.get("runtime")),
            game=GameInfo.from_dict(raw.get("game")),
            probe_inputs=_freeze_json_mapping(
                raw.get("probe_inputs", {}), "manifest probe inputs"
            ),
            determinism=_freeze_json_mapping(
                raw.get("determinism"), "manifest determinism"
            ),
            guards=_freeze_json_mapping(raw.get("guards"), "manifest guards"),
            images=tuple(
                ImageDefinition.from_dict(item)
                for item in cast(Sequence[object], raw.get("images", []))
            ),
            screens=tuple(
                ScreenDefinition.from_dict(item)
                for item in cast(Sequence[object], raw.get("screens", []))
            ),
            characters=tuple(
                CharacterRecord.from_dict(item)
                for item in cast(Sequence[object], raw.get("characters", []))
            ),
            character_aliases=tuple(
                CharacterAliasRecord.from_dict(item)
                for item in cast(Sequence[object], raw.get("character_aliases", []))
            ),
            speaker_observations=tuple(
                SpeakerObservationRecord.from_dict(item)
                for item in cast(Sequence[object], raw.get("speaker_observations", []))
            ),
            usages=tuple(
                UsageRecord.from_dict(item)
                for item in cast(Sequence[object], raw.get("usages", []))
            ),
            candidates=tuple(
                CandidateRecord.from_dict(item)
                for item in cast(Sequence[object], raw.get("candidates", []))
            ),
            proofs=tuple(
                ProofRecord.from_dict(item)
                for item in cast(Sequence[object], raw.get("proofs", []))
            ),
            recipes=tuple(
                RecipeRecord.from_dict(item)
                for item in cast(Sequence[object], raw.get("recipes", []))
            ),
            rewrites=tuple(
                RewriteRecord.from_dict(item)
                for item in cast(Sequence[object], raw.get("rewrites", []))
            ),
            diagnostics=_require_tuple_str(raw.get("diagnostics", []), "manifest diagnostics"),
            stats=_freeze_json_mapping(raw.get("stats", {}), "manifest stats"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "runtime": self.runtime.to_dict(),
            "game": self.game.to_dict(),
            "probe_inputs": dict(self.probe_inputs),
            "determinism": dict(self.determinism),
            "guards": dict(self.guards),
            "images": tuple(image.to_dict() for image in self.images),
            "screens": tuple(screen.to_dict() for screen in self.screens),
            "characters": tuple(character.to_dict() for character in self.characters),
            "character_aliases": tuple(
                alias.to_dict() for alias in self.character_aliases
            ),
            "speaker_observations": tuple(
                observation.to_dict() for observation in self.speaker_observations
            ),
            "usages": tuple(usage.to_dict() for usage in self.usages),
            "candidates": tuple(candidate.to_dict() for candidate in self.candidates),
            "proofs": tuple(proof.to_dict() for proof in self.proofs),
            "recipes": tuple(recipe.to_dict() for recipe in self.recipes),
            "rewrites": tuple(rewrite.to_dict() for rewrite in self.rewrites),
            "diagnostics": tuple(self.diagnostics),
            "stats": dict(self.stats),
        }


__all__ = [
    "CandidateRecord",
    "CharacterAliasRecord",
    "CharacterRecord",
    "ConditionDefinition",
    "DisplayableDescriptor",
    "GameInfo",
    "ImageDefinition",
    "LayerDefinition",
    "ProofRecord",
    "RecipeLayer",
    "RecipeRecord",
    "RewriteRecord",
    "RuntimeInfo",
    "RuntimeManifest",
    "ScreenDefinition",
    "ScreenNodeDefinition",
    "SpeakerObservationRecord",
    "UsageRecord",
    "canonical_hash",
]

# Public helper alias used by recipe and hash modules.
canonical_hash = _canonical_hash
