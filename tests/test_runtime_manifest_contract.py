"""Runtime manifest schema and validation contract tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from typing import Any, cast

import pytest

from converter.compose.compose_pass import verify_runtime_manifest
from converter.compose.config import ConfigError, GameConfig, load_config
from converter.compose.errors import ManifestError
from converter.compose.runtime_manifest.schema import (
    CharacterAliasRecord,
    CharacterRecord,
    RuntimeManifest,
)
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
    assert "schema" not in payload


def test_manifest_requires_exact_probe_input_fingerprints(
    runtime_manifest: RuntimeManifest,
) -> None:
    with pytest.raises(ManifestError, match="probe inputs"):
        validate_runtime_manifest(replace(runtime_manifest, probe_inputs={}))

    with pytest.raises(ManifestError, match="probe inputs"):
        validate_runtime_manifest(
            replace(
                runtime_manifest,
                probe_inputs={"fingerprint": "00" * 32},
            )
        )

    with pytest.raises(ManifestError, match="probe inputs"):
        validate_runtime_manifest(
            replace(
                runtime_manifest,
                probe_inputs={
                    "fingerprint": "not a digest",
                    "assets_fingerprint": "00" * 32,
                },
            )
        )


def test_manifest_domain_objects_are_immutable(
    runtime_manifest: RuntimeManifest,
) -> None:
    with pytest.raises(FrozenInstanceError):
        runtime_manifest.runtime.version = "other"  # type: ignore[misc]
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
    assert runtime_config.probe_script_play_audit is False
    assert runtime_config.probe_script_play_audit_max_statements == 64
    assert runtime_config.strict_proofs is True
    assert runtime_config.validation_mode == "validate"


def test_config_rejects_negative_script_play_audit_budget(
    runtime_config: GameConfig,
) -> None:
    with pytest.raises(ConfigError, match="script_play_audit_max_statements"):
        replace(runtime_config, probe_script_play_audit_max_statements=-1)


def test_config_round_trips_script_play_audit_options(
    runtime_config: GameConfig,
    tmp_path: Path,
) -> None:
    enabled = replace(
        runtime_config,
        probe_script_play_audit=True,
        probe_script_play_audit_max_statements=7,
    )
    config_path = tmp_path / "config.json"
    config_path.write_text(_json(enabled.to_dict()), encoding="utf-8")

    loaded = load_config(config_path)

    assert loaded.probe_script_play_audit is True
    assert loaded.probe_script_play_audit_max_statements == 7


def test_config_loads_the_configured_character_map(
    runtime_config: GameConfig,
    tmp_path: Path,
) -> None:
    map_path = tmp_path / "configured_map.json"
    map_path.write_text(
        _json(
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
            }
        ),
        encoding="utf-8",
    )
    payload = cast(dict[str, Any], runtime_config.to_dict())
    payload["character_map_path"] = str(map_path)
    config_path = tmp_path / "config.json"
    config_path.write_text(_json(payload), encoding="utf-8")

    config = load_config(config_path)

    assert config.character_map_path == map_path
    assert [entry.display_name for entry in config.curated_characters()] == [
        "Configured Helper"
    ]
    characters = cast(tuple[dict[str, Any], ...], config.character_map_payload()["characters"])
    assert characters[0]["display_name"] == "Configured Helper"
    assert cast(dict[str, Any], config.to_dict())["character_map_path"] == str(map_path)


def test_config_rejects_a_missing_character_map(
    runtime_config: GameConfig,
    tmp_path: Path,
) -> None:
    payload = cast(dict[str, Any], runtime_config.to_dict())
    payload["character_map_path"] = str(tmp_path / "missing.json")
    config_path = tmp_path / "config.json"
    config_path.write_text(_json(payload), encoding="utf-8")

    with pytest.raises(ConfigError, match="character map does not exist"):
        load_config(config_path)


def test_config_accepts_only_known_validation_modes(
    runtime_config: GameConfig,
    tmp_path: Path,
) -> None:
    payload = cast(dict[str, Any], runtime_config.to_dict())
    payload["render"]["validation_mode"] = "optimized"
    config_path = tmp_path / "config.json"
    config_path.write_text(_json(payload), encoding="utf-8")

    assert load_config(config_path).validation_mode == "optimized"

    payload["render"]["validation_mode"] = "bogus"
    config_path.write_text(_json(payload), encoding="utf-8")

    with pytest.raises(ConfigError, match="invalid validation mode"):
        load_config(config_path)


def test_manifest_rejects_unknown_validation_mode(
    runtime_manifest: RuntimeManifest,
) -> None:
    payload = cast(dict[str, Any], runtime_manifest.to_dict())
    payload["guards"]["validation_mode"] = "bogus"

    with pytest.raises(ManifestError, match="unknown validation mode"):
        validate_runtime_manifest_payload(payload)


def test_manifest_rejects_incomplete_condition_switch_validation_receipt(
    runtime_manifest: RuntimeManifest,
) -> None:
    payload = cast(dict[str, Any], runtime_manifest.to_dict())
    payload["guards"]["condition_switch_validation"] = {"accepted": True}

    with pytest.raises(ManifestError, match="invalid field set"):
        validate_runtime_manifest_payload(payload)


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


def test_shared_alias_requires_ambiguous_character_status(
    runtime_manifest: RuntimeManifest,
) -> None:
    hero = runtime_manifest.characters[0]
    shared = CharacterRecord(
        character_id="shadow",
        slug="shadow",
        display_name="Shadow",
        status="runtime",
        image_tags=("hero",),
        provenance="runtime:store",
    )
    collision = CharacterAliasRecord(
        alias="hero",
        alias_kind="image_tag",
        character_id="shadow",
        confidence="runtime",
        source="runtime",
    )
    manifest = replace(
        runtime_manifest,
        characters=runtime_manifest.characters + (shared,),
        character_aliases=runtime_manifest.character_aliases + (collision,),
    )

    with pytest.raises(ManifestError, match="maps to non-ambiguous character"):
        validate_runtime_manifest(manifest)

    hero_ambiguous = replace(hero, status="ambiguous", diagnostics=("ambiguous_alias:hero",))
    shadow_ambiguous = replace(
        shared, status="ambiguous", diagnostics=("ambiguous_alias:hero",)
    )
    resolved = replace(
        manifest,
        characters=(hero_ambiguous, shadow_ambiguous),
    )

    assert validate_runtime_manifest(resolved) == resolved


def test_curated_character_provenance_is_required(
    runtime_manifest: RuntimeManifest,
) -> None:
    hero = runtime_manifest.characters[0]
    manifest = replace(
        runtime_manifest,
        characters=(replace(hero, status="curated"),),
    )

    with pytest.raises(ManifestError, match="has no curated provenance"):
        validate_runtime_manifest(manifest)


def test_curated_alias_provenance_is_required(
    runtime_manifest: RuntimeManifest,
) -> None:
    alias = next(
        item
        for item in runtime_manifest.character_aliases
        if item.alias_kind == "display_name"
    )
    manifest = replace(
        runtime_manifest,
        character_aliases=tuple(
            replace(alias, alias_kind="curated", confidence="runtime")
            if item == alias
            else item
            for item in runtime_manifest.character_aliases
        ),
    )

    with pytest.raises(ManifestError, match="has invalid provenance"):
        validate_runtime_manifest(manifest)


def test_speaker_observation_requires_a_matching_alias(
    runtime_manifest: RuntimeManifest,
) -> None:
    observation = runtime_manifest.speaker_observations[0]
    manifest = replace(
        runtime_manifest,
        speaker_observations=(replace(observation, alias="unlisted"),),
    )

    with pytest.raises(ManifestError, match="has no matching alias"):
        validate_runtime_manifest(manifest)
