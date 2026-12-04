"""Data models for composite discovery, rendering, and manifests."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

ImageKind = Literal[
    "layeredimage",
    "composite",
    "conditionswitch",
    "dynamicdisplayable",
    "side",
    "atl",
    "simple",
    "unknown",
]


@dataclass(frozen=True)
class ComponentRef:
    source: str
    kind: Literal["file", "image", "displayable", "expression", "color", "unknown"] = "unknown"
    layer: str | None = None
    group: str | None = None
    attribute: str | None = None
    condition: str | None = None
    transform: str | None = None
    x: int = 0
    y: int = 0
    # Ren'Py anchor: float = fraction of THIS component's size, int = pixels.
    # The renderer subtracts it after decoding (the engine's place():
    # x = compute_raw(xpos, room) + xoffset - compute_raw(xanchor, child_w)).
    xanchor: float | None = None
    yanchor: float | None = None
    zorder: int = 0
    flip_x: bool = False
    flip_y: bool = False
    alpha: float | None = None
    zoom: float | None = None
    # Non-uniform zoom: `yzoom 2` must not double the width. None = uniform.
    zoom_y: float | None = None
    crop: tuple[int, int, int, int] | None = None  # (x, y, w, h) source rect


@dataclass
class ImageDef:
    name: str
    kind: ImageKind
    source_file: str
    line: int
    raw: str = ""
    components: list[ComponentRef] = field(default_factory=list)
    attributes: list[str] = field(default_factory=list)
    groups: list[str] = field(default_factory=list)
    conditions: list[str] = field(default_factory=list)
    variants: list[dict[str, Any]] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class CharacterDef:
    variable: str
    display_name: str
    image_tag: str | None
    source_file: str
    line: int
    aliases: set[str] = field(default_factory=set)
    speaker_variables: set[str] = field(default_factory=set)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class CompositeUsage:
    composite_name: str
    source_file: str
    line: int
    statement: str
    speaker: str | None = None
    context: str | None = None


@dataclass
class CompositeRecord:
    name: str
    kind: ImageKind
    source_file: str
    line: int
    output_path: str | None = None
    components: list[dict[str, Any]] = field(default_factory=list)
    usages: list[dict[str, Any]] = field(default_factory=list)
    character: str | None = None
    status: Literal["pending", "rendered", "skipped", "error", "filtered"] = "pending"
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
