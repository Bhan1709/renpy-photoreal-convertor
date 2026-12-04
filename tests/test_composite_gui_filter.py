"""Tests for the version-general GUI/UI classifier and filter."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from converter.composite.gui_filter import (
    GUI_FILTER_MODES,
    classify_and_filter,
    classify_composite,
    is_engine_definition,
    is_gui_asset,
    is_standard_gui_screen,
    normalize_source,
    should_filter,
)
from converter.composite.merge import load_shard, plan_composites


def _write_shard(path: Path, records: list[dict]) -> Path:
    path.write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
    )
    return path


def _screen_def(
    name: str,
    *,
    defined_at: dict | None = None,
    sources: tuple[str, ...] = ("gui/textbox.png",),
    action_classes: tuple[str, ...] = (),
) -> dict:
    return {
        "type": "image_def",
        "name": name,
        "tag": name,
        "kind": "screen",
        "class": "Screen",
        "files": [],
        "components": [],
        "defined_at": defined_at or {"file": "game/screens.rpy", "line": 1},
        "action_classes": list(action_classes),
        "states": [
            {
                "attrs": [],
                "components": [
                    {"source": src, "kind": "file", "zorder": i}
                    for i, src in enumerate(sources)
                ],
            }
        ],
    }


def test_normalize_source_strips_roots_and_doubled_slashes() -> None:
    assert normalize_source(r"C:\game\gui\textbox.png") == "gui/textbox.png"
    assert normalize_source("D:/proj/game/bgs//room.jpg") == "bgs/room.jpg"
    assert normalize_source("archive/gui/button.png") == "gui/button.png"
    assert normalize_source("./gui/x.png") == "gui/x.png"


def test_is_engine_definition_detects_7x_and_8x_common_tree() -> None:
    assert is_engine_definition({"file": "renpy/common/00gamemenu.rpy"})
    assert is_engine_definition({"file": "renpy/_developer/developer.rpy"})
    assert not is_engine_definition({"file": "game/screens.rpy"})
    assert not is_engine_definition(None)


def test_standard_gui_screen_names_cover_numbered_variants() -> None:
    assert is_standard_gui_screen("say")
    assert is_standard_gui_screen("quick_menu")
    assert is_standard_gui_screen("navigation2")
    assert is_standard_gui_screen("save_screen")
    assert not is_standard_gui_screen("custom_wardrobe")
    assert not is_standard_gui_screen("")


def test_is_gui_asset_accepts_ui_roots_only() -> None:
    assert is_gui_asset("gui/frame.png")
    assert is_gui_asset("images/ui/arrow.png")
    assert is_gui_asset("interface/hud.png")
    assert not is_gui_asset("chars/ha/body.png")
    # A file merely containing "gui" is not GUI art.
    assert not is_gui_asset("bgs/guilty_room.png")


@pytest.mark.parametrize(
    ("kwargs", "category"),
    [
        (
            {"name": "console", "kind": "screen", "defined_at": {"file": "renpy/common/_console.rpy"}},
            "engine",
        ),
        ({"name": "say", "kind": "screen"}, "standard"),
        (
            {
                "name": "customOverlay",
                "kind": "screen",
                "sources": ["gui/overlay.png", "images/ui/bar.png"],
            },
            "assets",
        ),
        (
            {
                "name": "wardrobe",
                "kind": "screen",
                "sources": ["gui/wardrobe.png"],
                "action_classes": ["Jump", "SetVariable"],
            },
            "gameplay",
        ),
        (
            {
                "name": "hud",
                "kind": "screen",
                "sources": ["gui/hud.png", "chars/ha/body.png"],
            },
            "mixed",
        ),
        (
            {
                "name": "ha",
                "kind": "layeredimage",
                "sources": ["chars/ha/body.png"],
            },
            "gameplay",
        ),
        ({"name": "empty", "kind": "screen"}, "unknown"),
    ],
)
def test_classify_composite_categories(kwargs: dict, category: str) -> None:
    assert classify_composite(**kwargs).category == category


def test_config_declared_screen_name_beats_asset_heuristic() -> None:
    verdict = classify_composite(
        name="myHud",
        kind="screen",
        sources=["gui/hud.png"],
        gui_screen_names=["myHud"],
    )
    assert verdict.category == "standard"
    assert verdict.reason.endswith("renpy.config/store")


def test_assets_mode_never_drops_a_story_driving_screen() -> None:
    verdict = classify_composite(
        name="hotspots",
        kind="screen",
        sources=["gui/hotspot.png"],
        action_classes=["Start"],
    )
    assert verdict.category == "gameplay"
    assert not should_filter(verdict, "all", kind="screen")


def test_filter_modes_are_additive() -> None:
    engine = classify_composite(
        name="console", kind="screen", defined_at={"file": "renpy/common/_console.rpy"}
    )
    standard = classify_composite(name="save", kind="screen")
    assets = classify_composite(
        name="customOverlay", kind="screen", sources=["gui/overlay.png"]
    )
    gameplay = classify_composite(
        name="ha", kind="layeredimage", sources=["chars/ha/body.png"]
    )

    assert not should_filter(engine, "off", kind="screen")
    assert should_filter(engine, "engine", kind="screen")
    assert not should_filter(standard, "engine", kind="screen")
    assert should_filter(standard, "standard", kind="screen")
    assert not should_filter(assets, "standard", kind="screen")
    assert should_filter(assets, "assets", kind="screen")
    # Image-kind composites stay in `assets` mode: the path alone cannot
    # separate GUI art from gameplay art (this game stores its DnD battle
    # art under gui/).  `all` drops them; a usage-based signal (an image
    # only referenced by GUI screens) is the safe long-term fix.
    assert not should_filter(assets, "assets", kind="layeredimage")
    assert not should_filter(assets, "assets", kind="displayable")
    assert should_filter(assets, "all", kind="layeredimage")
    assert not should_filter(gameplay, "all", kind="layeredimage")


def test_unknown_mode_is_rejected() -> None:
    with pytest.raises(ValueError, match="gui filter mode"):
        should_filter(classify_composite(name="x", kind="screen"), "bogus", kind="screen")


def test_classify_and_filter_marks_filtered() -> None:
    verdict = classify_and_filter(
        name="say", kind="screen", mode="standard"
    )
    assert verdict.filtered
    assert verdict.category == "standard"
    assert verdict.as_dict()["filtered"] is True


def test_plan_composites_always_annotates_gui_metadata(tmp_path: Path) -> None:
    shard = load_shard(
        _write_shard(
            tmp_path / "s.ndjson",
            [
                {"type": "meta", "renpy_version": "8.3.2"},
                _screen_def("say"),
                _screen_def(
                    "customOverlay",
                    sources=("gui/overlay.png",),
                ),
                _screen_def(
                    "ha",
                    defined_at={"file": "game/images.rpy", "line": 3},
                    sources=("chars/ha/body.png",),
                ),
            ],
        )
    )
    composites, _ = plan_composites(shard)  # mode off: classify only
    by_name = {c.name: c for c in composites}
    assert by_name["say"].metadata["gui"]["category"] == "standard"
    assert by_name["customOverlay"].metadata["gui"]["category"] == "assets"
    assert by_name["ha"].metadata["gui"]["category"] == "gameplay"
    assert all(c.metadata["renderable"] for c in composites)
    assert not any(c.metadata.get("gui_filtered") for c in composites)


def test_plan_composites_filters_but_keeps_states(tmp_path: Path) -> None:
    shard = load_shard(
        _write_shard(
            tmp_path / "s.ndjson",
            [
                {"type": "meta", "renpy_version": "8.3.2"},
                _screen_def("say"),
                _screen_def("navigation2"),
                _screen_def("customOverlay", sources=("gui/overlay.png",)),
                _screen_def(
                    "ha",
                    defined_at={"file": "game/images.rpy", "line": 3},
                    sources=("chars/ha/body.png",),
                ),
            ],
        )
    )
    composites, _ = plan_composites(shard, gui_filter="standard")
    by_name = {c.name: c for c in composites}

    # Filtered: not renderable, flagged, but the real states survive.
    say = by_name["say"]
    assert say.metadata["gui_filtered"] is True
    assert say.metadata["renderable"] is False
    assert say.states, "filtered composites must keep their real states"
    assert by_name["navigation2"].metadata["gui_filtered"] is True

    # Below the standard threshold: classified but untouched.
    assert by_name["customOverlay"].metadata["gui"]["category"] == "assets"
    assert not by_name["customOverlay"].metadata.get("gui_filtered")
    assert by_name["customOverlay"].metadata["renderable"] is True
    assert not by_name["ha"].metadata.get("gui_filtered")


def test_plan_composites_uses_config_declared_screen_names(tmp_path: Path) -> None:
    shard = load_shard(
        _write_shard(
            tmp_path / "s.ndjson",
            [
                {"type": "meta", "gui_screen_names": ["myHud"]},
                _screen_def("myHud", sources=("gui/hud.png",)),
            ],
        )
    )
    composites, _ = plan_composites(shard, gui_filter="standard")
    rec = composites[0]
    assert rec.metadata["gui"]["category"] == "standard"
    assert rec.metadata["gui_filtered"] is True
    assert rec.states


def test_every_documented_mode_is_accepted() -> None:
    assert GUI_FILTER_MODES == ("off", "engine", "standard", "assets", "all")
    verdict = classify_composite(name="ha", kind="layeredimage", sources=["chars/ha/body.png"])
    for mode in GUI_FILTER_MODES:
        assert should_filter(verdict, mode, kind="layeredimage") is False
