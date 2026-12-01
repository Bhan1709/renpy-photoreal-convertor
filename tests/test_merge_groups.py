"""Tests for the source-level merge of adjacent expression overlays."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

from PIL import Image

from converter.compose.apply_pass.applier import Applier
from converter.compose.apply_pass.script_patch import plan_merge_patches
from converter.compose.compose_pass.validation_receipt import manifest_probe_inputs
from converter.compose.config import GameConfig
from converter.compose.recipes.build import build_recipe_records
from converter.compose.recipes.merge import (
    MergeGroup,
    MergeStatement,
    analyze_merge_groups,
    merged_key_for,
)
from converter.compose.render.hashes import decoded_pixel_hash
from converter.compose.render.pillow import render_pillow
from converter.compose.render.pygame_blend import composite_pygame_at
from converter.compose.runtime_manifest.schema import (
    CandidateRecord,
    GameInfo,
    ProofRecord,
    RecipeRecord,
    RuntimeInfo,
    RuntimeManifest,
    UsageRecord,
)
from converter.compose.runtime_manifest.write import write_runtime_manifest

_BASE = "gui/base.png"
_ROCK = "gui/rock.png"


class _Recipe:
    def __init__(self, size: tuple[int, int] = (1920, 1080)) -> None:
        self.size = size


def _write(tmp_path: Path, name: str, text: str) -> None:
    (tmp_path / name).write_text(text, encoding="utf-8")


def _published(*paths: str) -> dict[str, _Recipe]:
    return {path: _Recipe() for path in paths}


def test_adjacent_overlays_are_merged(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "camp.rpy",
        "label start:\n"
        '    show expression "gui/bg.jpg"\n'
        '    show expression "gui/rock.png"\n'
        '    "hello"\n'
        '    hide expression "gui/bg.jpg"\n'
        '    hide expression "gui/rock.png"\n',
    )

    groups = analyze_merge_groups(
        ["camp.rpy"],
        tmp_path,
        _published("gui/bg.jpg", "gui/rock.png"),
    )

    assert len(groups) == 1
    group = groups[0]
    assert group.paths == ("gui/bg.jpg", "gui/rock.png")
    assert group.merged_key == merged_key_for(group.paths)
    assert [statement.line for statement in group.shows[0]] == [2, 3]
    assert [statement.line for statement in group.hides[0]] == [5, 6]


def test_dialogue_between_overlays_keeps_them_apart(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "camp.rpy",
        "label start:\n"
        '    show expression "gui/bg.jpg"\n'
        '    "hello"\n'
        '    show expression "gui/rock.png"\n',
    )

    groups = analyze_merge_groups(
        ["camp.rpy"],
        tmp_path,
        _published("gui/bg.jpg", "gui/rock.png"),
    )

    assert groups == ()


def test_member_shown_alone_is_not_merged(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "camp.rpy",
        "label start:\n"
        '    show expression "gui/bg.jpg"\n'
        '    show expression "gui/rock.png"\n'
        '    hide expression "gui/bg.jpg"\n'
        '    hide expression "gui/rock.png"\n'
        "label other:\n"
        '    show expression "gui/bg.jpg"\n',
    )

    groups = analyze_merge_groups(
        ["camp.rpy"],
        tmp_path,
        _published("gui/bg.jpg", "gui/rock.png"),
    )

    assert groups == ()


def test_member_hidden_alone_is_not_merged(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "camp.rpy",
        "label start:\n"
        '    show expression "gui/bg.jpg"\n'
        '    show expression "gui/rock.png"\n'
        '    hide expression "gui/rock.png"\n',
    )

    groups = analyze_merge_groups(
        ["camp.rpy"],
        tmp_path,
        _published("gui/bg.jpg", "gui/rock.png"),
    )

    assert groups == ()


def test_show_with_transition_is_not_merged(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "camp.rpy",
        "label start:\n"
        '    show expression "gui/bg.jpg"\n'
        '    show expression "gui/rock.png" with dissolve\n',
    )

    groups = analyze_merge_groups(
        ["camp.rpy"],
        tmp_path,
        _published("gui/bg.jpg", "gui/rock.png"),
    )

    assert groups == ()


def test_show_with_transform_block_is_not_merged(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "camp.rpy",
        "label start:\n"
        '    show expression "gui/bg.jpg"\n'
        '    show expression "gui/rock.png":\n'
        "        xalign 0.5\n",
    )

    groups = analyze_merge_groups(
        ["camp.rpy"],
        tmp_path,
        _published("gui/bg.jpg", "gui/rock.png"),
    )

    assert groups == ()


def test_unpublished_member_is_not_merged(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "camp.rpy",
        "label start:\n"
        '    show expression "gui/bg.jpg"\n'
        '    show expression "gui/rock.png"\n',
    )

    groups = analyze_merge_groups(["camp.rpy"], tmp_path, _published("gui/bg.jpg"))

    assert groups == ()


def test_members_with_different_canvases_are_not_merged(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "camp.rpy",
        "label start:\n"
        '    show expression "gui/bg.jpg"\n'
        '    show expression "gui/rock.png"\n',
    )

    groups = analyze_merge_groups(
        ["camp.rpy"],
        tmp_path,
        {
            "gui/bg.jpg": _Recipe((1920, 1080)),
            "gui/rock.png": _Recipe((800, 600)),
        },
    )

    assert groups == ()


def _group() -> MergeGroup:
    return MergeGroup(
        group_id="abc123",
        paths=("gui/bg.jpg", "gui/rock.png"),
        shows=(
            (
                MergeStatement(
                    script="camp.rpy",
                    line=2,
                    path="gui/bg.jpg",
                    indent="    ",
                ),
                MergeStatement(
                    script="camp.rpy",
                    line=3,
                    path="gui/rock.png",
                    indent="    ",
                ),
            ),
        ),
        hides=(
            (
                MergeStatement(
                    script="camp.rpy",
                    line=5,
                    path="gui/bg.jpg",
                    indent="    ",
                ),
                MergeStatement(
                    script="camp.rpy",
                    line=6,
                    path="gui/rock.png",
                    indent="    ",
                ),
            ),
        ),
        merged_key="compose_merged_abc123",
    )


def test_merge_patch_replaces_the_group(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    original = (
        "label start:\n"
        '    show expression "gui/bg.jpg"\n'
        '    show expression "gui/rock.png"\n'
        '    "hello"\n'
        '    hide expression "gui/bg.jpg"\n'
        '    hide expression "gui/rock.png"\n'
    )
    script.write_bytes(original.encode("utf-8"))

    targets, expected, patched = plan_merge_patches([_group()], tmp_path)

    assert patched == (
        "camp.rpy:2",
        "camp.rpy:3",
        "camp.rpy:5",
        "camp.rpy:6",
    )
    assert expected[script] == original.encode("utf-8")
    assert targets[script].decode("utf-8").splitlines() == [
        "label start:",
        "    show compose_merged_abc123",
        "    # compose-merge: gui/rock.png merged into compose_merged_abc123",
        '    "hello"',
        "    hide compose_merged_abc123",
        "    # compose-merge: gui/rock.png merged into compose_merged_abc123",
    ]


def test_merge_patch_preserves_crlf(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_bytes(
        b'label start:\r\n'
        b'    show expression "gui/bg.jpg"\r\n'
        b'    show expression "gui/rock.png"\r\n'
    )

    targets, _expected, _patched = plan_merge_patches([_group()], tmp_path)

    assert targets[script] == (
        b"label start:\r\n"
        b"    show compose_merged_abc123\r\n"
        b"    # compose-merge: gui/rock.png merged into compose_merged_abc123\r\n"
    )


def test_merge_patch_is_idempotent(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_text(
        "label start:\n"
        "    show compose_merged_abc123\n"
        "    # compose-merge: gui/rock.png merged into compose_merged_abc123\n",
        encoding="utf-8",
    )

    targets, expected, patched = plan_merge_patches([_group()], tmp_path)

    assert targets == {}
    assert expected == {}
    assert patched == ()


def _sha(data: bytes) -> str:
    """Return the SHA-256 digest of one fixture payload."""

    return hashlib.sha256(data).hexdigest()


def _merge_game(tmp_path: Path) -> tuple[GameConfig, RuntimeManifest]:
    """Return a fixture game with two mergeable expression overlays."""

    game_root = tmp_path / "game"
    game_root.mkdir()
    script = game_root / "script.rpy"
    script.write_text(
        "label start:\n"
        f'    show expression "{_BASE}"\n'
        f'    show expression "{_ROCK}"\n'
        '    "hello"\n'
        f'    hide expression "{_BASE}"\n'
        f'    hide expression "{_ROCK}"\n',
        encoding="utf-8",
    )
    overlays = (
        (_BASE, Image.new("RGBA", (4, 4), (200, 30, 30, 255))),
        (_ROCK, Image.new("RGBA", (4, 4), (30, 30, 200, 128))),
    )
    asset_hashes: dict[str, str] = {}
    candidates: list[CandidateRecord] = []
    proofs: list[ProofRecord] = []
    usages: list[UsageRecord] = []
    for index, (relative, overlay) in enumerate(overlays, start=1):
        asset = game_root / Path(*relative.split("/"))
        asset.parent.mkdir(parents=True, exist_ok=True)
        overlay.save(asset)
        proof_image = f"runtime-proofs/proof-{index}.png"
        proof_path = game_root / Path(*proof_image.split("/"))
        proof_path.parent.mkdir(parents=True, exist_ok=True)
        overlay.save(proof_path)
        asset_hashes[relative] = _sha(asset.read_bytes())
        proof_id = f"proof-{index}"
        candidates.append(
            CandidateRecord(
                candidate_id=f"candidate-{index}",
                source=f"script.rpy:{index + 1}",
                compositor="expression",
                image_name=relative,
                proof_id=proof_id,
                proven=True,
            )
        )
        proofs.append(
            ProofRecord(
                proof_id=proof_id,
                candidate_id=f"candidate-{index}",
                compositor="expression",
                image_name=relative,
                selected_sources=(relative,),
                displayable_identity=_sha(f"displayable-{index}".encode()),
                output_size=(4, 4),
                selection_resolved=True,
                stack_hash=_sha(f"stack-{index}".encode()),
                resolved_stack={
                    "canvas": [4, 4],
                    "host_capable": True,
                    "placement_valid": True,
                    "layers": [
                        {
                            "path": relative,
                            "pos": [0.0, 0.0],
                            "crop": None,
                            "alpha": 1.0,
                            "zoom": 1.0,
                            "matrixcolor": None,
                            "blend": None,
                        }
                    ],
                },
                pixel_hash=decoded_pixel_hash(overlay),
                proof_image=proof_image,
                proof_sha256=_sha(proof_path.read_bytes()),
            )
        )
        usages.append(
            UsageRecord(
                statement_id=f"usage-{index}",
                script="script.rpy",
                line=index + 1,
                kind="show",
                image_name=relative,
                compositor="expression",
                proof_id=proof_id,
            )
        )
    runtime_base = tmp_path / "runtime"
    runtime_base.mkdir()
    executable = runtime_base / "python.exe"
    executable.write_bytes(b"runtime")
    config = GameConfig(
        name="Fixture",
        game_root=game_root,
        runtime_base=runtime_base,
        runtime_executable=executable,
        active_script_set=("script.rpy",),
        determinism_profiles={"default": {"seed": 1}},
        output_dir=game_root / "composites",
        report_dir=game_root / "composites" / "reports",
    )
    manifest = RuntimeManifest(
        runtime=RuntimeInfo(version="8.3", executable="python"),
        game=GameInfo(
            root="",
            game_dir="",
            script_hashes={"script.rpy": _sha(script.read_bytes())},
            asset_hashes=asset_hashes,
            active_script_set=("script.rpy",),
        ),
        probe_inputs=dict(manifest_probe_inputs(config)),
        determinism={"context_id": _sha(b"context"), "validation_mode": "validate"},
        guards={
            "renderer_policy": "capability",
            "validation_mode": "validate",
            "condition_switch_validation": {
                "accepted": False,
                "validation_mode": "validate",
                "probe_inputs_fingerprint": _sha(b"probe-inputs"),
                "validated_stack_hashes": (),
                "proof_backed_host_matches": 0,
                "mismatches": 0,
                "outcomes": {},
            },
        },
        usages=tuple(usages),
        candidates=tuple(candidates),
        proofs=tuple(proofs),
        images=(),
        screens=(),
        characters=(),
        character_aliases=(),
        speaker_observations=(),
        recipes=(),
        rewrites=(),
        diagnostics=(),
        stats={},
    )
    return config, RuntimeManifest.from_dict(manifest.to_dict())


def _built_manifest(
    config: GameConfig,
    manifest: RuntimeManifest,
) -> RuntimeManifest:
    """Return the manifest with the merged overlay recipes built."""

    return build_recipe_records(
        manifest,
        game_root=config.game_root,
        output_dir=config.resolved_paths()["output_dir"],
        strict_proofs=config.strict_proofs,
        output_format=config.output_format,
    )


def _rendered_manifest(
    config: GameConfig,
    manifest: RuntimeManifest,
) -> RuntimeManifest:
    """Return the manifest with the host-only recipes rendered."""

    asset_hashes = dict(manifest.game.asset_hashes)
    recipes = []
    for recipe in manifest.recipes:
        if recipe.renderer == "pillow" and recipe.pixel_hash is None:
            _bytes, pixel_hash = render_pillow(
                recipe,
                config.game_root,
                config.resolved_paths()["output_dir"],
                asset_hashes,
                output_format=config.output_format,
            )
            recipe = replace(recipe, pixel_hash=pixel_hash)
        recipes.append(recipe)
    return replace(manifest, recipes=tuple(recipes))


def _merged_recipe(manifest: RuntimeManifest) -> RecipeRecord:
    """Return the single merged overlay recipe of a built manifest."""

    return next(
        recipe
        for recipe in manifest.recipes
        if recipe.guards.get("merged_stack") is True
    )


def test_merged_recipe_replaces_its_members(tmp_path: Path) -> None:
    config, manifest = _merge_game(tmp_path)

    built = _built_manifest(config, manifest)

    merged = [
        recipe
        for recipe in built.recipes
        if recipe.guards.get("merged_stack") is True
    ]
    assert len(merged) == 1
    recipe = merged[0]
    assert recipe.declaration_name == merged_key_for((_BASE, _ROCK))
    assert recipe.renderer == "pillow"
    assert recipe.guards["pillow_exact"] is True
    assert recipe.guards["blend_policy"] == "proof_exact"
    assert recipe.guards["merge_members"] == (_BASE, _ROCK)
    assert recipe.guards["fallback_image"] == _BASE
    assert [layer.path for layer in recipe.layers] == [_BASE, _ROCK]
    members = {
        item.image_name: item
        for item in built.recipes
        if item.image_name in (_BASE, _ROCK)
    }
    assert members[_BASE].renderer == "unresolved"
    assert members[_ROCK].renderer == "unresolved"


def test_merged_recipe_binds_a_usage_to_its_group(tmp_path: Path) -> None:
    config, manifest = _merge_game(tmp_path)

    built = _built_manifest(config, manifest)

    merged = _merged_recipe(built)
    usage_ids = [usage.statement_id for usage in built.usages]
    assert merged.usage_ids[0] in usage_ids
    rewrite = next(
        item for item in built.rewrites if item.statement_id == merged.usage_ids[0]
    )
    assert rewrite.declaration_name == merged.declaration_name
    assert rewrite.source_script == "script.rpy"
    assert rewrite.source_line == 2


def test_merged_recipe_matches_the_runtime_stacking(tmp_path: Path) -> None:
    config, manifest = _merge_game(tmp_path)

    built = _built_manifest(config, manifest)
    merged = _merged_recipe(built)

    _bytes, pixel_hash = render_pillow(
        merged,
        config.game_root,
        config.resolved_paths()["output_dir"],
        dict(manifest.game.asset_hashes),
        output_format=config.output_format,
    )
    sources = [
        Image.open(config.game_root / Path(*layer.path.split("/"))).convert("RGBA")
        for layer in merged.layers
    ]
    expected = composite_pygame_at(
        sources, [(0, 0)] * len(sources), size=merged.size
    )

    assert pixel_hash == decoded_pixel_hash(expected)


def test_apply_rewrites_the_merged_group(tmp_path: Path) -> None:
    config, manifest = _merge_game(tmp_path)
    built = _built_manifest(config, manifest)
    rendered = _rendered_manifest(config, built)
    paths = config.resolved_paths()
    write_runtime_manifest(paths["manifest_path"], rendered)

    result = Applier(config).apply()

    key = merged_key_for((_BASE, _ROCK))
    script = config.game_root / "script.rpy"
    assert script.read_text(encoding="utf-8").splitlines() == [
        "label start:",
        f"    show {key}",
        f"    # compose-merge: {_ROCK} merged into {key}",
        '    "hello"',
        f"    hide {key}",
        f"    # compose-merge: {_ROCK} merged into {key}",
    ]
    assert result.merged_statements == (
        "script.rpy:2",
        "script.rpy:3",
        "script.rpy:5",
        "script.rpy:6",
    )
    declaration = result.declaration_path.read_text(encoding="utf-8")
    assert declaration.count(f'renpy.image(("{key}",)') == 1
    assert f'"{_BASE}")' in declaration
    assert f"show {key}" not in declaration
    report = json.loads(result.report_path.read_text(encoding="utf-8"))
    assert report["merged_statements"] == list(result.merged_statements)
    assert report["counts"]["merged_statements"] == 4

