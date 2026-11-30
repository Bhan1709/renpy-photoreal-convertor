"""Plan-derived tests for the runtime-backed compose pipeline."""

from __future__ import annotations

import hashlib
import json
import os
import pickle
import shutil
import subprocess
import sys
import textwrap
from collections.abc import Callable
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from converter.compose.apply_pass.applier import Applier
from converter.compose.compose_pass import orchestrate as compose_orchestrate
from converter.compose.compose_pass.orchestrate import (
    Composer,
    DryRunReport,
    _alpha_canonical_hash_bytes,
    _encode_runtime_proof,
    _recipe_asset_hashes,
    _recipe_cache_path,
    _tier2_cache_hit_hash,
    clean_generated_output,
    clean_generated_output_dir,
    clean_render_cache,
    prune_stale_proof_artifacts,
    prune_stale_render_cache,
)
from converter.compose.compose_pass.validation_receipt import (
    asset_inputs_fingerprint,
    build_validation_receipt,
    manifest_probe_inputs,
    previous_validation_receipt,
    probe_inputs_fingerprint,
    probe_inputs_fingerprint_from_contract,
    probe_validity_fingerprint,
    receipt_is_current,
)
from converter.compose.compose_pass.verify import verify_runtime_manifest
from converter.compose.config import GameConfig
from converter.compose.errors import (
    ComposeError,
    RenderError,
    ResolutionError,
    RuntimeProbeError,
)
from converter.compose.reachability import generate_candidates, layer_reuse_report
from converter.compose.recipes import (
    build_recipe_records,
    declaration_name_for,
    generated_declaration_text,
    generated_image_relative,
    rendered_declaration_text,
    source_folder_for,
)
from converter.compose.render import (
    composite_premultiplied,
    composite_pygame_at,
    decoded_pixel_hash,
    evaluate_guards,
    from_premultiplied,
    render_pillow,
    to_premultiplied,
)
from converter.compose.render import pillow as pillow_render
from converter.compose.render.encoding import WEBP_LOSSLESS_METHOD
from converter.compose.render.hashes import (
    clear_decoded_image_cache,
    clear_file_hash_cache,
    configure_decoded_image_cache,
    configure_file_hash_cache,
    decoded_image_cache_stats,
    file_hash_cache_stats,
    memoized_decoded_rgba,
    memoized_sha256_file,
    reset_decoded_image_cache,
    reset_file_hash_cache,
)
from converter.compose.render.pygame_blend import BLEND_PIPELINE_VERSION
from converter.compose.resolution import compute_banned, inject_defaults
from converter.compose.review.report import manifest_review_report
from converter.compose.runtime_manifest import write_runtime_manifest
from converter.compose.runtime_manifest.schema import (
    CandidateRecord,
    ImageDefinition,
    LayerDefinition,
    ProofRecord,
    RecipeRecord,
    RuntimeManifest,
    UsageRecord,
    canonical_hash,
)
from converter.compose.runtime_manifest.validate import validate_runtime_manifest
from converter.compose.runtime_probe import PROBE_PROGRESS_TOTAL, ProbeRequest
from converter.compose.runtime_probe import runner as probe_runner
from converter.compose.runtime_probe.runner import _link_or_copy
from converter.utility.atomic import (
    atomic_write_json,
    json_payload_bytes,
    json_payload_digest,
)

ManifestFactory = Callable[..., RuntimeManifest]


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def test_atomic_json_uses_compact_canonical_bytes(tmp_path: Path) -> None:
    payload = {"z": 1, "a": {"label": "é"}, "n": [True, None]}

    published = atomic_write_json(tmp_path / "payload.json", payload)
    raw = published.read_bytes()

    assert raw == b'{"a":{"label":"\xc3\xa9"},"n":[true,null],"z":1}\n'
    assert raw == json_payload_bytes(payload)
    assert json_payload_digest(payload) == _sha(raw)
    assert json.loads(raw) == payload


def test_memoized_sha256_file_tracks_file_versions(tmp_path: Path) -> None:
    reset_file_hash_cache()
    try:
        path = tmp_path / "asset.bin"
        path.write_bytes(b"alpha")

        first = memoized_sha256_file(path)
        assert first == _sha(b"alpha")
        assert file_hash_cache_stats().misses == 1

        second = memoized_sha256_file(path)
        assert second == first
        stats = file_hash_cache_stats()
        assert stats.hits == 1
        assert stats.insertions == 1

        path.write_bytes(b"beta")
        third = memoized_sha256_file(path)
        assert third == _sha(b"beta")
        assert file_hash_cache_stats().misses == 2
    finally:
        reset_file_hash_cache()


def test_memoized_sha256_file_is_byte_bounded_lru(tmp_path: Path) -> None:
    reset_file_hash_cache()
    configure_file_hash_cache(max_bytes=2, max_entries=8)
    try:
        first = tmp_path / "a.bin"
        second = tmp_path / "b.bin"
        third = tmp_path / "c.bin"
        first.write_bytes(b"a")
        second.write_bytes(b"b")
        third.write_bytes(b"c")

        assert memoized_sha256_file(first) == _sha(b"a")
        assert memoized_sha256_file(second) == _sha(b"b")
        assert memoized_sha256_file(second) == _sha(b"b")
        assert memoized_sha256_file(third) == _sha(b"c")
        assert memoized_sha256_file(first) == _sha(b"a")

        stats = file_hash_cache_stats()
        assert stats.hits == 1
        assert stats.misses == 4
        assert stats.evictions == 2
        assert stats.entries == 2
        assert stats.bytes == 2
    finally:
        reset_file_hash_cache()


def test_memoized_decoded_rgba_tracks_file_versions(tmp_path: Path) -> None:
    reset_file_hash_cache()
    reset_decoded_image_cache()
    try:
        path = tmp_path / "source.png"
        Image.new("RGBA", (2, 2), (10, 20, 30, 255)).save(path)

        first = memoized_decoded_rgba(path)
        assert first.getpixel((0, 0))[:3] == (10, 20, 30)
        stats = decoded_image_cache_stats()
        assert stats.misses == 1
        assert stats.insertions == 1
        assert stats.bytes == 16

        second = memoized_decoded_rgba(path)
        assert second is not first
        assert second.getpixel((0, 0))[:3] == (10, 20, 30)
        assert decoded_image_cache_stats().hits == 1

        Image.new("RGBA", (2, 2), (40, 50, 60, 255)).save(path)
        stat_result = path.stat()
        os.utime(
            path,
            ns=(stat_result.st_atime_ns, stat_result.st_mtime_ns + 1_000_000),
        )
        third = memoized_decoded_rgba(path)

        assert third is not first
        assert third.getpixel((0, 0))[:3] == (40, 50, 60)
        assert decoded_image_cache_stats().misses == 2
    finally:
        reset_file_hash_cache()
        reset_decoded_image_cache()


def test_memoized_decoded_rgba_returns_private_copies(tmp_path: Path) -> None:
    reset_file_hash_cache()
    reset_decoded_image_cache()
    try:
        path = tmp_path / "source.png"
        Image.new("RGBA", (2, 2), (10, 20, 30, 255)).save(path)
        first = memoized_decoded_rgba(path)

        first.putpixel((0, 0), (200, 210, 220, 255))
        second = memoized_decoded_rgba(path)

        assert second is not first
        assert second.getpixel((0, 0))[:3] == (10, 20, 30)
        assert decoded_image_cache_stats().hits == 1
    finally:
        reset_file_hash_cache()
        reset_decoded_image_cache()


def test_clear_decoded_image_cache_resets_accounting(tmp_path: Path) -> None:
    reset_file_hash_cache()
    reset_decoded_image_cache()
    try:
        path = tmp_path / "source.png"
        Image.new("RGBA", (2, 2), (10, 20, 30, 255)).save(path)
        first = memoized_decoded_rgba(path)
        assert decoded_image_cache_stats().entries == 1

        clear_decoded_image_cache()
        cleared = decoded_image_cache_stats()

        assert cleared.entries == 0
        assert cleared.bytes == 0
        assert cleared.hits == 0
        assert cleared.misses == 0
        assert cleared.insertions == 0
        assert cleared.evictions == 0
        assert memoized_decoded_rgba(path) is not first
        assert decoded_image_cache_stats().misses == 1
    finally:
        reset_file_hash_cache()
        reset_decoded_image_cache()


def test_memoized_decoded_rgba_is_byte_bounded_lru(tmp_path: Path) -> None:
    reset_file_hash_cache()
    reset_decoded_image_cache()
    configure_decoded_image_cache(max_bytes=32, max_entries=8)
    try:
        first = tmp_path / "a.png"
        second = tmp_path / "b.png"
        third = tmp_path / "c.png"
        Image.new("RGBA", (2, 2), (10, 0, 0, 255)).save(first)
        Image.new("RGBA", (2, 2), (20, 0, 0, 255)).save(second)
        Image.new("RGBA", (2, 2), (30, 0, 0, 255)).save(third)

        memoized_decoded_rgba(first)
        memoized_decoded_rgba(second)
        memoized_decoded_rgba(second)
        memoized_decoded_rgba(third)
        memoized_decoded_rgba(first)

        stats = decoded_image_cache_stats()
        assert stats.hits == 1
        assert stats.misses == 4
        assert stats.evictions == 2
        assert stats.entries == 2
        assert stats.bytes == 32
    finally:
        reset_file_hash_cache()
        reset_decoded_image_cache()


def _execute_init_blocks(text: str, namespace: dict[str, Any], priority: int) -> None:
    """Execute generated blocks for one init priority in declaration order."""

    blocks: list[tuple[int, list[str]]] = []
    current: tuple[int, list[str]] | None = None
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == "init" and parts[1].isdigit() and parts[2] == "python:":
            if current is not None:
                blocks.append(current)
            current = (int(parts[1]), [])
        elif current is not None:
            if line.startswith("    ") or not line.strip():
                current[1].append(line)
            else:
                blocks.append(current)
                current = None
    if current is not None:
        blocks.append(current)
    for block_priority, body in blocks:
        if block_priority == priority:
            exec(  # noqa: S102 - generated declaration blocks are the subject under test
                textwrap.dedent("\n".join(body)),
                namespace,
            )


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


def test_pygame_composite_accumulates_overlapping_layers() -> None:
    red = Image.new("RGBA", (1, 1), (200, 0, 0, 128))
    blue = Image.new("RGBA", (1, 1), (0, 0, 200, 128))

    composed = composite_pygame_at(
        (red, blue, blue), ((0, 0), (0, 0), (1, 0)), size=(2, 1)
    )

    # The first pixel blends the blue layer over the red one on the same
    # canvas instead of overwriting it; the offset layer occupies the second.
    assert composed.getpixel((0, 0)) == (100, 0, 100, 192)
    assert composed.getpixel((1, 0)) == (0, 0, 200, 128)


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


def test_guarded_renderer_rejects_non_exact_placement(
    runtime_manifest: RuntimeManifest,
) -> None:
    recipe = replace(
        runtime_manifest.recipes[0],
        guards={**runtime_manifest.recipes[0].guards, "placement_valid": False},
    )

    guards = evaluate_guards(recipe, runtime_manifest, "capability", True)

    assert guards["placement_valid"] is False
    assert guards["pillow_exact"] is False
    assert guards["renderer"] == "unresolved"
    assert any("non-host-exact layer placement" in item for item in guards["reasons"])


def test_candidate_dedupe_keeps_distinct_placements_separate(
    runtime_manifest: RuntimeManifest,
) -> None:
    from converter.compose.reachability.candidates import make_candidate
    from converter.compose.reachability.dedupe import dedupe_candidates

    base = runtime_manifest.candidates[0]
    first = make_candidate(
        source=base.source,
        compositor=base.compositor,
        image_name=base.image_name,
        attributes=base.attributes,
        store_projection=base.store_projection,
        proof_id=base.proof_id,
        proven=base.proven,
        diagnostics=(*base.diagnostics, "placement_stack:" + "a" * 16),
    )
    second = make_candidate(
        source=base.source,
        compositor=base.compositor,
        image_name=base.image_name,
        attributes=base.attributes,
        store_projection=base.store_projection,
        proof_id=base.proof_id,
        proven=base.proven,
        diagnostics=(*base.diagnostics, "placement_stack:" + "b" * 16),
    )

    assert len(dedupe_candidates((first, second))) == 2


def test_condition_switch_resolution_still_requires_a_pixel_proof(
    runtime_manifest: RuntimeManifest,
) -> None:
    proof = replace(runtime_manifest.proofs[0], pixel_hash=None)
    recipe = replace(
        runtime_manifest.recipes[0],
        pixel_hash=None,
        guards={
            **runtime_manifest.recipes[0].guards,
            "host_capable": True,
            "condition_switch_resolved": True,
            "placement_valid": True,
            "canvas_known": True,
            "no_animations": True,
        },
    )
    manifest = replace(runtime_manifest, proofs=(proof,))

    guards = evaluate_guards(recipe, manifest, "capability", True)

    assert guards["condition_switch_resolved"] is True
    assert guards["pixel_proven"] is False
    assert guards["pillow_exact"] is False
    assert guards["renderer"] == "unresolved"
    assert any("lacks a decoded pixel proof" in item for item in guards["reasons"])


def test_recipe_package_imports_without_the_compose_pass() -> None:
    """The recipe package must import first without a circular import."""

    completed = subprocess.run(
        [sys.executable, "-c", "import converter.compose.recipes"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_condition_switch_receipt_restores_the_host_path(
    runtime_manifest: RuntimeManifest,
) -> None:
    recipe = replace(
        runtime_manifest.recipes[0],
        pixel_hash=None,
        guards={
            **runtime_manifest.recipes[0].guards,
            "host_capable": True,
            "condition_switch_resolved": True,
            "placement_valid": True,
            "canvas_known": True,
            "no_animations": True,
        },
    )
    stack_hash = recipe.stack_hash
    assert stack_hash
    receipt = {
        "accepted": True,
        "validation_mode": "validate",
        "probe_inputs_fingerprint": probe_inputs_fingerprint_from_contract(
            runtime_manifest.probe_inputs
        ),
        "validated_stack_hashes": (stack_hash,),
        "proof_backed_host_matches": 1,
        "mismatches": 0,
        "outcomes": {},
    }
    manifest = replace(
        runtime_manifest,
        guards={**runtime_manifest.guards, "condition_switch_validation": receipt},
    )
    proof = replace(runtime_manifest.proofs[0], pixel_hash=None)

    guards = evaluate_guards(
        recipe,
        replace(manifest, proofs=(proof,)),
        "capability",
        True,
        validated_stacks=frozenset({stack_hash}),
    )

    assert guards["condition_switch_receipt_validated"] is True
    assert guards["pixel_proven"] is False
    assert guards["pillow_exact"] is True
    assert guards["renderer"] == "pillow"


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


def test_recipe_build_links_every_usage_for_one_proof(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    manifest = replace(
        runtime_manifest,
        usages=runtime_manifest.usages
        + (replace(runtime_manifest.usages[0], statement_id="usage-2"),),
    )

    built = build_recipe_records(
        manifest,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )

    assert built.recipes[0].usage_ids == ("usage-1", "usage-2")
    assert {rewrite.statement_id for rewrite in built.rewrites} == {
        "usage-1",
        "usage-2",
    }
    validate_runtime_manifest(built)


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


def test_render_pillow_uses_proof_exact_blending_only_for_proven_stacks(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policies: list[str] = []

    def fake_composite_host(
        _layers: object, size: tuple[int, int], *, blend_policy: str
    ) -> Image.Image:
        policies.append(blend_policy)
        return Image.new("RGBA", size, (1, 2, 3, 255))

    monkeypatch.setattr(pillow_render, "composite_host", fake_composite_host)
    config = runtime_config.resolved_paths()["output_dir"]

    render_pillow(
        runtime_manifest.recipes[0],
        runtime_config.game_root,
        config,
        runtime_manifest.game.asset_hashes,
        blend_policy="premultiplied",
    )
    render_pillow(
        replace(runtime_manifest.recipes[0], pixel_hash=None),
        runtime_config.game_root,
        config,
        runtime_manifest.game.asset_hashes,
        blend_policy="premultiplied",
    )

    assert policies == ["proof_exact", "premultiplied"]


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
    assert declaration_name_for("you", ("ye9_3",), "a" * 64) == "you ye9_3"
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


def test_generated_image_relative_groups_by_unique_character(tmp_path: Path) -> None:
    recipe_id = "c" * 64
    game_root = tmp_path / "game"
    slugs = {"hero": "hero", "shadow": "hidden-identity"}

    unique = generated_image_relative(
        recipe_id,
        game_root / "composites",
        game_root,
        suffix=".webp",
        source_paths=["chars/hazel/body.png"],
        character_ids=("hero",),
        character_slugs=slugs,
    )
    ambiguous = generated_image_relative(
        recipe_id,
        game_root / "composites",
        game_root,
        suffix=".webp",
        source_paths=["chars/hazel/body.png"],
        character_ids=("hero", "shadow"),
        character_slugs=slugs,
    )

    assert unique == f"composites/recipes/characters/hero/{recipe_id}.webp"
    assert ambiguous == f"composites/recipes/chars/hazel/{recipe_id}.webp"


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
        f"composites/recipes/characters/hero/{built.recipes[0].recipe_id}.webp"
    )
    assert all("composite_id" not in rewrite.attributes for rewrite in built.rewrites)
    text = generated_declaration_text(built)
    # Attribute-aware proxies preserve the original name instead of replacing
    # it with a flat Image declaration, and fall back when attributes differ.
    assert "_compose_adoption_provider" in text
    assert "init 500 python:" in text
    assert "renpy.get_registered_image(key)" in text
    assert "renpy.get_attributes(tag, None, ())" in text
    assert "renpy.image((\"hero\",), DynamicDisplayable(" in text
    assert "renpy.image((\"hero\", \"smile\"), DynamicDisplayable(" in text
    assert "_compose_capture_original((\"hero\", \"smile\"))" in text
    assert "composites/recipes/" in text
    assert "({}, \"composites/recipes/" in text
    assert "return Image(path), None" in text
    assert "return fallback, None" in text
    assert "renpy.display.image.images" not in text
    assert "entry.attributes" not in text
    assert "layer.inserts" not in text
    assert "= Image(" not in text


def test_generated_proxy_snapshots_originals_and_uses_runtime_apis(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    built = build_recipe_records(
        runtime_manifest,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )
    text = generated_declaration_text(built)
    expected_path = str(built.recipes[0].guards["output_image"]).replace("\\", "/")

    class SceneListEntry:
        __slots__ = (
            "animation_time",
            "displayable",
            "name",
            "show_time",
            "tag",
            "zorder",
        )

        def __init__(self, name: tuple[str, ...]) -> None:
            self.tag = name[0]
            self.zorder = 0
            self.show_time = 0.0
            self.animation_time = 0.0
            self.displayable: object | None = None
            self.name = name

    entry = SceneListEntry(("hero", "smile"))

    class FakeImages:
        def get_attributes(
            self,
            layer: str | None,
            tag: str,
            if_hidden: object,
        ) -> tuple[str, ...]:
            assert layer in (None, "master")
            if tag == entry.tag:
                return entry.name[1:]
            return tuple(if_hidden) if isinstance(if_hidden, tuple) else ()

    context = SimpleNamespace(
        scene_lists=SimpleNamespace(layers={"master": [entry]}),
        images=FakeImages(),
    )

    class FakeRenpy:
        def __init__(self, images: dict[tuple[str, ...], object]) -> None:
            self.store = SimpleNamespace()
            self.images = images

        def context(self) -> SimpleNamespace:
            return context

        def get_registered_image(self, name: tuple[str, ...]) -> object | None:
            return self.images.get(tuple(name))

        def get_attributes(
            self,
            tag: str,
            layer: str | None = None,
            if_hidden: object = (),
        ) -> tuple[str, ...]:
            return context.images.get_attributes(layer, tag, if_hidden)

        def image(self, name: tuple[str, ...], displayable: object) -> None:
            self.images[tuple(name)] = displayable

    class Image:
        def __init__(self, path: str) -> None:
            self.path = path

    class Null:
        pass

    class DynamicDisplayable:
        def __init__(self, provider: Callable[[float, object | None], tuple[object, object | None]]) -> None:
            self.provider = provider

    bare_original = object()
    smile_original = object()
    renpy = FakeRenpy(
        {
            ("hero",): bare_original,
            ("hero", "smile"): smile_original,
        }
    )
    namespace: dict[str, Any] = {
        "renpy": renpy,
        "Image": Image,
        "Null": Null,
        "DynamicDisplayable": DynamicDisplayable,
    }

    _execute_init_blocks(text, namespace, 0)
    assert isinstance(namespace["_compose_original_images"], dict)
    _execute_init_blocks(text, namespace, 500)

    originals = namespace["_compose_original_images"]
    assert isinstance(originals, dict)
    assert originals[("hero",)] is bare_original
    assert originals[("hero", "smile")] is smile_original
    assert renpy.images[("hero",)] is not bare_original
    assert renpy.images[("hero", "smile")] is not smile_original

    bare_proxy = renpy.images[("hero",)]
    smile_proxy = renpy.images[("hero", "smile")]
    assert isinstance(bare_proxy, DynamicDisplayable)
    assert isinstance(smile_proxy, DynamicDisplayable)

    adopted, redraw = smile_proxy.provider(0.0, None)
    assert isinstance(adopted, Image)
    assert adopted.path == expected_path
    assert redraw is None

    originals[("hero", "calm", "smile")] = smile_original
    provider = namespace["_compose_adoption_provider"](
        ("hero", "calm", "smile"),
        (({}, "calm-smile.webp"),),
    )
    for name in (("hero", "calm", "smile"), ("hero", "smile", "calm")):
        entry.name = name
        displayable, redraw = provider(0.0, None)
        assert isinstance(displayable, Image)
        assert displayable.path == "calm-smile.webp"
        assert redraw is None

    entry.name = ("hero", "angry")
    fallback, redraw = smile_proxy.provider(0.0, None)
    assert fallback is bare_original
    assert redraw is None


def test_ambiguous_character_keeps_the_source_folder_layout(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    hero = replace(
        runtime_manifest.characters[0],
        status="ambiguous",
        diagnostics=("ambiguous_alias:hero",),
    )
    ambiguous = replace(runtime_manifest, characters=(hero,))

    built = build_recipe_records(
        ambiguous,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )

    assert built.recipes[0].guards["output_image"] == (
        f"composites/recipes/chars/{built.recipes[0].recipe_id}.webp"
    )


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


def test_projection_disambiguated_override_names_share_one_proxy(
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
        store_projection={"youArmL": 10, "youBlush": False},
        selected_layer_ids=("body",),
        selected_sources=(second_asset,),
        displayable_identity=_sha(b"displayable-2"),
        stack_hash=_sha(b"fixture-stack-2"),
        selection_resolved=True,
        output_size=(2, 2),
        pixel_hash=decoded_pixel_hash(Image.open(second_artifact)),
        proof_image=second_proof_image,
        resolved_stack={
            "canvas": [2, 2],
            "host_capable": True,
            "layers": [
                {
                    "path": second_asset,
                    "pos": [0.0, 0.0],
                    "crop": None,
                    "alpha": 1.0,
                    "zoom": 1.0,
                    "matrixcolor": None,
                    "blend": None,
                }
            ],
        },
    )
    manifest = replace(
        manifest,
        game=replace(
            manifest.game,
            asset_hashes={**manifest.game.asset_hashes, second_asset: asset_hash},
        ),
        proofs=(
            replace(
                manifest.proofs[0],
                store_projection={"youArmL": 1, "youBlush": True},
            ),
            proof,
        ),
        usages=manifest.usages + (usage,),
        candidates=manifest.candidates + (candidate,),
    )

    built = build_recipe_records(
        manifest,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )

    assert len(built.recipes) == 2
    assert {recipe.declaration_name for recipe in built.recipes} == {"hero smile"}
    assert all(recipe.renderer == "pillow" for recipe in built.recipes)
    assert all(
        recipe.guards["declaration_projection_disambiguated"] is True
        for recipe in built.recipes
    )
    # Records are sent to the host render workers through ProcessPoolExecutor.
    for recipe in built.recipes:
        pickle.dumps(recipe)
    text = generated_declaration_text(built)
    assert text.count('renpy.image(("hero", "smile"), DynamicDisplayable(') == 1
    assert "{\"youArmL\": 1, \"youBlush\": True}" in text
    assert "{\"youArmL\": 10, \"youBlush\": False}" in text
    assert "true" not in text and "false" not in text
    validate_runtime_manifest(built)


def test_recipe_builder_derives_expression_size_from_source_asset(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    candidate = replace(
        runtime_manifest.candidates[0],
        candidate_id="candidate-source-size",
        compositor="expression",
        image_name="chars/base.png",
        attributes=(),
        proof_id="proof-source-size",
        diagnostics=("ast_harvested",),
    )
    proof = replace(
        runtime_manifest.proofs[0],
        proof_id="proof-source-size",
        candidate_id="candidate-source-size",
        compositor="expression",
        image_name="chars/base.png",
        attributes=(),
        selected_layer_ids=(),
        selected_sources=("chars/base.png",),
        layer_sizes={},
        output_size=None,
        resolved_stack={"host_capable": True, "canvas": [2, 2]},
        selection_resolved=False,
        pixel_hash=None,
        proof_image=None,
        proof_sha256=None,
        diagnostics=(),
    )
    usage = replace(runtime_manifest.usages[0], proof_id="proof-source-size")
    manifest = replace(
        runtime_manifest,
        candidates=(candidate,),
        images=(),
        proofs=(proof,),
        usages=(usage,),
        recipes=(),
        rewrites=(),
    )

    built = build_recipe_records(
        manifest,
        game_root=runtime_config.game_root,
        output_dir=runtime_config.resolved_paths()["output_dir"],
    )

    assert len(built.recipes) == 1
    assert built.recipes[0].size == (2, 2)
    assert built.recipes[0].guards["source_size"] is True
    assert built.recipes[0].guards["pillow_exact"] is True
    assert any(
        "output size derived from source asset chars/base.png (2x2)" in item
        for item in built.diagnostics
    )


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


def test_guards_reject_a_layer_larger_than_the_proven_canvas(
    runtime_manifest: RuntimeManifest,
) -> None:
    proof = replace(runtime_manifest.proofs[0], layer_sizes={"body": (848, 1200)})
    layer = replace(runtime_manifest.recipes[0].layers[0], layer_id="body")
    recipe = replace(
        runtime_manifest.recipes[0],
        size=(1920, 1080),
        layers=(layer,),
        proof_ids=(proof.proof_id,),
        guards={
            **runtime_manifest.recipes[0].guards,
            "canvas_known": True,
            "no_animations": True,
        },
    )
    manifest = replace(runtime_manifest, proofs=(proof,), recipes=(recipe,))

    guards = evaluate_guards(recipe, manifest, "capability", True)

    assert guards["pillow_geometry_valid"] is False
    assert guards["renderer"] == "unresolved"

    fitted = replace(recipe, size=(848, 1200))
    fitted_manifest = replace(manifest, recipes=(fitted,))
    fitted_guards = evaluate_guards(fitted, fitted_manifest, "capability", True)

    assert fitted_guards["pillow_geometry_valid"] is True
    assert fitted_guards["renderer"] == "pillow"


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
    assert "schema" not in report.to_dict()
    assert events == [
        ("clean", 0, 1),
        ("clean", 1, 1),
        ("plan", 0, 1),
        ("plan", 1, 1),
    ]


def test_compose_report_is_versionless(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    report = Composer(runtime_config)._build_report(runtime_manifest, {})

    assert "schema" not in report
    assert report["counts"]["characters"] == 1
    assert report["validation"]["validation_mode"] == "validate"
    assert report["condition_switch_validation"]["accepted"] is False
    assert report["condition_switch_validation"]["mismatches"] == 0


def test_compose_report_records_manifest_derived_restyle_ratio(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    report = Composer(runtime_config)._build_report(runtime_manifest, {})

    assert report["restyle"] == {
        "states": 1,
        "states_with_sources": 1,
        "unique_layer_sources": 1,
        "multiplier": 1.0,
        "advisories": (),
    }


def test_restyle_report_normalizes_sources_and_includes_unproven_states(
    runtime_manifest: RuntimeManifest,
) -> None:
    candidate = runtime_manifest.candidates[0]
    proof = runtime_manifest.proofs[0]
    unproven = replace(
        candidate,
        candidate_id="candidate-2",
        proof_id="proof-2",
        proven=False,
    )
    uncovered = replace(candidate, candidate_id="candidate-3")
    manifest = replace(
        runtime_manifest,
        candidates=(candidate, unproven, uncovered),
        proofs=(
            replace(
                proof,
                selected_sources=(
                    "chars/base.png",
                    "chars//body.png",
                    "game/chars/base.png",
                    "",
                    "../outside.png",
                ),
            ),
            replace(
                proof,
                proof_id="proof-2",
                candidate_id="candidate-2",
                selected_sources=("chars\\body.png",),
            ),
            replace(
                proof,
                proof_id="orphan",
                candidate_id="missing",
                selected_sources=("chars/orphan.png",),
            ),
        ),
    )

    assert layer_reuse_report(manifest) == {
        "states": 3,
        "states_with_sources": 2,
        "unique_layer_sources": 2,
        "multiplier": 1.5,
        "advisories": ("restyle_multiplier_partial:2/3",),
    }


def test_compose_report_handles_unavailable_restyle_ratio(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    manifest = replace(runtime_manifest, proofs=())
    verification = {"advisories": ("verification only",)}

    report = Composer(runtime_config)._build_report(manifest, verification)

    assert report["restyle"] == {
        "states": 1,
        "states_with_sources": 0,
        "unique_layer_sources": 0,
        "multiplier": None,
        "advisories": ("restyle_multiplier_unavailable:no_layer_sources",),
    }
    assert report["advisories"] == ("verification only",)
    assert report["verification"]["advisories"] == ("verification only",)


def test_compose_report_records_verification_advisories(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    advisories = ("active script set differs from configuration: extra=[]",)
    verification = {
        "ok": True,
        "diagnostics": (),
        "checks": {"active_script_set": False},
        "advisories": advisories,
    }

    report = Composer(runtime_config)._build_report(runtime_manifest, verification)

    assert report["advisories"] == advisories
    assert report["verification"]["advisories"] == advisories


def test_compose_report_records_four_way_validation_outcomes(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    outcomes = compose_orchestrate._new_render_outcomes()
    outcomes.update(
        {
            "proof_backed_host_matches": 2,
            "host_only_renders": 1,
            "renpy_proof_transcodes": 3,
            "unresolved": 4,
            "proof_mismatches": 0,
            "condition_switch_proof_backed_host_matches": 2,
            "condition_switch_host_only_renders": 1,
            "condition_switch_renpy_proof_transcodes": 3,
            "condition_switch_unresolved": 4,
            "condition_switch_proof_mismatches": 0,
            "condition_switch_validated_stacks": ("ab" * 32, "cd" * 32),
        }
    )

    fingerprint = probe_inputs_fingerprint(runtime_config)
    receipt = build_validation_receipt(outcomes, runtime_config, fingerprint, {})
    manifest = replace(
        runtime_manifest,
        guards={**runtime_manifest.guards, "condition_switch_validation": receipt},
    )
    report = Composer(runtime_config)._build_report(manifest, {}, outcomes)

    assert report["validation"]["outcomes"] == {
        "proof_backed_host_matches": 2,
        "host_only_renders": 1,
        "renpy_proof_transcodes": 3,
        "unresolved": 4,
        "proof_mismatches": 0,
    }
    validation = report["condition_switch_validation"]
    assert validation["accepted"] is True
    assert validation["validation_mode"] == "validate"
    assert validation["probe_inputs_fingerprint"] == fingerprint
    assert validation["validated_stack_hashes"] == ("ab" * 32, "cd" * 32)
    assert validation["proof_backed_host_matches"] == 2
    assert validation["mismatches"] == 0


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


def test_tier_one_render_cache_includes_blend_contract_version(
    runtime_manifest: RuntimeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stack_hash = "ab" * 32
    recipe = replace(
        runtime_manifest.recipes[0],
        renderer="pillow",
        stack_hash=stack_hash,
    )

    path = _recipe_cache_path(recipe, Path("cache"), ".webp")
    source_key = canonical_hash(
        {"source_hashes": tuple(sorted(recipe.source_hashes.items()))}
    )

    assert path == (
        Path("cache")
        / f"{stack_hash}-{source_key}-blend{BLEND_PIPELINE_VERSION}.webp"
    )

    changed_asset = replace(
        recipe,
        source_hashes={"chars/base.png": "cd" * 32},
    )
    assert _recipe_cache_path(changed_asset, Path("cache"), ".webp") != path

    monkeypatch.setattr(
        compose_orchestrate,
        "BLEND_PIPELINE_VERSION",
        BLEND_PIPELINE_VERSION + 1,
    )
    assert _recipe_cache_path(recipe, Path("cache"), ".webp") != path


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
    source.save(
        webp_buffer, format="WEBP", lossless=True, method=WEBP_LOSSLESS_METHOD
    )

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


def test_runtime_proof_transcode_preserves_pixels_with_fast_webp() -> None:
    source = Image.new("RGBA", (4, 4), (10, 20, 30, 255))
    png_buffer = BytesIO()
    source.save(png_buffer, format="PNG")

    encoded = _encode_runtime_proof(png_buffer.getvalue(), "webp")

    with Image.open(BytesIO(encoded)) as decoded:
        assert decoded.convert("RGBA").tobytes() == source.tobytes()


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
    altered.save(
        webp_buffer, format="WEBP", lossless=True, method=WEBP_LOSSLESS_METHOD
    )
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
    assert not paths["character_manifest_path"].exists()
    assert not paths["report_path"].exists()
    assert not paths["declaration_path"].exists()
    assert script.read_bytes() == original_script


def test_compose_probe_lets_runtime_harvest_authoritative_states(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    map_path = tmp_path / "configured_map.json"
    map_path.write_text(
        json.dumps(
            {
                "characters": [
                    {
                        "character_id": "helper",
                        "slug": "helper",
                        "display_name": "Configured Helper",
                        "aliases": ["Guide"],
                        "provenance": "curated: configured",
                    }
                ]
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    config = replace(
        runtime_config,
        character_map_path=map_path,
        probe_script_play_audit=True,
        probe_script_play_audit_max_statements=12,
    )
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

    Composer(config).probe(
        publish=False,
        progress=lambda stage, done, total: events.append((stage, done, total)),
    )

    assert len(seen) == 1
    assert seen[0].candidates == ()
    assert seen[0].harvest_ast_usages is True
    assert seen[0].script_play_audit is True
    assert seen[0].script_play_audit_max_statements == 12
    assert seen[0].scope["include_layered"] is True
    assert seen[0].character_map["characters"][0]["display_name"] == (
        "Configured Helper"
    )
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
        '{"obsolete": "manifest"}', encoding="utf-8"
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
        probe_inputs: dict[str, object] | None = None,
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
    # Unique stacks are cached before publication under the resolved hash and
    # the active host blend contract version.
    cache_path = _recipe_cache_path(recipe, paths["cache_dir"], ".webp")
    assert cache_path is not None
    assert cache_path.is_file()
    assert paths["manifest_path"].is_file()
    assert paths["character_manifest_path"].is_file()
    assert paths["report_path"].is_file()
    assert not paths["declaration_path"].exists()


def test_compose_reuses_a_verified_manifest_when_inputs_are_unchanged(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def fake_probe(
        _self: Composer,
        *,
        publish: bool = True,
        progress: Callable[[str, int, int], None] | None = None,
        probe_inputs: dict[str, object] | None = None,
    ) -> RuntimeManifest:
        nonlocal calls
        calls += 1
        if progress is not None:
            progress("probe", 50, PROBE_PROGRESS_TOTAL)
        return runtime_manifest

    monkeypatch.setattr(Composer, "probe", fake_probe)
    first = Composer(runtime_config).compose()
    assert calls == 1
    assert isinstance(first, RuntimeManifest)

    def fail_probe(*_args: object, **_kwargs: object) -> RuntimeManifest:
        raise AssertionError("unchanged inputs must reuse the probe manifest")

    monkeypatch.setattr(Composer, "probe", fail_probe)
    second = Composer(runtime_config).compose()

    assert calls == 1
    assert isinstance(second, RuntimeManifest)
    assert dict(second.probe_inputs) == manifest_probe_inputs(runtime_config)
    report = json.loads(
        runtime_config.resolved_paths()["report_path"].read_text(encoding="utf-8")
    )
    assert report["probe_reused"] is True
    assert report["probe_inputs"] == manifest_probe_inputs(runtime_config)


def test_compose_reprobes_and_invalidates_cache_after_asset_change(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
    runtime_manifest_factory: ManifestFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def initial_probe(
        _self: Composer,
        *,
        publish: bool = True,
        progress: Callable[[str, int, int], None] | None = None,
        probe_inputs: dict[str, object] | None = None,
    ) -> RuntimeManifest:
        nonlocal calls
        calls += 1
        return runtime_manifest

    monkeypatch.setattr(Composer, "probe", initial_probe)
    first = Composer(runtime_config).compose()
    assert isinstance(first, RuntimeManifest)
    old_cache = _recipe_cache_path(
        first.recipes[0], runtime_config.resolved_paths()["cache_dir"], ".webp"
    )
    assert old_cache is not None

    replacement = Image.new("RGBA", (2, 2), (200, 100, 50, 255))
    asset = runtime_config.game_root / "chars" / "base.png"
    proof = runtime_config.game_root / "runtime-proofs" / "proof-1.png"
    replacement.save(asset)
    replacement.save(proof)
    script_hash = _sha((runtime_config.game_root / "script.rpy").read_bytes())
    asset_hash = _sha(asset.read_bytes())
    reset_file_hash_cache()
    fresh = runtime_manifest_factory(
        script_hash=script_hash,
        asset_hash=asset_hash,
        game_root=runtime_config.game_root,
        probe_inputs=dict(manifest_probe_inputs(runtime_config)),
    )

    def changed_probe(
        _self: Composer,
        *,
        publish: bool = True,
        progress: Callable[[str, int, int], None] | None = None,
        probe_inputs: dict[str, object] | None = None,
    ) -> RuntimeManifest:
        nonlocal calls
        calls += 1
        return fresh

    monkeypatch.setattr(Composer, "probe", changed_probe)
    second = Composer(runtime_config).compose()

    assert calls == 2
    assert isinstance(second, RuntimeManifest)
    new_cache = _recipe_cache_path(
        second.recipes[0], runtime_config.resolved_paths()["cache_dir"], ".webp"
    )
    assert new_cache is not None
    assert new_cache != old_cache
    assert new_cache.is_file()
    assert second.game.asset_hashes["chars/base.png"] == asset_hash
    assert second.recipes[0].source_hashes["chars/base.png"] == asset_hash
    report = json.loads(
        runtime_config.resolved_paths()["report_path"].read_text(encoding="utf-8")
    )
    assert report["probe_reused"] is False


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


def test_probe_stages_runtime_trees_as_windows_junctions(
    runtime_config: GameConfig,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for name in ("renpy", "lib"):
        directory = runtime_config.runtime_base / name
        directory.mkdir()
        (directory / f"{name}.txt").write_text(name, encoding="utf-8")
    launcher = runtime_config.runtime_base / "launcher.py"
    launcher.write_text("# launcher\n", encoding="utf-8")
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        launcher_name=launcher.name,
        python_executable=runtime_config.runtime_executable,
        active_script_set=("script.rpy",),
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    commands: list[list[str]] = []

    def fake_run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        commands.append(list(command))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    linked: list[tuple[Path, Path]] = []
    real_link_or_copy = probe_runner._link_or_copy

    def spy_link_or_copy(source: Path, target: Path) -> None:
        linked.append((source, target))
        real_link_or_copy(source, target)

    monkeypatch.setattr(probe_runner, "_windows_junctions_supported", lambda: True)
    monkeypatch.setattr(probe_runner.subprocess, "run", fake_run)
    monkeypatch.setattr(probe_runner, "_link_or_copy", spy_link_or_copy)

    probe_runner._prepare_workspace(request, workspace)

    assert len(commands) == 2
    assert all(command[:4] == ["cmd", "/c", "mklink", "/J"] for command in commands)
    assert {Path(command[-2]).name for command in commands} == {"renpy", "lib"}
    assert {Path(command[-1]).name for command in commands} == {"renpy", "lib"}
    assert {source.name for source, _ in linked} == {"chars", "runtime-proofs"}


def test_probe_runtime_junction_failure_falls_back_to_staging(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "renpy"
    source.mkdir()
    (source / "runtime.txt").write_text("runtime", encoding="utf-8")
    target = tmp_path / "workspace" / "renpy"

    def fake_run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        partial = Path(command[-2])
        partial.mkdir(parents=True, exist_ok=True)
        (partial / "partial.txt").write_text("partial", encoding="utf-8")
        return SimpleNamespace(returncode=1, stdout="", stderr="mklink failed")

    fallback: list[tuple[Path, Path]] = []

    monkeypatch.setattr(probe_runner, "_windows_junctions_supported", lambda: True)
    monkeypatch.setattr(probe_runner.subprocess, "run", fake_run)
    monkeypatch.setattr(
        probe_runner,
        "_link_or_copy",
        lambda source_path, target_path: fallback.append((source_path, target_path)),
    )

    probe_runner._link_runtime_tree(source, target)

    assert fallback == [(source, target)]
    assert not target.exists()


def test_probe_workspace_cleanup_does_not_rmtree_junctions(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    junction = workspace / "linked"
    real_directory = workspace / "real"
    junction.mkdir(parents=True)
    real_directory.mkdir()
    (real_directory / "file.txt").write_text("payload", encoding="utf-8")
    real_rmtree = shutil.rmtree

    def guarded_rmtree(path: str, *args: object, **kwargs: object) -> None:
        if Path(path) == junction:
            raise AssertionError("workspace cleanup traversed a junction")
        real_rmtree(path, *args, **kwargs)

    original_is_junction = getattr(Path, "is_junction", lambda _self: False)

    def fake_is_junction(self: Path) -> bool:
        return self == junction or bool(original_is_junction(self))

    monkeypatch.setattr(probe_runner.shutil, "rmtree", guarded_rmtree)
    monkeypatch.setattr(Path, "is_junction", fake_is_junction, raising=False)

    probe_runner._remove_probe_tree(workspace)

    assert not workspace.exists()


def test_probe_cleans_workspace_with_junction_aware_removal(
    runtime_config: GameConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launcher = runtime_config.runtime_base / "launcher.py"
    launcher.write_text("# launcher\n", encoding="utf-8")
    removed: list[Path] = []
    real_remove = probe_runner._remove_probe_tree

    def spy_remove(path: Path) -> None:
        if path.name.startswith("renpy-compose-probe-"):
            removed.append(path)
        real_remove(path)

    monkeypatch.setattr(probe_runner, "_remove_probe_tree", spy_remove)
    monkeypatch.setattr(
        probe_runner.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=9, stdout="out", stderr="runtime failed"
        ),
    )
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        launcher_name=launcher.name,
        python_executable=runtime_config.runtime_executable,
        active_script_set=("script.rpy",),
    )

    with pytest.raises(RuntimeProbeError, match="exited with status 9"):
        probe_runner.run_probe(request)

    assert len(removed) == 1
    assert removed[0].name.startswith("renpy-compose-probe-")


def test_verification_rehashes_a_changed_source_after_memoization(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    reset_file_hash_cache()
    try:
        assert verify_runtime_manifest(runtime_manifest, runtime_config).ok

        asset = runtime_config.game_root / "chars" / "base.png"
        asset.write_bytes(b"tampered")
        result = verify_runtime_manifest(runtime_manifest, runtime_config)

        assert not result.ok
        assert any(
            "asset hash mismatch: chars/base.png" in item
            for item in result.diagnostics
        )
    finally:
        reset_file_hash_cache()


def test_verification_reports_active_script_set_drift_as_advisory(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    manifest = replace(
        runtime_manifest,
        game=replace(runtime_manifest.game, active_script_set=("game/script.rpy",)),
    )

    result = verify_runtime_manifest(manifest, runtime_config)

    assert result.ok
    assert result.diagnostics == ()
    assert result.checks["active_script_set"] is False
    assert any(
        "active script set differs from configuration" in item
        for item in result.advisories
    )
    assert "advisories" in result.to_dict()
    assert verify_runtime_manifest(
        manifest, runtime_config, raise_on_error=True
    ).ok


def test_verification_rejects_a_validation_mode_mismatch(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    manifest = replace(
        runtime_manifest,
        determinism={
            **runtime_manifest.determinism,
            "validation_mode": "optimized",
        },
    )

    result = verify_runtime_manifest(manifest, runtime_config)

    assert not result.ok
    assert result.checks["validation_mode"] is False
    assert any("validation mode does not match" in item for item in result.diagnostics)


def test_verification_rejects_an_inconsistent_renderer_mode(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    manifest = replace(
        runtime_manifest,
        guards={
            **runtime_manifest.guards,
            "renderer_mode": "resolution_only",
            "renderer_started": True,
        },
        runtime=replace(
            runtime_manifest.runtime,
            capabilities={
                "renderer_mode": "resolution_only",
                "renderer_prepared": True,
                "renderer_started": True,
            },
        ),
    )

    result = verify_runtime_manifest(manifest, runtime_config)

    assert result.checks["renderer_mode"] is False
    assert any("renderer mode and capabilities disagree" in item for item in result.diagnostics)


def test_verification_accepts_a_consistent_resolution_only_manifest(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    proof = replace(
        runtime_manifest.proofs[0],
        pixel_hash=None,
        proof_image=None,
        proof_sha256=None,
    )
    manifest = replace(
        runtime_manifest,
        proofs=(proof,),
        guards={
            **runtime_manifest.guards,
            "renderer_mode": "resolution_only",
            "renderer_started": False,
        },
        runtime=replace(
            runtime_manifest.runtime,
            capabilities={
                "renderer_mode": "resolution_only",
                "renderer_prepared": True,
                "renderer_started": False,
            },
        ),
    )

    result = verify_runtime_manifest(manifest, runtime_config)

    assert result.checks["renderer_mode"] is True


def test_verification_accepts_a_consistent_proof_manifest(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    manifest = replace(
        runtime_manifest,
        guards={
            **runtime_manifest.guards,
            "renderer_mode": "proof",
            "renderer_started": True,
        },
        runtime=replace(
            runtime_manifest.runtime,
            capabilities={
                "renderer_mode": "proof",
                "renderer_prepared": True,
                "renderer_started": True,
            },
        ),
    )

    result = verify_runtime_manifest(manifest, runtime_config)

    assert result.ok
    assert result.checks["renderer_mode"] is True


def test_validation_fingerprint_tracks_configured_character_map_content(
    runtime_config: GameConfig,
    tmp_path: Path,
) -> None:
    map_path = tmp_path / "configured_map.json"

    def write_map(display_name: str) -> None:
        map_path.write_text(
            json.dumps(
                {
                    "characters": [
                        {
                            "character_id": "helper",
                            "slug": "helper",
                            "display_name": display_name,
                            "aliases": ["Guide"],
                            "provenance": "curated: configured",
                        }
                    ]
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )

    write_map("First")
    configured = replace(runtime_config, character_map_path=map_path)
    first = probe_inputs_fingerprint(configured)

    assert probe_inputs_fingerprint(configured) == first

    write_map("Second")

    assert probe_inputs_fingerprint(configured) != first


def test_validation_fingerprint_tracks_assets_but_not_validation_mode(
    runtime_config: GameConfig,
) -> None:
    reset_file_hash_cache()
    try:
        first = probe_inputs_fingerprint(runtime_config)
        assert probe_inputs_fingerprint(runtime_config) == first

        optimized = replace(runtime_config, validation_mode="optimized")
        assert probe_inputs_fingerprint(optimized) == first

        output = runtime_config.game_root / "generated"
        output.mkdir()
        custom = replace(runtime_config, output_dir=output)
        before_output = probe_inputs_fingerprint(custom)
        Image.new("RGBA", (2, 2), (10, 20, 30, 255)).save(output / "derived.webp")
        assert probe_inputs_fingerprint(custom) == before_output

        asset = runtime_config.game_root / "chars" / "base.png"
        asset.write_bytes(b"changed asset bytes")
        assert probe_inputs_fingerprint(runtime_config) != first
    finally:
        reset_file_hash_cache()


def test_probe_validity_and_asset_inputs_have_independent_fingerprints(
    runtime_config: GameConfig,
) -> None:
    reset_file_hash_cache()
    try:
        validity = probe_validity_fingerprint(runtime_config)
        assets = asset_inputs_fingerprint(runtime_config)
        contract = manifest_probe_inputs(runtime_config)
        receipt_fingerprint = probe_inputs_fingerprint(runtime_config)
        assert contract == {
            "fingerprint": validity,
            "assets_fingerprint": assets,
        }

        asset = runtime_config.game_root / "chars" / "base.png"
        asset.write_bytes(b"new asset bytes")
        assert probe_validity_fingerprint(runtime_config) == validity
        assert asset_inputs_fingerprint(runtime_config) != assets
        assert manifest_probe_inputs(runtime_config)["assets_fingerprint"] != assets
        assert probe_inputs_fingerprint(runtime_config) != receipt_fingerprint

        modes = replace(runtime_config, validation_mode="optimized")
        assert probe_validity_fingerprint(modes) == validity
        assert manifest_probe_inputs(modes) == manifest_probe_inputs(runtime_config)
    finally:
        reset_file_hash_cache()


def test_validation_receipt_requires_clean_evidence_and_survives_mode_switch(
    runtime_config: GameConfig,
) -> None:
    fingerprint = probe_inputs_fingerprint(runtime_config)
    outcomes = compose_orchestrate._new_render_outcomes()
    outcomes.update(
        {
            "condition_switch_proof_backed_host_matches": 1,
            "condition_switch_proof_mismatches": 0,
            "condition_switch_validated_stacks": ("ab" * 32,),
        }
    )

    accepted = build_validation_receipt(outcomes, runtime_config, fingerprint, {})
    assert accepted["accepted"] is True
    assert accepted["validation_mode"] == "validate"
    assert accepted["validated_stack_hashes"] == ("ab" * 32,)
    assert receipt_is_current(accepted, fingerprint)

    mismatched = dict(outcomes)
    mismatched["condition_switch_proof_mismatches"] = 1
    rejected = build_validation_receipt(mismatched, runtime_config, fingerprint, {})
    assert rejected["accepted"] is False
    assert not receipt_is_current(rejected, fingerprint)

    optimized = replace(runtime_config, validation_mode="optimized")
    carried = build_validation_receipt(
        compose_orchestrate._new_render_outcomes(),
        optimized,
        fingerprint,
        accepted,
    )
    assert carried["accepted"] is True
    assert carried["validation_mode"] == "validate"
    assert carried["validated_stack_hashes"] == ("ab" * 32,)

    drifted = build_validation_receipt(
        compose_orchestrate._new_render_outcomes(),
        optimized,
        "drifted",
        accepted,
    )
    assert drifted["accepted"] is False
    assert not receipt_is_current(drifted, "drifted")


def test_previous_validation_receipt_is_ignored_when_stale(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    fingerprint = probe_inputs_fingerprint(runtime_config)
    outcomes = compose_orchestrate._new_render_outcomes()
    outcomes.update(
        {
            "condition_switch_proof_backed_host_matches": 1,
            "condition_switch_validated_stacks": ("ab" * 32,),
        }
    )
    receipt = build_validation_receipt(outcomes, runtime_config, fingerprint, {})
    manifest = replace(
        runtime_manifest,
        guards={**runtime_manifest.guards, "condition_switch_validation": receipt},
    )

    assert previous_validation_receipt(manifest, fingerprint) == receipt
    assert previous_validation_receipt(manifest, "drifted") == {}


def test_verification_rejects_a_stale_accepted_receipt(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    fingerprint = probe_inputs_fingerprint(runtime_config)
    outcomes = compose_orchestrate._new_render_outcomes()
    outcomes.update(
        {
            "condition_switch_proof_backed_host_matches": 1,
            "condition_switch_validated_stacks": ("ab" * 32,),
        }
    )
    receipt = build_validation_receipt(outcomes, runtime_config, fingerprint, {})
    manifest = replace(
        runtime_manifest,
        guards={**runtime_manifest.guards, "condition_switch_validation": receipt},
    )

    assert verify_runtime_manifest(manifest, runtime_config).ok

    stale = replace(
        manifest,
        guards={
            **manifest.guards,
            "condition_switch_validation": {
                **receipt,
                "probe_inputs_fingerprint": "00" * 32,
            },
        },
    )
    result = verify_runtime_manifest(stale, runtime_config)

    assert not result.ok
    assert result.checks["validation_receipt"] is False
    assert any("validation receipt is stale" in item for item in result.diagnostics)


def test_verification_recomputes_manifest_probe_inputs(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    assert verify_runtime_manifest(runtime_manifest, runtime_config).ok

    stale = replace(
        runtime_manifest,
        probe_inputs={
            "fingerprint": "11" * 32,
            "assets_fingerprint": "22" * 32,
        },
    )
    result = verify_runtime_manifest(stale, runtime_config)

    assert not result.ok
    assert result.checks["probe_inputs"] is False
    assert any("manifest probe inputs are stale" in item for item in result.diagnostics)


def test_verification_can_reuse_precomputed_probe_inputs(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = manifest_probe_inputs(runtime_config)

    def fail_recompute(*args: object, **kwargs: object) -> dict[str, str]:
        raise AssertionError("verification recomputed the probe inputs")

    monkeypatch.setattr(
        "converter.compose.compose_pass.verify.manifest_probe_inputs",
        fail_recompute,
    )

    assert verify_runtime_manifest(
        runtime_manifest, runtime_config, expected_probe_inputs=contract
    ).ok

    stale = replace(
        runtime_manifest,
        probe_inputs={
            "fingerprint": "11" * 32,
            "assets_fingerprint": "22" * 32,
        },
    )
    result = verify_runtime_manifest(
        stale, runtime_config, expected_probe_inputs=contract
    )

    assert not result.ok
    assert result.checks["probe_inputs"] is False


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


def test_stale_render_cache_pruning_keeps_manifest_referenced_artifacts(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    cache_dir = runtime_config.resolved_paths()["cache_dir"]
    keep_tier1 = _recipe_cache_path(
        runtime_manifest.recipes[0], cache_dir, ".webp"
    )
    assert keep_tier1 is not None
    tier2_recipe = replace(
        runtime_manifest.recipes[0],
        renderer="renpy",
        guards={
            **runtime_manifest.recipes[0].guards,
            "proof_sha256": "cd" * 32,
        },
    )
    keep_tier2 = _recipe_cache_path(tier2_recipe, cache_dir, ".webp")
    assert keep_tier2 is not None
    stale_tier1 = (
        cache_dir / f"{'11' * 32}-{'22' * 32}-blend{BLEND_PIPELINE_VERSION}.webp"
    )
    stale_tier2 = cache_dir / "renpy" / f"{'33' * 32}.webp"
    foreign = cache_dir / "stack.webp"
    for path in (
        keep_tier1,
        keep_tier2,
        stale_tier1,
        stale_tier2,
        foreign,
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"cached")
    manifest = replace(
        runtime_manifest, recipes=(runtime_manifest.recipes[0], tier2_recipe)
    )

    removed, removed_bytes = prune_stale_render_cache(runtime_config, manifest)

    assert removed == 2
    assert removed_bytes == 2 * len(b"cached")
    assert keep_tier1.is_file()
    assert keep_tier2.is_file()
    assert foreign.is_file()
    assert not stale_tier1.exists()
    assert not stale_tier2.exists()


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
        probe_inputs: dict[str, object] | None = None,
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


def test_optimized_condition_switch_renders_with_an_accepted_receipt(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolved_stack = dict(runtime_manifest.proofs[0].resolved_stack)
    resolved_stack.update(
        {
            "host_capable": True,
            "placement_valid": True,
            "condition_switch_resolved": 1,
        }
    )
    proof = replace(
        runtime_manifest.proofs[0],
        pixel_hash=None,
        proof_image=None,
        proof_sha256=None,
        resolved_stack=resolved_stack,
        diagnostics=("pixel_proof_skipped_host_capable",),
    )
    recipe = replace(
        runtime_manifest.recipes[0],
        pixel_hash=None,
        guards={
            **runtime_manifest.recipes[0].guards,
            "host_capable": True,
            "condition_switch_resolved": True,
            "placement_valid": True,
            "canvas_known": True,
            "no_animations": True,
        },
    )
    stack_hash = recipe.stack_hash
    assert stack_hash
    receipt = {
        "accepted": True,
        "validation_mode": "validate",
        "probe_inputs_fingerprint": probe_inputs_fingerprint_from_contract(
            runtime_manifest.probe_inputs
        ),
        "validated_stack_hashes": (stack_hash,),
        "proof_backed_host_matches": 1,
        "mismatches": 0,
        "outcomes": {},
    }
    manifest = replace(
        runtime_manifest,
        determinism={
            **runtime_manifest.determinism,
            "validation_mode": "optimized",
        },
        guards={
            **runtime_manifest.guards,
            "validation_mode": "optimized",
            "condition_switch_validation": receipt,
        },
        proofs=(proof,),
        recipes=(recipe,),
    )

    def fake_probe(
        _self: Composer,
        *,
        publish: bool = True,
        progress: Callable[[str, int, int], None] | None = None,
        probe_inputs: dict[str, object] | None = None,
    ) -> RuntimeManifest:
        return manifest

    monkeypatch.setattr(Composer, "probe", fake_probe)
    optimized_config = replace(runtime_config, validation_mode="optimized")

    result = Composer(optimized_config).compose()

    rendered = result.recipes[0]
    assert rendered.renderer == "pillow"
    assert rendered.pixel_hash is not None
    assert rendered.guards["condition_switch_receipt_validated"] is True
    output_image = rendered.guards["output_image"]
    assert isinstance(output_image, str)
    assert (optimized_config.game_root / output_image).is_file()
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
            "validation_mode": request.validation_mode,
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


def test_probe_runner_memoizes_repeated_source_hashes(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        python_executable=runtime_config.runtime_executable,
        active_script_set=("script.rpy",),
        source_bindings=dict(runtime_manifest.game.script_hashes),
    )
    manifest = replace(
        runtime_manifest,
        determinism={
            "context_id": request.determinism_context,
            "strict_proofs": True,
            "renderer_policy": "capability",
            "validation_mode": request.validation_mode,
        },
    )
    clear_file_hash_cache()

    first = probe_runner._enrich_manifest(request, manifest)
    first_stats = file_hash_cache_stats()
    assert first_stats.misses > 0

    second = probe_runner._enrich_manifest(request, manifest)

    assert second.game.asset_hashes == first.game.asset_hashes
    assert file_hash_cache_stats().hits > first_stats.hits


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
            "validation_mode": request.validation_mode,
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
    assert "schema" not in review
    assert review["unresolved_candidates"][0]["candidate_id"] == "candidate-1"
    assert (
        "required_asset_unavailable:chars/missing.png"
        in review["unresolved_candidates"][0]["diagnostics"]
    )


def test_probe_request_binds_script_play_audit(
    runtime_config: GameConfig,
) -> None:
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
    )

    payload = request.payload()
    assert payload["script_play_audit"] is False
    assert payload["script_play_audit_max_statements"] == 64

    enabled = replace(
        request,
        script_play_audit=True,
        script_play_audit_max_statements=7,
    )
    enabled_payload = enabled.payload()

    assert enabled_payload["script_play_audit"] is True
    assert enabled_payload["script_play_audit_max_statements"] == 7
    assert probe_validity_fingerprint(runtime_config) != probe_validity_fingerprint(
        replace(
            runtime_config,
            probe_script_play_audit=True,
            probe_script_play_audit_max_statements=7,
        )
    )
    with pytest.raises(ValueError, match="script_play_audit_max_statements"):
        replace(request, script_play_audit_max_statements=-1)


def test_probe_request_binds_validation_mode(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        active_script_set=("script.rpy",),
        source_bindings=dict(runtime_manifest.game.script_hashes),
        validation_mode="optimized",
    )

    assert request.payload()["validation_mode"] == "optimized"

    receipt = build_validation_receipt(
        compose_orchestrate._new_render_outcomes(),
        runtime_config,
        "fingerprint",
        {},
    )
    request_with_receipt = replace(
        request,
        validation_receipt=receipt,
        validation_fingerprint="fingerprint",
    )
    payload = request_with_receipt.payload()

    assert payload["validation_receipt"] == {
        **receipt,
        "validated_stack_hashes": [],
    }
    assert payload["validation_fingerprint"] == "fingerprint"

    mismatched = replace(
        runtime_manifest,
        determinism={
            "context_id": request.determinism_context,
            "strict_proofs": True,
            "renderer_policy": "capability",
            "validation_mode": "validate",
        },
        guards={
            **dict(runtime_manifest.guards),
            "validation_mode": "validate",
        },
    )
    with pytest.raises(RuntimeProbeError, match="probe determinism context differs"):
        probe_runner._enrich_manifest(request, mismatched)

    aligned = replace(
        runtime_manifest,
        determinism={
            "context_id": request.determinism_context,
            "strict_proofs": True,
            "renderer_policy": "capability",
            "validation_mode": "optimized",
        },
        guards={
            **dict(runtime_manifest.guards),
            "validation_mode": "optimized",
        },
    )

    enriched = probe_runner._enrich_manifest(request, aligned)

    assert enriched.determinism["validation_mode"] == "optimized"
    assert enriched.guards["validation_mode"] == "optimized"


def test_probe_request_binds_manifest_probe_inputs(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    contract = manifest_probe_inputs(runtime_config)
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        active_script_set=("script.rpy",),
        source_bindings=dict(runtime_manifest.game.script_hashes),
        probe_inputs=dict(contract),
    )
    aligned = replace(
        runtime_manifest,
        determinism={
            "context_id": request.determinism_context,
            "strict_proofs": True,
            "renderer_policy": "capability",
            "validation_mode": request.validation_mode,
        },
        probe_inputs=dict(contract),
    )

    enriched = probe_runner._enrich_manifest(request, aligned)

    assert enriched.probe_inputs == contract
    assert request.payload()["probe_inputs"] == contract

    tampered = replace(
        aligned,
        probe_inputs={
            "fingerprint": "11" * 32,
            "assets_fingerprint": "22" * 32,
        },
    )
    with pytest.raises(RuntimeProbeError, match="probe inputs differ from the request"):
        probe_runner._enrich_manifest(request, tampered)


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
            "validation_mode": request.validation_mode,
        },
        guards={"render_mode": "runtime"},
    )

    with pytest.raises(RuntimeProbeError, match="override runtime guards"):
        probe_runner._enrich_manifest(request, manifest)


def test_probe_rejects_dropped_curated_character(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        active_script_set=("script.rpy",),
        character_map={
            "characters": (
                {
                    "character_id": "helper",
                    "slug": "helper",
                    "display_name": "Helper",
                    "aliases": ("Hint",),
                    "provenance": "curated: test",
                },
            )
        },
    )

    with pytest.raises(RuntimeProbeError, match="probe dropped curated character: helper"):
        probe_runner._enrich_manifest(request, runtime_manifest)


def test_probe_clears_file_hash_cache_before_binding(
    runtime_config: GameConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    monkeypatch.setattr(
        probe_runner, "clear_file_hash_cache", lambda: events.append("clear")
    )
    real_bindings = probe_runner._source_bindings

    def spy_bindings(request: ProbeRequest) -> dict[str, str]:
        events.append("bindings")
        return real_bindings(request)

    monkeypatch.setattr(probe_runner, "_source_bindings", spy_bindings)
    launcher = runtime_config.runtime_base / "launcher.py"
    launcher.write_text("# launcher\n", encoding="utf-8")
    monkeypatch.setattr(
        probe_runner.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=9, stdout="out", stderr="runtime failed"
        ),
    )
    request = ProbeRequest(
        game_base=runtime_config.runtime_base,
        game_dir=runtime_config.game_root,
        launcher_name=launcher.name,
        python_executable=runtime_config.runtime_executable,
        active_script_set=("script.rpy",),
    )

    with pytest.raises(RuntimeProbeError, match="exited with status 9"):
        probe_runner.run_probe(request)

    assert events == ["clear", "bindings"]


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


def test_clean_generated_output_preserves_render_cache(
    runtime_config: GameConfig,
) -> None:
    paths = runtime_config.resolved_paths()
    cache_file = paths["cache_dir"] / "stack.webp"
    raster = paths["output_dir"] / "recipes" / "old.webp"
    cache_file.parent.mkdir(parents=True)
    raster.parent.mkdir(parents=True)
    cache_file.write_bytes(b"cache")
    raster.write_bytes(b"raster")
    paths["report_path"].parent.mkdir(parents=True, exist_ok=True)
    paths["report_path"].write_text("{}", encoding="utf-8")

    clean_generated_output(runtime_config)

    assert cache_file.read_bytes() == b"cache"
    assert not raster.exists()
    assert not paths["report_path"].exists()


def test_clean_generated_output_can_remove_render_cache(
    runtime_config: GameConfig,
) -> None:
    paths = runtime_config.resolved_paths()
    cache_file = paths["cache_dir"] / "stack.webp"
    cache_file.parent.mkdir(parents=True)
    cache_file.write_bytes(b"cache")

    clean_generated_output(runtime_config, preserve_cache=False)

    assert not cache_file.exists()


def test_clean_render_cache_removes_only_cache(
    runtime_config: GameConfig,
) -> None:
    paths = runtime_config.resolved_paths()
    cache_file = paths["cache_dir"] / "stack.webp"
    raster = paths["output_dir"] / "old.webp"
    cache_file.parent.mkdir(parents=True)
    raster.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_bytes(b"cache")
    raster.write_bytes(b"raster")

    clean_render_cache(runtime_config)

    assert not cache_file.exists()
    assert raster.read_bytes() == b"raster"


def test_recipe_asset_hashes_are_limited_to_recipe_layers(
    runtime_manifest: RuntimeManifest,
) -> None:
    recipe = runtime_manifest.recipes[0]
    game = replace(
        runtime_manifest.game,
        asset_hashes={
            "chars/base.png": "base-hash",
            "chars/unused.png": "unused-hash",
        },
    )
    manifest = replace(runtime_manifest, game=game)

    assert _recipe_asset_hashes(recipe, manifest.game.asset_hashes) == {
        "chars/base.png": "base-hash"
    }


def test_render_recipes_passes_only_recipe_hashes_to_host_workers(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, str]] = []

    def fake_render_pillow(
        _recipe: Any,
        _game_root: Path,
        _output_dir: Path,
        asset_hashes: Any,
        _output_format: str,
        _blend_policy: str,
    ) -> tuple[bytes, str]:
        captured.append(dict(asset_hashes))
        recipe = runtime_manifest.recipes[0]
        return b"rendered", recipe.pixel_hash or ""

    monkeypatch.setattr(
        compose_orchestrate, "_render_pillow_task", fake_render_pillow
    )
    game = replace(
        runtime_manifest.game,
        asset_hashes={
            "chars/base.png": "base-hash",
            "chars/unused.png": "unused-hash",
        },
    )
    manifest = replace(runtime_manifest, game=game)

    rendered, _diagnostics, outcomes = Composer(runtime_config)._render_recipes(
        manifest
    )

    assert outcomes["proof_backed_host_matches"] == 1
    assert captured == [{"chars/base.png": "base-hash"}]
    assert rendered[0].renderer == "pillow"


def test_proof_comparison_ignores_rgb_hidden_by_alpha(
    runtime_config: GameConfig,
    runtime_manifest_factory: ManifestFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proof_path = runtime_config.game_root / "runtime-proofs" / "hidden.png"
    proof_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (2, 2), (255, 0, 0, 0)).save(proof_path)

    script_hash = _sha((runtime_config.game_root / "script.rpy").read_bytes())
    asset_hash = _sha((runtime_config.game_root / "chars" / "base.png").read_bytes())
    manifest = runtime_manifest_factory(
        script_hash=script_hash,
        asset_hash=asset_hash,
        game_root=runtime_config.game_root,
        proof_image="runtime-proofs/hidden.png",
    )
    proof = manifest.proofs[0]
    recipe = manifest.recipes[0]
    assert proof.proof_image is not None
    assert recipe.pixel_hash is not None
    manifest = replace(
        manifest,
        recipes=(
            replace(
                recipe,
                guards={
                    **recipe.guards,
                    "proof_artifact": proof.proof_image,
                    "proof_sha256": proof.proof_sha256,
                },
            ),
        ),
    )

    with Image.open(proof_path) as opened:
        variant = opened.convert("RGBA")
    variant.putpixel((0, 0), (0, 255, 255, 0))
    buffer = BytesIO()
    variant.save(buffer, format="PNG")
    host_bytes = buffer.getvalue()
    host_hash = decoded_pixel_hash(Image.open(BytesIO(host_bytes)))
    assert host_hash != recipe.pixel_hash
    assert _alpha_canonical_hash_bytes(host_bytes) == _alpha_canonical_hash_bytes(
        proof_path.read_bytes()
    )

    def fake_render_pillow(*_args: object, **_kwargs: object) -> tuple[bytes, str]:
        return host_bytes, host_hash

    monkeypatch.setattr(
        compose_orchestrate, "_render_pillow_task", fake_render_pillow
    )

    rendered, diagnostics, outcomes = Composer(runtime_config)._render_recipes(
        manifest
    )

    assert diagnostics == ()
    assert outcomes["proof_backed_host_matches"] == 1
    assert outcomes["proof_mismatches"] == 0
    assert rendered[0].renderer == "pillow"
    assert rendered[0].pixel_hash == recipe.pixel_hash


def test_condition_switch_mismatch_falls_back_to_the_runtime_proof(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recipe = runtime_manifest.recipes[0]
    expected_hash = recipe.pixel_hash
    assert expected_hash is not None
    manifest = replace(
        runtime_manifest,
        recipes=(
            replace(
                recipe,
                guards={**recipe.guards, "condition_switch_resolved": True},
            ),
        ),
    )

    def fake_render_pillow(*_args: object, **_kwargs: object) -> tuple[bytes, str]:
        return b"host-output", "ff" * 32

    def fake_renpy_bytes(
        _recipe: RecipeRecord, _config: GameConfig
    ) -> tuple[bytes, str]:
        return b"runtime-proof-bytes", expected_hash

    monkeypatch.setattr(
        compose_orchestrate, "_render_pillow_task", fake_render_pillow
    )
    monkeypatch.setattr(
        compose_orchestrate, "_render_renpy_recipe_bytes", fake_renpy_bytes
    )

    rendered, diagnostics, outcomes = Composer(runtime_config)._render_recipes(
        manifest
    )

    assert outcomes["proof_mismatches"] == 1
    assert outcomes["condition_switch_proof_mismatches"] == 1
    assert outcomes["renpy_proof_transcodes"] == 1
    assert outcomes["condition_switch_renpy_proof_transcodes"] == 1
    assert outcomes["unresolved"] == 0
    assert any("condition_switch_host_proof_mismatch" in item for item in diagnostics)
    assert rendered[0].renderer == "renpy"
    assert rendered[0].pixel_hash == expected_hash


def test_renpy_proof_fallback_accepts_host_typed_recipe(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    recipe = runtime_manifest.recipes[0]
    proof = runtime_manifest.proofs[0]
    assert proof.proof_image is not None
    assert proof.proof_sha256 is not None
    host_typed = replace(
        recipe,
        renderer="pillow",
        guards={
            **recipe.guards,
            "proof_artifact": proof.proof_image,
            "proof_sha256": proof.proof_sha256,
        },
    )

    payload, pixel_hash = compose_orchestrate._render_renpy_recipe_bytes(
        host_typed, runtime_config
    )

    assert payload
    assert pixel_hash == recipe.pixel_hash


def test_finalize_rendered_declarations_rehashes_renderer_changes(
    runtime_manifest: RuntimeManifest,
) -> None:
    recipe = runtime_manifest.recipes[0]
    proof = runtime_manifest.proofs[0]
    assert proof.proof_image is not None
    assert proof.proof_sha256 is not None
    changed = replace(
        recipe,
        renderer="renpy",
        guards={
            **recipe.guards,
            "renderer": "renpy",
            "proof_artifact": proof.proof_image,
            "proof_sha256": proof.proof_sha256,
        },
    )
    manifest = replace(runtime_manifest, recipes=(changed,))

    finalized = compose_orchestrate._finalize_rendered_declarations(manifest)

    expected = _sha(
        rendered_declaration_text(finalized.recipes[0], finalized).encode("utf-8")
    )
    assert finalized.recipes[0].guards["declaration_hash"] == expected
    assert finalized.rewrites[0].declaration_hash == expected
