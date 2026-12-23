"""Merge/generator integration tests for the Phase 0 integrity gate."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import converter.composite.generator as generator_module
from converter.composite.config import CompositeConfig
from converter.composite.generator import CompositeGenerator
from converter.composite.integrity import (
    apply_verdict,
    build_usage_substitution_index,
    is_render_eligible,
    manifest_status,
    summarize_records,
    validate_state,
)
from converter.composite.merge import (
    RuntimeComposite,
    RuntimeState,
    ShardData,
    build_unresolved_review,
    merge_playthrough_states,
    plan_composites,
)
from converter.composite.models import ComponentRef

PACK_PATH = (
    Path(__file__).parents[1]
    / "src/converter/composite/validation/regression_cases.json"
)
CASES = {
    case["id"]: case
    for case in json.loads(PACK_PATH.read_text(encoding="utf-8"))["cases"]
}


def _plan(case_id: str) -> dict[str, RuntimeComposite]:
    case = CASES[case_id]
    shard = ShardData(
        meta={"screen_width": 1920, "screen_height": 1080},
        image_defs=case["definitions"],
        usages=case.get("usages") or [],
        characters=[],
    )
    composites, _summaries = plan_composites(shard)
    return {composite.name: composite for composite in composites}


def _states(composite: RuntimeComposite) -> dict[str, RuntimeState]:
    return {str(state.state.get("state_tag")): state for state in composite.states}


def _records(composites: dict[str, RuntimeComposite]) -> list[dict[str, Any]]:
    """Model generator recording without rendering or touching game assets."""
    records = []
    for composite in composites.values():
        rows = []
        for index, state in enumerate(composite.states):
            eligible = is_render_eligible(state.state)
            rows.append(
                {
                    "suffix": state.suffix or "__base",
                    "state": state.state,
                    "status": "rendered" if eligible else manifest_status(state.state),
                    "output_path": f"out/{composite.name}-{index}.webp" if eligible else None,
                }
            )
        first = next((row for row in rows if row["status"] == "rendered"), None)
        records.append(
            {
                "name": composite.name,
                "tag": composite.tag,
                "kind": composite.kind,
                "components": composite.components,
                "usages": composite.usages,
                "metadata": composite.metadata,
                "states": rows,
                "output_path": first["output_path"] if first else None,
            }
        )
    return records


def _usage(index: dict[str, list[dict[str, Any]]], key: str, name: str) -> dict[str, Any]:
    return next(entry for entry in index[key] if entry["name"] == name)


@pytest.mark.parametrize(
    "case_id",
    [
        "ghXS1-headless-body-variants",
        "giXS1-second-meeting-chimera",
        "ghXS2-dependent-parts-without-body",
        "q1cg3-upper-body-reset-fragment",
    ],
)
def test_regression_verdicts_survive_merge(case_id: str) -> None:
    case = CASES[case_id]
    name = case["definitions"][0]["name"]
    states = _states(_plan(case_id)[name])
    assert set(states) == set(case["expected"]["states"])
    for tag, expected in case["expected"]["states"].items():
        state = states[tag]
        assert state.state["integrity"]["status"] == expected["integrity"]
        assert is_render_eligible(state.state) is expected["render_eligible"]
        if "manifest_status" in expected:
            assert manifest_status(state.state) == expected["manifest_status"]


def test_action_derived_symbolic_states_require_execution_witness() -> None:
    components = [
        {"source": "xxx/arsenic/three/bg.jpg", "kind": "file", "zorder": 0},
        {"source": "xxx/arsenic/three/panel2.5.png", "kind": "file", "zorder": 1},
        {"source": "xxx/arsenic/three/girls.png", "kind": "file", "zorder": 2},
        {"source": "xxx/arsenic/three/mask.png", "kind": "file", "zorder": 3},
    ]
    symbolic = {
        "coverage": "runtime-resolved",
        "state_tag": "v_arXS2Cum_0_arXS2Mask_True_arXS2Panel_2.5_arXS2Plr_False",
        "symbolic_overrides": {
            "arXS2Cum": "0",
            "arXS2Mask": "True",
            "arXS2Panel": "2.5",
            "arXS2Plr": "False",
        },
        "produced_by": [
            {
                "file": "game/social.rpyc",
                "line": 2715,
                "label": "_call_resetSummonArsenicAmber_1",
            }
        ],
        "grounded_by": [
            {
                "var": "arXS2Plr",
                "value": "False",
                "screen": "arXS2",
                "action": "ToggleVariable",
            }
        ],
        "components": components,
    }
    playthrough = {
        "coverage": "playthrough",
        "state_tag": "pt_arXS2",
        "symbolic_overrides": dict(symbolic["symbolic_overrides"]),
        "file": "game/social.rpyc",
        "line": 2715,
        "components": components,
    }
    case = {
        "definitions": [
            {
                "name": "arXS2",
                "tag": "arXS2",
                "kind": "screen",
                "components": components,
                "states": [symbolic, playthrough],
            }
        ],
        "usages": [],
    }
    CASES["arXS2-action-expansion-unwitnessed"] = case
    try:
        states = _states(_plan("arXS2-action-expansion-unwitnessed")["arXS2"])
        symbolic_state = next(
            state
            for state in states.values()
            if state.state["coverage"] == "runtime-resolved"
        )
        witnessed_state = next(
            state for state in states.values() if state.state["coverage"] == "playthrough"
        )
        assert symbolic_state.state["integrity"]["status"] == "unsupported"
        assert not is_render_eligible(symbolic_state.state)
        assert manifest_status(symbolic_state.state) == "skipped"
        assert witnessed_state.state["integrity"]["status"] == "valid"
        assert is_render_eligible(witnessed_state.state)
    finally:
        del CASES["arXS2-action-expansion-unwitnessed"]


def test_nested_only_animation_parts_are_not_standalone() -> None:
    case_id = "nested-animation-parts"
    parent_bg = [{"source": "xxx/lola/sex/bg.jpg", "kind": "file"}]
    panel = [{"source": "xxx/lola/sex/panel1.1.png", "kind": "file"}]
    CASES[case_id] = {
        "definitions": [
            {
                "name": "loXS7",
                "tag": "loXS7",
                "kind": "screen",
                "uses_images": ["loXS7VagAni"],
                "components": parent_bg + panel,
                "states": [{"coverage": "runtime-resolved", "components": parent_bg + panel}],
            },
            {
                "name": "loXS7VagAni",
                "tag": "loXS7VagAni",
                "kind": "displayable",
                "components": panel,
                "states": [],
            },
            {
                "name": "loXS9",
                "tag": "loXS9",
                "kind": "screen",
                "uses_images": ["loXS9Ani"],
                "components": parent_bg + panel,
                "states": [{"coverage": "runtime-resolved", "components": parent_bg + panel}],
            },
            {
                "name": "loXS9Ani",
                "tag": "loXS9Ani",
                "kind": "displayable",
                "components": panel,
                "states": [],
            },
        ],
        "usages": [],
    }
    CASES[case_id]["definitions"][1]["part_of"] = ["loXS7"]
    CASES[case_id]["definitions"][2]["part_of"] = ["loXS9"]
    try:
        composites = _plan(case_id)
        for name in ("loXS7VagAni", "loXS9Ani"):
            part = composites[name]
            assert part.metadata["standalone"]["standalone"] is False
            assert part.metadata["standalone"]["status"] == "part-only"
            assert part.metadata["renderable"] is False
            assert all(not is_render_eligible(state.state) for state in part.states)
    finally:
        del CASES[case_id]


def test_nested_only_makeup_is_not_standalone() -> None:
    case_id = "nested-makeup-part"
    components = [{"source": "chars/amber/makeup.png", "kind": "file"}]
    CASES[case_id] = {
        "definitions": [
            {
                "name": "amXS1V1",
                "tag": "amXS1V1",
                "kind": "screen",
                "uses_images": ["amXS1Makeup"],
                "components": components,
                "states": [{"coverage": "runtime-resolved", "components": components}],
            },
            {
                "name": "amXS1Makeup",
                "tag": "amXS1Makeup",
                "kind": "layeredimage",
                "components": components,
                "states": [],
            },
        ],
        "usages": [],
    }
    try:
        part = _plan(case_id)["amXS1Makeup"]
        assert part.metadata["standalone"]["standalone"] is False
        assert part.metadata["standalone"]["status"] == "part-only"
        assert part.metadata["renderable"] is False
        assert all(not is_render_eligible(state.state) for state in part.states)
    finally:
        del CASES[case_id]


def test_playthrough_witness_promotes_dormant_makeup_to_part_only() -> None:
    case_id = "nested-makeup-witness"
    parent_bg = [{"source": "xxx/amber/amXS1V1/bg.jpg", "kind": "file"}]
    makeup = [{"source": "xxx/amber/amXS1V1/makeup/writing.png", "kind": "file"}]
    CASES[case_id] = {
        "definitions": [
            {
                "name": "amXS1V1",
                "tag": "amXS1V1",
                "kind": "screen",
                "uses_images": ["amXS1Makeup"],
                "components": parent_bg,
                "states": [{"coverage": "runtime-resolved", "components": parent_bg}],
            },
            {
                "name": "amXS1Makeup",
                "tag": "amXS1Makeup",
                "kind": "layeredimage",
                "components": makeup,
                "states": [],
            },
        ],
        "usages": [],
    }
    try:
        composites, _ = plan_composites(ShardData({}, CASES[case_id]["definitions"], [], []))
        part = next(rec for rec in composites if rec.name == "amXS1Makeup")
        assert part.metadata["standalone"]["status"] == "dormant-part"

        merge_playthrough_states(
            composites,
            [
                {
                    "type": "state",
                    "tag": "amXS1V1",
                    "fingerprint": "makeup-witness",
                    "attrs": [],
                    "coverage": "playthrough",
                    "file": "game/eventReplays.rpy",
                    "line": 1595,
                    "symbolic_overrides": {"makeupPotionActive": "True"},
                    "components": parent_bg + makeup,
                }
            ],
        )
        assert part.metadata["standalone"]["status"] == "part-only"
        assert part.metadata["standalone"]["parent_inclusion_verified"] is True
    finally:
        del CASES[case_id]


def test_deXS3_body_switch_is_not_standalone() -> None:
    case_id = "deXS3-body-switch"
    components = [{"source": "xxx/denise/3/bg.jpg", "kind": "file"}]
    CASES[case_id] = {
        "definitions": [
            {
                "name": "deXS3",
                "tag": "deXS3",
                "kind": "screen",
                "components": components,
                "states": [
                    {
                        "coverage": "runtime-resolved",
                        "state_tag": "v_deXS1Body_2",
                        "symbolic_overrides": {"deXS1Body": "2"},
                        "produced_by": [
                            {"file": "game/eventReplays.rpyc", "line": 8204}
                        ],
                        "components": components,
                    }
                ],
            }
        ],
        "usages": [],
    }
    try:
        state = _plan(case_id)["deXS3"].states[0]
        assert state.state["integrity"]["status"] == "invalid-incomplete"
        assert not is_render_eligible(state.state)
        assert manifest_status(state.state) == "suppressed-incomplete"
    finally:
        del CASES[case_id]


def test_invalid_identical_stacks_cannot_become_dedupe_canonicals() -> None:
    gh_states = _states(_plan("ghXS1-headless-body-variants")["ghXS1"])
    headless = [state for tag, state in gh_states.items() if tag.startswith("headless_")]
    assert len(headless) == 4
    assert len({state.suffix for state in headless}) == 4
    assert all(not is_render_eligible(state.state) for state in headless)
    assert "duplicate_state_aliases" not in gh_states["valid_head_1"].state

    gi_states = _states(_plan("giXS1-second-meeting-chimera")["giXS1"])
    bad = gi_states["second_meeting_chimera"]
    good = gi_states["legitimate_third_meeting"]
    assert bad.state["fingerprint"] == good.state["fingerprint"]
    assert not is_render_eligible(bad.state)
    assert is_render_eligible(good.state)
    assert is_render_eligible(gi_states["legitimate_second_frame2"].state)


def test_makeup_role_and_parent_metadata_survive_merge() -> None:
    composites = _plan("giXS1Makeup-nested-dormant-part")
    makeup = composites["giXS1Makeup"]
    expected = CASES["giXS1Makeup-nested-dormant-part"]["expected"]
    assert makeup.metadata["part_of"] == expected["part_of"]
    assert makeup.metadata["standalone"]["status"] == "dormant-part"
    assert makeup.metadata["standalone"]["standalone"] is False
    assert makeup.metadata["renderable"] is False
    assert composites["giXS1"].metadata["nested_images"] == ["giXS1Makeup"]
    state = makeup.states[0]
    assert state.state["integrity"]["status"] == "valid"
    assert manifest_status(state.state) == "dormant-part"
    assert [component.source for component in state.components] == expected[
        "ordered_components"
    ]
    assert state.components[-1].alpha == 0.0


def test_makeup_with_verified_parent_inclusion_is_part_only() -> None:
    case_id = "giXS1Makeup-nested-dormant-part"
    original = CASES[case_id]
    modified = json.loads(json.dumps(original))
    CASES[case_id] = modified
    try:
        parent_components = modified["definitions"][0]["states"][0]["components"]
        parent_components.extend(modified["definitions"][1]["states"][0]["components"])
        makeup = _plan(case_id)["giXS1Makeup"]
        assert makeup.metadata["standalone"]["status"] == "part-only"
        assert makeup.metadata["standalone"]["parent_inclusion_verified"] is True
        assert makeup.metadata["renderable"] is False
    finally:
        CASES[case_id] = original


def test_river_merge_retains_frames_but_renders_one_representative() -> None:
    river = _plan("riverFX-direct-scene-overlay-animation")["riverFX"]
    expected = CASES["riverFX-direct-scene-overlay-animation"]["expected"]
    animation = river.metadata["animation"]
    assert animation["role"] == "scene-overlay"
    assert animation["frames"] == expected["frames"]
    assert animation["frame_duration_s"] == 0.55
    assert animation["frame_durations_s"] == [0.55, 0.55, 0.55]
    assert animation["repeat"] is True
    assert animation["full_static_scene"] is False
    assert animation["full_animation_exported"] is False
    assert animation["temporal_alternatives_stacked"] is False
    assert animation["scene_group"] == expected["scene_group"]
    assert river.metadata["standalone"]["role"] == "scene-overlay"
    assert [component.source for component in river.states[0].components] == [
        "bgs/river/river1.png"
    ]
    assert [component["source"] for component in river.components] == expected["frames"]


def test_flagged_non_gui_sites_are_blocked_but_legitimate_sites_survive() -> None:
    gh_records = _records(_plan("ghXS2-dependent-parts-without-body"))
    gh_index, gh_report = build_usage_substitution_index(gh_records)
    fragment = _usage(gh_index, "game/camp.rpy:2400", "ghXS2")
    full = _usage(gh_index, "game/camp.rpy:2500", "ghXS2")
    assert fragment["apply_ready"] is False
    assert fragment["output_path"] is None
    assert fragment["integrity_verdicts"] == ["invalid-incomplete"]
    assert full["apply_ready"] is True
    assert gh_report["apply_ready"] is False

    q_index, _ = build_usage_substitution_index(
        _records(_plan("q1cg3-upper-body-reset-fragment"))
    )
    assert _usage(q_index, "game/quests.rpy:6541", "q1cg3")["apply_ready"] is False
    assert _usage(q_index, "game/quests.rpy:6500", "q1cg3")["apply_ready"] is True

    gi_index, _ = build_usage_substitution_index(
        _records(_plan("giXS1-second-meeting-chimera"))
    )
    second = _usage(gi_index, "game/emma.rpy:1440", "giXS1")
    third = _usage(gi_index, "game/emma.rpy:1560", "giXS1")
    assert second["apply_ready"] is False
    assert second["integrity_verdicts"] == ["invalid-unreachable"]
    assert third["apply_ready"] is True

    river_index, river_report = build_usage_substitution_index(
        _records(_plan("riverFX-direct-scene-overlay-animation"))
    )
    river = _usage(river_index, "game/river.rpy:100", "riverFX")
    assert river["apply_ready"] is False
    assert river["output_path"] is None
    assert river["substitution_status"] == "blocked-output"
    assert river_report["substitution_status"] == "partial"


def test_review_and_summary_census_integrity_statuses() -> None:
    records = []
    for case_id in (
        "ghXS1-headless-body-variants",
        "giXS1-second-meeting-chimera",
        "ghXS2-dependent-parts-without-body",
        "q1cg3-upper-body-reset-fragment",
        "giXS1Makeup-nested-dormant-part",
    ):
        records.extend(_records(_plan(case_id)))
    counts = summarize_records(records)
    assert counts["invalid-incomplete"] == 6
    assert counts["invalid-unreachable"] == 1
    assert counts["suppressed-incomplete"] == 6
    assert counts["dormant-part"] == 1
    assert counts["valid"] > 0
    review = build_unresolved_review(ShardData({}, [], [], []), records)
    assert review["summary"]["state_integrity"] == counts
    assert review["summary"]["invalid-incomplete"] == 6
    assert review["summary"]["invalid-unreachable"] == 1
    assert all(
        row["output_path"] is None
        for row in review["state_integrity"]
        if row["status"] in ("invalid-incomplete", "invalid-unreachable")
    )


def _generator(tmp_path: Path) -> CompositeGenerator:
    game = tmp_path / "game"
    game.mkdir()
    return CompositeGenerator(
        CompositeConfig(
            config_path=tmp_path / "config.json",
            game_folder=game,
            source_path=tmp_path,
            runtime_base=tmp_path,
            runtime_executable=None,
            runtime_version="",
            launcher_name="",
            active_script_set=(),
            output_dir=tmp_path / "out",
            report_dir=tmp_path / "reports",
            raw={},
        )
    )


def test_generator_excludes_bad_states_and_versions_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    generator = _generator(tmp_path)
    source = generator.config.game_folder / "xxx/gh/head1.png"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"test-layer")
    component = ComponentRef(source="xxx/gh/head1.png", kind="file")
    definition = {"name": "ghXS1", "kind": "screen", "files": ["xxx/gh/head1.png"]}
    bad_raw = {
        "state_tag": "bad",
        "symbolic_overrides": {"ghXS1Body": "1", "ghXS1Head": "0"},
        "components": [{"source": "xxx/gh/head1.png", "kind": "file"}],
    }
    bad_meta: dict[str, Any] = {
        "state_tag": "bad",
        "symbolic_overrides": bad_raw["symbolic_overrides"],
    }
    apply_verdict(bad_meta, validate_state(definition, bad_raw, [component]))
    rec = RuntimeComposite(
        name="ghXS1",
        tag="ghXS1",
        kind="screen",
        character=None,
        states=[
            RuntimeState("__bad", [component], bad_meta),
            RuntimeState("__good", [component], {"integrity": {"status": "valid"}}),
        ],
        usages=[],
        components=[],
    )
    task = generator._build_sprite_task(rec, "webp", 75, 0)
    assert task["render_cache_keys"][0] is None
    assert task["fingerprints"][0] is None
    assert task["states"][0][1] == []
    assert task["render_cache_keys"][1] is not None
    assert task["fingerprints"][1] is not None

    args = ("webp", 75, 0, [str(source)], ((0, 0, 0, 0),))
    first = generator._render_cache_key(*args, {"status": "valid"})
    monkeypatch.setattr(generator_module, "INTEGRITY_VALIDATOR_VERSION", "changed")
    assert generator._render_cache_key(*args, {"status": "valid"}) != first


def test_gui_strip_revalidates_required_head() -> None:
    definition = {
        "name": "ghXS1",
        "tag": "ghXS1",
        "kind": "screen",
        "components": [],
        "states": [
            {
                "state_tag": "head_removed",
                "symbolic_overrides": {"ghXS1Body": "1", "ghXS1Head": "1"},
                "components": [
                    {"source": "xxx/gh/body1.png", "kind": "file"},
                    {"source": "gui/head1.png", "kind": "file"},
                ],
            }
        ],
    }
    composites, _ = plan_composites(ShardData({}, [definition], [], []), gui_filter="assets")
    state = composites[0].states[0]
    assert [component.source for component in state.components] == ["xxx/gh/body1.png"]
    assert state.state["integrity"]["status"] == "invalid-incomplete"
    assert not is_render_eligible(state.state)


def test_zero_and_transparent_positive_controls_remain_eligible() -> None:
    gh = _states(_plan("ghXS1-headless-body-variants")["ghXS1"])
    q1 = _states(_plan("q1cg3-upper-body-reset-fragment")["q1cg3"])
    fx = _plan("transparent-optional-overlay-positive-control")["transparentFX"]
    assert is_render_eligible(gh["valid_zero"].state)
    assert is_render_eligible(q1["background_only_reset"].state)
    assert is_render_eligible(fx.states[0].state)
    assert fx.states[0].components[0].alpha == 0.0
