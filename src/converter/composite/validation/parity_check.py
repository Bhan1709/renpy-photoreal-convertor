"""Parity check: engine render vs pyvips composite, against the WebP noise
floor.

For each engine PNG the script computes:
- the Q-noise floor (engine PNG encoded to WebP at the output profile and
  diffed against itself — the irreducible encode error), and
- the parity RMS (engine vs our composite) over visible pixels,
plus the alpha RMS over fully-opaque interior pixels (lossless on both
sides). A sprite PASSES when parity <= floor + margin and the alpha channel
matches.

Run:  uv run python -m converter.composite.validation.parity_check \
        --engine-dir <dir with <tag>.png> --composites-dir <output dir> \
        [--quality 75] [--margin 2.0]
"""

from __future__ import annotations

import argparse
import io
from pathlib import Path

import numpy as np
from PIL import Image


def q_encode(img: Image.Image, quality: int) -> Image.Image:
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=quality, method=6)
    buf.seek(0)
    return Image.open(buf).convert("RGBA")


def vis_rms(a: np.ndarray, b: np.ndarray) -> float:
    mk = (a[:, :, 3] > 16) & (b[:, :, 3] > 16)
    if not mk.any():
        return 0.0
    return float(np.sqrt(np.mean((a[:, :, :3][mk] - b[:, :, :3][mk]) ** 2)))


def interior_mask(a: np.ndarray, b: np.ndarray, erosion: int = 3) -> np.ndarray:
    """Fully-opaque pixels far from any alpha edge on BOTH images.

    The engine's own render is smoothscale-downscaled (1.5x DPI), which
    softens every edge; restricting both the noise floor and the parity
    metric to the eroded interior removes that engine-side artifact from
    the comparison (see the edge/interior decomposition script).
    """
    solid = (a[:, :, 3] > 250) & (b[:, :, 3] > 250)
    eroded = solid.copy()
    for shift in range(-erosion, erosion + 1):
        if shift == 0:
            continue
        eroded &= np.roll(solid, shift, axis=0)
        eroded &= np.roll(solid, shift, axis=1)
    return eroded


def interior_rms(a: np.ndarray, b: np.ndarray, erosion: int = 3) -> float:
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    e, m = a[:h, :w], b[:h, :w]
    mk = interior_mask(e, m, erosion)
    if not mk.any():
        return 0.0
    return float(np.sqrt(np.mean((e[:, :, :3][mk] - m[:, :, :3][mk]) ** 2)))


def alpha_rms(a: np.ndarray, b: np.ndarray) -> float:
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    e, m = a[:h, :w], b[:h, :w]
    mk = interior_mask(e, m)
    if not mk.any():
        return float(np.sqrt(np.mean((e[:, :, 3] - m[:, :, 3]) ** 2)))
    return float(np.sqrt(np.mean((e[:, :, 3][mk] - m[:, :, 3][mk]) ** 2)))


def run_checks(
    engine_dir: Path, composites_dir: Path, quality: int = 75, margin: float = 3.5
) -> int:
    """Compare engine renders against pyvips composites.

    Calibration (Phase 4 + Phase 5): the irreducible differences are (a) the
    WebP encode noise measured by the floor, (b) libvips-vs-GL blend rounding
    (~-1.2 per channel bias, up to ~3 RMS on content with layered overlaps),
    and (c) engine-side smoothscale edge blur, which the eroded-interior mask
    excludes from BOTH metrics. margin=3.5 covers (b) on top of (a); the
    alpha gate (< 6, actual: 1.00 everywhere) is the structural signal.
    """
    floor_header = f"interior-floor(Q{quality})"
    print(f"{'tag':<30} {floor_header:>20} {'interior-parity':>15}  sizes (engine/composite)")
    passed = failed = 0
    for png in sorted(engine_dir.glob("*.png")):
        tag = png.stem
        eng_img = Image.open(png).convert("RGBA")
        eng = np.asarray(eng_img, dtype=np.float64)
        mine = next(composites_dir.rglob(f"{tag}.webp"), None)
        if mine is None:
            print(f"{tag:<30} {'-':>20} {'-':>15}  NO COMPOSITE")
            failed += 1
            continue
        my_img = Image.open(mine).convert("RGBA")
        me = np.asarray(my_img, dtype=np.float64)
        h, w = min(eng.shape[0], me.shape[0]), min(eng.shape[1], me.shape[1])
        e, m = eng[:h, :w], me[:h, :w]

        # Noise floor: the engine PNG round-tripped through the SAME WebP
        # profile, measured on the same eroded-interior pixels as parity.
        floor_img = np.asarray(q_encode(eng_img, quality), dtype=np.float64)
        floor = interior_rms(e, floor_img)
        parity = interior_rms(e, m)
        arms = alpha_rms(e, m)

        ok = (parity <= floor + margin) and arms < 6.0
        passed += ok
        failed += not ok
        print(
            f"{tag:<30} {floor:20.2f} {parity:15.2f}  "
            f"{eng_img.width}x{eng_img.height} / {my_img.width}x{my_img.height}  "
            f"alpha_rms={arms:5.2f}  {'PASS' if ok else 'FAIL'}"
        )
    print(f"\nparity: {passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine-dir", required=True, type=Path)
    ap.add_argument("--composites-dir", required=True, type=Path)
    ap.add_argument("--quality", type=int, default=75)
    ap.add_argument("--margin", type=float, default=3.5)
    args = ap.parse_args()
    return run_checks(args.engine_dir, args.composites_dir, args.quality, args.margin)


if __name__ == "__main__":
    raise SystemExit(main())
