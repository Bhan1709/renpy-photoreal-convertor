"""Renderer tests: stacking order (P0.4) and deterministic path picks (P0.9)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from converter.composite.renderer import (
    _composite_memory,
    resolve_component_path,
)


def _png(tmp_path: Path, name: str, color: tuple[int, int, int, int]) -> Path:
    p = tmp_path / name
    Image.new("RGBA", (8, 8), color).save(p)
    return p


def test_composite_memory_stacks_by_zorder_not_y(tmp_path: Path) -> None:
    """P0.4: the old y-sort reordered overlapping pieces once y offsets
    appear; stacking must be zorder-stable (definition order for ties)."""
    bottom = _png(tmp_path, "bottom.png", (255, 0, 0, 255))
    top = _png(tmp_path, "top.png", (0, 0, 255, 255))
    decoded = {str(bottom): __import__("pyvips").Image.new_from_file(
        str(bottom), access="random"), str(top): __import__("pyvips").Image.new_from_file(
        str(top), access="random")}
    out = tmp_path / "out.png"
    # Same zorder: definition order wins (red below blue) despite y offsets.
    placements = [
        {"key": str(bottom), "zorder": 0, "x": 0, "y": 4},
        {"key": str(top), "zorder": 0, "x": 0, "y": 0},
    ]
    rr = _composite_memory(decoded, placements, out)
    assert rr.status == "rendered"
    img = Image.open(out).convert("RGBA")
    assert img.getpixel((4, 0)) == (0, 0, 255, 255)  # top listed last at y=0
    # Cross-zorder: the higher zorder layer wins regardless of y.
    placements = [
        {"key": str(top), "zorder": 0, "x": 0, "y": 4},
        {"key": str(bottom), "zorder": 1, "x": 0, "y": 0},
    ]
    rr = _composite_memory(decoded, placements, out)
    assert rr.status == "rendered"
    img = Image.open(out).convert("RGBA")
    assert img.getpixel((4, 0)) == (255, 0, 0, 255)


def test_resolve_component_path_is_deterministic_when_ambiguous(
    tmp_path: Path,
) -> None:
    """P0.9: ambiguity picks the shortest relative path instead of None."""
    sub_a = tmp_path / "a"
    sub_b = tmp_path / "bbbbbb"
    sub_a.mkdir()
    sub_b.mkdir()
    (sub_a / "x.png").write_bytes(b"")
    (sub_b / "x.png").write_bytes(b"")
    index = {
        "a/x.png": [sub_a / "x.png"],
        "bbbbbb/x.png": [sub_b / "x.png"],
    }
    got = resolve_component_path("x.png", tmp_path, file_index=index)
    assert got is not None
    assert Path(got).as_posix().endswith("a/x.png")
