"""Plan-derived tests for the runtime-backed compose pipeline."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from converter.compose.apply_pass.applier import Applier
from converter.compose.compose_pass.orchestrate import (
    Composer,
    DryRunReport,
    _alpha_canonical_hash_bytes,
    _recipe_cache_path,
    _tier2_cache_hit_hash,
    clean_generated_output_dir,
    prune_stale_proof_artifacts,
)
from converter.compose.compose_pass.verify import verify_runtime_manifest
from converter.compose.config import GameConfig
from converter.compose.errors import (
    ComposeError,
    RenderError,
    ResolutionError,
    RuntimeProbeError,
)
from converter.compose.reachability import generate_candidates
from converter.compose.recipes import (
    build_recipe_records,
    declaration_name_for,
    generated_declaration_text,
    generated_image_relative,
    source_folder_for,
)
from converter.compose.render import (
    composite_premultiplied,
    decoded_pixel_hash,
    evaluate_guards,
    from_premultiplied,
    render_pillow,
    to_premultiplied,
)
from converter.compose.resolution import compute_banned, inject_defaults
from converter.compose.review.report import manifest_review_report
from converter.compose.runtime_manifest import write_runtime_manifest
from converter.compose.runtime_manifest.schema import (
    CandidateRecord,
    ImageDefinition,
    LayerDefinition,
    ProofRecord,
    RuntimeManifest,
    UsageRecord,
)
from converter.compose.runtime_probe import PROBE_PROGRESS_TOTAL, ProbeRequest
from converter.compose.runtime_probe import runner as probe_runner
from converter.compose.runtime_probe.runner import _link_or_copy

ManifestFactory = Callable[..., RuntimeManifest]


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def test_candidates_are_bounded_and_cover_declared_images(tmp_path: Path) -> None:
    script = tmp_path / "script.rpy"
    script.write_text(
        "default mood = 'happy'\n"
        'image bgRoom = "bgs/bgRoom.jpg"\n'
        "layeredimage hero:\n"
        '    image body "chars/body.png"\n'
        "label start:\n"
        "    show hero smile\n"
        "    show bgRoom\n"
        "    call screen cg_scene\n"
        "    hide hero\n",
        encoding="utf-8",
    )

    candidates = generate_candidates(("script.rpy",), tmp_path, limit=8)

    assert candidates
    assert len(candidates) <= 8
    assert {item.compositor for item in candidates} <= {"layeredimage", "expression"}
    assert any(item.image_name == "hero" for item in candidates)
    assert any(item.image_name == "bgRoom" for item in candidates)
    # Screens are outside the composite scope, and an image that is neither
    # declared nor a background never becomes a candidate.
    assert not any(item.image_name == "cg_scene" for item in candidates)
    assert all(item.source.startswith("script.rpy:") for item in candidates)


def test_expression_keyword_is_not_treated_as_an_image(tmp_path: Path) -> None:
    script = tmp_path / "script.rpy"
    script.write_text(
        'label start:\n    show expression "xxx/photos/guard.jpg" with fade\n',
        encoding="utf-8",
    )

    candidates = generate_candidates(("script.rpy",), tmp_path, limit=8)

    assert all(item.image_name != "expression" for item in candidates)


def test_candidate_limit_is_enforced(tmp_path: Path) -> None:
    script = tmp_path / "script.rpy"
    script.write_text(
        "layeredimage hero:\n"
        '    image body "chars/body.png"\n'
        + "".join(f"show hero state{i}\n" for i in range(20)),
        encoding="utf-8",
    )

    candidates = generate_candidates(("script.rpy",), tmp_path, limit=3)

    assert len(candidates) == 3


def _projections_for(script_text: str, tmp_path: Path, image_name: str) -> list[dict]:
    script = tmp_path / "script.rpy"
    script.write_text(script_text, encoding="utf-8")

    candidates = generate_candidates(("script.rpy",), tmp_path, limit=200)

    return [
        dict(item.store_projection)
        for item in candidates
        if item.image_name == image_name
    ]


def test_range_condition_projects_the_value_that_reaches_the_arm(
    tmp_path: Path,
) -> None:
    projections = _projections_for(
        "default stage = 1\n"
        "layeredimage room:\n"
        "    if stage >= 23:\n"
        '        "bgs/room.png"\n'
        "label start:\n"
        "    show room\n",
        tmp_path,
        "room",
    )

    assert {"stage": 23} in projections


def test_conjunctive_condition_projects_every_variable_at_once(
    tmp_path: Path,
) -> None:
    projections = _projections_for(
        "default stage = 1\n"
        "default uniform = 0\n"
        "layeredimage room:\n"
        "    if stage >= 23:\n"
        '        "bgs/room.png"\n'
        "    if stage >= 23 and uniform == 1:\n"
        '        "bgs/roomUniform.png"\n'
        "label start:\n"
        "    show room\n",
        tmp_path,
        "room",
    )

    # The second arm needs both variables at once, so a projection that
    # varies one variable alone can never reach it.
    assert {"stage": 23, "uniform": 1} in projections


def test_chained_range_condition_projects_a_value_inside_the_range(
    tmp_path: Path,
) -> None:
    projections = _projections_for(
        "default stage = 1\n"
        "layeredimage room:\n"
        "    if 17 <= stage <= 22:\n"
        '        "bgs/room.png"\n'
        "label start:\n"
        "    show room\n",
        tmp_path,
        "room",
    )

    assert {"stage": 17} in projections
    assert {"stage": 22} in projections


def test_unparsable_condition_produces_no_guessed_projection(
    tmp_path: Path,
) -> None:
    projections = _projections_for(
        "default stage = 1\n"
        "layeredimage room:\n"
        "    if stage_is_late(stage):\n"
        '        "bgs/room.png"\n'
        "label start:\n"
        "    show room\n",
        tmp_path,
        "room",
    )

    # The host may only propose a store state; it may never decide that a
    # condition it cannot read is satisfied.  Only the game's own default
    # state is proposed.
    assert projections == [{"stage": 1}]


def test_condition_requirements_reject_mixed_expressions() -> None:
    from converter.compose.reachability.cfg import parse_condition_requirements

    assert parse_condition_requirements("stage >= 23") is not None
    assert parse_condition_requirements("17 <= stage <= 22") is not None
    assert parse_condition_requirements("stage >= 23 and uniform == 1") is not None
    assert parse_condition_requirements("stage_is_late(stage)") is None
    assert parse_condition_requirements("stage > 23 or uniform == 1") is None


def test_group_defaults_are_injected_only_when_not_banned() -> None:
    image = ImageDefinition(
        name="hero",
        kind="layeredimage",
        attribute_to_groups={
            "smile": ("expression",),
            "angry": ("expression",),
            "dress": ("clothes",),
        },
        group_to_attributes={
            "expression": ("smile", "angry"),
            "clothes": ("dress",),
        },
        layers=(
            LayerDefinition(layer_id="smile", layer_type="image", attribute="smile"),
            LayerDefinition(
                layer_id="dress", layer_type="image", attribute="dress", default=True
            ),
        ),
    )

    assert compute_banned(image, ("smile",)) == frozenset({"angry"})
    assert inject_defaults(image, ("smile",)) == frozenset({"smile", "dress"})
    assert inject_defaults(image, ("angry",)) == frozenset({"angry", "dress"})


def test_premultiplied_pipeline_round_trips_and_composites_exactly() -> None:
    opaque = Image.new("RGBA", (2, 2), (255, 0, 0, 255))
    translucent = Image.new("RGBA", (2, 2), (0, 0, 255, 128))

    premultiplied = to_premultiplied(translucent)
    assert premultiplied.getpixel((0, 0)) == (0, 0, 128, 128)
    assert from_premultiplied(premultiplied).getpixel((0, 0)) == (0, 0, 255, 128)

    composed = from_premultiplied(
        composite_premultiplied((to_premultiplied(opaque), premultiplied))
    )
    assert composed.getpixel((0, 0)) == (127, 0, 128, 255)


def test_premultiplied_rounding_matches_the_runtime_contract() -> None:
    source = Image.new("RGBA", (1, 1), (3, 2, 3, 96))

    premultiplied = to_premultiplied(source)

    assert premultiplied.getpixel((0, 0)) == (1, 1, 1, 96)
    assert from_premultiplied(premultiplied).getpixel((0, 0)) == (2, 2, 2, 96)


def test_guarded_renderer_rejects_timing_uncertainty(
    runtime_manifest: RuntimeManifest,
) -> None:
    recipe = replace(
        runtime_manifest.recipes[0],
        guards={**runtime_manifest.recipes[0].guards, "no_animations": False},
    )

    guards = evaluate_guards(recipe, runtime_manifest, "capability", True)

    assert guards["timing_valid"] is False
    assert guards["pillow_exact"] is False
    assert guards["renderer"] == "unresolved"


def test_recipe_build_evaluates_guards_once_per_group(
    monkeypatch: pytest.MonkeyPatch,
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    from converter.compose.recipes import build as build_module

    calls = 0
    original = build_module.evaluate_guards

    def counting(*args: object, **kwargs: object) -> Any:
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(build_module, "evaluate_guards", counting)

    build_recipe_records(
        runtime_manifest,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )

    assert calls == 1


def test_render_pillow_matches_the_runtime_pixel_proof(
    runtime_config: GameConfig,
    runtime_manifest_factory: ManifestFactory,
) -> None:
    asset = runtime_config.game_root / "chars" / "base.png"
    pixel_hash = decoded_pixel_hash(Image.open(asset))
    manifest = runtime_manifest_factory(
        script_hash=_sha((runtime_config.game_root / "script.rpy").read_bytes()),
        asset_hash=_sha(asset.read_bytes()),
        pixel_hash=pixel_hash,
    )

    png_bytes, produced_hash = render_pillow(
        manifest.recipes[0],
        runtime_config.game_root,
        runtime_config.resolved_paths()["output_dir"],
        manifest.game.asset_hashes,
    )

    assert png_bytes.startswith(b"\x89PNG")
    assert produced_hash == pixel_hash


def test_render_pillow_resolves_extracted_archive_assets(
    runtime_config: GameConfig,
    runtime_manifest_factory: ManifestFactory,
) -> None:
    asset = runtime_config.game_root / "chars" / "base.png"
    asset_bytes = asset.read_bytes()
    pixel_hash = decoded_pixel_hash(Image.open(asset))
    manifest = runtime_manifest_factory(
        script_hash=_sha((runtime_config.game_root / "script.rpy").read_bytes()),
        asset_hash=_sha(asset_bytes),
        pixel_hash=pixel_hash,
    )
    archived = runtime_config.game_root / "archive" / "chars" / "base.png"
    archived.parent.mkdir(parents=True)
    asset.rename(archived)

    png_bytes, produced_hash = render_pillow(
        manifest.recipes[0],
        runtime_config.game_root,
        runtime_config.resolved_paths()["output_dir"],
        manifest.game.asset_hashes,
    )

    assert png_bytes.startswith(b"\x89PNG")
    assert produced_hash == pixel_hash


def test_declaration_names_override_original_image_names() -> None:
    name = declaration_name_for("hero/happy", ("smile",), "a" * 64)

    assert name == "hero happy smile"
    assert "composite_id" not in name
    with pytest.raises(ResolutionError, match="composite_id"):
        declaration_name_for("hero", ("composite-id",), "a" * 64)


def test_generated_image_relative_groups_by_source_folder(tmp_path: Path) -> None:
    recipe_id = "a" * 64
    game_root = tmp_path / "game"

    relative = generated_image_relative(
        recipe_id,
        game_root / "composites",
        game_root,
        suffix=".webp",
        source_paths=[
            "chars/hazel/corrupt/armL1.png",
            "chars/hazel/corrupt/body.png",
        ],
        image_name="corruptHa",
    )

    assert source_folder_for(
        ["chars/hazel/corrupt/armL1.png", "chars/hazel/corrupt/body.png"]
    ) == "chars/hazel/corrupt"
    assert relative == f"composites/recipes/chars/hazel/corrupt/{recipe_id}.webp"


def test_generated_image_relative_falls_back_for_mixed_sources(
    tmp_path: Path,
) -> None:
    recipe_id = "b" * 64
    game_root = tmp_path / "game"

    mixed = generated_image_relative(
        recipe_id,
        game_root / "composites",
        game_root,
        suffix=".webp",
        source_paths=["chars/hazel/body.png", "bgs/mess/morning.jpg"],
        image_name="corruptHa",
    )
    unsafe = generated_image_relative(
        recipe_id,
        game_root / "composites",
        game_root,
        suffix=".webp",
        source_paths=["../escape.png"],
        image_name="",
    )

    assert mixed == f"composites/recipes/corruptHa/{recipe_id}.webp"
    assert unsafe == f"composites/recipes/_mixed/{recipe_id}.webp"


def test_recipe_build_produces_original_name_declarations(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    built = build_recipe_records(
        runtime_manifest,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )

    assert built.recipes[0].declaration_name == "hero smile"
    assert built.rewrites[0].declaration_name == "hero smile"
    assert built.recipes[0].guards["output_image"] == (
        f"composites/recipes/chars/{built.recipes[0].recipe_id}.webp"
    )
    assert all("composite_id" not in rewrite.attributes for rewrite in built.rewrites)
    text = generated_declaration_text(built)
    # Attribute-aware proxies preserve the original name instead of replacing
    # it with a flat Image declaration, and fall back when attributes differ.
    assert "_compose_adoption_provider" in text
    assert "image hero = DynamicDisplayable(" in text
    assert "image hero smile = DynamicDisplayable(" in text
    assert "composites/recipes/" in text
    assert text.endswith(".webp\"))\n")
    assert "= Image(" not in text


def test_conflicting_override_names_fail_closed(
    runtime_config: GameConfig,
    runtime_manifest_factory: ManifestFactory,
) -> None:
    script_hash = _sha((runtime_config.game_root / "script.rpy").read_bytes())
    asset_hash = _sha((runtime_config.game_root / "chars" / "base.png").read_bytes())
    manifest = runtime_manifest_factory(
        script_hash=script_hash,
        asset_hash=asset_hash,
        game_root=runtime_config.game_root,
    )
    second_asset = "chars/other.png"
    second_proof_image = "runtime-proofs/proof-2.png"
    second_artifact = runtime_config.game_root / Path(*second_proof_image.split("/"))
    second_artifact.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (2, 2), (40, 50, 60, 255)).save(second_artifact)
    usage = UsageRecord(
        statement_id="usage-2",
        script="script.rpy",
        line=2,
        kind="show",
        image_name="hero",
        attributes=("smile",),
        compositor="layeredimage",
        proof_id="proof-2",
    )
    candidate = CandidateRecord(
        candidate_id="candidate-2",
        source="script.rpy:2",
        compositor="layeredimage",
        image_name="hero",
        attributes=("smile",),
        proof_id="proof-2",
        proven=True,
    )
    proof = ProofRecord(
        proof_id="proof-2",
        candidate_id="candidate-2",
        compositor="layeredimage",
        image_name="hero",
        attributes=("smile",),
        selected_layer_ids=("body",),
        selected_sources=(second_asset,),
        displayable_identity=_sha(b"displayable-2"),
        selection_resolved=True,
        output_size=(2, 2),
        pixel_hash=decoded_pixel_hash(Image.open(second_artifact)),
        proof_image=second_proof_image,
    )
    manifest = replace(
        manifest,
        game=replace(
            manifest.game,
            asset_hashes={**manifest.game.asset_hashes, second_asset: asset_hash},
        ),
        usages=manifest.usages + (usage,),
        candidates=manifest.candidates + (candidate,),
        proofs=manifest.proofs + (proof,),
    )

    built = build_recipe_records(
        manifest,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )

    assert all(recipe.renderer == "unresolved" for recipe in built.recipes)
    assert built.rewrites == ()
    assert generated_declaration_text(built) == ""
    assert any("ambiguous" in item for item in built.diagnostics)


def test_recipe_builder_uses_runtime_proof_output_size(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    image = replace(
        runtime_manifest.images[0],
        layers=tuple(replace(layer, size=None) for layer in runtime_manifest.images[0].layers),
        metadata={},
    )
    proof = replace(runtime_manifest.proofs[0], output_size=(7, 5))
    manifest = replace(
        runtime_manifest,
        images=(image,),
        proofs=(proof,),
        recipes=(),
        rewrites=(),
    )

    built = build_recipe_records(
        manifest,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )

    assert len(built.recipes) == 1
    assert built.recipes[0].size == (7, 5)


def test_recipe_without_runtime_proof_artifact_falls_back_to_pillow(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    proof = replace(runtime_manifest.proofs[0], proof_image=None)
    manifest = replace(runtime_manifest, proofs=(proof,), recipes=(), rewrites=())

    built = build_recipe_records(
        manifest,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )

    # Without the runtime's own bytes the host may still publish its
    # reproduction, but only when the Pillow path is proven exact.
    assert len(built.recipes) == 1
    assert built.recipes[0].renderer == "pillow"
    assert "proof_artifact" not in built.recipes[0].guards


def test_recipe_without_any_proof_stays_unresolved(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    proof = replace(
        runtime_manifest.proofs[0],
        proof_image=None,
        selection_resolved=False,
        resolved_stack={},
    )
    manifest = replace(runtime_manifest, proofs=(proof,), recipes=(), rewrites=())

    built = build_recipe_records(
        manifest,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )

    assert built.recipes == ()
    assert any(
        "no runtime proof artifact" in item for item in built.diagnostics
    )


def test_recipe_binds_the_runtime_proof_artifact_bytes(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    # A dynamic (non-host-capable) stack must use Tier 2 and bind the
    # runtime's own proof bytes.
    proof = replace(
        runtime_manifest.proofs[0],
        resolved_stack={
            **runtime_manifest.proofs[0].resolved_stack,
            "host_capable": False,
        },
    )
    manifest = replace(
        runtime_manifest, proofs=(proof,), recipes=(), rewrites=()
    )
    built = build_recipe_records(
        manifest,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )

    recipe = built.recipes[0]
    assert recipe.renderer == "renpy"
    assert recipe.guards["proof_artifact"] == "runtime-proofs/proof-1.png"
    artifact = runtime_config.game_root / "runtime-proofs" / "proof-1.png"
    assert recipe.guards["proof_sha256"] == _sha(artifact.read_bytes())


def test_tampered_runtime_proof_artifact_fails_the_render(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    from converter.compose.errors import RenderError
    from converter.compose.render.renpy_renderer import render_renpy

    artifact = runtime_config.game_root / "runtime-proofs" / "proof-1.png"
    proof = replace(
        runtime_manifest.proofs[0],
        resolved_stack={
            **runtime_manifest.proofs[0].resolved_stack,
            "host_capable": False,
        },
    )
    manifest = replace(
        runtime_manifest, proofs=(proof,), recipes=(), rewrites=()
    )
    built = build_recipe_records(
        manifest,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )
    Image.new("RGBA", (2, 2), (90, 80, 70, 255)).save(artifact)

    with pytest.raises(RenderError, match="hash mismatch"):
        render_renpy(built.recipes[0], artifact)


def test_apply_publishes_declarations_without_editing_live_scripts(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    paths = runtime_config.resolved_paths()
    write_runtime_manifest(paths["manifest_path"], runtime_manifest)
    script = runtime_config.game_root / "script.rpy"
    original_script = script.read_bytes()

    result = Applier(runtime_config).apply()

    declaration = result.declaration_path.read_text(encoding="utf-8")
    assert declaration == generated_declaration_text(runtime_manifest)
    assert "composite_id" not in declaration
    assert result.report_path.is_file()
    assert script.read_bytes() == original_script


def test_compose_dry_run_reports_plan_progress_without_probing(
    runtime_config: GameConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, int, int]] = []

    def fail_probe(*_args: object, **_kwargs: object) -> RuntimeManifest:
        raise AssertionError("dry run must not launch the runtime probe")

    monkeypatch.setattr(Composer, "probe", fail_probe)

    report = Composer(runtime_config).compose(
        dry_run=True,
        progress=lambda stage, done, total: events.append((stage, done, total)),
    )

    assert isinstance(report, DryRunReport)
    assert events == [
        ("clean", 0, 1),
        ("clean", 1, 1),
        ("plan", 0, 1),
        ("plan", 1, 1),
    ]


def test_compose_prints_stage_timings_when_output_is_redirected(
    runtime_config: GameConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_probe(*_args: object, **_kwargs: object) -> RuntimeManifest:
        raise AssertionError("dry run must not launch the runtime probe")

    monkeypatch.setattr(Composer, "probe", fail_probe)

    Composer(runtime_config).compose(dry_run=True)

    output = capsys.readouterr().out
    assert "[timing] plan: started" in output
    assert "[timing] plan:" in output
    assert "[timing] compose total (dry run):" in output


def test_tier_two_render_cache_keys_on_the_runtime_proof_bytes(
    runtime_manifest: RuntimeManifest,
) -> None:
    byte_hash = "cd" * 32
    recipe = replace(
        runtime_manifest.recipes[0],
        renderer="renpy",
        stack_hash="ab" * 32,
        guards={**runtime_manifest.recipes[0].guards, "proof_sha256": byte_hash},
    )

    path = _recipe_cache_path(recipe, Path("cache"), ".webp")

    assert path == Path("cache") / "renpy" / f"{byte_hash}.webp"


def test_tier2_cache_hit_accepts_hidden_rgb_changes_from_lossless_webp(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    source = Image.new("RGBA", (2, 2))
    source.putdata(
        [
            (255, 255, 255, 0),
            (10, 20, 30, 255),
            (40, 50, 60, 255),
            (70, 80, 90, 255),
        ]
    )
    png_buffer = BytesIO()
    source.save(png_buffer, format="PNG")
    proof_bytes = png_buffer.getvalue()
    artifact = runtime_config.game_root / "proof.png"
    artifact.write_bytes(proof_bytes)
    webp_buffer = BytesIO()
    source.save(webp_buffer, format="WEBP", lossless=True, method=6)

    recipe = replace(
        runtime_manifest.recipes[0],
        renderer="renpy",
        size=(2, 2),
        pixel_hash=decoded_pixel_hash(source),
        guards={
            **runtime_manifest.recipes[0].guards,
            "proof_artifact": "proof.png",
            "proof_sha256": _sha(proof_bytes),
        },
    )

    assert _alpha_canonical_hash_bytes(proof_bytes) == _alpha_canonical_hash_bytes(
        webp_buffer.getvalue()
    )
    assert _tier2_cache_hit_hash(
        recipe, runtime_config, webp_buffer.getvalue()
    ) == recipe.pixel_hash


def test_tier2_cache_hit_rejects_visible_pixel_changes(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    source = Image.new("RGBA", (2, 2), (10, 20, 30, 255))
    png_buffer = BytesIO()
    source.save(png_buffer, format="PNG")
    proof_bytes = png_buffer.getvalue()
    (runtime_config.game_root / "proof.png").write_bytes(proof_bytes)
    altered = Image.new("RGBA", (2, 2), (10, 20, 31, 255))
    webp_buffer = BytesIO()
    altered.save(webp_buffer, format="WEBP", lossless=True, method=6)
    recipe = replace(
        runtime_manifest.recipes[0],
        renderer="renpy",
        size=(2, 2),
        pixel_hash=decoded_pixel_hash(source),
        guards={
            **runtime_manifest.recipes[0].guards,
            "proof_artifact": "proof.png",
            "proof_sha256": _sha(proof_bytes),
        },
    )

    with pytest.raises(RenderError, match="cached pixels do not match"):
        _tier2_cache_hit_hash(recipe, runtime_config, webp_buffer.getvalue())


def test_compose_dry_run_publishes_nothing(
    runtime_config: GameConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_probe(*_args: object, **_kwargs: object) -> RuntimeManifest:
        raise AssertionError("dry run must not launch the runtime probe")

    monkeypatch.setattr(Composer, "probe", fail_probe)
    script = runtime_config.game_root / "script.rpy"
    original_script = script.read_bytes()

    result = Composer(runtime_config).compose(dry_run=True)

    paths = runtime_config.resolved_paths()
    assert isinstance(result, DryRunReport)
    assert len(result.candidates) == 1
    assert result.cached_stacks == ()
    assert len(result.unrendered_stacks) == 1
    assert not paths["output_dir"].exists()
    assert not paths["manifest_path"].exists()
    assert not paths["report_path"].exists()
    assert not paths["declaration_path"].exists()
    assert script.read_bytes() == original_script


def test_compose_probe_lets_runtime_harvest_authoritative_states(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[ProbeRequest] = []
    events: list[tuple[str, int, int]] = []

    def fake_run_probe(
        request: ProbeRequest,
        *,
        progress: Callable[[str, int, int], None] | None = None,
    ) -> RuntimeManifest:
        seen.append(request)
        if progress is not None:
            progress("probe", 25, PROBE_PROGRESS_TOTAL)
        return runtime_manifest

    monkeypatch.setattr(
        "converter.compose.compose_pass.orchestrate.run_probe", fake_run_probe
    )

    Composer(runtime_config).probe(
        publish=False,
        progress=lambda stage, done, total: events.append((stage, done, total)),
    )

    assert len(seen) == 1
    assert seen[0].candidates == ()
    assert seen[0].harvest_ast_usages is True
    assert seen[0].scope["include_layered"] is True
    assert events == [("probe", 25, PROBE_PROGRESS_TOTAL)]


def test_compose_dry_run_tolerates_a_stale_manifest(
    runtime_config: GameConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_probe(*_args: object, **_kwargs: object) -> RuntimeManifest:
        raise AssertionError("dry run must not launch the runtime probe")

    monkeypatch.setattr(Composer, "probe", fail_probe)
    paths = runtime_config.resolved_paths()
    manifest_path = paths["manifest_path"]
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        '{"schema": "renpy-compose-runtime-v1"}', encoding="utf-8"
    )

    result = Composer(runtime_config).compose(dry_run=True)

    assert isinstance(result, DryRunReport)
    assert len(result.candidates) == 1
    assert result.cached_stacks == ()
    assert len(result.unrendered_stacks) == 1


def test_compose_publishes_rendered_webp_and_manifest(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_probe(
        _self: Composer,
        *,
        publish: bool = True,
        progress: Callable[[str, int, int], None] | None = None,
    ) -> RuntimeManifest:
        assert publish is True
        assert progress is not None
        progress("probe", 50, PROBE_PROGRESS_TOTAL)
        return runtime_manifest

    monkeypatch.setattr(Composer, "probe", fake_probe)

    events: list[tuple[str, int, int]] = []
    result = Composer(runtime_config).compose(
        progress=lambda stage, done, total: events.append((stage, done, total))
    )

    assert ("probe", 50, PROBE_PROGRESS_TOTAL) in events
    assert ("render", 0, len(runtime_manifest.recipes)) in events
    assert ("render", len(runtime_manifest.recipes), len(runtime_manifest.recipes)) in events
    assert ("prune", 1, 1) in events

    paths = runtime_config.resolved_paths()
    recipe = result.recipes[0]
    output_image = recipe.guards["output_image"]
    assert isinstance(output_image, str)
    published = runtime_config.game_root / output_image
    assert published.suffix == ".webp"
    assert published.is_file()
    with (
        Image.open(published) as rendered,
        Image.open(runtime_config.game_root / "chars" / "base.png") as source,
    ):
        assert decoded_pixel_hash(rendered) == decoded_pixel_hash(source)
    # Unique stacks are cached before publication, keyed by the resolved hash.
    assert (paths["cache_dir"] / f"{recipe.stack_hash}.webp").is_file()
    assert paths["manifest_path"].is_file()
    assert paths["report_path"].is_file()
    assert not paths["declaration_path"].exists()


def test_staging_hardlinks_assets_when_symlinks_are_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "source.bin"
    source.write_bytes(b"asset-bytes")
    probe = tmp_path / "probe.bin"
    try:
        os.link(source, probe)
    except OSError:
        pytest.skip("hardlinks are unavailable on this filesystem")
    finally:
        if probe.exists():
            probe.unlink()
    target = tmp_path / "target.bin"

    def fail_symlink(_self: Path, *_args: object, **_kwargs: object) -> None:
        raise OSError("symlinks are unavailable")

    real_link = os.link
    linked: list[tuple[Path, Path]] = []

    def link(source_path: str | bytes | os.PathLike[str], target_path: str | bytes | os.PathLike[str]) -> None:
        linked.append((Path(source_path), Path(target_path)))
        real_link(source_path, target_path)

    monkeypatch.setattr(Path, "symlink_to", fail_symlink)
    monkeypatch.setattr(os, "link", link)

    _link_or_copy(source, target)

    assert target.read_bytes() == b"asset-bytes"
    assert linked == [(source, target)]


def test_verification_ignores_unproven_missing_asset_proofs(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    missing = "bgs/missing.jpg"
    candidate = replace(
        runtime_manifest.candidates[0],
        proven=False,
        diagnostics=(f"required_asset_unavailable:{missing}",),
    )
    proof = replace(
        runtime_manifest.proofs[0], selected_sources=(missing,)
    )
    manifest = replace(
        runtime_manifest, candidates=(candidate,), proofs=(proof,)
    )

    result = verify_runtime_manifest(manifest, runtime_config)

    assert result.ok, result.diagnostics
    assert not any("proof source is not hashed" in item for item in result.diagnostics)


def test_verification_normalizes_runtime_proof_source_separators(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    proof = replace(
        runtime_manifest.proofs[0], selected_sources=("chars//base.png",)
    )
    manifest = replace(runtime_manifest, proofs=(proof,))

    result = verify_runtime_manifest(manifest, runtime_config)

    assert result.ok, result.diagnostics
    assert not any("proof source is not hashed" in item for item in result.diagnostics)


def test_verification_still_rejects_proven_missing_asset_sources(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    missing = "bgs/missing.jpg"
    proof = replace(
        runtime_manifest.proofs[0], selected_sources=(missing,)
    )
    manifest = replace(runtime_manifest, proofs=(proof,))

    result = verify_runtime_manifest(manifest, runtime_config)

    assert not result.ok
    assert any(
        f"proof source is not hashed: {missing}" in item
        for item in result.diagnostics
    )


def test_stale_proof_pruning_keeps_manifest_referenced_artifacts(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    proof_dir = runtime_config.game_root / "composites" / "proofs"
    proof_dir.mkdir(parents=True, exist_ok=True)
    keep_relative = "composites/proofs/keep.png"
    keep = runtime_config.game_root / keep_relative
    keep.write_bytes(b"keep")
    stale = proof_dir / "stale.png"
    stale.write_bytes(b"stale-123")
    nested = proof_dir / "nested" / "old.png"
    nested.parent.mkdir()
    nested.write_bytes(b"old")
    manifest = replace(
        runtime_manifest,
        proofs=(replace(runtime_manifest.proofs[0], proof_image=keep_relative),),
    )

    removed, removed_bytes = prune_stale_proof_artifacts(runtime_config, manifest)

    assert removed == 2
    assert removed_bytes == len(b"stale-123") + len(b"old")
    assert keep.is_file()
    assert not stale.exists()
    assert not nested.exists()


def test_host_capable_stack_renders_without_a_runtime_pixel_proof(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proof = replace(
        runtime_manifest.proofs[0],
        pixel_hash=None,
        proof_image=None,
        proof_sha256=None,
        diagnostics=("pixel_proof_skipped_host_capable",),
    )
    recipe = replace(runtime_manifest.recipes[0], pixel_hash=None)
    manifest = replace(
        runtime_manifest,
        proofs=(proof,),
        recipes=(recipe,),
    )

    def fake_probe(
        _self: Composer,
        *,
        publish: bool = True,
        progress: Callable[[str, int, int], None] | None = None,
    ) -> RuntimeManifest:
        return manifest

    monkeypatch.setattr(Composer, "probe", fake_probe)

    result = Composer(runtime_config).compose()

    rendered = result.recipes[0]
    assert rendered.renderer == "pillow"
    assert rendered.pixel_hash is not None
    output_image = rendered.guards["output_image"]
    assert isinstance(output_image, str)
    assert (runtime_config.game_root / output_image).is_file()
    assert not any(
        "lacks a decoded pixel proof" in item for item in result.diagnostics
    )


def test_probe_asset_detection_ignores_ui_text() -> None:
    from converter.compose.runtime_probe.runner import _is_asset_reference

    assert _is_asset_reference("chars/base.png")
    assert _is_asset_reference("images/cg/01.jpg")
    assert not _is_asset_reference('_("Self-voicing support is limited.")')
    assert not _is_asset_reference('"{size=-3}/n/n{/size}"')
    assert not _is_asset_reference("hero smile")


def test_unused_missing_assets_are_reported_as_passthroughs(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        active_script_set=("script.rpy",),
        source_bindings=dict(runtime_manifest.game.script_hashes),
    )
    manifest = replace(
        runtime_manifest,
        determinism={
            "context_id": request.determinism_context,
            "strict_proofs": True,
            "renderer_policy": "capability",
        },
        images=(
            replace(
                runtime_manifest.images[0],
                asset_paths=("chars/base.png", "chars/missing.png"),
            ),
        ),
    )

    enriched = probe_runner._enrich_manifest(request, manifest)

    assert "chars/base.png" in enriched.game.asset_hashes
    assert "chars/missing.png" not in enriched.game.asset_hashes
    assert any(
        diagnostic == "asset_unavailable:chars/missing.png"
        for diagnostic in enriched.diagnostics
    )


def test_proven_proof_with_missing_asset_is_dropped(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        active_script_set=("script.rpy",),
        source_bindings=dict(runtime_manifest.game.script_hashes),
    )
    manifest = replace(
        runtime_manifest,
        determinism={
            "context_id": request.determinism_context,
            "strict_proofs": True,
            "renderer_policy": "capability",
        },
        proofs=(
            replace(
                runtime_manifest.proofs[0],
                selected_sources=("chars/missing.png",),
            ),
        ),
    )

    enriched = probe_runner._enrich_manifest(request, manifest)

    assert enriched.candidates[0].proven is False
    assert "required_asset_unavailable:chars/missing.png" in enriched.candidates[0].diagnostics
    assert "required_asset_unavailable:chars/missing.png" in enriched.diagnostics
    assert "chars/missing.png" not in enriched.game.asset_hashes
    # The proof is kept so the expensive probe output remains diagnosable.
    assert enriched.proofs[0].proof_id == manifest.proofs[0].proof_id
    probe_runner.validate_runtime_manifest(enriched)

    review = manifest_review_report(enriched)
    assert review["unresolved_candidates"][0]["candidate_id"] == "candidate-1"
    assert (
        "required_asset_unavailable:chars/missing.png"
        in review["unresolved_candidates"][0]["diagnostics"]
    )


def test_probe_rejects_runtime_guard_conflicts(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        active_script_set=("script.rpy",),
        source_bindings={
            "script.rpy": _sha((runtime_config.game_root / "script.rpy").read_bytes())
        },
        guards={"render_mode": "host"},
    )
    manifest = replace(
        runtime_manifest,
        determinism={
            "context_id": request.determinism_context,
            "strict_proofs": True,
            "renderer_policy": "capability",
        },
        guards={"render_mode": "runtime"},
    )

    with pytest.raises(RuntimeProbeError, match="override runtime guards"):
        probe_runner._enrich_manifest(request, manifest)


def test_probe_rejects_stale_revision(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        active_script_set=("script.rpy",),
    )
    manifest = replace(
        runtime_manifest,
        runtime=replace(runtime_manifest.runtime, probe_revision="stale"),
    )

    with pytest.raises(RuntimeProbeError, match="probe revision mismatch"):
        probe_runner._enrich_manifest(request, manifest)


def test_probe_fails_closed_on_nonzero_runtime_exit(
    runtime_config: GameConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launcher = runtime_config.runtime_base / "launcher.py"
    launcher.write_text("# launcher\n", encoding="utf-8")
    completed = SimpleNamespace(returncode=9, stdout="out", stderr="runtime failed")

    def fake_run(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
        return completed

    monkeypatch.setattr(probe_runner.subprocess, "run", fake_run)
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        launcher_name=launcher.name,
        python_executable=runtime_config.runtime_executable,
        active_script_set=("script.rpy",),
    )

    with pytest.raises(RuntimeProbeError, match="exited with status 9"):
        probe_runner.run_probe(request)


def test_probe_forwards_runtime_progress_checkpoints(
    runtime_config: GameConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launcher = runtime_config.runtime_base / "launcher.py"
    launcher.write_text("# launcher\n", encoding="utf-8")
    events: list[tuple[str, int, int]] = []

    def fake_run(*_args: Any, **kwargs: Any) -> SimpleNamespace:
        env = kwargs["env"]
        progress_path = Path(env["RENPY_COMPOSE_PROGRESS_PATH"])
        payload = {"completed": 37, "total": PROBE_PROGRESS_TOTAL}
        progress_path.write_text(json.dumps(payload), encoding="utf-8")
        return SimpleNamespace(returncode=9, stdout="out", stderr="runtime failed")

    monkeypatch.setattr(probe_runner.subprocess, "run", fake_run)
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        launcher_name=launcher.name,
        python_executable=runtime_config.runtime_executable,
        active_script_set=("script.rpy",),
    )

    with pytest.raises(RuntimeProbeError, match="exited with status 9"):
        probe_runner.run_probe(
            request,
            progress=lambda stage, done, total: events.append((stage, done, total)),
        )

    assert ("probe", 37, PROBE_PROGRESS_TOTAL) in events


def test_renpy_renderer_requires_a_real_proof_artifact(
    runtime_manifest: RuntimeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from converter.compose.errors import RenderError
    from converter.compose.render import render_renpy

    recipe = replace(runtime_manifest.recipes[0], renderer="renpy")

    monkeypatch.delenv("SDL_VIDEODRIVER", raising=False)
    with pytest.raises(RenderError, match="no runtime PNG proof artifact"):
        render_renpy(recipe, None)


def test_clean_generated_output_dir_removes_default_output(tmp_path: Path) -> None:
    game_root = tmp_path / "game"
    output = game_root / "composites"
    keep = game_root / "keep.txt"
    output.mkdir(parents=True)
    (output / "artifact.webp").write_bytes(b"generated")
    keep.write_bytes(b"live")

    clean_generated_output_dir(game_root)

    assert not output.exists()
    assert keep.read_bytes() == b"live"


def test_clean_generated_output_dir_accepts_custom_output_under_game_root(
    tmp_path: Path,
) -> None:
    game_root = tmp_path / "game"
    custom = game_root / "custom-output"
    custom.mkdir(parents=True)
    (custom / "artifact.webp").write_bytes(b"generated")

    clean_generated_output_dir(game_root, custom)

    assert not custom.exists()
    assert game_root.is_dir()


def test_clean_generated_output_dir_rejects_output_outside_game_root(
    tmp_path: Path,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()

    with pytest.raises(ComposeError, match="outside the game folder"):
        clean_generated_output_dir(game_root, outside)

    assert outside.is_dir()
