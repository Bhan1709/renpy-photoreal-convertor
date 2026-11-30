"""Shared fixtures for the runtime-backed compose contract tests."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from converter.compose.compose_pass.validation_receipt import manifest_probe_inputs
from converter.compose.config import GameConfig
from converter.compose.recipes import rendered_declaration_text
from converter.compose.render.hashes import decoded_pixel_hash
from converter.compose.runtime_manifest.schema import (
    CandidateRecord,
    CharacterAliasRecord,
    CharacterRecord,
    GameInfo,
    ImageDefinition,
    LayerDefinition,
    ProofRecord,
    RecipeLayer,
    RecipeRecord,
    RewriteRecord,
    RuntimeInfo,
    RuntimeManifest,
    SpeakerObservationRecord,
    UsageRecord,
)

ManifestFactory = Callable[..., RuntimeManifest]

PROOF_IMAGE = "runtime-proofs/proof-1.png"
"""Game-root-relative path of the runtime proof artifact in the fixture."""


def digest(value: bytes) -> str:
    """Return the SHA-256 used by the runtime manifest contract."""

    return hashlib.sha256(value).hexdigest()


def proof_pixel_hash(game_root: Path, proof_image: str = PROOF_IMAGE) -> str:
    """Return the decoded pixel hash of one fixture proof artifact."""

    artifact = game_root / Path(*proof_image.split("/"))
    with Image.open(artifact) as opened:
        return decoded_pixel_hash(opened)


def _manifest(
    *,
    script_hash: str,
    asset_hash: str,
    pixel_hash: str | None = None,
    game_root: Path | None = None,
    proof_image: str | None = None,
    recipe_pixel_hash: str | None = None,
    image_name: str = "hero",
    attributes: tuple[str, ...] = ("smile",),
    declaration_name: str = "hero smile",
    renderer: str = "pillow",
    guards: dict[str, Any] | None = None,
    rewrites: tuple[RewriteRecord, ...] | None = None,
    probe_inputs: dict[str, str] | None = None,
) -> RuntimeManifest:
    proof_id = "proof-1"
    usage_id = "usage-1"
    recipe_id = digest(b"recipe-1")
    proof_sha256 = None
    if game_root is not None:
        proof_image = proof_image or PROOF_IMAGE
        if pixel_hash is None:
            pixel_hash = proof_pixel_hash(game_root, proof_image)
        proof_sha256 = digest(
            (game_root / Path(*proof_image.split("/"))).read_bytes()
        )
    pixel_hash = pixel_hash or digest(b"pixels")
    effective_guards = {
        "pillow_exact": True,
        "host_capable": True,
        "source_hashes_valid": True,
        "geometry_valid": True,
        "timing_valid": True,
        "interaction_valid": True,
        "output_image": f"recipes/{recipe_id}.png",
        "declaration_hash": "",
    }
    if guards is not None:
        effective_guards.update(guards)
    record_rewrites = (
        (
            RewriteRecord(
                statement_id=usage_id,
                image_name=image_name,
                declaration_name=declaration_name,
                recipe_id=recipe_id,
                source_script="script.rpy",
                source_line=1,
                attributes=attributes,
                guard="pillow_exact",
                declaration_hash="",
                character_ids=("hero",),
            ),
        )
        if rewrites is None
        else rewrites
    )
    manifest = RuntimeManifest(
        runtime=RuntimeInfo(
            version="8.3",
            executable="python",
        ),
        game=GameInfo(
            root="",
            game_dir="",
            script_hashes={"script.rpy": script_hash},
            asset_hashes={"chars/base.png": asset_hash},
            active_script_set=("script.rpy",),
        ),
        probe_inputs=dict(
            probe_inputs
            or {
                "fingerprint": digest(b"probe-validity"),
                "assets_fingerprint": digest(b"asset-inputs"),
            }
        ),
        determinism={
            "context_id": digest(b"context"),
            "validation_mode": "validate",
        },
        guards={
            "renderer_policy": "capability",
            "validation_mode": "validate",
            "condition_switch_validation": {
                "accepted": False,
                "validation_mode": "validate",
                "probe_inputs_fingerprint": digest(b"probe-inputs"),
                "validated_stack_hashes": (),
                "proof_backed_host_matches": 0,
                "mismatches": 0,
                "outcomes": {},
            },
        },
        images=(
            ImageDefinition(
                name=image_name,
                kind="layeredimage",
                identity=digest(b"image"),
                layers=(
                    LayerDefinition(
                        layer_id="body",
                        layer_type="image",
                        source="chars/base.png",
                        size=(2, 2),
                    ),
                ),
                asset_paths=("chars/base.png",),
            ),
        ),
        screens=(),
        characters=(
            CharacterRecord(
                character_id="hero",
                slug="hero",
                display_name="Hero",
                status="runtime",
                aliases=("Hero", "hero"),
                image_tags=("hero",),
                say_count=1,
                source_file="script.rpy",
                source_line=1,
                class_name="ADVCharacter",
                primary_alias="hero",
                provenance="runtime:fixture",
            ),
        ),
        character_aliases=(
            CharacterAliasRecord(
                alias="hero",
                alias_kind="store_variable",
                character_id="hero",
                confidence="runtime",
                source="store",
                script="script.rpy",
                line=1,
            ),
            CharacterAliasRecord(
                alias="hero",
                alias_kind="image_tag",
                character_id="hero",
                confidence="runtime",
                source="runtime",
                script="script.rpy",
                line=1,
            ),
            CharacterAliasRecord(
                alias="Hero",
                alias_kind="display_name",
                character_id="hero",
                confidence="runtime",
                source="runtime",
                script="script.rpy",
                line=1,
            ),
        ),
        speaker_observations=(
            SpeakerObservationRecord(
                alias="hero",
                count=1,
                script="script.rpy",
                line=1,
                resolution="character",
                matched_character_id="hero",
            ),
        ),
        usages=(
            UsageRecord(
                statement_id=usage_id,
                script="script.rpy",
                line=1,
                kind="show",
                image_name=image_name,
                attributes=attributes,
                compositor="layeredimage",
                proof_id=proof_id,
                character_ids=("hero",),
            ),
        ),
        candidates=(
            CandidateRecord(
                candidate_id="candidate-1",
                source="script.rpy:1",
                compositor="layeredimage",
                image_name=image_name,
                attributes=attributes,
                proof_id=proof_id,
                proven=True,
            ),
        ),
        proofs=(
            ProofRecord(
                proof_id=proof_id,
                candidate_id="candidate-1",
                compositor="layeredimage",
                image_name=image_name,
                attributes=attributes,
                selected_layer_ids=("body",),
                selected_sources=("chars/base.png",),
                displayable_identity=digest(b"displayable"),
                output_size=(2, 2),
                selection_resolved=True,
                stack_hash=digest(b"fixture-stack"),
                resolved_stack={
                    "canvas": [2, 2],
                    "host_capable": True,
                    "layers": [
                        {
                            "path": "chars/base.png",
                            "pos": [0.0, 0.0],
                            "crop": None,
                            "alpha": 1.0,
                            "zoom": 1.0,
                            "matrixcolor": None,
                            "blend": None,
                        }
                    ],
                },
                pixel_hash=pixel_hash,
                proof_image=proof_image,
                proof_sha256=proof_sha256,
            ),
        ),
        recipes=(
            RecipeRecord(
                recipe_id=recipe_id,
                renderer=renderer,  # type: ignore[arg-type]
                size=(2, 2),
                layers=(RecipeLayer(path="chars/base.png"),),
                compositor="layeredimage",
                image_name=image_name,
                declaration_name=declaration_name,
                usage_ids=(usage_id,),
                proof_ids=(proof_id,),
                source_hashes={"chars/base.png": asset_hash},
                guards=effective_guards,
                stack_hash=digest(b"fixture-stack"),
                character_ids=("hero",),
                pixel_hash=recipe_pixel_hash
                if recipe_pixel_hash is not None
                else pixel_hash,
            ),
        ),
        rewrites=record_rewrites,
        diagnostics=(),
        stats={},
    )
    manifest = RuntimeManifest.from_dict(manifest.to_dict())
    declaration_hash = digest(
        rendered_declaration_text(manifest.recipes[0]).encode("utf-8")
    )
    recipe = replace(
        manifest.recipes[0],
        guards={**manifest.recipes[0].guards, "declaration_hash": declaration_hash},
    )
    rewrite = replace(manifest.rewrites[0], declaration_hash=declaration_hash)
    return RuntimeManifest.from_dict(
        replace(manifest, recipes=(recipe,), rewrites=(rewrite,)).to_dict()
    )


@pytest.fixture
def runtime_manifest_factory(runtime_config: GameConfig) -> ManifestFactory:
    """Return a factory bound to the active fixture config's probe contract."""

    def factory(*args: Any, **kwargs: Any) -> RuntimeManifest:
        kwargs.setdefault("probe_inputs", dict(manifest_probe_inputs(runtime_config)))
        return _manifest(*args, **kwargs)

    return factory


@pytest.fixture
def runtime_config(tmp_path: Path) -> GameConfig:
    """Return a strict config with one editable script and one PNG asset."""

    game_root = tmp_path / "game"
    game_root.mkdir()
    script = game_root / "script.rpy"
    script.write_text(
        'layeredimage hero:\n    image body "chars/base.png"\n\n'
        "label start:\n    show hero smile\n",
        encoding="utf-8",
    )
    asset = game_root / "chars" / "base.png"
    asset.parent.mkdir()
    Image.new("RGBA", (2, 2), (10, 20, 30, 255)).save(asset)
    proof = game_root / Path(*PROOF_IMAGE.split("/"))
    proof.parent.mkdir(parents=True)
    Image.new("RGBA", (2, 2), (10, 20, 30, 255)).save(proof)
    runtime_base = tmp_path / "runtime"
    runtime_base.mkdir()
    executable = runtime_base / "python.exe"
    executable.write_bytes(b"runtime")
    return GameConfig(
        name="Fixture",
        game_root=game_root,
        runtime_base=runtime_base,
        runtime_executable=executable,
        active_script_set=("script.rpy",),
        determinism_profiles={"default": {"seed": 1}},
        output_dir=game_root / "composites",
        report_dir=game_root / "composites" / "reports",
    )


@pytest.fixture
def runtime_manifest(
    runtime_config: GameConfig,
    runtime_manifest_factory: ManifestFactory,
) -> RuntimeManifest:
    """Return a valid manifest bound to the fixture game files."""

    script_hash = digest((runtime_config.game_root / "script.rpy").read_bytes())
    asset_hash = digest((runtime_config.game_root / "chars" / "base.png").read_bytes())
    return runtime_manifest_factory(
        script_hash=script_hash,
        asset_hash=asset_hash,
        game_root=runtime_config.game_root,
    )


def with_manifest_changes(
    manifest: RuntimeManifest, **changes: Any
) -> RuntimeManifest:
    """Return a copy of a manifest with top-level replacements."""

    return replace(manifest, **changes)
