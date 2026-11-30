"""Verification of runtime manifests before review, apply, and publication."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from ...utility.immutability import JsonValue
from ..config import GameConfig
from ..errors import ManifestError, VerificationError
from ..recipes import rendered_declaration_text
from ..render.guards import normalize_source_path
from ..render.hashes import memoized_sha256_file, sha256_bytes
from ..runtime_manifest.schema import RecipeRecord, RuntimeManifest, canonical_hash
from ..runtime_manifest.validate import validate_runtime_manifest
from .validation_receipt import (
    manifest_probe_inputs,
    probe_inputs_fingerprint_from_contract,
    receipt_is_current,
)


def _resolve_asset(root: Path, relative: str) -> Path | None:
    """Resolve one game-relative asset, including extracted archive copies."""

    resolved_root = root.resolve()
    for candidate in (root / relative, root / "archive" / relative):
        try:
            resolved = candidate.resolve()
            resolved.relative_to(resolved_root)
        except (OSError, ValueError):
            continue
        if resolved.is_file():
            return resolved
    return None


@dataclass(frozen=True)
class VerificationResult:
    """The outcome of one manifest verification pass."""

    manifest: RuntimeManifest
    ok: bool
    diagnostics: tuple[str, ...]
    checks: Mapping[str, JsonValue]
    advisories: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, JsonValue]:
        """Return a report-friendly representation."""
        return {
            "ok": self.ok,
            "diagnostics": tuple(self.diagnostics),
            "checks": dict(self.checks),
            "advisories": tuple(self.advisories),
        }


def verify_runtime_manifest(
    manifest: RuntimeManifest,
    config: GameConfig,
    *,
    expected_probe_inputs: Mapping[str, JsonValue] | None = None,
    raise_on_error: bool = False,
) -> VerificationResult:
    """Verify source bindings, proofs, hashes, and declaration constraints.

    Non-fatal drift is reported in ``advisories`` and does not affect ``ok``.
    """
    diagnostics: list[str] = []
    advisories: list[str] = []
    checks: dict[str, JsonValue] = {}
    recipes_by_id: dict[str, RecipeRecord] = {}
    for recipe in manifest.recipes:
        recipes_by_id.setdefault(recipe.recipe_id, recipe)

    try:
        validate_runtime_manifest(manifest)
        checks["manifest"] = True
    except (ManifestError, TypeError, ValueError) as exc:
        checks["manifest"] = False
        diagnostics.append(f"manifest validation failed: {exc}")

    active = set(config.active_script_set)
    manifest_scripts = set(manifest.game.active_script_set)
    if active != manifest_scripts:
        advisories.append(
            "active script set differs from configuration: "
            f"missing={sorted(active - manifest_scripts)!r} "
            f"extra={sorted(manifest_scripts - active)!r}"
        )
    checks["active_script_set"] = active == manifest_scripts

    contract = (
        manifest_probe_inputs(config)
        if expected_probe_inputs is None
        else dict(expected_probe_inputs)
    )
    actual_probe_inputs = dict(manifest.probe_inputs)
    checks["probe_inputs"] = actual_probe_inputs == contract
    if not checks["probe_inputs"]:
        diagnostics.append(
            "manifest probe inputs are stale: "
            f"fingerprint={actual_probe_inputs.get('fingerprint')!r} "
            f"expected={contract['fingerprint']!r} "
            f"assets_fingerprint={actual_probe_inputs.get('assets_fingerprint')!r} "
            f"expected={contract['assets_fingerprint']!r}"
        )

    script_mismatches: list[str] = []
    for relative in sorted(active):
        path = config.game_root / Path(*relative.split("/"))
        expected = manifest.game.script_hashes.get(relative)
        if not path.is_file():
            script_mismatches.append(f"{relative}: missing")
            continue
        actual = memoized_sha256_file(path)
        if expected != actual:
            script_mismatches.append(f"{relative}: {expected!r} != {actual}")
    for relative in sorted(set(manifest.game.script_hashes) - active):
        script_mismatches.append(f"{relative}: not in the active script set")
    checks["script_hashes"] = not script_mismatches
    diagnostics.extend(f"script hash mismatch: {item}" for item in script_mismatches)

    asset_mismatches: list[str] = []
    for relative, expected in sorted(manifest.game.asset_hashes.items()):
        asset_path = _resolve_asset(config.game_root, relative)
        if asset_path is None:
            asset_mismatches.append(f"{relative}: missing")
            continue
        actual = memoized_sha256_file(asset_path)
        if expected != actual:
            asset_mismatches.append(f"{relative}: {expected!r} != {actual}")
    checks["asset_hashes"] = not asset_mismatches
    diagnostics.extend(f"asset hash mismatch: {item}" for item in asset_mismatches)

    # Missing source assets demote their candidates to unproven during probe
    # enrichment and are reported in review.  Only proofs backing proven
    # candidates may require a source hash; unproven proofs are diagnostic
    # evidence and must not abort publication.
    proven_proof_ids = {
        candidate.proof_id
        for candidate in manifest.candidates
        if candidate.proven and candidate.proof_id
    }
    # Runtime paths can contain duplicate separators (``dir//file.png``).
    # Asset hashes are stored in normalized portable form, so compare both
    # sides through the same normalizer before flagging mismatches.
    hashed_sources: set[str] = set()
    for source in manifest.game.asset_hashes:
        try:
            hashed_sources.add(normalize_source_path(source))
        except ValueError:
            continue
    proof_sources: set[str] = set()
    for proof in manifest.proofs:
        if proof.proof_id not in proven_proof_ids:
            continue
        for source in proof.selected_sources:
            try:
                proof_sources.add(normalize_source_path(source))
            except ValueError:
                continue
    unhashed_proof_sources = sorted(proof_sources - hashed_sources)
    checks["proof_sources"] = not unhashed_proof_sources
    diagnostics.extend(
        f"proof source is not hashed: {source}" for source in unhashed_proof_sources
    )

    source_hash_mismatches: list[str] = []
    for recipe in manifest.recipes:
        for source, expected in recipe.source_hashes.items():
            recorded = manifest.game.asset_hashes.get(source)
            if recorded != expected:
                source_hash_mismatches.append(
                    f"{recipe.recipe_id}: {source} {expected!r} != {recorded!r}"
                )
    checks["recipe_source_hashes"] = not source_hash_mismatches
    diagnostics.extend(
        f"recipe source hash mismatch: {item}" for item in source_hash_mismatches
    )

    invalid_recipes: list[str] = []
    for recipe in manifest.recipes:
        if recipe.renderer == "pillow":
            if recipe.guards.get("pillow_exact") is not True:
                invalid_recipes.append(
                    f"{recipe.recipe_id}: pillow_exact guard is not true"
                )
            if config.strict_proofs and recipe.pixel_hash is None:
                invalid_recipes.append(f"{recipe.recipe_id}: missing decoded pixel hash")
            if config.renderer_policy == "unresolved-only":
                invalid_recipes.append(
                    f"{recipe.recipe_id}: pillow recipe violates render policy"
                )
        if recipe.renderer == "renpy" and recipe.pixel_hash is None:
            invalid_recipes.append(f"{recipe.recipe_id}: Ren'Py proof has no pixel hash")
    checks["recipes"] = not invalid_recipes
    diagnostics.extend(f"invalid recipe: {item}" for item in invalid_recipes)

    # A recipe that publishes the runtime's own bytes must name the artifact
    # it publishes, and the artifact must still hash to the recorded value.
    artifact_mismatches: list[str] = []
    for recipe in manifest.recipes:
        if recipe.renderer != "renpy":
            continue
        relative_value = recipe.guards.get("proof_artifact")
        expected_value = recipe.guards.get("proof_sha256")
        relative = relative_value if isinstance(relative_value, str) else ""
        expected = expected_value if isinstance(expected_value, str) else ""
        if not relative:
            artifact_mismatches.append(
                f"{recipe.recipe_id}: recipe names no runtime proof artifact"
            )
            continue
        if not expected:
            artifact_mismatches.append(
                f"{recipe.recipe_id}: recipe has no runtime proof hash"
            )
            continue
        artifact = config.game_root / Path(*relative.split("/"))
        if not artifact.is_file():
            artifact_mismatches.append(
                f"{recipe.recipe_id}: runtime proof artifact is missing: {relative}"
            )
            continue
        actual = memoized_sha256_file(artifact)
        if actual != expected:
            artifact_mismatches.append(
                f"{recipe.recipe_id}: runtime proof artifact hash mismatch"
            )
    checks["proof_artifacts"] = not artifact_mismatches
    diagnostics.extend(
        f"invalid runtime proof artifact: {item}" for item in artifact_mismatches
    )

    bad_declarations = [
        rewrite.statement_id
        for rewrite in manifest.rewrites
        if "composite_id" in rewrite.attributes
    ]
    checks["declarations"] = not bad_declarations
    diagnostics.extend(
        f"rewrite adds the forbidden composite_id attribute: {item}"
        for item in bad_declarations
    )

    declaration_hashes: dict[str, str] = {}
    for recipe in manifest.recipes:
        if recipe.renderer not in {"pillow", "renpy"} or not recipe.declaration_name:
            continue
        declaration = rendered_declaration_text(recipe, manifest).encode("utf-8")
        expected = sha256_bytes(declaration)
        declaration_hashes[recipe.recipe_id] = expected
        recorded_value = recipe.guards.get("declaration_hash")
        recorded = recorded_value if isinstance(recorded_value, str) else None
        if recorded != expected:
            invalid_recipes.append(
                f"{recipe.recipe_id}: declaration hash {recorded!r} != {expected!r}"
            )
        if "composite_id" in recipe.declaration_name.casefold():
            invalid_recipes.append(
                f"{recipe.recipe_id}: declaration name uses composite_id"
            )
    checks["recipes"] = not invalid_recipes
    diagnostics.extend(f"invalid recipe: {item}" for item in invalid_recipes)

    for rewrite in manifest.rewrites:
        expected_recipe = recipes_by_id.get(rewrite.recipe_id)
        expected_name = (
            expected_recipe.declaration_name if expected_recipe is not None else ""
        )
        if rewrite.declaration_name != expected_name:
            bad_declarations.append(
                f"{rewrite.statement_id}: declaration name does not match its recipe"
            )
        expected_hash = declaration_hashes.get(rewrite.recipe_id)
        if expected_hash is not None and rewrite.declaration_hash != expected_hash:
            bad_declarations.append(
                f"{rewrite.statement_id}: declaration hash does not match its recipe"
            )
    checks["declarations"] = not bad_declarations
    diagnostics.extend(f"invalid declaration: {item}" for item in bad_declarations)

    checks["determinism"] = bool(manifest.determinism)
    if not manifest.determinism:
        diagnostics.append("manifest has no determinism context")
    recorded_validation_mode = manifest.determinism.get("validation_mode")
    guard_validation_mode = manifest.guards.get("validation_mode")
    checks["validation_mode"] = (
        recorded_validation_mode == config.validation_mode
        and guard_validation_mode == config.validation_mode
    )
    if not checks["validation_mode"]:
        diagnostics.append(
            "manifest validation mode does not match the configured mode"
        )

    renderer_mode = manifest.guards.get("renderer_mode")
    capabilities = manifest.runtime.capabilities
    guard_started = manifest.guards.get("renderer_started")
    cap_started = capabilities.get("renderer_started")
    cap_prepared = capabilities.get("renderer_prepared")
    cap_mode = capabilities.get("renderer_mode")
    if renderer_mode is None and cap_mode is None:
        # Older manifests predate the resolution-only contract.
        checks["renderer_mode"] = True
    else:
        started_state = guard_started is True and cap_started is True
        expected_started = renderer_mode == "proof"
        retained_proofs = (
            tuple(
                proof.proof_id
                for proof in manifest.proofs
                if proof.pixel_hash is not None
                or proof.proof_image is not None
                or proof.proof_sha256 is not None
            )
            if renderer_mode == "resolution_only"
            else ()
        )
        checks["renderer_mode"] = (
            renderer_mode in ("proof", "resolution_only")
            and cap_mode == renderer_mode
            and cap_prepared is True
            and started_state == expected_started
            and not retained_proofs
        )
        if not checks["renderer_mode"]:
            diagnostics.append(
                "renderer mode and capabilities disagree: "
                f"guards={renderer_mode!r}/{guard_started!r} "
                f"capabilities={cap_mode!r}/{cap_started!r}/{cap_prepared!r} "
                f"proof_artifacts={list(retained_proofs)!r}"
            )

    receipt = manifest.guards.get("condition_switch_validation")
    if isinstance(receipt, Mapping):
        accepted = receipt.get("accepted") is True
        current = receipt_is_current(
            receipt, probe_inputs_fingerprint_from_contract(contract)
        )
        checks["validation_receipt"] = not accepted or current
        if accepted and not current:
            diagnostics.append(
                "accepted condition switch validation receipt is stale or incomplete"
            )
    else:
        checks["validation_receipt"] = False
        diagnostics.append("manifest has no condition switch validation receipt")

    identity_mismatches = [
        recipe.recipe_id
        for recipe in manifest.recipes
        if recipe.visual_hash
        != canonical_hash(
            {
                "size": tuple(recipe.size),
                "layers": tuple(layer.to_dict() for layer in recipe.layers),
            }
        )
    ]
    checks["recipe_identity"] = not identity_mismatches
    diagnostics.extend(
        f"recipe visual identity mismatch: {item}" for item in identity_mismatches
    )

    ok = not diagnostics
    result = VerificationResult(
        manifest=manifest,
        ok=ok,
        diagnostics=tuple(diagnostics),
        checks=cast(dict[str, JsonValue], checks),
        advisories=tuple(advisories),
    )
    if raise_on_error and not ok:
        raise VerificationError(
            "runtime manifest verification failed:\n" + "\n".join(diagnostics)
        )
    return result
