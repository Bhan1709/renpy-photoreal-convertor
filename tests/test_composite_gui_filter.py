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


def test_standard_gui_screen_variants_do_not_swallow_game_screens() -> None:
    """A permissive ``_\\w+`` suffix matched any game screen whose name
    merely began with a canonical one — ``save_room``, ``load_game`` and
    ``help_custom`` would all have been dropped in standard mode."""
    for name in (
        "save_room",
        "history_log",
        "input_data",
        "help_custom",
        "load_game",
        "main_menu_custom",
        "navigation_root",
    ):
        assert not is_standard_gui_screen(name), name
    # Ren'Py's real variant conventions still classify.
    assert is_standard_gui_screen("navigation2")
    assert is_standard_gui_screen("quick_menu2")
    assert is_standard_gui_screen("save_screen")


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


def test_gui_control_assets_do_not_borrow_jump_target_backgrounds() -> None:
    verdict = classify_composite(
        name="interactUIDND",
        kind="screen",
        fallback_sources=["dndCabins1", "dndCenter"],
        control_sources=["gui/nav/right.png", "gui/nav/right-hover.png"],
        action_classes=["Jump"],
    )
    assert verdict.category == "gameplay"
    assert verdict.total_assets == 2
    assert verdict.gui_assets == 2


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


def test_assets_mode_never_drops_a_render_action_screen() -> None:
    """The photo-UI screens carry no Jump at all — only SetVariable widgets
    that change what the player sees. They are gameplay."""
    verdict = classify_composite(
        name="sexUI",
        kind="screen",
        sources=["gui/sexui.png"],
        action_classes=["SetVariable"],
    )
    assert verdict.category == "assets"
    assert not should_filter(verdict, "assets", kind="screen")
    assert not should_filter(verdict, "all", kind="screen")


def test_assets_mode_never_drops_a_screen_local_state_screen() -> None:
    """Custom HUDs are commonly driven by screen-local state actions; a
    screen whose only widget actions are those is classified assets and
    must survive assets/all (render rather than drop)."""
    for action in (
        "SetScreenVariable",
        "ToggleScreenVariable",
        "SetLocalVariable",
        "SetDict",
        "ToggleField",
        "Function",
    ):
        verdict = classify_composite(
            name="customHud",
            kind="screen",
            sources=["gui/hud.png"],
            action_classes=[action],
        )
        assert not should_filter(verdict, "assets", kind="screen"), action
        assert not should_filter(verdict, "all", kind="screen"), action


def test_navigation_actions_do_not_protect_a_pure_gui_screen() -> None:
    """Show/Hide are navigation, like the menu-closing Return: they do not
    make a screen gameplay, so a pure-GUI screen carrying only them is
    still droppable in assets/all."""
    verdict = classify_composite(
        name="customOverlay",
        kind="screen",
        sources=["gui/overlay.png"],
        action_classes=["Show", "Hide"],
    )
    assert verdict.category == "assets"
    assert should_filter(verdict, "assets", kind="screen")


def test_all_mode_is_an_alias_of_assets() -> None:
    """The documented screens-vs-images split is not implemented: `all`
    must behave exactly like `assets` for every category, or the docs lie."""
    cases = [
        classify_composite(name="say", kind="screen"),
        classify_composite(
            name="console", kind="screen", defined_at={"file": "renpy/common/_console.rpy"}
        ),
        classify_composite(name="hud", kind="screen", sources=["gui/hud.png"]),
        classify_composite(
            name="ha", kind="layeredimage", sources=["chars/ha/body.png"]
        ),
        classify_composite(
            name="mix", kind="screen", sources=["gui/a.png", "chars/ha/body.png"]
        ),
    ]
    for verdict in cases:
        for mode in ("assets", "all"):
            assert should_filter(verdict, mode, kind="screen") == should_filter(
                verdict, "assets", kind="screen"
            )


def test_uppercase_mode_behaves_like_lowercase() -> None:
    """`should_filter` lowercases; the stripping step must agree, or a
    programmatic 'ASSETS' filters a composite but never strips it."""
    verdict = classify_composite(name="hud", kind="screen", sources=["gui/hud.png"])
    assert should_filter(verdict, "ASSETS", kind="screen")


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
    # A pure-GUI IMAGE composite is dropped too (the game owner accepted
    # the DnD battle art under gui/ going with it).
    assert should_filter(assets, "assets", kind="layeredimage")
    assert should_filter(assets, "assets", kind="displayable")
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


def test_plan_composites_strips_gui_layers_from_mixed_composites(
    tmp_path: Path,
) -> None:
    """A mixed composite keeps its states but loses the gui/ layers: the
    game draws those from the unconverted originals."""
    shard = load_shard(
        _write_shard(
            tmp_path / "s.ndjson",
            [
                {"type": "meta", "renpy_version": "8.3.2"},
                _screen_def(
                    "mixed",
                    sources=("gui/hud.png", "chars/ha/body.png"),
                ),
            ],
        )
    )
    composites, _ = plan_composites(shard, gui_filter="assets")
    rec = composites[0]
    assert rec.metadata["gui"]["category"] == "mixed"
    assert rec.metadata["renderable"] is True
    assert not rec.metadata.get("gui_emptied")
    assert rec.metadata["gui_components_stripped"] == 1
    assert len(rec.states) == 1
    assert [c.source for c in rec.states[0].components] == ["chars/ha/body.png"]
    # The per-state evidence: the count and the component_count were
    # derived pre-strip and must not lie afterwards.
    assert rec.states[0].state["gui_components_stripped"] == 1
    assert rec.states[0].state["component_count"] == 1


def test_plan_composites_never_silently_empties_a_protected_screen(
    tmp_path: Path,
) -> None:
    """A screen whose every component is gui/ art and whose widget actions
    advance the story is classified gameplay — the guard protects it — and
    then stripping removed every layer anyway: 14 such screens rendered as
    empty files. The composite is now a named non-renderable decision."""
    shard = load_shard(
        _write_shard(
            tmp_path / "s.ndjson",
            [
                {"type": "meta", "renpy_version": "8.3.2"},
                _screen_def(
                    "journal",
                    sources=("gui/journal.png",),
                    action_classes=("Jump", "SetVariable"),
                ),
            ],
        )
    )
    composites, _ = plan_composites(shard, gui_filter="assets")
    rec = composites[0]
    assert rec.metadata["gui"]["category"] == "gameplay"
    assert rec.metadata["gui_emptied"] is True
    assert rec.metadata["renderable"] is False
    assert not rec.metadata.get("gui_filtered")
    assert rec.metadata["gui_components_stripped"] == 1
    emptied = rec.metadata["gui_states_emptied"]
    assert len(emptied) == 1
    assert emptied[0]["components"] == 1
    assert rec.states == []


def test_plan_composites_drops_only_the_emptied_states(tmp_path: Path) -> None:
    """One all-gui state among mixed states must not cost the composite:
    the emptied state goes, the rest keep rendering."""
    shard = load_shard(
        _write_shard(
            tmp_path / "s.ndjson",
            [
                {"type": "meta", "renpy_version": "8.3.2"},
                {
                    "type": "image_def",
                    "name": "wardrobe",
                    "tag": "wardrobe",
                    "kind": "screen",
                    "files": [],
                    "components": [],
                    "defined_at": {"file": "game/screens.rpy", "line": 1},
                    "action_classes": ["Jump", "SetVariable"],
                    "states": [
                        {
                            "attrs": [],
                            "components": [
                                {"source": "gui/wardrobe.png", "kind": "file", "zorder": 0}
                            ],
                        },
                        {
                            "attrs": ["open"],
                            "components": [
                                {"source": "gui/wardrobe.png", "kind": "file", "zorder": 0},
                                {"source": "chars/ha/body.png", "kind": "file", "zorder": 1},
                            ],
                        },
                    ],
                },
            ],
        )
    )
    composites, _ = plan_composites(shard, gui_filter="assets")
    rec = composites[0]
    assert rec.metadata["renderable"] is True
    assert not rec.metadata.get("gui_emptied")
    assert rec.metadata["gui_states_emptied"]
    assert len(rec.states) == 1
    assert [c.source for c in rec.states[0].components] == ["chars/ha/body.png"]


def test_plan_composites_resolves_uses_images_through_the_registry(
    tmp_path: Path,
) -> None:
    """``uses_images`` are image NAMES, not paths: feeding them to the
    classifier as asset sources could never match a GUI root, it only
    inflated the asset total and flipped four gameplay screens to mixed."""
    shard = load_shard(
        _write_shard(
            tmp_path / "s.ndjson",
            [
                {"type": "meta", "renpy_version": "8.3.2"},
                _screen_def(
                    "hudScreen",
                    sources=("gui/hud.png",),
                ),
                _screen_def(
                    "unknownRef",
                    sources=("gui/hud.png",),
                ),
                {
                    "type": "image_def",
                    "name": "combatGhost",
                    "tag": "combatGhost",
                    "kind": "displayable",
                    "files": [],
                    "components": [],
                    "states": [
                        {
                            "attrs": [],
                            "components": [
                                {"source": "chars/ghost/body.png", "kind": "file", "zorder": 0}
                            ],
                        }
                    ],
                },
            ],
        )
    )
    # Wire the static references AFTER load: _screen_def has no key for it.
    records = _iter_shard(tmp_path / "s.ndjson")
    for rec in records:
        if rec.get("name") == "hudScreen":
            rec["uses_images"] = ["combatGhost"]
        if rec.get("name") == "unknownRef":
            rec["uses_images"] = ["notInTheRegistry"]
    (tmp_path / "s.ndjson").write_text(
        "\n".join(json.dumps(r) for r in records), encoding="utf-8"
    )
    shard = load_shard(tmp_path / "s.ndjson")
    composites, _ = plan_composites(shard, gui_filter="assets")
    by_name = {c.name: c for c in composites}

    # hudScreen: gui/ hud + the referenced image's gameplay art = mixed,
    # never filtered. The reference became computable evidence.
    hud = by_name["hudScreen"]
    assert hud.metadata["gui"]["category"] == "mixed"
    assert hud.metadata["gui"]["total_assets"] == 2
    assert not hud.metadata.get("static_references")

    # A name that resolves to nothing is still recorded — as a reference,
    # not as an asset that feeds the ratio.
    unknown = by_name["unknownRef"]
    assert unknown.metadata["gui"]["category"] == "assets"
    assert unknown.metadata["static_references"] == ["notInTheRegistry"]
    assert unknown.metadata["gui"]["total_assets"] == 1


def _iter_shard(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_plan_composites_rejects_an_unknown_mode(tmp_path: Path) -> None:
    shard = load_shard(
        _write_shard(
            tmp_path / "s.ndjson",
            [
                {"type": "meta", "renpy_version": "8.3.2"},
                _screen_def("say"),
            ],
        )
    )
    with pytest.raises(ValueError, match="gui filter mode"):
        plan_composites(shard, gui_filter="bogus")


def test_plan_composites_records_the_filter_mode(tmp_path: Path) -> None:
    shard = load_shard(
        _write_shard(
            tmp_path / "s.ndjson",
            [
                {"type": "meta", "renpy_version": "8.3.2"},
                _screen_def("say"),
            ],
        )
    )
    composites, _ = plan_composites(shard, gui_filter="standard")
    assert composites[0].metadata["gui"]["mode"] == "standard"
