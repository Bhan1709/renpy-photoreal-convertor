"""Behavioral tests for the export integrity and standalone-role policy."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from converter.composite.generator import CompositeGenerator
from converter.composite.integrity import (
    INTEGRITY_VALIDATOR_VERSION,
    animation_metadata,
    apply_verdict,
    is_render_eligible,
    manifest_status,
    representative_components,
    standalone_metadata,
    validate_state,
)

REGRESSION_PATH = (
    Path(__file__).parents[1]
    / "src"
    / "converter"
    / "composite"
    / "validation"
    / "regression_cases.json"
)


def _cases() -> dict[str, dict[str, Any]]:
    payload = json.loads(REGRESSION_PATH.read_text(encoding="utf-8"))
    return {str(case["id"]): case for case in payload["cases"]}


def _state(case_id: str, state_tag: str) -> tuple[dict[str, Any], dict[str, Any]]:
    definition = _cases()[case_id]["definitions"][0]
    state = next(
        candidate
        for candidate in definition.get("states") or ()
        if candidate.get("state_tag") == state_tag
    )
    return definition, state


def _assert_state(case_id: str, state_tag: str) -> None:
    definition, state = _state(case_id, state_tag)
    verdict = validate_state(definition, state)
    expected = _cases()[case_id]["expected"]["states"][state_tag]
    assert verdict["status"] == expected["integrity"], (state_tag, verdict)

    verified = copy.deepcopy(state)
    apply_verdict(verified, verdict)
    assert is_render_eligible(verified) is expected["render_eligible"]
    if "manifest_status" in expected:
        assert manifest_status(verified) == expected["manifest_status"]


def test_validator_version_gates_the_render_cache() -> None:
    assert INTEGRITY_VALIDATOR_VERSION.startswith("phase0-integrity-v")
    assert CompositeGenerator.RENDER_CACHE_VERSION >= 2
    source = Path(CompositeGenerator._render_cache_key.__code__.co_filename).read_text(
        encoding="utf-8"
    )
    assert '"integrity_validator": INTEGRITY_VALIDATOR_VERSION' in source


def test_ghxs1_requires_a_head_but_keeps_zero_body_and_valid_head() -> None:
    case_id = "ghXS1-headless-body-variants"
    case = _cases()[case_id]
    for state_tag in ("headless_1", "headless_2", "headless_3", "headless_4"):
        _assert_state(case_id, state_tag)
    _assert_state(case_id, "valid_head_1")
    _assert_state(case_id, "valid_zero")

    registered = {
        source.rsplit("/", 1)[-1] for source in case["definitions"][0].get("files") or ()
    }
    assert len({name for name in registered if name.startswith("head")}) == 5


def test_gixs1_rejects_only_the_cross_branch_chimera() -> None:
    case_id = "giXS1-second-meeting-chimera"
    _assert_state(case_id, "second_meeting_chimera")
    _assert_state(case_id, "legitimate_third_meeting")
    _assert_state(case_id, "legitimate_second_frame2")


def test_gixs1_rejects_reset_chimeras_but_keeps_gibbly_only_and_full_scenes() -> None:
    definition = {"name": "giXS1", "tag": "giXS1", "kind": "screen"}

    def verdict(line: int, **overrides: object) -> dict[str, Any]:
        return validate_state(
            definition,
            {
                "produced_by": [
                    {
                        "file": "game/eventReplays.rpyc",
                        "label": "emGibblySex",
                        "line": line,
                    }
                ],
                "symbolic_overrides": overrides,
            },
        )

    attached_reset = verdict(
        1440,
        giXS1EmmaBody=0,
        giXS1PlayerBody=1,
        giXS1Frame2=0,
        giXS1Frame3=0,
    )
    assert attached_reset["status"] == "invalid-unreachable"
    attached_frame = verdict(
        1440,
        giXS1EmmaBody=0,
        giXS1PlayerBody=1,
        giXS1Frame2=0,
        giXS1Frame3=1,
    )
    assert attached_frame["status"] == "invalid-unreachable"

    gibbly_only = verdict(
        1285,
        giXS1EmmaBody=0,
        giXS1PlayerBody=0,
        giXS1Frame2=0,
        giXS1Frame3=0,
    )
    assert gibbly_only["status"] == "valid"
    full_threesome = verdict(
        1496,
        giXS1EmmaBody=1,
        giXS1PlayerBody=1,
        giXS1Frame2=0,
        giXS1Frame3=1,
    )
    assert full_threesome["status"] == "valid"
    all_zero_reset = verdict(
        1440,
        giXS1EmmaBody=0,
        giXS1PlayerBody=0,
        giXS1Frame2=0,
        giXS1Frame3=0,
    )
    assert all_zero_reset["status"] == "invalid-incomplete"


def test_gixs1_rejects_outfit_and_zoom_crossovers() -> None:
    definition = {"name": "giXS1", "tag": "giXS1", "kind": "screen"}

    def verdict(**overrides: object) -> dict[str, Any]:
        return validate_state(
            definition,
            {
                "produced_by": [
                    {"file": "game/eventReplays.rpyc", "label": "emGibblySex", "line": 1400}
                ],
                "symbolic_overrides": overrides,
            },
        )

    attached = verdict(
        giXS1EmmaBody=1,
        giXS1EmmaOutfit=1,
        giXS1PlayerBody=1,
        giXS1PlayerCock=1,
        giXS1Frame3=2,
        gibblyZoom=True,
    )
    assert attached["status"] == "invalid-unreachable"
    assert "giXS1EmmaOutfit=1" in attached["reason"]
    zoom_conflict = verdict(
        giXS1EmmaBody=1,
        giXS1EmmaOutfit=0,
        giXS1PlayerBody=0,
        giXS1Frame3=1,
        gibblyZoom=True,
    )
    assert zoom_conflict["status"] == "invalid-unreachable"
    assert "gibblyZoom" in zoom_conflict["reason"]

    second = verdict(
        giXS1EmmaBody=1,
        giXS1EmmaOutfit=1,
        giXS1PlayerBody=0,
        giXS1Frame3=0,
        gibblyZoom=False,
    )
    assert second["status"] == "valid"
    third = verdict(
        giXS1EmmaBody=1,
        giXS1EmmaOutfit=0,
        giXS1PlayerBody=1,
        giXS1Frame3=2,
        gibblyZoom=False,
    )
    assert third["status"] == "valid"


def test_ghxs2_fragment_is_reachable_but_incomplete() -> None:
    case_id = "ghXS2-dependent-parts-without-body"
    _assert_state(case_id, "reachable_journal_fragment")
    _assert_state(case_id, "initialized_full_scene")
    definition, fragment = _state(case_id, "reachable_journal_fragment")
    verdict = validate_state(definition, fragment)
    assert "journal" in verdict["reason"]


def test_ghxs2_hand_and_genital_layers_require_body() -> None:
    definition = {"name": "ghXS2", "tag": "ghXS2", "kind": "screen"}

    def verdict(**overrides: object) -> dict[str, Any]:
        return validate_state(
            definition,
            {
                "produced_by": [
                    {"file": "game/script.rpyc", "label": "journalPhotoView", "line": 11974}
                ],
                "symbolic_overrides": overrides,
            },
        )

    attached = verdict(
        ghXS1Body=0,
        ghXS1Head=0,
        ghXS1Eyes=0,
        ghXS1Brow=0,
        ghXS2Hand=1,
        ghXS2Penis=False,
        ghXS2Cum=0,
    )
    assert attached["status"] == "invalid-incomplete"
    assert "hand" in attached["reason"]
    assert verdict(ghXS1Body=0, ghXS1Hand=0, ghXS2Penis=True)["status"] == (
        "invalid-incomplete"
    )
    assert verdict(ghXS1Body=0, ghXS2Cum=1)["status"] == "invalid-incomplete"
    assert verdict(ghXS1Body=0, ghXS2Hand=0)["status"] == "valid"
    assert verdict(ghXS1Body=1, ghXS2Hand=1)["status"] == "valid"


def test_q1cg3_fragment_is_suppressed_but_resets_and_full_states_remain() -> None:
    case_id = "q1cg3-upper-body-reset-fragment"
    _assert_state(case_id, "upper_body_only")
    _assert_state(case_id, "background_only_reset")
    _assert_state(case_id, "full_default")

    # Real reset branches may omit Torso from symbolic_overrides while the
    # resolved stack still selects upperBody.png. Source evidence must count.
    real_fragment = {
        "state_tag": "real_reset",
        "symbolic_overrides": {
            "q1cg3Legs": "0",
            "q1cg3Eyes": "0",
            "q1cg3Mouth": "0",
            "q1cg3Brow": "0",
        },
        "components": [{"source": "xxx/q1cg3/3/upperBody.png", "kind": "file"}],
        "produced_by": [{"label": "_call_dia_205", "file": "game/quests.rpyc", "line": 6541}],
    }
    definition = {
        "name": "q1cg3",
        "tag": "q1cg3",
        "kind": "layeredimage",
        "files": ["xxx/q1cg3/3/upperBody.png", "xxx/q1cg3/3/lowerBody.png"],
    }
    verdict = validate_state(definition, real_fragment)
    assert verdict["status"] == "invalid-incomplete"


def test_gixs1_makeup_is_nested_only_and_dormant_without_parent_inclusion() -> None:
    case = _cases()["giXS1Makeup-nested-dormant-part"]
    parent, child = case["definitions"]
    parent_sources = [
        component["source"] for component in parent["states"][0]["components"]
    ]
    expected = case["expected"]
    child_usages = [
        usage for usage in case["usages"] if usage.get("name") == child["name"]
    ]
    standalone = standalone_metadata(
        child,
        child_usages,
        expected["part_of"],
        parent_sources,
        visual_only=True,
    )
    assert standalone is not None
    assert standalone["standalone"] is expected["standalone"]
    assert standalone["status"] == expected["status"]
    assert standalone["parent_inclusion_verified"] is expected["parent_inclusion_verified"]
    assert [
        component["source"] for component in child["states"][0]["components"]
    ] == expected["ordered_components"]


def test_riverfx_is_a_three_frame_scene_overlay_and_keeps_one_representative() -> None:
    case = _cases()["riverFX-direct-scene-overlay-animation"]
    definition = case["definitions"][0]
    expected = case["expected"]
    animation = animation_metadata(definition)
    assert animation is not None
    for key in (
        "role",
        "frames",
        "frame_duration_s",
        "repeat",
        "full_static_scene",
        "scene_group",
    ):
        assert animation[key] == expected[key]
    assert animation["full_animation_exported"] is expected["full_animation_exported"]
    components = [SimpleNamespace(**component) for component in definition["components"]]
    representative = representative_components(components, animation)
    assert [component.source for component in representative] == (
        expected["representative_components"]
    )
    standalone = standalone_metadata(definition, case["usages"], [])
    assert standalone is not None
    assert standalone["role"] == expected["role"]
    assert standalone["standalone"] is True
    assert standalone["full_static_scene"] is False


def test_generic_animation_keeps_the_complete_first_frame_stack() -> None:
    definition = {
        "name": "genericFX",
        "tag": "genericFX",
        "kind": "displayable",
        "animation": {
            "role": "animation",
            "frames": ["fx/a.png", "fx/detail-a.png", "fx/b.png"],
            "representative_frame": "fx/a.png",
            "representative_sources": ["fx/a.png", "fx/detail-a.png"],
            "repeat": True,
        },
    }
    animation = animation_metadata(definition)
    assert animation is not None
    components = [
        SimpleNamespace(source=source)
        for source in ("fx/a.png", "fx/detail-a.png", "fx/b.png")
    ]
    assert [
        component.source
        for component in representative_components(components, animation)
    ] == ["fx/a.png", "fx/detail-a.png"]
    standalone = standalone_metadata(
        definition,
        [{"statement": "show", "name": "genericFX"}],
        [],
    )
    assert standalone is not None
    assert standalone["role"] == "animation"
    assert standalone["standalone"] is True


def test_animation_is_not_inferred_from_a_legacy_image_name() -> None:
    assert animation_metadata(
        {
            "name": "riverFX",
            "files": ["bgs/river/river1.png", "bgs/river/river2.png"],
        }
    ) is None


def test_ghxs2_uses_the_real_body_dimension_for_full_and_fragment_states() -> None:
    definition = {"name": "ghXS2", "tag": "ghXS2", "kind": "screen"}
    full = validate_state(
        definition,
        {
            "symbolic_overrides": {"ghXS1Body": "1", "ghXS1Head": "1"},
            "components": [{"source": "xxx/gh/body.png", "kind": "file"}],
        },
    )
    fragment = validate_state(
        definition,
        {
            "symbolic_overrides": {"ghXS1Body": "0", "ghXS1Head": "1"},
            "components": [{"source": "xxx/gh/head1.png", "kind": "file"}],
        },
    )
    assert full["status"] == "valid"
    assert fragment["status"] == "invalid-incomplete"


def test_validator_contains_no_game_specific_name_or_site_branches() -> None:
    import inspect

    source = inspect.getsource(validate_state)
    for name in ("giXS1", "ghXS1", "deXS3", "ghXS2", "q1cg3"):
        assert name not in source


def test_transparent_optional_overlay_is_not_treated_as_corruption() -> None:
    case = _cases()["transparent-optional-overlay-positive-control"]
    definition = case["definitions"][0]
    state = definition["states"][0] if definition.get("states") else {}
    state.setdefault(
        "components",
        definition.get("components")
        or [{"source": "fx/transparent.png", "kind": "file", "alpha": 0.0}],
    )
    state.setdefault("symbolic_overrides", {})
    state.setdefault("state_tag", "default")
    assert validate_state(definition, state)["status"] == "valid"
    assert definition["components"][0]["alpha"] == 0.0
