"""Parity RMS decomposition: edge (alpha-transition) vs interior pixels.

If interior RMS ~ 0, any difference is engine-side downscale blur or encode
noise concentrated at edges — not misplaced or missing layers.

Run:  uv run python -m converter.composite.validation.parity_decomposed \
        --engine-dir <dir with <tag>.png> --composites-dir <output dir>
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from PIL import Image


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine-dir", required=True, type=Path)
    ap.add_argument("--composites-dir", required=True, type=Path)
    args = ap.parse_args()

    print(f"{'tag':<8} {'edge-rms':>9} {'interior-rms':>13} {'alpha>250-rms':>14}")
    for png in sorted(args.engine_dir.glob("*.png")):
        tag = png.stem
        eng = np.asarray(Image.open(png).convert("RGBA"), dtype=np.float64)
        mine = next(args.composites_dir.rglob(f"{tag}.webp"), None)
        if mine is None:
            print(f"{tag:<8} {'-':>9} {'-':>13} {'-':>14}")
            continue
        me = np.asarray(Image.open(mine).convert("RGBA"), dtype=np.float64)
        h, w = min(eng.shape[0], me.shape[0]), min(eng.shape[1], me.shape[1])
        e, m = eng[:h, :w], me[:h, :w]

        ea = e[:, :, 3]
        solid = (ea > 250) & (m[:, :, 3] > 250)
        eroded = solid.copy()
        for shift in (-3, -2, -1, 1, 2, 3):
            eroded &= np.roll(solid, shift, axis=0)
            eroded &= np.roll(solid, shift, axis=1)
        edge = ~eroded & (ea > 16) & (m[:, :, 3] > 16)

        def rms(a, b, mk):
            return float(np.sqrt(np.mean((a[mk] - b[mk]) ** 2))) if mk.any() else 0.0

        edge_rms = rms(e[:, :, :3], m[:, :, :3], edge)
        interior_rms = rms(e[:, :, :3], m[:, :, :3], eroded)
        alpha_solid_rms = rms(e[:, :, 3], m[:, :, 3], eroded)
        print(
            f"{tag:<8} {edge_rms:9.2f} {interior_rms:13.2f} {alpha_solid_rms:14.2f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
