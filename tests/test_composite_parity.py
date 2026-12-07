"""Negative controls for the parity gate.

The old checker could false-pass structural corruption: different-sized
images were cropped to their common rectangle, only pixels opaque in BOTH
images were compared, an empty mask produced RMS 0.0, and a missing or
added layer disappeared once some common opaque interior existed. Every
corruption class below must now FAIL.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import numpy as np
from PIL import Image

from converter.composite.validation.parity_check import run_checks


def _base_image() -> Image.Image:
    """A 200x150 RGBA frame: opaque blue body + small opaque red detail."""
    img = np.zeros((150, 200, 4), dtype=np.uint8)
    img[30:120, 40:160] = (40, 90, 200, 255)  # blue body
    img[50:70, 60:90] = (200, 40, 40, 255)  # red detail
    return Image.fromarray(img, "RGBA")


def _write_webp(img: Image.Image, path: Path) -> None:
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=75)
    path.write_bytes(buf.getvalue())


def _run(engine: Image.Image, composite: Image.Image | None, tmp_path: Path) -> int:
    engine_dir = tmp_path / "engine"
    composites_dir = tmp_path / "composites"
    engine_dir.mkdir()
    composites_dir.mkdir()
    engine.save(engine_dir / "sprite.png")
    if composite is not None:
        _write_webp(composite, composites_dir / "sprite.webp")
    return run_checks(engine_dir, composites_dir)


def test_identical_render_passes(tmp_path: Path) -> None:
    base = _base_image()
    assert _run(base, base, tmp_path) == 0


def test_shifted_content_fails(tmp_path: Path) -> None:
    base = _base_image()
    shifted = Image.new("RGBA", base.size, (0, 0, 0, 0))
    shifted.paste(base, (18, 12))
    assert _run(base, shifted, tmp_path) == 1


def test_missing_layer_fails(tmp_path: Path) -> None:
    base = _base_image()
    arr = np.asarray(base).copy()
    arr[50:70, 60:90] = (0, 0, 0, 0)  # the red detail vanishes
    missing = Image.fromarray(arr, "RGBA")
    assert _run(base, missing, tmp_path) == 1


def test_extra_layer_fails(tmp_path: Path) -> None:
    base = _base_image()
    arr = np.asarray(base).copy()
    arr[100:130, 150:190] = (30, 180, 60, 255)  # an extra green block
    extra = Image.fromarray(arr, "RGBA")
    assert _run(base, extra, tmp_path) == 1


def test_cropped_composite_fails(tmp_path: Path) -> None:
    base = _base_image()
    cropped = base.crop((0, 0, 180, 130))
    assert _run(base, cropped, tmp_path) == 1


def test_resized_composite_fails(tmp_path: Path) -> None:
    base = _base_image()
    resized = base.resize((220, 160))
    assert _run(base, resized, tmp_path) == 1


def test_insufficient_coverage_fails(tmp_path: Path) -> None:
    """A composite that is almost entirely transparent cannot be compared:
    the gate must fail loudly instead of returning RMS 0.0 on an empty
    mask."""
    base = _base_image()
    arr = np.zeros((150, 200, 4), dtype=np.uint8)
    arr[70:72, 99:102] = (40, 90, 200, 255)  # a ~0.02% opaque sliver
    sliver = Image.fromarray(arr, "RGBA")
    assert _run(base, sliver, tmp_path) == 1


def test_missing_composite_fails(tmp_path: Path) -> None:
    base = _base_image()
    assert _run(base, None, tmp_path) == 1


def test_compare_shards_reports_additions_and_removals(tmp_path: Path) -> None:
    """The semantic harness must classify state additions and removals per
    composite — sorted fingerprints would hide reorderings, and file counts
    hide everything."""
    import subprocess
    import sys as _sys

    def _shard(states: list[dict], reports: Path) -> None:
        (reports / "shards").mkdir(parents=True)
        lines = [
            json.dumps({"type": "meta", "partial": False}),
            json.dumps(
                {
                    "type": "image_def",
                    "name": "spr",
                    "tag": "spr",
                    "kind": "layeredimage",
                    "components": [],
                    "states": states,
                }
            ),
        ]
        (reports / "shards" / "introspect.ndjson").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )

    old_reports = tmp_path / "old"
    new_reports = tmp_path / "new"
    comp_a = {"source": "a.png", "kind": "file", "zorder": 0}
    comp_b = {"source": "b.png", "kind": "file", "zorder": 1}
    _shard(
        [
            {"attrs": [], "components": [comp_a], "coverage": "runtime-resolved"},
        ],
        old_reports,
    )
    _shard(
        [
            # ORDER MATTERS: [a, b] and [b, a] are different visual stacks.
            {"attrs": [], "components": [comp_a, comp_b], "coverage": "runtime-resolved"},
            {"attrs": [], "components": [comp_b, comp_a], "coverage": "runtime-resolved"},
        ],
        new_reports,
    )
    proc = subprocess.run(
        [
            _sys.executable,
            "-m",
            "converter.composite.validation.compare_shards",
            "--old",
            str(old_reports),
            "--new",
            str(new_reports),
        ],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")},
    )
    assert proc.returncode == 0
    assert "+2 / -1" in proc.stdout
