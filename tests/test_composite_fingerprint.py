from __future__ import annotations

from pathlib import Path

from converter.composite.fingerprint import (
    composite_identity,
    pixel_fp,
    runtime_fingerprint_source,
)
from converter.composite.merge import RuntimeComposite, RuntimeState, _fingerprint
from converter.composite.models import ComponentRef


def test_pixel_fingerprint_preserves_equal_zorder_stacking_order() -> None:
    first = ComponentRef(source="a.png", zorder=2)
    second = ComponentRef(source="b.png", zorder=2)
    assert pixel_fp([first, second]) != pixel_fp([second, first])
    assert _fingerprint([first, second]) == pixel_fp([first, second])


def test_pixel_fingerprint_preserves_non_adjacent_repeated_layers() -> None:
    from converter.composite.fingerprint import ordered_visual_components

    a = ComponentRef(source="a.png", alpha=0.5, zorder=0)
    b = ComponentRef(source="b.png", zorder=1)
    a_top = ComponentRef(source="a.png", alpha=0.5, zorder=2)
    a_opaque = ComponentRef(source="a.png", zorder=0)
    a_opaque_top = ComponentRef(source="a.png", zorder=2)
    # Adjacent OPAQUE repeats are visually redundant and collapse...
    assert len(ordered_visual_components([a_opaque, a_opaque_top])) == 1
    # ...but adjacent TRANSLUCENT repeats double-blend and must survive:
    # the renderer draws both, so the fingerprint may not collapse them.
    assert len(ordered_visual_components([a, a_top])) == 2
    assert pixel_fp([a, a_top]) != pixel_fp([a])
    # Non-adjacent repeats are always retained: A, B, A differs from A, B.
    assert len(ordered_visual_components([a, b, a_top])) == 3
    assert pixel_fp([a, b, a_top]) != pixel_fp([a, b])


def test_pixel_fingerprint_normalizes_renderer_default_transforms() -> None:
    implicit = ComponentRef(source="a.png")
    explicit = ComponentRef(
        source="a.png",
        alpha=1.0,
        zoom=1.0,
        zoom_y=1.0,
        xanchor=0.0,
        yanchor=0.0,
    )
    assert pixel_fp([implicit]) == pixel_fp([explicit])

    inherited = ComponentRef(source="a.png", zoom=2.0)
    explicit_y = ComponentRef(source="a.png", zoom=2.0, zoom_y=2.0)
    independent_y = ComponentRef(source="a.png", zoom=2.0, zoom_y=1.0)
    assert pixel_fp([inherited]) == pixel_fp([explicit_y])
    assert pixel_fp([inherited]) != pixel_fp([independent_y])


def test_pixel_fingerprint_matches_playthrough_and_planner() -> None:
    components = [
        ComponentRef(source="b.png", x=4, y=8, zorder=3, flip_x=True),
        ComponentRef(source="a.png", x=1, y=2, zorder=1, zoom=0.5),
    ]
    assert _fingerprint(components) == pixel_fp(components)


def test_injected_runtime_fingerprint_is_the_host_implementation() -> None:
    namespace = {}
    exec(runtime_fingerprint_source(), namespace)  # noqa: S102
    components = [
        {"source": "b.png", "x": 4, "zorder": 2, "zoom_y": 0.5},
        {"source": "a.png", "y": -3, "zorder": 2, "crop": [0, 0, 8, 8]},
    ]
    assert namespace["pixel_fp"](components) == pixel_fp(components)

    from converter.composite.playthrough import generated_playthrough_hook_text
    from converter.composite.runtime_export import generated_hook_text

    for hook in (generated_hook_text(), generated_playthrough_hook_text()):
        assert "@@PIXEL_FINGERPRINT@@" not in hook
        assert "def pixel_fp(components:" in hook


def test_duplicate_definition_identity_is_stable_and_distinct() -> None:
    first = composite_identity("peXS1", "layeredimage", None, 0)
    second = composite_identity("peXS1", "screen", None, 1)
    assert first != second
    assert first == composite_identity("peXS1", "layeredimage", None, 0)


def test_record_state_keeps_duplicate_definitions_separate() -> None:
    from converter.composite.generator import CompositeGenerator
    from converter.composite.renderer import RenderResult

    generator = CompositeGenerator.__new__(CompositeGenerator)
    records = []
    first = RuntimeComposite(
        name="peXS1",
        tag="peXS1",
        kind="layeredimage",
        character=None,
        states=[],
        usages=[],
        components=[],
        metadata={"composite_id": "first"},
    )
    second = RuntimeComposite(
        name="peXS1",
        tag="peXS1",
        kind="screen",
        character=None,
        states=[],
        usages=[],
        components=[],
        metadata={"composite_id": "second"},
    )
    state = RuntimeState("__base", [], {"coverage": "runtime-resolved"})
    result = RenderResult(output_path=None, status="skipped")
    records_by_id: dict[str, dict] = {}
    generator._record_state(first, state, result, records, records_by_id)
    generator._record_state(second, state, result, records, records_by_id)
    assert [record["composite_id"] for record in records] == ["first", "second"]
    assert all(len(record["states"]) == 1 for record in records)


def test_render_origin_survives_manifest_and_cache_round_trips(tmp_path: Path) -> None:
    from converter.composite.generator import (
        CompositeGenerator,
        _cache_origin,
        _store_cache_origin,
    )
    from converter.composite.renderer import RenderResult

    cache = tmp_path / "cached.webp"
    assert _cache_origin(cache) is None
    _store_cache_origin(cache, -9, -4)
    assert _cache_origin(cache) == (-9, -4)

    generator = CompositeGenerator.__new__(CompositeGenerator)
    rec = RuntimeComposite(
        name="shifted",
        tag="shifted",
        kind="screen",
        character=None,
        states=[],
        usages=[],
        components=[],
        metadata={"composite_id": "shifted-id"},
    )
    state = RuntimeState("__base", [], {"coverage": "runtime-resolved"})
    records = []
    generator._record_state(
        rec,
        state,
        RenderResult(
            output_path=tmp_path / "shifted.webp",
            status="rendered",
            origin_x=-9,
            origin_y=-4,
        ),
        records,
        {},
    )
    assert records[0]["states"][0]["state"]["render_origin"] == {
        "x": -9,
        "y": -4,
    }


def test_safe_output_name_disambiguates_duplicates_and_long_names() -> None:
    from converter.composite.generator import _safe_output_name

    rec = RuntimeComposite(
        name="a b",
        tag="a b",
        kind="screen",
        character=None,
        states=[],
        usages=[],
        components=[],
        metadata={"composite_id": "abc123", "definition_ordinal": 1},
    )
    assert _safe_output_name(rec) == "a_b__abc123"
    long_rec = RuntimeComposite(
        name="x" * 180,
        tag="x",
        kind="screen",
        character=None,
        states=[],
        usages=[],
        components=[],
        metadata={"composite_id": "abc123"},
    )
    assert len(_safe_output_name(long_rec)) < 100
