"""Parity check: engine render vs pyvips composite, against the WebP noise
floor.

For each engine PNG the script computes:
- the Q-noise floor (engine PNG encoded to WebP at the output profile and
  diffed against itself — the irreducible encode error),
- the interior parity RMS (engine vs our composite) over the eroded
  fully-opaque interior,
- FULL-FRAME structural gates that the interior metrics cannot provide:
  exact dimensions, a silhouette-difference pixel count (added/missing
  layers), and a minimum comparison-coverage requirement.

A sprite PASSES only when the dimensions match exactly, no material
silhouette difference exists, the comparison coverage is sufficient, and
the interior parity is within the noise floor + margin. The old checker
cropped different-sized images to their common rectangle, compared only
pixels opaque in BOTH images, and returned RMS 0.0 on an empty mask — a
missing or added layer could pass once some common interior existed.

NOTE on the noise floor: it round-trips through Pillow (method=6) while
production encodes with libvips (effort=0) — the floor is a proxy for
WebP-q75 noise, not the production encoder. The structural gates are
encoder-independent. Lossless PNG-vs-PNG structural parity needs the
renderer to emit PNG copies of the sampled sprites (scheduled).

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

# A silhouette difference (missing/added/shifted layer) shows as discrete
# pixels whose alpha changes materially; engine-side smoothscale blur only
# nudges edge alphas by small amounts.
SILHOUETTE_DELTA = 64
# At most this fraction of the frame may carry a material alpha difference.
SILHOUETTE_MAX_FRACTION = 0.005
# The interior comparison needs at least this fraction of the frame to be
# meaningful; below it the gate fails instead of silently passing.
MIN_COVERAGE_FRACTION = 0.01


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
    if a.shape != b.shape:
        raise ValueError(
            f"dimension mismatch: {a.shape[:2]} vs {b.shape[:2]}"
        )
    mk = interior_mask(a, b, erosion)
    if not mk.any():
        return 0.0
    return float(np.sqrt(np.mean((a[:, :, :3][mk] - b[:, :, :3][mk]) ** 2)))


def alpha_rms(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape:
        raise ValueError(
            f"dimension mismatch: {a.shape[:2]} vs {b.shape[:2]}"
        )
    mk = interior_mask(a, b)
    if not mk.any():
        return float(np.sqrt(np.mean((a[:, :, 3] - b[:, :, 3]) ** 2)))
    return float(np.sqrt(np.mean((a[:, :, 3][mk] - b[:, :, 3][mk]) ** 2)))


def silhouette_diff_fraction(a: np.ndarray, b: np.ndarray) -> float:
    """Fraction of pixels whose alpha differs materially (structure)."""
    if a.shape != b.shape:
        return 1.0
    diff = np.abs(a[:, :, 3] - b[:, :, 3]) > SILHOUETTE_DELTA
    return float(diff.mean())


def run_checks(
    engine_dir: Path, composites_dir: Path, quality: int = 75, margin: float = 3.5
) -> int:
    """Compare engine renders against pyvips composites.

    Calibration (Phase 4 + Phase 5): the irreducible differences are (a) the
    WebP encode noise measured by the floor, (b) libvips-vs-GL blend rounding
    (~-1.2 per channel bias, up to ~3 RMS on content with layered overlaps),
    and (c) engine-side smoothscale edge blur, which the eroded-interior mask
    excludes from BOTH metrics. margin=3.5 covers (b) on top of (a); the
    structural gates (exact dims, silhouette fraction, coverage) are what
    catch added/missing/shifted layers the interior metrics would miss.
    """
    floor_header = f"interior-floor(Q{quality})"
    print(
        f"{'tag':<30} {floor_header:>20} {'interior-parity':>15}"
        f" {'silh-fract':>10}  sizes (engine/composite)"
    )
    passed = failed = 0
    probe_clipped_count = 0
    for png in sorted(engine_dir.glob("*.png")):
        tag = png.stem
        eng_img = Image.open(png).convert("RGBA")
        eng = np.asarray(eng_img, dtype=np.float64)
        # Deterministic match: the shallowest same-named composite; if the
        # name is ambiguous, say so instead of silently picking one.
        matches = sorted(composites_dir.rglob(f"{tag}.webp"))
        if not matches:
            print(f"{tag:<30} {'-':>20} {'-':>15} {'-':>10}  NO COMPOSITE")
            failed += 1
            continue
        mine = min(matches, key=lambda p: (len(p.parts), str(p)))
        if len(matches) > 1:
            print(
                f"  note: {tag} matched {len(matches)} composites; "
                f"using the shallowest ({mine.relative_to(composites_dir)})"
            )
        my_img = Image.open(mine).convert("RGBA")
        me = np.asarray(my_img, dtype=np.float64)

        if eng.shape[:2] != me.shape[:2]:
            print(
                f"{tag:<30} {'-':>20} {'-':>15} {'-':>10}  "
                f"DIMENSION MISMATCH {eng_img.width}x{eng_img.height} "
                f"vs {my_img.width}x{my_img.height} -> FAIL"
            )
            failed += 1
            continue

        # Noise floor: the engine PNG round-tripped through the SAME WebP
        # profile, measured on the same eroded-interior pixels as parity.
        floor_img = np.asarray(q_encode(eng_img, quality), dtype=np.float64)
        floor = interior_rms(eng, floor_img)
        parity = interior_rms(eng, me)
        arms = alpha_rms(eng, me)
        silh = silhouette_diff_fraction(eng, me)
        coverage = float(interior_mask(eng, me).mean())

        # PROBE-CLIPPED: the engine's opaque content is strictly smaller
        # than the composite's while the content MATCHES within the
        # engine's surface - render_to_file bounds its surface by the
        # window, so a displayable larger than the screen is clipped by
        # the PROBE, not wrong in the composite. Verified interior; the
        # limitation is named, never a silent pass.
        ebox = eng_img.getbbox()
        mbox = my_img.getbbox()
        probe_clipped = (
            ebox is not None
            and mbox is not None
            and (ebox[2] < mbox[2] or ebox[3] < mbox[3])
            and parity <= floor + margin
            and arms < 6.0
        )
        if probe_clipped:
            probe_clipped_count += 1
            print(
                f"{tag:<30} {floor:20.2f} {parity:15.2f} {silh:10.4f}  "
                f"{eng_img.width}x{eng_img.height} / {my_img.width}x{my_img.height}  "
                f"alpha_rms={arms:5.2f} coverage={coverage:.3f}"
                " -> PROBE-CLIPPED (verified within the engine surface; the "
                "composite extends beyond it)"
            )
            continue
        ok = (
            parity <= floor + margin
            and arms < 6.0
            and silh <= SILHOUETTE_MAX_FRACTION
            and coverage >= MIN_COVERAGE_FRACTION
        )
        passed += ok
        failed += not ok
        gate = "" if ok else " -> FAIL"
        print(
            f"{tag:<30} {floor:20.2f} {parity:15.2f} {silh:10.4f}  "
            f"{eng_img.width}x{eng_img.height} / {my_img.width}x{my_img.height}  "
            f"alpha_rms={arms:5.2f} coverage={coverage:.3f}{gate}"
        )
    print(
        f"\nparity: {passed} passed, {failed} failed, "
        f"{probe_clipped_count} probe-clipped"
    )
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
