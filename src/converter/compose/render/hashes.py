"""Deterministic byte and decoded-pixel hashes for render artifacts."""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
from PIL import Image


def sha256_bytes(payload: bytes) -> str:
    """Return the lowercase SHA-256 digest of one byte string."""

    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: str | Path) -> str:
    """Stream one file through SHA-256 without loading it entirely into memory."""

    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def decoded_pixel_hash(image: Image.Image) -> str:
    """Hash the decoded RGBA bytes and dimensions of one image."""

    rgba = image.convert("RGBA")
    header = f"{rgba.width}x{rgba.height}:".encode("ascii")
    return hashlib.sha256(header + rgba.tobytes()).hexdigest()


def decoded_alpha_canonical_hash(image: Image.Image) -> str:
    """Hash decoded pixels after clearing RGB under fully transparent alpha.

    Lossless WebP preserves visible pixels but may alter the hidden RGB bytes
    of pixels whose alpha is zero.  The runtime PNG proof and its WebP cache
    still depict the same image, so cache verification compares this canonical
    form instead of the raw RGBA bytes.
    """

    rgba = image.convert("RGBA")
    pixels = np.array(rgba, copy=True)
    pixels[pixels[:, :, 3] == 0, :3] = 0
    canonical = Image.fromarray(pixels)
    header = f"{canonical.width}x{canonical.height}:".encode("ascii")
    return hashlib.sha256(header + canonical.tobytes()).hexdigest()


__all__ = [
    "decoded_alpha_canonical_hash",
    "decoded_pixel_hash",
    "sha256_bytes",
    "sha256_file",
]
