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


def test_missing_required_component_is_an_error_not_a_sprite(tmp_path: Path) -> None:
    from converter.composite.renderer import render_sprite_task

    task = {
        "layers": [],
        "states": [(str(tmp_path / "bad.webp"), [])],
        "missing": [(0, "chars/face/missing.png")],
    }
    result = render_sprite_task(task)[0]
    assert result["status"] == "error"
    assert "missing components" in result["error"]
    assert not (tmp_path / "bad.webp").exists()


def test_negative_origin_is_recorded(tmp_path: Path) -> None:
    source = _png(tmp_path, "layer.png", (255, 0, 0, 255))
    decoded = {
        str(source): __import__("pyvips").Image.new_from_file(
            str(source), access="random"
        )
    }
    out = tmp_path / "negative.png"
    result = _composite_memory(
        decoded,
        [{"key": str(source), "zorder": 0, "x": -3, "y": -2}],
        out,
    )
    assert result.status == "rendered"
    assert (result.origin_x, result.origin_y) == (-3, -2)

    from converter.composite.renderer import render_sprite_task

    task_result = render_sprite_task(
        {
            "layers": [str(source)],
            "states": [
                (
                    str(tmp_path / "task.png"),
                    [(0, 0, -3, -2, False, False, None, None, None, None, None, None)],
                )
            ],
            "missing": [],
        }
    )[0]
    assert (task_result["origin_x"], task_result["origin_y"]) == (-3, -2)


def test_static_stack_with_missing_component_does_not_write_output(
    tmp_path: Path,
) -> None:
    from converter.composite.models import ComponentRef
    from converter.composite.renderer import render_file_stack

    source = _png(tmp_path, "present.png", (255, 0, 0, 255))
    output = tmp_path / "incomplete.png"
    result = render_file_stack(
        [
            ComponentRef(source=source.name, kind="file"),
            ComponentRef(source="missing.png", kind="file"),
        ],
        tmp_path,
        output,
    )
    assert result.status == "error"
    assert "missing components" in (result.error or "")
    assert not output.exists()


def test_zoom_zero_produces_transparent_pixel_not_full_size(tmp_path: Path) -> None:
    from converter.composite.renderer import _prep_placement

    source = _png(tmp_path, "layer.png", (255, 0, 0, 255))
    decoded = {
        str(source): __import__("pyvips").Image.new_from_file(
            str(source), access="random"
        )
    }
    result = _prep_placement(decoded, str(source), {"zoom": 0.0})
    assert result.width == 1
    assert result.height == 1
    assert max(result[3]) == 0


def test_zoom_y_inheritance_cannot_reuse_square_scaled_cache(
    tmp_path: Path,
) -> None:
    from converter.composite.renderer import _prep_placement

    source = _png(tmp_path, "layer.png", (255, 0, 0, 255))
    decoded = {
        str(source): __import__("pyvips").Image.new_from_file(
            str(source), access="random"
        )
    }
    cache = {}
    inherited = _prep_placement(decoded, str(source), {"zoom": 2.0}, cache=cache)
    independent = _prep_placement(
        decoded,
        str(source),
        {"zoom": 2.0, "zoom_y": 1.0},
        cache=cache,
    )
    assert (inherited.width, inherited.height) == (16, 16)
    assert (independent.width, independent.height) == (16, 8)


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


def test_cached_suffix_resolution_matches_full_scan(tmp_path: Path) -> None:
    from converter.composite.renderer import build_file_index

    for relative in (
        "archive/chars/unique.png",
        "archive/chars/shared.png",
        "chars/shared.png",
        "other/shared.png",
    ):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    file_index = build_file_index(tmp_path)

    for source in (
        "archive/chars/unique.png",
        "chars/unique.png",
        "unique.png",
        "shared.png",
        "missing.png",
    ):
        expected = resolve_component_path(source, tmp_path, file_index=file_index)
        actual = resolve_component_path(source, tmp_path)
        assert actual == expected
