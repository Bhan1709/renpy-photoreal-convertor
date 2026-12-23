"""Tests for the runtime shard merge module (pure host-side logic)."""

from __future__ import annotations

import json
from pathlib import Path

from converter.composite.merge import (
    build_character_records,
    build_scene_records,
    load_shard,
    map_usages,
    merge_playthrough_states,
    plan_composites,
    plan_states,
    to_component_ref,
)


def _write_shard(path: Path, records: list[dict]) -> Path:
    path.write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
    )
    return path


def _meta() -> dict:
    return {
        "type": "meta",
        "renpy_version": "8.3.2",
        "screen_width": 1920,
        "screen_height": 1080,
    }


def test_load_shard(tmp_path: Path) -> None:
    shard_path = _write_shard(
        tmp_path / "shard.ndjson",
        [
            _meta(),
            {"type": "image_def", "name": "ha", "tag": "ha", "kind": "layeredimage", "components": []},
            {"type": "usage", "statement": "show", "name": "ha", "tag": "ha", "source_file": "game/a.rpy", "line": 5},
            {"type": "character", "variable": "h", "name": "Hazel", "image_tag": "ha"},
        ],
    )
    shard = load_shard(shard_path)
    assert shard.meta["renpy_version"] == "8.3.2"
    assert len(shard.image_defs) == 1
    assert len(shard.usages) == 1
    assert len(shard.characters) == 1


def test_to_component_ref_maps_dynamic_kind() -> None:
    ref = to_component_ref(
        {"source": "a.png", "kind": "file", "x": 10, "y": 20, "zorder": 3, "condition": "c", "group": "g", "attribute": "a"}
    )
    assert ref.source == "a.png"
    assert ref.kind == "file"
    assert (ref.x, ref.y, ref.zorder) == (10, 20, 3)
    assert ref.condition == "c"
    assert to_component_ref({"source": "@dynamic:x", "kind": "dynamic"}).kind == "displayable"


def test_plan_states_conditionswitch_groups_by_condition() -> None:
    image_def = {
        "name": "sw",
        "tag": "sw",
        "kind": "conditionswitch",
        "components": [
            {"source": "a1.png", "kind": "file", "condition": "condA"},
            {"source": "a2.png", "kind": "file", "condition": "condA"},
            {"source": "b1.png", "kind": "file", "condition": "True"},
        ],
    }
    states = plan_states(image_def)
    assert len(states) == 2
    assert states[0].suffix.startswith("__cond0_")
    assert [c.source for c in states[0].components] == ["a1.png", "a2.png"]
    assert states[0].state["condition"] == "condA"
    assert [c.source for c in states[1].components] == ["b1.png"]
    assert states[1].state["branch_index"] == 1


def test_plan_states_collapses_atl_animation_frames() -> None:
    image_def = {
        "name": "ani",
        "tag": "ani",
        "kind": "displayable",
        "components": [
            {"source": "f1.png", "kind": "file", "x": 0, "y": 0},
            {"source": "f2.png", "kind": "file", "x": 0, "y": 0},
            {"source": "bg.png", "kind": "file", "x": 100, "y": 0},
        ],
    }
    states = plan_states(image_def)
    assert len(states) == 1
    assert [c.source for c in states[0].components] == ["f1.png", "bg.png"]
    assert states[0].state["atl_frames_collapsed"] == 1


def test_plan_states_rejects_unresolved_independent_condition_combinations() -> None:
    image_def = {
        "name": "em",
        "tag": "em",
        "kind": "layeredimage",
        "components": [
            {"source": "body.png", "kind": "file", "zorder": 0},
            {"source": "brow.png", "kind": "file", "zorder": 1},
            {"source": "arm1.png", "kind": "file", "zorder": 2, "condition": "emmaArmL == 1"},
            {"source": "arm2.png", "kind": "file", "zorder": 3, "condition": "emmaArmL == 2"},
            {"source": "outfit_top.png", "kind": "file", "zorder": 4, "condition": 'emmaOutfit == "witch"'},
            {"source": "outfit_leg.png", "kind": "file", "zorder": 5, "condition": 'emmaOutfit == "witch"'},
        ],
    }
    states = plan_states(image_def)
    assert len(states) == 4
    base = states[0]
    assert base.suffix == ""
    assert [c.source for c in base.components] == ["body.png", "brow.png"]
    variants = states[1:]
    assert all(state.state["coverage"] == "unresolved" for state in variants)
    assert all(state.state["renderable"] is False for state in variants)
    assert all(
        state.state["integrity"]["status"] == "unsupported"
        for state in variants
    )
    witch = next(s for s in states if "witch" in s.suffix)
    assert [c.source for c in witch.components] == [
        "body.png",
        "brow.png",
        "outfit_top.png",
        "outfit_leg.png",
    ]
    assert not any(
        {"arm1.png", "outfit_top.png"}.issubset(
            {component.source for component in state.components}
        )
        for state in states
    )


def test_plan_states_gated_only_has_no_base_state() -> None:
    image_def = {
        "name": "x",
        "tag": "x",
        "kind": "layeredimage",
        "components": [
            {"source": "a.png", "kind": "file", "condition": "x == 1"},
            {"source": "b.png", "kind": "file", "condition": "x == 2"},
        ],
    }
    states = plan_states(image_def)
    assert len(states) == 2
    assert all(s.suffix.startswith("__if_") for s in states)
    assert all(s.components for s in states)
    assert all(s.state["coverage"] == "registry-variant" for s in states)
    assert all(s.state["integrity"]["status"] == "valid" for s in states)


def test_plan_states_uses_worker_full_stacks_and_dedups() -> None:
    base = [
        {"source": "body.png", "kind": "file", "zorder": 0},
        {"source": "arm1.png", "kind": "file", "zorder": 1, "resolved_condition": "emmaArmL == 1"},
    ]
    same_stack = list(base)
    variant = [
        {"source": "body.png", "kind": "file", "zorder": 0},
        {"source": "arm2.png", "kind": "file", "zorder": 1, "resolved_condition": "emmaArmL == 2"},
    ]
    image_def = {
        "name": "em",
        "tag": "em",
        "kind": "layeredimage",
        "states": [
            {"attrs": [], "components": base, "assumptions": 0},
            {"attrs": ["happy"], "components": same_stack, "assumptions": 0},  # duplicate stack
            {"attrs": ["waving"], "components": variant, "assumptions": 1},
        ],
    }
    states = plan_states(image_def)
    # 3 worker states -> 2 unique stacks (fingerprint dedup, user point 4)
    assert len(states) == 2
    assert states[0].suffix == ""
    assert states[0].state["coverage"] == "runtime-resolved"
    assert states[0].state["fingerprint"] == states[0].state["fingerprint"]
    waving = states[1]
    assert "waving" in waving.suffix
    assert waving.state["assumptions"] == 1
    assert [c.source for c in waving.components] == ["body.png", "arm2.png"]


def test_plan_states_single_default_and_non_renderable() -> None:
    simple = {"name": "bg", "tag": "bg", "kind": "simple", "components": [{"source": "b.png", "kind": "file"}]}
    states = plan_states(simple)
    assert len(states) == 1
    assert states[0].suffix == ""
    assert states[0].state["coverage"] == "registry-default"

    text = {"name": "text", "tag": "text", "kind": "displayable", "components": []}
    assert plan_states(text) == []


def _shard_fixture() -> list[dict]:
    return [
        _meta(),
        {
            "type": "image_def",
            "name": "ha",
            "tag": "ha",
            "kind": "layeredimage",
            "class": "LayeredImage",
            "components": [{"source": "chars/ha/body.png", "kind": "file"}],
            "layers_meta": [],
            "groups": {},
            "files": ["chars/ha/body.png"],
        },
        {
            "type": "image_def",
            "name": "bgRoom",
            "tag": "bgRoom",
            "kind": "simple",
            "class": "Image",
            "components": [{"source": "bgs/room.png", "kind": "file"}],
            "files": ["bgs/room.png"],
        },
        {"type": "usage", "statement": "show", "name": "ha he5", "tag": "ha", "attributes": ["he5"], "source_file": "game/a.rpy", "line": 10},
        {"type": "usage", "statement": "show", "name": "ha he5", "tag": "ha", "attributes": ["he5"], "source_file": "game/a.rpy", "line": 10},
        {"type": "usage", "statement": "hide", "name": "ha", "tag": "ha", "source_file": "game/a.rpy", "line": 20},
        {"type": "usage", "statement": "scene", "name": "bgRoom", "tag": "bgRoom", "source_file": "game/a.rpy", "line": 1},
        {"type": "usage", "statement": "say", "speaker": "h", "source_file": "game/a.rpy", "line": 12, "label": "room"},
        {"type": "character", "variable": "h", "name": "Hazel", "image_tag": "ha", "dynamic": False, "who_args_keys": ["color"]},
    ]


def test_map_usages_attaches_by_tag_and_dedups(tmp_path: Path) -> None:
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _shard_fixture()))
    mapped = map_usages(shard.image_defs, shard.usages)
    ha = mapped["ha"]
    assert len(ha) == 2  # duplicate show deduped, hide attached
    assert {u["statement"] for u in ha} == {"show", "hide"}
    show = next(u for u in ha if u["statement"] == "show")
    assert show["attributes"] == ["he5"]
    assert mapped["bgRoom"][0]["statement"] == "scene"


def test_map_usages_preserves_shared_site_attribute_variants(tmp_path: Path) -> None:
    records = _shard_fixture()
    records.append(
        {
            "type": "usage",
            "statement": "show",
            "name": "ha he5",
            "tag": "ha",
            "attributes": ["he5"],
            "cumulative_attrs": ["he5", "hb1"],
            "source_file": "game/a.rpy",
            "line": 10,
        }
    )
    shard = load_shard(_write_shard(tmp_path / "variants.ndjson", records))
    shows = [
        usage
        for usage in map_usages(shard.image_defs, shard.usages)["ha"]
        if usage["statement"] == "show"
    ]
    assert len(shows) == 2
    assert {tuple(usage["cumulative_attrs"]) for usage in shows} == {
        (),
        ("he5", "hb1"),
    }


def test_map_usages_unwraps_quoted_expression_name(tmp_path: Path) -> None:
    records = _shard_fixture() + [
        {
            "type": "usage",
            "statement": "show",
            "name": '"bgRoom"',
            "tag": '"bgRoom"',
            "source_file": "game/a.rpy",
            "line": 42,
        }
    ]
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", records))
    mapped = map_usages(shard.image_defs, shard.usages)
    assert any(u["line"] == 42 for u in mapped["bgRoom"])


def test_nested_image_part_with_states_renders_standalone(tmp_path: Path) -> None:
    """A nested part with planned states of its own still ships standalone:
    the registry references the tag, so runtime substitution needs the file
    even where a parent also bakes the pixels in. The part_of metadata keeps
    documenting the parents."""
    records = [
        _meta(),
        {
            "type": "image_def",
            "name": "bgHome",
            "tag": "bgHome",
            "kind": "layeredimage",
            "components": [{"source": "bgs/home/day.jpg", "kind": "file"}],
            "states": [
                {
                    "coverage": "runtime-resolved",
                    "components": [{"source": "bgs/home/day.jpg", "kind": "file"}],
                }
            ],
            "nested_images": ["homeFurniture"],
        },
        {
            "type": "image_def",
            "name": "homeFurniture",
            "tag": "homeFurniture",
            "kind": "layeredimage",
            "components": [{"source": "bgs/home/furniture.png", "kind": "file"}],
        },
        {
            "type": "usage",
            "statement": "scene",
            "name": "bgHome",
            "tag": "bgHome",
            "source_file": "game/home.rpy",
            "line": 10,
        },
    ]
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", records))
    composites, _summaries = plan_composites(shard)
    by_name = {c.name: c for c in composites}
    part = by_name["homeFurniture"]
    assert part.metadata["part_of"] == ["bgHome"]
    # With planned states of its own the part renders standalone (the game
    # registry references the tag), while still documented as a part.
    assert part.metadata["renderable"] is not False
    assert part.states
    assert by_name["bgHome"].metadata["renderable"] is not False


def test_nested_image_part_still_renderable_when_shown_directly(tmp_path: Path) -> None:
    records = [
        _meta(),
        {
            "type": "image_def",
            "name": "bgHome",
            "tag": "bgHome",
            "kind": "layeredimage",
            "components": [{"source": "bgs/home/day.jpg", "kind": "file"}],
            "nested_images": ["homeFurniture"],
        },
        {
            "type": "image_def",
            "name": "homeFurniture",
            "tag": "homeFurniture",
            "kind": "layeredimage",
            "components": [{"source": "bgs/home/furniture.png", "kind": "file"}],
        },
        {
            "type": "usage",
            "statement": "show",
            "name": "homeFurniture",
            "tag": "homeFurniture",
            "source_file": "game/home.rpy",
            "line": 20,
        },
    ]
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", records))
    composites, _summaries = plan_composites(shard)
    part = next(c for c in composites if c.name == "homeFurniture")
    assert "part_of" not in part.metadata
    assert part.metadata["renderable"] is not False


def test_plan_composites_links_character_and_usages(tmp_path: Path) -> None:
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _shard_fixture()))
    composites, summaries = plan_composites(shard)
    by_name = {c.name: c for c in composites}
    ha = by_name["ha"]
    assert ha.character == "Hazel"
    assert len(ha.usages) == 2
    assert ha.states[0].components[0].source == "chars/ha/body.png"
    assert summaries["ha"][0]["usages"] == 2
    assert by_name["bgRoom"].character is None


def test_build_character_records_counts_dialogue(tmp_path: Path) -> None:
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _shard_fixture()))
    _composites, summaries = plan_composites(shard)
    records = build_character_records(shard.characters, shard.usages, summaries)
    assert len(records) == 1
    rec = records[0]
    assert rec["variable"] == "h"
    assert rec["display_name"] == "Hazel"
    assert rec["image_tag"] == "ha"
    assert rec["dialogue_count"] == 1
    assert rec["composites"][0]["name"] == "ha"


def test_build_scene_records_associates_speakers(tmp_path: Path) -> None:
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _shard_fixture()))
    scenes = build_scene_records(shard.usages, {"h": "Hazel"})
    assert len(scenes) == 1
    scene = scenes[0]
    assert scene["name"] == "bgRoom"
    assert scene["say_count"] == 1
    assert scene["speakers"] == ["Hazel"]
    assert scene["speaker_variables"] == ["h"]
    assert scene["shown_tags"] == ["ha"]


def test_merge_playthrough_states_adds_and_dedups(tmp_path: Path) -> None:
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _shard_fixture()))
    composites, _summaries = plan_composites(shard)
    ha = next(c for c in composites if c.name == "ha")
    base_count = len(ha.states)

    pt_state = {
        "type": "state",
        "tag": "ha",
        "fingerprint": "abc123def456",
        "attrs": ["he5"],
        "speaker": "h",
        "file": "game/a.rpy",
        "line": 99,
        "side_image": "side ha.png",
        "components": [
            {"source": "chars/ha/body.png", "kind": "file", "zorder": 0},
            {"source": "chars/ha/arm2.png", "kind": "file", "zorder": 1, "flip_x": True},
        ],
    }
    added = merge_playthrough_states(composites, [pt_state, dict(pt_state)])
    assert added == 1  # duplicate fingerprint deduped

    ha = next(c for c in composites if c.name == "ha")
    assert len(ha.states) == base_count + 1
    st = ha.states[-1]
    from converter.composite.fingerprint import pixel_fp

    expected_fp = pixel_fp(pt_state["components"])
    assert expected_fp != "abc123def456"
    assert st.suffix.startswith(f"__pt_{expected_fp}")
    assert st.state["fingerprint"] == expected_fp
    assert st.state["coverage"] == "playthrough"
    assert st.state["speaker"] == "h"
    assert [c.source for c in st.components] == ["chars/ha/body.png", "chars/ha/arm2.png"]
    assert st.components[1].flip_x is True


def test_merge_playthrough_states_revives_unresolved_composite(tmp_path: Path) -> None:
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _shard_fixture()))
    composites, _summaries = plan_composites(shard)
    ha = next(c for c in composites if c.name == "ha")
    ha.metadata["renderable"] = False
    ha.metadata["all_states_unresolved"] = True

    added = merge_playthrough_states(
        composites,
        [
            {
                "type": "state",
                "tag": "ha",
                "fingerprint": "abc123def456",
                "attrs": ["he5"],
                "components": [
                    {"source": "chars/ha/body.png", "kind": "file"}
                ],
            }
        ],
    )

    assert added == 1
    assert ha.metadata["renderable"] is True
    assert "all_states_unresolved" not in ha.metadata


def test_merge_playthrough_states_creates_dynamic_tag(tmp_path: Path) -> None:
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _shard_fixture()))
    composites, _summaries = plan_composites(shard)
    before = len(composites)
    pt_state = {
        "type": "state",
        "tag": "mysteryGirl",
        "fingerprint": "fff000111222",
        "attrs": [],
        "components": [{"source": "bgs/night.png", "kind": "file"}],
    }
    added = merge_playthrough_states(composites, [pt_state])
    assert added == 1
    assert len(composites) == before + 1
    new = next(c for c in composites if c.tag == "mysteryGirl")
    assert new.metadata.get("dynamic_name") is True
    assert new.states[0].state["coverage"] == "playthrough"


def test_merge_playthrough_quoted_tag_prefers_registered_image(tmp_path: Path) -> None:
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _shard_fixture()))
    composites, _summaries = plan_composites(shard)
    before = len(composites)

    added = merge_playthrough_states(
        composites,
        [
            {
                "type": "state",
                "tag": '"bgRoom"',
                "attrs": [],
                "components": [{"source": "bgs/room-variant.png", "kind": "file"}],
            },
            {
                "type": "state",
                "tag": '"bgs/home/letter.png"',
                "attrs": [],
                "components": [{"source": "bgs/home/letter.png", "kind": "file"}],
            },
        ],
    )

    assert added == 2
    assert len(composites) == before + 1
    room = next(c for c in composites if c.tag == "bgRoom")
    assert any(
        component.source == "bgs/room-variant.png"
        for state in room.states
        for component in state.components
    )
    direct = next(c for c in composites if c.tag == '"bgs/home/letter.png"')
    assert direct.metadata["dynamic_name"] is True


def test_merge_playthrough_states_preserves_native_empty_dynamic_tag(tmp_path: Path) -> None:
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _shard_fixture()))
    composites, _summaries = plan_composites(shard)
    before = len(composites)

    added = merge_playthrough_states(
        composites,
        [
            {
                "type": "state",
                "tag": "bgCabins4",
                "fingerprint": "empty000",
                "attrs": [],
                "file": "game/cabins.rpy",
                "line": 3069,
                "components": [],
            }
        ],
    )

    assert added == 1
    assert len(composites) == before + 1
    native = next(c for c in composites if c.tag == "bgCabins4")
    assert native.metadata.get("renderable") is False
    assert native.states[0].state["coverage"] == "playthrough"
    assert native.states[0].state["renderable"] is False
    assert native.states[0].components == []


def test_playthrough_duplicate_tag_uses_nearest_same_file_site() -> None:
    from converter.composite.merge import RuntimeComposite, merge_playthrough_states

    def record(line: int) -> RuntimeComposite:
        return RuntimeComposite(
            name="q1cg3",
            tag="q1cg3",
            kind="screen",
            character=None,
            states=[],
            usages=[{"source_file": "game/a.rpyc", "line": line}],
            components=[],
            metadata={"renderable": True},
        )

    composites = [record(100), record(200)]
    added = merge_playthrough_states(
        composites,
        [
            {
                "type": "state",
                "tag": "q1cg3",
                "fingerprint": "nearby",
                "file": "game/a.rpyc",
                "line": 195,
                "components": [{"source": "xxx/q1cg3/bg1.jpg", "kind": "file"}],
            }
        ],
    )
    assert added == 1
    assert len(composites[1].states) == 1
    assert not composites[0].states


def test_playthrough_frame_sequence_is_native_animation_not_static_dispatch(tmp_path: Path) -> None:
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _shard_fixture()))
    composites, _summaries = plan_composites(shard)
    frames = [
        {
            "type": "state",
            "tag": "butterfly1",
            "fingerprint": "frame1",
            "attrs": [],
            "components": [{"source": "bgs/butterfly1.png", "kind": "file"}],
        },
        {
            "type": "state",
            "tag": "butterfly1",
            "fingerprint": "frame2",
            "attrs": [],
            "components": [{"source": "bgs/butterfly2.png", "kind": "file"}],
        },
    ]

    assert merge_playthrough_states(composites, frames) == 2
    butterfly = next(c for c in composites if c.tag == "butterfly1")
    animation = butterfly.metadata["animation"]
    assert animation["frames"] == ["bgs/butterfly1.png", "bgs/butterfly2.png"]
    assert animation["full_static_scene"] is False
    assert butterfly.metadata["standalone"]["role"] == "scene-overlay"


def test_playthrough_overrides_are_scoped_to_definition_dimensions(tmp_path: Path) -> None:
    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _shard_fixture()))
    composites, _summaries = plan_composites(shard)
    ha = next(c for c in composites if c.name == "ha")
    ha.states[0].state["symbolic_overrides"] = {"hazelArmL": "1"}
    pt_state = {
        "type": "state",
        "tag": "ha",
        "fingerprint": "abc123def456",
        "attrs": [],
        "components": [{"source": "chars/ha/body.png", "kind": "file"}],
        "symbolic_overrides": {"hazelArmL": "2", "unrelated": "999"},
    }
    assert merge_playthrough_states(composites, [pt_state]) == 1
    assert ha.states[-1].state["symbolic_overrides"] == {"hazelArmL": "2"}


def test_plan_states_preserves_worker_state_metadata() -> None:
    """P0.5: coverage / symbolic_overrides / state_tag survive the merge."""
    comps = [{"source": "body.png", "kind": "file", "zorder": 0}]
    image_def = {
        "name": "am",
        "tag": "am",
        "kind": "layeredimage",
        "states": [
            {
                "attrs": ["ab4", "am2"],
                "components": comps,
                "assumptions": 0,
                "coverage": "partial",
                "missing_groups": ["amberBoobs"],
                "symbolic_overrides": {"amberArmR": "1"},
                "state_tag": "v_amberArmR_1",
            },
            {
                "attrs": ["ab1"],
                "components": [{"source": "x.png", "kind": "file", "zorder": 0}],
                "assumptions": 0,
                "coverage": "unobserved-constructible",
            },
        ],
    }
    states = plan_states(image_def)
    assert len(states) == 2
    first = states[0].state
    assert first["coverage"] == "partial"
    assert first["missing_groups"] == ["amberBoobs"]
    assert first["symbolic_overrides"] == {"amberArmR": "1"}
    assert first["state_tag"] == "v_amberArmR_1"
    assert states[1].state["coverage"] == "unobserved-constructible"


def test_plan_states_preserves_grounding_verdict() -> None:
    """P0.11: the worker's grounding field must reach the manifest so a
    consumer can refuse a defaults-resolved state in favor of a grounded one."""
    comps = [{"source": "body.png", "kind": "file", "zorder": 0}]
    grounded_comps = [{"source": "hoodie.png", "kind": "file", "zorder": 0}]
    image_def = {
        "name": "sa",
        "tag": "sa",
        "kind": "layeredimage",
        "states": [
            {
                "attrs": ["se3", "sm3"],
                "components": comps,
                "assumptions": 0,
                "coverage": "runtime-resolved",
                "grounding": "defaults",
            },
            {
                "attrs": ["se3", "sm3"],
                "components": grounded_comps,
                "assumptions": 0,
                "coverage": "runtime-resolved",
                "grounding": "site",
                "symbolic_overrides": {"samaArmL": "100"},
                "state_tag": "v_samaArmL_100",
            },
        ],
    }
    states = plan_states(image_def)
    assert len(states) == 2
    assert states[0].state["grounding"] == "defaults"
    assert states[1].state["grounding"] == "site"


def test_build_unresolved_review_classifies_all_classes() -> None:
    """The review file must separate the three unrenderable classes with a
    diagnosis each: unknown store values, screen errors, missing files."""
    from converter.composite.merge import build_unresolved_review, load_shard

    shard_path = _write_shard(
        Path("shard_review.ndjson"),
        [
            _meta(),
            {
                "type": "error",
                "where": "screen-eval:tilePuzzle",
                "error": "NameError: name 'randomPuzzle' is not defined",
            },
            {
                "type": "image_def",
                "name": "tile1",
                "tag": "tile1",
                "kind": "layeredimage",
                "components": [],
                "states": [
                    {
                        "attrs": [],
                        "components": [],
                        "assumptions": 0,
                        "coverage": "unresolved",
                        "renderable": False,
                        "assumed_dims": ["randomPuzzle"],
                        "produced_by": [
                            {"file": "game/script.rpyc", "line": 10, "label": "puzzleStart"}
                        ],
                    }
                ],
            },
            {
                "type": "image_def",
                "name": "kat",
                "tag": "kat",
                "kind": "layeredimage",
                "components": [],
                "states": [
                    {
                        "attrs": ["km3"],
                        "components": [],
                        "assumptions": 0,
                        "coverage": "unresolved",
                        "renderable": False,
                        "assumed_dims": ["kateyTop"],
                        "assumption_evidence": [
                            {
                                "selected": "kateyBra=0",
                                "ungrounded_dim": "kateyTop",
                                "missing_condition": "kateyBra == 0 and kateyTop == 0",
                                "default": "1",
                            }
                        ],
                    }
                ],
            },
        ],
    )
    shard = load_shard(shard_path)
    records = [
        {
            "name": "bgEntrance",
            "tag": "bgEntrance",
            "states": [
                {
                    "suffix": "__base",
                    "status": "skipped",
                    "error": "no renderable placements; missing: bgs/bgEntrance.jpg",
                }
            ],
        },
        {
            "name": "bgForest2",
            "tag": "bgForest2",
            "states": [
                {
                    "suffix": "__base",
                    "status": "rendered",
                    "error": "missing components: bgs/forest/bgForest2Morning.jpg",
                    "missing_components": "missing components: bgs/forest/bgForest2Morning.jpg",
                }
            ],
        },
    ]
    review = build_unresolved_review(shard, records)
    assert review["summary"]["unresolved_states"] == 2
    assert review["summary"]["screen_errors"] == 1
    assert review["summary"]["missing_component_states"] == 2
    causes = {u["composite"]: u["cause"] for u in review["unresolved_states"]}
    assert causes == {"tile1": "store-value-unknown", "kat": "condition-coupled-default"}
    assert "randomPuzzle" in review["screen_errors"][0]["diagnosis"]
    actions = {m["composite"]: m["action"] for m in review["missing_component_states"]}
    assert actions == {
        "bgEntrance": "skipped-all-components-missing",
        "bgForest2": "rendered-without",
    }
    shard_path.unlink()


def test_unresolved_review_links_playthrough_captures() -> None:
    """Path A bridge: an unresolved state whose tag received an engine-
    resolved playthrough capture must be linked to it in the review file."""
    from converter.composite.merge import build_unresolved_review, load_shard

    shard_path = _write_shard(
        Path("shard_review_pt.ndjson"),
        [
            _meta(),
            {
                "type": "image_def",
                "name": "pe",
                "tag": "pe",
                "kind": "layeredimage",
                "components": [],
                "states": [
                    {
                        "attrs": ["pm3"],
                        "components": [],
                        "assumptions": 0,
                        "coverage": "unresolved",
                        "renderable": False,
                        "assumed_dims": ["penelopeBoobs"],
                    }
                ],
            },
        ],
    )
    shard = load_shard(shard_path)
    records = [
        {
            "name": "pe",
            "tag": "pe",
            "states": [
                {
                    "suffix": "__pt_abc123",
                    "state": {
                        "coverage": "playthrough",
                        "fingerprint": "abc123",
                        "attrs": ["pm3"],
                        "file": "game/social.rpyc",
                        "line": 9614,
                    },
                }
            ],
        },
        {"name": "ha", "tag": "ha", "states": []},
    ]
    review = build_unresolved_review(shard, records)
    u = review["unresolved_states"][0]
    assert u["playthrough_linked"] is True
    assert u["playthrough_captures"] == 1
    assert u["playthrough_examples"][0]["file"] == "game/social.rpyc"
    assert review["summary"]["unresolved_playthrough_linked"] == 1
    shard_path.unlink()


def test_unresolved_review_excludes_states_with_grounded_twin() -> None:
    """The review file is the human-attention list: a state whose attribute
    set already has a grounded, renderable sibling is resolved for
    downstream purposes and is counted, not listed."""
    from converter.composite.merge import build_unresolved_review, load_shard

    shard_path = _write_shard(
        Path("shard_review_twin.ndjson"),
        [
            _meta(),
            {
                "type": "image_def",
                "name": "pe",
                "tag": "pe",
                "kind": "layeredimage",
                "components": [],
                "states": [
                    {
                        "attrs": ["pm3", "pe7"],
                        "components": [],
                        "assumptions": 0,
                        "coverage": "unresolved",
                        "renderable": False,
                        "assumed_dims": ["penelopeBoobs"],
                    },
                    {
                        "attrs": ["pm3", "pe7"],
                        "components": [{"source": "a.png", "kind": "file"}],
                        "assumptions": 0,
                        "coverage": "runtime-resolved",
                        "symbolic_overrides": {"samaArmL": "100"},
                    },
                    {
                        "attrs": ["pb5"],
                        "components": [],
                        "assumptions": 0,
                        "coverage": "unresolved",
                        "renderable": False,
                        "assumed_dims": ["penelopeBoobs"],
                    },
                ],
            },
        ],
    )
    shard = load_shard(shard_path)
    review = build_unresolved_review(shard, [])
    # (pm3, pe7) has a grounded twin: excluded and counted. (pb5) has none:
    # listed for human review.
    assert review["summary"]["unresolved_states"] == 1
    assert review["summary"]["resolved_by_grounded_twin"] == 1
    assert [u["attrs"] for u in review["unresolved_states"]] == [["pb5"]]
    shard_path.unlink()


def test_unresolved_review_flags_art_gap_states() -> None:
    """A rendered state whose dim value has art elsewhere in the same
    screen but satisfies no guard that draws it is a game-art gap
    (amXS1V1: head=1 + eyes=3 - there is no h1eyes3.png; the amSex1Replay
    label resets amXS1_head but not amXS1_eyes)."""
    from converter.composite.merge import build_unresolved_review, load_shard

    shard_path = _write_shard(
        Path("shard_review_artgap.ndjson"),
        [
            _meta(),
            {
                "type": "image_def",
                "name": "amXS1V1",
                "tag": "amXS1V1",
                "kind": "screen",
                "components": [],
                "art_guards": [
                    {
                        "file": "xxx/am/h1eyes1.png",
                        "raw": "amXS1_head == 1 and amXS1_eyes == 1",
                        "atoms": [
                            ["==", "amXS1_head", "1"],
                            ["==", "amXS1_eyes", "1"],
                        ],
                    },
                    {
                        "file": "xxx/am/h1eyes2.png",
                        "raw": "amXS1_head == 1 and amXS1_eyes == 2",
                        "atoms": [
                            ["==", "amXS1_head", "1"],
                            ["==", "amXS1_eyes", "2"],
                        ],
                    },
                    {
                        # head=1 also draws brows/mouth art independent of
                        # the eyes value (as in the real screen): a state
                        # that satisfies one of those guards HAS art for
                        # its head value, so only the eyes value is gapped.
                        "file": "xxx/am/h1brows1.png",
                        "raw": "amXS1_head == 1 and amXS1_brows == 1",
                        "atoms": [
                            ["==", "amXS1_head", "1"],
                            ["==", "amXS1_brows", "1"],
                        ],
                    },
                    {
                        "file": "xxx/am/h2eyes3.png",
                        "raw": "amXS1_head == 2 and amXS1_eyes == 3",
                        "atoms": [
                            ["==", "amXS1_head", "2"],
                            ["==", "amXS1_eyes", "3"],
                        ],
                    },
                    {
                        # A False flag hiding art is intended mode
                        # switching, never a gap.
                        "file": "xxx/am/bra.png",
                        "raw": "amXS1_bra and amXS1_female",
                        "atoms": [
                            ["truthy", "amXS1_bra", ""],
                            ["truthy", "amXS1_female", ""],
                        ],
                    },
                    {
                        "file": "xxx/am/h1mouth2.png",
                        "raw": "amXS1_head == 1 and amXS1_mouth == 2",
                        "atoms": [
                            ["==", "amXS1_head", "1"],
                            ["==", "amXS1_mouth", "2"],
                        ],
                    },
                    {
                        "file": "xxx/am/h2mouth2.png",
                        "raw": "amXS1_head == 2 and amXS1_mouth == 2",
                        "atoms": [
                            ["==", "amXS1_head", "2"],
                            ["==", "amXS1_mouth", "2"],
                        ],
                    },
                    {
                        # `== False` is a MODE SWITCH (zoom off), not an
                        # enumerated value: a state in the other mode is
                        # not a gap even though it holds frame==2.
                        "file": "xxx/am/zoomFrame2.png",
                        "raw": "gibblyZoom == False and amFrame3 == 2",
                        "atoms": [
                            ["==", "gibblyZoom", "False"],
                            ["==", "amFrame3", "2"],
                        ],
                    },
                    {
                        # `== True` on the matched side is likewise a mode
                        # flag, never a "value with art".
                        "file": "xxx/am/monster.png",
                        "raw": "hazMon == True and amPose == 1",
                        "atoms": [
                            ["==", "hazMon", "True"],
                            ["==", "amPose", "1"],
                        ],
                    },
                    {
                        # Unjudgeable atom: the guard is skipped entirely.
                        "file": "xxx/am/cum.png",
                        "raw": "amXS1_cum >= 1 and amXS1_cum != 9",
                        "atoms": [
                            [">=", "amXS1_cum", "1"],
                            ["!=", "amXS1_cum", "9"],
                        ],
                    },
                ],
                "states": [
                    {
                        # GAP: eyes=3 has art (h2eyes3.png) but head=1
                        # blocks every guard that draws it.
                        "state_tag": "v_amXS1_head_1_amXS1_eyes_3",
                        "symbolic_overrides": {
                            "amXS1_head": "1",
                            "amXS1_eyes": "3",
                            "amXS1_brows": "1",
                        },
                        "components": [
                            {"source": "xxx/am/bg.jpg", "kind": "file"},
                            {"source": "xxx/am/h1brows1.png", "kind": "file"},
                        ],
                        "produced_by": [
                            {
                                "file": "game/eventReplays.rpyc",
                                "label": "amSex1Replay",
                                "line": 1614,
                            }
                        ],
                    },
                    {
                        # fine: h2eyes3's guard is satisfied here.
                        "state_tag": "v_amXS1_head_2_amXS1_eyes_3",
                        "symbolic_overrides": {
                            "amXS1_head": "2",
                            "amXS1_eyes": "3",
                        },
                        "components": [
                            {"source": "xxx/am/h2eyes3.png", "kind": "file"}
                        ],
                    },
                    {
                        # fine: h1eyes2's guard is satisfied here.
                        "state_tag": "v_amXS1_head_1_amXS1_eyes_2",
                        "symbolic_overrides": {
                            "amXS1_head": "1",
                            "amXS1_eyes": "2",
                            "amXS1_brows": "1",
                        },
                        "components": [
                            {"source": "xxx/am/h1eyes2.png", "kind": "file"},
                            {"source": "xxx/am/h1brows1.png", "kind": "file"},
                        ],
                    },
                    {
                        # fine: bra=False hiding bra.png is intended.
                        "state_tag": "v_amXS1_bra_False",
                        "symbolic_overrides": {
                            "amXS1_bra": "False",
                            "amXS1_female": "True",
                        },
                        "components": [],
                    },
                    {
                        # The overrides projection omits head (untracked):
                        # the eval store drew h1mouth2 under the default
                        # head=1, so the render CONTAINS the mouth-2 art.
                        # The old store-level rule flagged this (no guard
                        # for mouth==2 was "satisfied" - head is absent);
                        # the render-grounded rule must not.
                        "state_tag": "v_amXS1_mouth_2",
                        "symbolic_overrides": {"amXS1_mouth": "2"},
                        "components": [
                            {"source": "xxx/am/bg.jpg", "kind": "file"},
                            {"source": "xxx/am/h1mouth2.png", "kind": "file"},
                        ],
                    },
                    {
                        # Zoom mode ON with frame==2: the zoomed art needs
                        # zoom OFF; the boolean blocker is intended mode
                        # switching, never a gap.
                        "state_tag": "v_zoom_off_frame2",
                        "symbolic_overrides": {
                            "gibblyZoom": "True",
                            "amFrame3": "2",
                        },
                        "components": [
                            {"source": "xxx/am/frame2.png", "kind": "file"}
                        ],
                    },
                    {
                        # Monster flag ON but pose 2: the monster art is
                        # for pose 1; the flag itself is not a "value with
                        # art" and must not be the matched dim.
                        "state_tag": "v_mon_pose2",
                        "symbolic_overrides": {"hazMon": "True", "amPose": "2"},
                        "components": [
                            {"source": "xxx/am/pose2.png", "kind": "file"}
                        ],
                    },
                    {
                        # Unresolved states are reviewed separately and are
                        # never art-gap candidates.
                        "state_tag": "v_unresolved",
                        "symbolic_overrides": {
                            "amXS1_head": "1",
                            "amXS1_eyes": "3",
                        },
                        "components": [],
                        "renderable": False,
                    },
                ],
            },
        ],
    )
    shard = load_shard(shard_path)
    review = build_unresolved_review(shard, [])
    assert review["summary"]["art_gap_states"] == 1
    assert review["summary"]["art_gap_findings"] == 1
    gap = review["art_gaps"][0]
    assert gap["composite"] == "amXS1V1"
    assert gap["art"] == "xxx/am/h2eyes3.png"
    assert gap["value_dims"] == [{"var": "amXS1_eyes", "value": "3"}]
    assert gap["blocked_by"] == [{"op": "==", "var": "amXS1_head", "value": "2"}]
    assert gap["states"] == 1
    assert gap["example_state_tags"] == ["v_amXS1_head_1_amXS1_eyes_3"]
    assert gap["sites"] == ["amSex1Replay:1614"]
    shard_path.unlink()


def test_unresolved_review_omits_art_gaps_when_shard_lacks_them() -> None:
    """Shards written before the art-guard scan carry no `art_guards`: the
    review must treat that as "no gap data", not as a failure."""
    from converter.composite.merge import build_unresolved_review, load_shard

    shard_path = _write_shard(
        Path("shard_review_no_guards.ndjson"),
        [
            _meta(),
            {
                "type": "image_def",
                "name": "pe",
                "tag": "pe",
                "kind": "screen",
                "components": [],
                "states": [
                    {
                        "state_tag": "v_pe_1",
                        "symbolic_overrides": {"peEyes": "3"},
                        "components": [
                            {"source": "xxx/pe/bg.jpg", "kind": "file"}
                        ],
                    }
                ],
            },
        ],
    )
    shard = load_shard(shard_path)
    review = build_unresolved_review(shard, [])
    assert review["summary"]["art_gap_states"] == 0
    assert review["summary"]["art_gap_findings"] == 0
    assert review["art_gaps"] == []
    shard_path.unlink()


def test_screen_plan_excludes_only_interactive_occurrences() -> None:
    """A static add and a Drag may share a source without sharing ownership."""
    from converter.composite.fingerprint import pixel_fp

    static = {"source": "bgs/room.png", "kind": "file", "zorder": 0}
    same_source_static = {"source": "chars/item.png", "kind": "file", "x": 10}
    dragged = {
        "source": "chars/item.png",
        "kind": "file",
        "x": 200,
        "interactive": True,
        "nested_image": "itemGraphic",
    }
    hovered = {
        "source": "chars/item-hover.png",
        "kind": "file",
        "x": 200,
        "interactive": True,
        "nested_image": "itemGraphic",
    }
    raw = [static, same_source_static, dragged, hovered]
    states = plan_states(
        {
            "name": "sample",
            "tag": "sample",
            "kind": "screen",
            "states": [{"attrs": [], "components": raw}],
        }
    )

    assert [component.source for component in states[0].components] == [
        "bgs/room.png",
        "chars/item.png",
    ]
    assert states[0].state["fingerprint"] == pixel_fp(
        [static, same_source_static]
    )
    assert states[0].state["captured_component_count"] == 4
    assert states[0].state["interactive_components_stripped"] == 2
    assert states[0].state["interactive_control_images"] == ["itemGraphic"]
    assert states[0].state["interactive_capture_provenance"] == "execution"


def test_legacy_screen_controls_strip_and_interaction_only_stays_empty(tmp_path: Path) -> None:
    records = [
        _meta(),
        {
            "type": "image_def",
            "name": "sample",
            "tag": "sample",
            "kind": "screen",
            "uses_images": ["itemGraphic"],
            "control_assets": ["itemGraphic"],
            "states": [
                {
                    "attrs": [],
                    "components": [
                        {"source": "bgs/room.png", "kind": "file"},
                        {"source": "chars/item.png", "kind": "file"},
                    ],
                }
            ],
        },
        {
            "type": "image_def",
            "name": "itemGraphic",
            "tag": "itemGraphic",
            "kind": "layeredimage",
            "components": [{"source": "chars/item.png", "kind": "file"}],
            "states": [
                {
                    "attrs": [],
                    "components": [{"source": "chars/item.png", "kind": "file"}],
                }
            ],
        },
    ]
    shard = load_shard(_write_shard(tmp_path / "controls.ndjson", records))
    composites, _ = plan_composites(shard)
    parent = next(record for record in composites if record.name == "sample")
    child = next(record for record in composites if record.name == "itemGraphic")

    assert [component.source for component in parent.states[0].components] == [
        "bgs/room.png"
    ]
    assert parent.states[0].state["interactive_capture_provenance"] == "control-assets"
    assert child.metadata["part_of"] == ["sample"]
    assert child.states[0].components[0].source == "chars/item.png"

    empty = plan_states(
        {
            "name": "controlsOnly",
            "tag": "controlsOnly",
            "kind": "screen",
            "states": [
                {
                    "attrs": [],
                    "symbolic_overrides": {"tab": "1"},
                    "components": [
                        {
                            "source": "chars/item.png",
                            "kind": "file",
                            "interactive": True,
                        }
                    ],
                }
            ],
        }
    )[0]
    assert empty.components == []
    assert empty.state["interaction_only"] is True
    assert empty.state["renderable"] is False


def test_legacy_shared_control_and_static_source_retains_native_screen(tmp_path: Path) -> None:
    records = [
        _meta(),
        {
            "type": "image_def",
            "name": "ambiguous",
            "tag": "ambiguous",
            "kind": "screen",
            "control_assets": ["chars/item.png"],
            "art_guards": [{"file": "chars/item.png", "raw": "True", "atoms": []}],
            "states": [
                {
                    "attrs": [],
                    "components": [
                        {"source": "bgs/room.png", "kind": "file"},
                        {"source": "chars/item.png", "kind": "file"},
                    ],
                }
            ],
        },
    ]
    shard = load_shard(_write_shard(tmp_path / "ambiguous.ndjson", records))
    composites, _ = plan_composites(shard)
    parent = composites[0]

    assert parent.metadata["interaction_ambiguous"] is True
    assert parent.states[0].state["interactive_control_ambiguous"] is True
    assert parent.states[0].state["renderable"] is False


def test_playthrough_parent_fingerprint_excludes_legacy_controls(tmp_path: Path) -> None:
    records = [
        _meta(),
        {
            "type": "image_def",
            "name": "sample",
            "tag": "sample",
            "kind": "screen",
            "control_assets": ["chars/item.png"],
            "states": [
                {
                    "attrs": [],
                    "symbolic_overrides": {"tab": "0"},
                    "components": [{"source": "bgs/room.png", "kind": "file"}],
                }
            ],
        },
    ]
    shard = load_shard(_write_shard(tmp_path / "replay.ndjson", records))
    composites, _ = plan_composites(shard)
    static = [{"source": "bgs/room.png", "kind": "file"}]
    captured = static + [{"source": "chars/item.png", "kind": "file"}]

    assert merge_playthrough_states(
        composites,
        [
            {
                "tag": "sample",
                "kind": "screen",
                "components": captured,
                "symbolic_overrides": {"tab": "1"},
            }
        ],
    ) == 1
    from converter.composite.fingerprint import pixel_fp

    state = composites[0].states[-1]
    assert [component.source for component in state.components] == ["bgs/room.png"]
    assert state.state["fingerprint"] == pixel_fp(static)
    assert state.suffix == f"__pt_{pixel_fp(static)}"
    assert state.state["interactive_components_stripped"] == 1


def test_replay_prescan_strips_child_variants_from_later_shards(tmp_path: Path) -> None:
    records = [
        _meta(),
        {
            "type": "image_def",
            "name": "sample",
            "tag": "sample",
            "kind": "screen",
            "uses_images": ["itemGraphic"],
            "control_assets": ["itemGraphic"],
            "states": [
                {
                    "attrs": [],
                    "symbolic_overrides": {"tab": "0"},
                    "components": [{"source": "bgs/room.png", "kind": "file"}],
                }
            ],
        },
        {
            "type": "image_def",
            "name": "itemGraphic",
            "tag": "itemGraphic",
            "kind": "layeredimage",
            "components": [{"source": "chars/item.png", "kind": "file"}],
            "states": [
                {
                    "attrs": [],
                    "components": [{"source": "chars/item.png", "kind": "file"}],
                }
            ],
        },
    ]
    shard = load_shard(_write_shard(tmp_path / "variant_prescan.ndjson", records))
    composites, _ = plan_composites(shard)
    witnesses = [
        {
            "tag": "sample",
            "kind": "screen",
            "components": [
                {"source": "bgs/room.png", "kind": "file"},
                {"source": "chars/item-hover.png", "kind": "file"},
            ],
            "symbolic_overrides": {"tab": "1"},
        },
        {
            "tag": "itemGraphic",
            "kind": "layeredimage",
            "nested_of": "sample",
            "components": [{"source": "chars/item-hover.png", "kind": "file"}],
            "symbolic_overrides": {"active": "True"},
        },
    ]

    assert merge_playthrough_states(composites, witnesses) == 2
    parent = next(record for record in composites if record.name == "sample")
    captured = next(
        state for state in parent.states if state.state.get("coverage") == "playthrough"
    )
    assert [component.source for component in captured.components] == ["bgs/room.png"]
    assert captured.state["interactive_component_sources"] == ["chars/item-hover.png"]
    assert "chars/item-hover.png" in parent.metadata["interaction_control_sources"]


def test_duplicate_interaction_only_witnesses_are_deduped(tmp_path: Path) -> None:
    records = [
        _meta(),
        {
            "type": "image_def",
            "name": "sample",
            "tag": "sample",
            "kind": "screen",
            "control_assets": ["chars/item.png"],
            "states": [
                {
                    "attrs": [],
                    "symbolic_overrides": {"tab": "0"},
                    "components": [{"source": "bgs/room.png", "kind": "file"}],
                }
            ],
        },
    ]
    shard = load_shard(_write_shard(tmp_path / "empty_replay.ndjson", records))
    composites, _ = plan_composites(shard)
    witness = {
        "tag": "sample",
        "kind": "screen",
        "components": [{"source": "chars/item.png", "kind": "file"}],
        "symbolic_overrides": {"tab": "1"},
    }

    assert merge_playthrough_states(composites, [witness, dict(witness)]) == 1
    empty = [state for state in composites[0].states if state.state.get("interaction_only")]
    assert len(empty) == 1


def _part_of_shard_records() -> list[dict]:
    """A screen consuming one layered image plus one image with no states."""
    return [
        _meta(),
        {
            "type": "image_def",
            "name": "drag_sample",
            "tag": "drag_sample",
            "kind": "screen",
            "components": [],
            "uses_images": ["acorn1Graphic", "butterfly1Purp"],
            "control_assets": ["acorn1Graphic"],
            "states": [
                {
                    "attrs": [],
                    "state_tag": "v_tod_4",
                    "symbolic_overrides": {"itemAcorn1": "0"},
                    "components": [
                        {"source": "bgs/home/bg.png", "kind": "file", "zorder": 0}
                    ],
                }
            ],
        },
        {
            "type": "image_def",
            "name": "acorn1Graphic",
            "tag": "acorn1Graphic",
            "kind": "layeredimage",
            "components": [{"source": "bgs/home/alchemy/acorn1.png", "kind": "file"}],
            "states": [
                {
                    "attrs": [],
                    "components": [
                        {"source": "bgs/home/alchemy/acorn1.png", "kind": "file", "zorder": 0}
                    ],
                    "assumptions": 0,
                    "coverage": "runtime-resolved",
                }
            ],
        },
        {
            "type": "image_def",
            "name": "butterfly1Purp",
            "tag": "butterfly1Purp",
            "kind": "layeredimage",
            # No worker states AND no components: nothing to plan, so the
            # part is consumed by its parent.
            "components": [],
            "states": [],
        },
    ]


def test_part_of_with_states_still_renders_standalone(tmp_path: Path) -> None:
    """A part with planned states of its own still ships as a standalone
    sprite: the game's registry references the tag (imagebutton idle, drag
    child), so runtime substitution needs the file even where a parent also
    bakes the pixels in - and the parents only render OBSERVED variable
    combinations, so the conditional part had NO parent pixels at all."""
    from converter.composite.merge import load_shard, plan_composites

    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _part_of_shard_records()))
    composites, _summaries = plan_composites(shard)
    acorn = next(c for c in composites if c.name == "acorn1Graphic")
    assert acorn.metadata["part_of"] == ["drag_sample"]
    # The planned state is kept and the composite is NOT suppressed.
    assert len(acorn.states) == 1
    assert not acorn.metadata.get("renderable") is False
    assert acorn.states[0].components[0].source == "bgs/home/alchemy/acorn1.png"


def test_part_of_without_states_is_skipped_as_part(tmp_path: Path) -> None:
    """Only a part with no planned state of its own is consumed by its
    parents; the metadata documents the parents for the skip reason."""
    from converter.composite.merge import load_shard, plan_composites

    shard = load_shard(_write_shard(tmp_path / "s.ndjson", _part_of_shard_records()))
    composites, _summaries = plan_composites(shard)
    butterfly = next(c for c in composites if c.name == "butterfly1Purp")
    assert butterfly.metadata["part_of"] == ["drag_sample"]
    assert butterfly.metadata["renderable"] is False
    assert butterfly.states == []


def test_zero_state_reasons_are_distinguished(tmp_path: Path) -> None:
    """A screen whose compiled function raised, a composite whose every
    state is unresolved, and a genuinely empty composite are three different
    skip reasons - the generator and review report them separately."""
    from converter.composite.merge import load_shard, plan_composites

    shard = load_shard(
        _write_shard(
            tmp_path / "s.ndjson",
            [
                _meta(),
                {
                    "type": "image_def",
                    "name": "dndInteractionUI",
                    "tag": "dndInteractionUI",
                    "kind": "screen",
                    "components": [],
                    "states": [],
                },
                {
                    "type": "image_def",
                    "name": "pe",
                    "tag": "pe",
                    "kind": "layeredimage",
                    "components": [],
                    "states": [
                        {
                            "attrs": ["pb5"],
                            "components": [],
                            "renderable": False,
                            "coverage": "unresolved",
                        }
                    ],
                },
                {
                    "type": "image_def",
                    "name": "tile5",
                    "tag": "tile5",
                    "kind": "screen",
                    "components": [],
                    "states": [],
                },
                {
                    "type": "error",
                    "where": "screen-eval:dndInteractionUI",
                    "error": "Traceback (most recent call last):\n"
                    "  File ...\nNameError: name 'dndCurrentAdventure' is not defined",
                },
            ],
        )
    )
    composites, _summaries = plan_composites(shard)
    by = {c.name: c for c in composites}
    assert by["dndInteractionUI"].metadata["screen_eval_failed"].endswith(
        "NameError: name 'dndCurrentAdventure' is not defined"
    )
    assert by["pe"].metadata["all_states_unresolved"] is True
    assert "screen_eval_failed" not in by["tile5"].metadata
    assert "all_states_unresolved" not in by["tile5"].metadata


def test_review_part_of_bucket(tmp_path: Path) -> None:
    """The review's skipped_no_visible_layers bucket collects only genuine
    no-layers composites; a part consumed by its parents is listed with its
    parents under part_of_skipped."""
    from converter.composite.merge import build_unresolved_review, load_shard

    shard = load_shard(_write_shard(tmp_path / "s.ndjson", [_meta()]))
    records = [
        {
            "name": "butterfly1Purp",
            "tag": "butterfly1Purp",
            "metadata": {"part_of": ["edgeScroll"]},
            "states": [
                {
                    "suffix": "__base",
                    "status": "skipped",
                    "error": "part of edgeScroll - the part has no renderable "
                    "default state of its own and no parent state renders it",
                }
            ],
        },
        {
            "name": "tile5",
            "tag": "tile5",
            "metadata": {},
            "states": [
                {
                    "suffix": "__base",
                    "status": "skipped",
                    "error": "default state resolves to no visible layers "
                    "(all conditions false under game defaults)",
                }
            ],
        },
    ]
    review = build_unresolved_review(shard, records)
    assert review["skipped_no_visible_layers"] == ["tile5"]
    assert review["summary"]["skipped_no_visible_layers"] == 1
    assert review["summary"]["part_of_skipped"] == 1
    assert review["part_of_skipped"][0]["composite"] == "butterfly1Purp"
    assert review["part_of_skipped"][0]["parents"] == ["edgeScroll"]
