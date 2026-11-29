"""Runtime manifest schema and validation contract tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from typing import Any

import pytest

from converter.compose.compose_pass import verify_runtime_manifest
from converter.compose.config import ConfigError, GameConfig, load_config
from converter.compose.errors import ManifestError
from converter.compose.runtime_manifest.schema import MANIFEST_SCHEMA, RuntimeManifest
from converter.compose.runtime_manifest.validate import (
    validate_runtime_manifest,
    validate_runtime_manifest_payload,
)

ManifestFactory = Callable[..., RuntimeManifest]


def test_manifest_round_trips_through_strict_payload(
    runtime_manifest: RuntimeManifest,
) -> None:
    payload = runtime_manifest.to_dict()

    restored = validate_runtime_manifest_payload(payload)

    assert restored == runtime_manifest
    assert restored.schema == MANIFEST_SCHEMA


def test_manifest_domain_objects_are_immutable(
    runtime_manifest: RuntimeManifest,
) -> None:
    with pytest.raises(FrozenInstanceError):
        runtime_manifest.schema = "other"  # type: ignore[misc]
    with pytest.raises(TypeError):
        runtime_manifest.game.script_hashes["script.rpy"] = "other"  # type: ignore[index]
    with pytest.raises(TypeError):
        runtime_manifest.recipes[0].guards["pillow_exact"] = False  # type: ignore[index]


def test_payload_with_unexpected_nested_field_is_rejected(
    runtime_manifest: RuntimeManifest,
) -> None:
    payload: dict[str, Any] = dict(runtime_manifest.to_dict())
    images = list(payload["images"])
    images[0] = {**images[0], "legacy_mode": "all"}
    payload["images"] = images

    with pytest.raises(ManifestError, match="invalid field set"):
        validate_runtime_manifest_payload(payload)


def test_proof_must_reference_a_declared_candidate(
    runtime_manifest: RuntimeManifest,
) -> None:
    manifest = replace(
        runtime_manifest,
        candidates=(),
    )

    with pytest.raises(ManifestError, match="unknown candidate"):
        validate_runtime_manifest(manifest)


def test_pillow_recipe_requires_exactness_guard_and_pixel_proof(
    runtime_manifest: RuntimeManifest,
) -> None:
    recipe = replace(
        runtime_manifest.recipes[0],
        guards={**runtime_manifest.recipes[0].guards, "pillow_exact": False},
        pixel_hash=None,
    )

    with pytest.raises(ManifestError, match="exactness proof guard"):
        validate_runtime_manifest(replace(runtime_manifest, recipes=(recipe,)))


def test_stale_recipe_source_hash_is_rejected(
    runtime_manifest: RuntimeManifest,
) -> None:
    recipe = replace(
        runtime_manifest.recipes[0],
        source_hashes={"chars/base.png": "0" * 64},
    )

    with pytest.raises(ManifestError, match="stale source hash"):
        validate_runtime_manifest(replace(runtime_manifest, recipes=(recipe,)))


def test_composite_id_declaration_name_is_rejected(
    runtime_manifest: RuntimeManifest,
) -> None:
    recipe = replace(
        runtime_manifest.recipes[0],
        declaration_name="hero composite_id",
    )

    with pytest.raises(ManifestError, match="cannot use composite_id"):
        validate_runtime_manifest(replace(runtime_manifest, recipes=(recipe,)))


def test_unsafe_generated_output_path_is_rejected(
    runtime_manifest: RuntimeManifest,
) -> None:
    recipe = replace(
        runtime_manifest.recipes[0],
        guards={
            **runtime_manifest.recipes[0].guards,
            "output_image": "../outside.png",
        },
    )

    with pytest.raises(ManifestError, match="unsafe manifest source path"):
        validate_runtime_manifest(replace(runtime_manifest, recipes=(recipe,)))


def test_tampered_declaration_hash_is_rejected(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    recipe = replace(
        runtime_manifest.recipes[0],
        guards={
            **runtime_manifest.recipes[0].guards,
            "declaration_hash": "0" * 64,
        },
    )
    manifest = replace(runtime_manifest, recipes=(recipe,))

    result = verify_runtime_manifest(manifest, runtime_config)

    assert result.ok is False
    assert any("declaration hash" in item for item in result.diagnostics)


def test_malformed_proof_output_size_is_rejected(
    runtime_manifest: RuntimeManifest,
) -> None:
    payload = runtime_manifest.to_dict()
    proofs = payload["proofs"]
    assert isinstance(proofs, tuple)
    assert isinstance(proofs[0], dict)
    proofs[0]["output_size"] = [4, -1]

    with pytest.raises((TypeError, ValueError)):
        validate_runtime_manifest_payload(payload)


def test_verification_accepts_extracted_archive_assets(
    runtime_config: GameConfig,
    runtime_manifest: RuntimeManifest,
) -> None:
    source = runtime_config.game_root / "chars" / "base.png"
    archived = runtime_config.game_root / "archive" / "chars" / "base.png"
    archived.parent.mkdir(parents=True)
    source.rename(archived)

    result = verify_runtime_manifest(runtime_manifest, runtime_config)

    assert result.ok is True
    assert result.diagnostics == ()


def test_composite_id_rewrite_is_rejected(
    runtime_manifest: RuntimeManifest,
) -> None:
    rewrite = replace(
        runtime_manifest.rewrites[0],
        attributes=("composite_id",),
    )

    with pytest.raises(ManifestError, match="composite_id"):
        validate_runtime_manifest(replace(runtime_manifest, rewrites=(rewrite,)))


def test_active_script_normalisation_rejects_duplicate_paths(
    runtime_manifest: RuntimeManifest,
) -> None:
    manifest = replace(
        runtime_manifest,
        game=replace(
            runtime_manifest.game,
            active_script_set=("script.rpy", "game/script.rpy"),
        ),
    )

    with pytest.raises(ManifestError, match="duplicate normalized paths"):
        validate_runtime_manifest(manifest)


def test_config_rejects_deleted_compose_fields(tmp_path: Path) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    script = game_root / "script.rpy"
    script.write_text("label start:\n    pass\n", encoding="utf-8")
    runtime_base = tmp_path / "runtime"
    runtime_base.mkdir()
    executable = runtime_base / "python.exe"
    executable.write_bytes(b"runtime")
    config_path = tmp_path / "config.json"
    payload: dict[str, Any] = {
        "schema": 2,
        "source_game": "Fixture",
        "game_folder": str(game_root),
        "runtime_base": str(runtime_base),
        "runtime_executable": str(executable),
        "active_script_set": ["script.rpy"],
        "probe": {
            "timeout_seconds": 1.0,
            "max_usages": 1,
            "max_candidates": 1,
            "max_output_bytes": 1,
        },
        "determinism_profiles": {"default": {"seed": 1}},
        "active_determinism_profile": "default",
        "render": {
            "policy": "capability",
            "cache_enabled": False,
            "workers": 1,
            "strict_proofs": True,
        },
        "compose_modes": ["all"],
    }
    config_path.write_text(_json(payload), encoding="utf-8")

    with pytest.raises(ConfigError, match="deleted compose fields"):
        load_config(config_path)


def _json(payload: dict[str, Any]) -> str:
    import json

    return json.dumps(payload, sort_keys=True)


def test_config_factory_uses_expected_game_config(runtime_config: GameConfig) -> None:
    assert runtime_config.active_script_set == ("script.rpy",)
    assert runtime_config.probe_max_candidates == 512
    assert runtime_config.strict_proofs is True


def test_manifest_factory_returns_a_valid_manifest(
    runtime_manifest: RuntimeManifest,
    runtime_manifest_factory: ManifestFactory,
) -> None:
    assert validate_runtime_manifest(runtime_manifest) == runtime_manifest

    modified = runtime_manifest_factory(
        script_hash=runtime_manifest.game.script_hashes["script.rpy"],
        asset_hash=runtime_manifest.game.asset_hashes["chars/base.png"],
        pixel_hash=runtime_manifest.proofs[0].pixel_hash or "",
        image_name="hero",
    )
    assert validate_runtime_manifest(modified) == modified
