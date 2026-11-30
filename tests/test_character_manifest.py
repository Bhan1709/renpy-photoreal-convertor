"""Strict projection of runtime character evidence for downstream consumers."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from converter.compose.character_manifest import (
    build_character_manifest,
    load_character_manifest,
    validate_character_manifest_binding,
    validate_character_manifest_payload,
    write_character_manifest,
)
from converter.compose.config import GameConfig
from converter.compose.errors import ManifestError
from converter.compose.runtime_manifest.schema import RuntimeManifest, canonical_hash
from converter.utility.immutability import thaw_json


def test_character_manifest_projects_runtime_associations(
    runtime_manifest: RuntimeManifest,
) -> None:
    projected = build_character_manifest(runtime_manifest)

    validate_character_manifest_binding(projected, runtime_manifest)
    assert projected.source_manifest_sha256 == canonical_hash(runtime_manifest.to_dict())
    assert projected.characters == runtime_manifest.characters
    assert projected.character_aliases == runtime_manifest.character_aliases
    assert projected.speaker_observations == runtime_manifest.speaker_observations

    association = projected.associations[0]
    assert association.character_id == "hero"
    assert association.slug == "hero"
    assert association.image_names == ("hero",)
    assert "chars/base.png" in association.source_paths
    assert association.recipe_ids == (runtime_manifest.recipes[0].recipe_id,)
    assert association.declaration_names == ("hero smile",)
    assert association.output_images == (
        runtime_manifest.recipes[0].guards["output_image"],
    )
    assert association.usage_count == 1
    assert association.say_count == 1
    assert "runtime:image_tag" in association.provenance
    assert "runtime:recipe" in association.provenance
    assert projected.stats["counts"] == {
        "characters": 1,
        "character_aliases": 3,
        "speaker_observations": 1,
        "associations": 1,
        "matched_speaker_observations": 1,
        "associated_characters": 1,
    }


def test_character_manifest_round_trips_atomically(
    tmp_path: Path,
    runtime_manifest: RuntimeManifest,
) -> None:
    projected = build_character_manifest(runtime_manifest)
    target = tmp_path / "reports" / "character_manifest.json"

    written = write_character_manifest(target, projected)
    loaded = load_character_manifest(written)

    assert written == target
    assert loaded == projected
    validate_character_manifest_binding(loaded, runtime_manifest)


def test_character_manifest_does_not_auto_map_an_ambiguous_image_tag(
    runtime_manifest: RuntimeManifest,
) -> None:
    captain = replace(
        runtime_manifest.characters[0],
        character_id="captain",
        slug="captain",
        display_name="Captain",
        image_tags=("sc",),
        say_count=0,
        say_with_image_count=0,
    )
    scarlet = replace(
        runtime_manifest.characters[0],
        character_id="scarlet",
        slug="scarlet",
        display_name="Scarlet",
        image_tags=("sc",),
        say_count=0,
        say_with_image_count=0,
    )
    shared_image = replace(
        runtime_manifest.images[0], name="sc", attributes=(), asset_paths=("sc/base.png",)
    )
    shared = replace(
        runtime_manifest,
        images=(shared_image,),
        usages=(),
        characters=(captain, scarlet),
        recipes=(),
        rewrites=(),
        character_aliases=(),
        speaker_observations=(),
    )

    projected = build_character_manifest(shared)

    assert all(item.image_names == () for item in projected.associations)
    assert all(item.source_paths == () for item in projected.associations)
    assert all(item.image_tags == () for item in projected.associations)


def test_character_manifest_rejects_extra_fields(
    runtime_manifest: RuntimeManifest,
) -> None:
    payload = thaw_json(build_character_manifest(runtime_manifest).to_dict())
    assert isinstance(payload, dict)
    payload["schema_version"] = 1

    with pytest.raises(ManifestError, match="invalid field set"):
        validate_character_manifest_payload(payload)


def test_character_manifest_rejects_stale_association_counts(
    runtime_manifest: RuntimeManifest,
) -> None:
    payload = thaw_json(build_character_manifest(runtime_manifest).to_dict())
    assert isinstance(payload, dict)
    associations = payload["associations"]
    assert isinstance(associations, list)
    first = associations[0]
    assert isinstance(first, dict)
    first["say_count"] = 99

    with pytest.raises(ManifestError, match="stale say count"):
        validate_character_manifest_payload(payload)


def test_character_manifest_binding_rejects_a_different_source(
    runtime_manifest: RuntimeManifest,
) -> None:
    projected = build_character_manifest(runtime_manifest)
    changed = replace(runtime_manifest, stats={"seed": 2})

    with pytest.raises(ManifestError, match="bound to a different runtime manifest"):
        validate_character_manifest_binding(projected, changed)


def test_resolved_paths_include_the_character_manifest(
    runtime_config: GameConfig,
) -> None:
    paths = runtime_config.resolved_paths()

    assert paths["character_manifest_path"] == (
        paths["report_dir"] / "character_manifest.json"
    )
    assert paths["character_manifest_path"] == Path(
        runtime_config.to_dict()["character_manifest_path"]
    )
