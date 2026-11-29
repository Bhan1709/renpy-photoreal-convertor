"""Premultiplied-alpha compositing used by the Pillow producer path.

Sources are decoded to premultiplied RGBA, composited in premultiplied space,
and un-premultiplied only when encoding the final PNG.  Straight-alpha
``alpha_composite`` is deliberately never used here.

The rounding is an exact contract with the Ren'Py GL texture path: source
colours are premultiplied with ``(c * a + 127) // 255`` and un-premultiplied
with ``(c * 255) // a``.  Changing either formula breaks strict pixel proofs.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from PIL import Image

from ..errors import RenderError

PREMULTIPLIED_PIPELINE_VERSION = 1


def to_premultiplied(image: Image.Image) -> Image.Image:
    """Return a new RGBA image whose colour channels are premultiplied."""

    rgba = image.convert("RGBA")
    pixels = np.asarray(rgba, dtype=np.uint16)
    alpha = pixels[:, :, 3:4]
    premultiplied = pixels.copy()
    premultiplied[:, :, :3] = (pixels[:, :, :3] * alpha + 127) // 255
    return Image.fromarray(premultiplied.astype(np.uint8), "RGBA")


def from_premultiplied(image: Image.Image) -> Image.Image:
    """Return a straight-alpha RGBA copy, un-premultiplying once on export."""

    pixels = np.asarray(image.convert("RGBA"), dtype=np.uint16)
    alpha = pixels[:, :, 3:4]
    straight = pixels.copy()
    safe_alpha = np.where(alpha == 0, 1, alpha)
    straight[:, :, :3] = np.minimum(
        255,
        (pixels[:, :, :3] * 255) // safe_alpha,
    )
    straight[:, :, :3] = np.where(alpha == 0, 0, straight[:, :, :3])
    return Image.fromarray(straight.astype(np.uint8), "RGBA")


def composite_premultiplied(
    layers: Sequence[Image.Image],
    size: tuple[int, int] | None = None,
) -> Image.Image:
    """Composite premultiplied layers bottom-to-top into a premultiplied canvas.

    Inputs must already be premultiplied with :func:`to_premultiplied`; the
    function never applies a second premultiplication.

    ``size`` is the canvas size.  A layered image is composited by Ren'Py on
    a canvas that is the largest selected layer, with every layer drawn at the
    canvas origin, so a layer smaller than the canvas is composited over the
    matching corner and leaves the rest of the canvas untouched.
    """

    ordered = tuple(layers)
    if not ordered:
        raise RenderError("premultiplied composite requires at least one layer")
    if size is None:
        canvas_size = (ordered[0].width, ordered[0].height)
    else:
        canvas_size = (int(size[0]), int(size[1]))
    if canvas_size[0] <= 0 or canvas_size[1] <= 0:
        raise RenderError("premultiplied composite has an invalid canvas size")
    canvas = np.zeros((canvas_size[1], canvas_size[0], 4), dtype=np.uint16)
    for layer in ordered:
        if layer.width > canvas_size[0] or layer.height > canvas_size[1]:
            raise RenderError("premultiplied composite layer exceeds the canvas")
        source = np.asarray(layer.convert("RGBA"), dtype=np.uint16)
        source_alpha = source[:, :, 3:4]
        inverse = 255 - source_alpha
        scaled = (canvas[: layer.height, : layer.width] * inverse) // 255
        canvas[: layer.height, : layer.width] = source + scaled
        canvas = np.clip(canvas, 0, 255).astype(np.uint16)
    return Image.fromarray(canvas.astype(np.uint8), "RGBA")


__all__ = [
    "PREMULTIPLIED_PIPELINE_VERSION",
    "composite_premultiplied",
    "from_premultiplied",
    "to_premultiplied",
]
