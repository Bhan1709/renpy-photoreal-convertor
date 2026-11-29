"""Tier 1 host compositor for resolved static raster stacks.

The runtime probe resolves the exact layer stack inside Ren'Py and hashes it
before any pixel is rendered.  This module turns that stack into pixels on the
host.  It supports integer offsets, crops, alpha, and integer zoom, and uses
premultiplied float arithmetic by default to avoid dark halos around
semi-transparent sprite edges.  The ``proof_exact`` policy reproduces the
runtime's software blitter bit-for-bit when a caller needs proof equality.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from PIL import Image

from ..errors import RenderError
from ..runtime_manifest.schema import RecipeLayer
from .pygame_blend import composite_pygame

PREMULTIPLIED_TIER_VERSION = 3


@dataclass(frozen=True)
class HostLayer:
    """One decoded source and its resolved static geometry."""

    image: Image.Image
    layer: RecipeLayer


def _integer(value: float, label: str) -> int:
    rounded = round(float(value))
    if abs(float(value) - rounded) > 1e-6:
        raise RenderError(f"{label} is not an integer offset: {value!r}")
    return int(rounded)


def _prepare(layer: HostLayer, *, proof_exact: bool) -> Image.Image:
    source = layer.image.convert("RGBA")
    crop = layer.layer.crop
    if crop is not None:
        left, top, right, bottom = crop
        if right <= left or bottom <= top:
            raise RenderError("recipe layer has an empty crop")
        source = source.crop(crop)
    zoom = layer.layer.zoom
    if proof_exact and zoom != 1.0:
        raise RenderError("proof-exact rendering only supports zoom=1")
    if zoom <= 0 or abs(zoom - round(zoom)) > 1e-6:
        raise RenderError(f"unsupported non-integer zoom: {zoom!r}")
    zoomed = int(zoom)
    if zoomed != 1:
        resample = getattr(Image, "Resampling", Image).NEAREST
        source = source.resize(
            (source.width * zoomed, source.height * zoomed), resample=resample
        )
    if not 0.0 <= layer.layer.alpha <= 1.0:
        raise RenderError(f"unsupported layer alpha: {layer.layer.alpha!r}")
    if layer.layer.alpha != 1.0:
        alpha = source.getchannel("A").point(
            lambda value: int(value * layer.layer.alpha)
        )
        source.putalpha(alpha)
    return source


def _blend_premultiplied(
    canvas: np.ndarray,
    source: np.ndarray,
    x: int,
    y: int,
) -> np.ndarray:
    """Blend one source array onto a premultiplied float32 canvas."""

    height, width = source.shape[:2]
    region = canvas[y : y + height, x : x + width]
    source_alpha = source[:, :, 3:4] / 255.0
    source_premultiplied = source[:, :, :3] * source_alpha
    canvas_alpha = region[:, :, 3:4] / 255.0
    combined_alpha = source_alpha + canvas_alpha * (1.0 - source_alpha)
    combined_premultiplied = source_premultiplied + region[:, :, :3] * (
        1.0 - source_alpha
    )
    region[:, :, :3] = np.clip(combined_premultiplied, 0.0, 255.0)
    region[:, :, 3:4] = np.clip(combined_alpha * 255.0, 0.0, 255.0)
    return canvas


def composite_host(
    layers: Sequence[HostLayer],
    size: tuple[int, int],
    *,
    blend_policy: str = "premultiplied",
) -> Image.Image:
    """Composite decoded layers at their resolved offsets onto ``size``."""

    if not layers:
        raise RenderError("host composite requires at least one layer")
    width, height = int(size[0]), int(size[1])
    if width <= 0 or height <= 0:
        raise RenderError("host composite has an invalid canvas size")
    proof_exact = blend_policy == "proof_exact"
    if blend_policy not in ("premultiplied", "proof_exact"):
        raise RenderError(f"unknown blend policy: {blend_policy!r}")

    prepared = [(layer, _prepare(layer, proof_exact=proof_exact)) for layer in layers]
    for layer, source in prepared:
        x = _integer(layer.layer.pos[0], "recipe layer x")
        y = _integer(layer.layer.pos[1], "recipe layer y")
        if x < 0 or y < 0 or x + source.width > width or y + source.height > height:
            raise RenderError("recipe layer does not fit on the proven canvas")
        if layer.layer.blend not in (None, "normal"):
            raise RenderError(f"unsupported layer blend: {layer.layer.blend!r}")
        if layer.layer.matrixcolor is not None:
            raise RenderError(
                f"unsupported layer matrixcolor: {layer.layer.matrixcolor!r}"
            )

    if proof_exact:
        canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        for layer, source in prepared:
            x = _integer(layer.layer.pos[0], "recipe layer x")
            y = _integer(layer.layer.pos[1], "recipe layer y")
            region = canvas.crop((x, y, x + source.width, y + source.height))
            merged = composite_pygame([source], size=region.size)
            canvas.paste(merged, (x, y))
        return canvas

    canvas_array = np.zeros((height, width, 4), dtype=np.float32)
    for layer, source in prepared:
        x = _integer(layer.layer.pos[0], "recipe layer x")
        y = _integer(layer.layer.pos[1], "recipe layer y")
        source_array = np.asarray(source, dtype=np.float32)
        canvas_array = _blend_premultiplied(canvas_array, source_array, x, y)
    straight = np.zeros_like(canvas_array)
    alpha = canvas_array[:, :, 3:4]
    safe_alpha = np.where(alpha <= 0.0, 1.0, alpha)
    straight[:, :, :3] = np.clip(
        canvas_array[:, :, :3] * 255.0 / safe_alpha, 0.0, 255.0
    )
    straight[:, :, 3:4] = alpha
    return Image.fromarray(np.rint(straight).astype(np.uint8), "RGBA")


__all__ = [
    "PREMULTIPLIED_TIER_VERSION",
    "HostLayer",
    "composite_host",
]
