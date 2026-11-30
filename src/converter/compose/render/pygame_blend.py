"""Exact reproduction of the pygame alpha blit used by Ren'Py's software renderer.

Ren'Py's software renderer (``renpy.display.swdraw``) composites a layered
image by drawing every selected layer onto one canvas surface with
``pygame.Surface.blit``.  The generic pygame path uses the ``ALPHA_BLEND``
macro from pygame's ``src_c/surface.h``:

.. code-block:: c

    #define ALPHA_BLEND_COMP(sC, dC, sA) ((((sC - dC) * sA + sC) >> 8) + dC)

    #define ALPHA_BLEND(sR, sG, sB, sA, dR, dG, dB, dA)         \
        do {                                                    \
            if (dA)                                             \
            {                                                   \
                dR = ALPHA_BLEND_COMP(sR, dR, sA);              \
                ...                                             \
                dA = sA + dA - ((sA * dA) / 255);               \
            }                                                   \
            else                                                \
            {                                                   \
                dR = sR; dG = sG; dB = sB; dA = sA;            \
            }                                                   \
        } while (0)

The right shift is an arithmetic shift, so a negative intermediate rounds
towards negative infinity.  pygame's SSE2 path computes the same expression
with a non-negative intermediate, so both paths agree bit for bit.

The blend is *not* a premultiplied "over": the destination colour is not
scaled by the destination alpha, and a fully transparent destination takes
the source pixel unchanged.  Reproducing that arithmetic exactly is what
makes a host-rendered composite comparable to the runtime proof.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from PIL import Image

from ..errors import RenderError

BLEND_PIPELINE_VERSION = 3
"""Version of the host blend contract recorded in recipe guards."""


def _blend(source: np.ndarray, destination: np.ndarray) -> np.ndarray:
    """Blend one source layer over one destination region, pygame-style."""

    source_alpha = source[:, :, 3:4]
    destination_alpha = destination[:, :, 3:4]

    # ALPHA_BLEND_COMP: dC = (((sC - dC) * sA + sC) >> 8) + dC
    blended_rgb = (
        (
            ((source[:, :, :3] - destination[:, :, :3]) * source_alpha)
            + source[:, :, :3]
        )
        >> 8
    ) + destination[:, :, :3]

    # ALPHA_BLEND: dA = sA + dA - ((sA * dA) / 255)
    blended_alpha = (
        source_alpha + destination_alpha - (source_alpha * destination_alpha) // 255
    )

    result = np.empty_like(destination)
    result[:, :, :3] = blended_rgb
    result[:, :, 3:4] = blended_alpha

    # A fully transparent destination takes the source pixel unchanged.
    transparent = destination_alpha == 0
    if transparent.any():
        result = np.where(transparent, source, result)
    return np.clip(result, 0, 255)


def composite_pygame_at(
    layers: Sequence[Image.Image],
    offsets: Sequence[tuple[int, int]],
    size: tuple[int, int] | None = None,
) -> Image.Image:
    """Blit every layer onto one canvas at its resolved integer offset.

    All layers must be blended onto the same destination surface.  Blending
    each layer onto a fresh canvas and pasting it back would make overlapping
    layers overwrite one another instead of accumulating alpha, which does not
    reproduce the runtime's image of a multi-layer stack.
    """

    ordered = tuple(layers)
    placed = tuple((int(offset[0]), int(offset[1])) for offset in offsets)
    if not ordered:
        raise RenderError("pygame composite requires at least one layer")
    if len(placed) != len(ordered):
        raise RenderError("pygame composite requires one offset per layer")
    if size is None:
        canvas_size = (ordered[0].width, ordered[0].height)
    else:
        canvas_size = (int(size[0]), int(size[1]))
    if canvas_size[0] <= 0 or canvas_size[1] <= 0:
        raise RenderError("pygame composite has an invalid canvas size")
    canvas = np.zeros((canvas_size[1], canvas_size[0], 4), dtype=np.int32)
    for layer, (x, y) in zip(ordered, placed):
        if x < 0 or y < 0:
            raise RenderError("pygame composite layer has a negative offset")
        if x + layer.width > canvas_size[0] or y + layer.height > canvas_size[1]:
            raise RenderError("pygame composite layer exceeds the canvas")
        source = np.asarray(layer.convert("RGBA"), dtype=np.int32)
        region = canvas[y : y + layer.height, x : x + layer.width]
        canvas[y : y + layer.height, x : x + layer.width] = _blend(source, region)
    return Image.fromarray(canvas.astype(np.uint8), "RGBA")


def composite_pygame(
    layers: Sequence[Image.Image],
    size: tuple[int, int] | None = None,
) -> Image.Image:
    """Composite layers bottom-to-top at the origin with pygame blit semantics.

    ``size`` is the canvas size.  A layered image is composited by Ren'Py on
    a canvas that is the largest selected layer, with every layer drawn at the
    canvas origin, so a layer smaller than the canvas is composited over the
    matching corner and leaves the rest of the canvas untouched.
    """

    ordered = tuple(layers)
    return composite_pygame_at(ordered, [(0, 0)] * len(ordered), size=size)


__all__ = [
    "BLEND_PIPELINE_VERSION",
    "composite_pygame",
    "composite_pygame_at",
]
