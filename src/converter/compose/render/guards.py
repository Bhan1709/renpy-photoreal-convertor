"""Per-recipe renderer guards for the guarded Pillow fast path."""

from __future__ import annotations

from collections.abc import Mapping
from collections.abc import Set as AbstractSet

from ...utility.immutability import JsonValue, freeze_mapping
from ...utility.safe_paths import safe_relative_path
from ..runtime_manifest.schema import ProofRecord, RecipeRecord, RuntimeManifest


def normalize_source_path(value: str, *, field_name: str = "source") -> str:
    """Normalize one manifest source path to a safe portable relative path."""

    raw = value.replace("\\", "/").strip()
    for prefix in ("game/", "../game/"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :]
            break
    return safe_relative_path(raw, field_name=field_name).as_posix()


def normalized_hash_keys(mapping: Mapping[str, str]) -> set[str]:
    """Normalize asset-hash keys once instead of once per recipe."""

    keys: set[str] = set()
    for key in mapping:
        try:
            keys.add(normalize_source_path(key))
        except ValueError:
            continue
    return keys


_hash_keys = normalized_hash_keys


def evaluate_guards(
    recipe: RecipeRecord,
    manifest: RuntimeManifest,
    policy: str,
    strict_proofs: bool,
    hash_keys: AbstractSet[str] | None = None,
    proof_pixel_ids: AbstractSet[str] | None = None,
    proofs_by_id: Mapping[str, ProofRecord] | None = None,
    validated_stacks: AbstractSet[str] | None = None,
) -> Mapping[str, JsonValue]:
    """Evaluate all renderer gates for one recipe against the manifest.

    ``hash_keys``, ``proof_pixel_ids``, and ``proofs_by_id`` are optional
    precomputed projections of the manifest.  Recipe building has thousands of
    stack groups, so it normalizes those projections once and passes them to
    every guard call.  ``validated_stacks`` contains stack hashes covered by a
    current accepted validation receipt; optimized runs use it as proof that a
    resolved ``ConditionSwitch`` stack was host-verified in an earlier validate
    run.
    """

    reasons = list(recipe.diagnostics)
    source_guards = recipe.guards
    proof_ids = frozenset(recipe.proof_ids)
    hashes = normalized_hash_keys(manifest.game.asset_hashes) if hash_keys is None else hash_keys
    source_paths: list[str] = []
    for layer in recipe.layers:
        try:
            source_paths.append(normalize_source_path(layer.path))
        except ValueError as exc:
            reasons.append(f"unsafe recipe source {layer.path!r}: {exc}")

    source_hashes_valid = bool(source_paths) and all(
        path in hashes for path in source_paths
    )
    if not source_hashes_valid:
        reasons.append(f"recipe {recipe.recipe_id} has missing or mismatched source hashes")

    geometry_valid = (
        recipe.size[0] > 0
        and recipe.size[1] > 0
        and source_guards.get("canvas_known") is True
    )
    if not geometry_valid:
        reasons.append(f"recipe {recipe.recipe_id} fails geometry guards")

    def _integer(value: float) -> bool:
        return abs(value - round(value)) <= 1e-6

    proof_layer_sizes: dict[str, tuple[int, int]] = {}
    proof_records = (
        proofs_by_id.values() if proofs_by_id is not None else manifest.proofs
    )
    for proof in proof_records:
        if proof.proof_id not in proof_ids:
            continue
        for layer_id, size in proof.layer_sizes.items():
            proof_layer_sizes[layer_id] = size

    placement_valid = source_guards.get("placement_valid", True) is True
    if not placement_valid:
        reasons.append(
            f"recipe {recipe.recipe_id} has non-host-exact layer placement"
        )

    pillow_geometry_valid = (
        geometry_valid
        and source_guards.get("canvas_known") is True
        and placement_valid
    )
    for layer in recipe.layers:
        crop_valid = layer.crop is None or (
            len(layer.crop) == 4
            and layer.crop[2] > layer.crop[0]
            and layer.crop[3] > layer.crop[1]
        )
        fits_canvas = True
        layer_size = proof_layer_sizes.get(layer.layer_id or "")
        if layer_size is not None:
            if layer.crop is None:
                width = float(layer_size[0])
                height = float(layer_size[1])
            else:
                width = float(layer.crop[2] - layer.crop[0])
                height = float(layer.crop[3] - layer.crop[1])
            width *= layer.zoom
            height *= layer.zoom
            fits_canvas = (
                layer.pos[0] >= 0.0
                and layer.pos[1] >= 0.0
                and layer.pos[0] + width <= recipe.size[0]
                and layer.pos[1] + height <= recipe.size[1]
            )
        if not (
            _integer(layer.pos[0])
            and _integer(layer.pos[1])
            and crop_valid
            and fits_canvas
            and 0.0 <= layer.alpha <= 1.0
            and layer.zoom > 0
            and _integer(layer.zoom)
            and layer.matrixcolor is None
            and layer.blend in (None, "normal")
        ):
            pillow_geometry_valid = False
            break
    if not pillow_geometry_valid:
        reasons.append(
            f"recipe {recipe.recipe_id} is not a host-composable static stack"
        )

    timing_valid = source_guards.get("no_animations") is True
    if not timing_valid:
        reasons.append(f"recipe {recipe.recipe_id} has timing-dependent sources")

    interaction_valid = source_guards.get("interaction_valid", True) is True and (
        source_guards.get("no_interaction", True) is True
    )
    if not interaction_valid:
        reasons.append(f"recipe {recipe.recipe_id} depends on interaction state")

    host_capable = source_guards.get("host_capable") is True
    condition_switch_resolved = (
        source_guards.get("condition_switch_resolved") is True
    )
    if proof_pixel_ids is None:
        proof_pixels = tuple(
            proof
            for proof in manifest.proofs
            if proof.proof_id in proof_ids and proof.pixel_hash is not None
        )
        has_proof_pixels = bool(proof_pixels)
    else:
        has_proof_pixels = bool(proof_ids & proof_pixel_ids)
    pixel_proven = recipe.pixel_hash is not None or has_proof_pixels
    receipt_validated = (
        validated_stacks is not None
        and condition_switch_resolved
        and bool(recipe.stack_hash)
        and recipe.stack_hash in validated_stacks
        and recipe.pixel_hash is None
    )
    if receipt_validated:
        reasons.append(
            f"recipe {recipe.recipe_id} is covered by an accepted validation receipt"
        )
    # Under the capability policy a host-composable stack is proven by the
    # runtime-resolved stack plus validated source hashes; the host renders
    # its own pixels, so the probe skips the expensive runtime pixel proof.
    # A resolved ConditionSwitch has no standalone host-capable shortcut, so
    # its skipped proof is trusted only when the receipt covers this exact
    # content hash.
    host_pixel_proven = pixel_proven or receipt_validated or (
        policy == "capability"
        and host_capable
        and not condition_switch_resolved
        and source_hashes_valid
        and pillow_geometry_valid
        and timing_valid
        and interaction_valid
    )
    if strict_proofs and not host_pixel_proven:
        reasons.append(f"recipe {recipe.recipe_id} lacks a decoded pixel proof")

    selection_resolved = source_guards.get("selection_resolved", True) is True
    if not selection_resolved:
        reasons.append(f"recipe {recipe.recipe_id} has an unresolved layer selection")
    conditions_agree = source_guards.get("conditions_agree", True) is not False
    if not conditions_agree:
        reasons.append(f"recipe {recipe.recipe_id} contradicts the runtime selection")

    pillow_candidate = (
        host_capable
        and placement_valid
        and source_hashes_valid
        and pillow_geometry_valid
        and timing_valid
        and interaction_valid
        and host_pixel_proven
    )
    pillow_exact = pillow_candidate and (not strict_proofs or host_pixel_proven)
    if not pillow_exact:
        reasons.append(f"recipe {recipe.recipe_id} is not proven pillow-exact")

    hard_unsupported = (
        source_guards.get("pixel_conflict") is True
        or any(
            marker in diagnostic.casefold()
            for diagnostic in recipe.diagnostics
            for marker in ("unsupported", "forbidden")
        )
    )
    proof_artifact = source_guards.get("proof_artifact")
    proof_sha256 = source_guards.get("proof_sha256")
    artifact_bound = (
        isinstance(proof_artifact, str)
        and bool(proof_artifact)
        and isinstance(proof_sha256, str)
        and bool(proof_sha256)
    )
    if not artifact_bound:
        reasons.append(f"recipe {recipe.recipe_id} has no runtime proof artifact")
    complex_tier = source_guards.get("host_capable") is not True
    # Tier 2 publishes the runtime's own proof bytes, so a transform/ATL stack
    # is safe once the artifact is bound even when static timing guards fail.
    renpy_timing_valid = timing_valid or (
        complex_tier and artifact_bound and pixel_proven
    )
    renpy_safe = (
        pixel_proven
        and source_hashes_valid
        and geometry_valid
        and renpy_timing_valid
        and interaction_valid
        and selection_resolved
        and conditions_agree
        and artifact_bound
        and not hard_unsupported
    )

    if policy == "unresolved-only":
        renderer: str = "unresolved"
        reasons.append(f"renderer policy {policy!r} disables proven renderers")
    elif policy == "renpy-only":
        renderer = "renpy" if renpy_safe else "unresolved"
        if renderer == "unresolved":
            reasons.append(
                f"recipe {recipe.recipe_id} cannot use renpy with unresolved guards"
            )
    elif policy == "capability":
        # One deterministic router: Tier 1 handles every static raster stack
        # the runtime resolved; Tier 2 is reserved for transforms, shaders,
        # movies, text, and other displayables the host cannot reproduce.
        if pillow_exact:
            renderer = "pillow"
            reasons.append(
                f"recipe {recipe.recipe_id} is a unique static stack and uses the host tier"
            )
        elif renpy_safe:
            renderer = "renpy"
            reasons.append(
                f"recipe {recipe.recipe_id} is guarded out of the host tier; "
                "the targeted Ren'Py tier is required"
            )
        else:
            renderer = "unresolved"
            reasons.append(
                f"recipe {recipe.recipe_id} has unsupported guards and stays a passthrough"
            )
    else:
        renderer = "unresolved"
        reasons.append(f"unknown renderer policy {policy!r}")

    guards: dict[str, JsonValue] = {
        "pillow_exact": pillow_exact,
        "host_capable": host_capable,
        "placement_valid": placement_valid,
        "condition_switch_resolved": condition_switch_resolved,
        "condition_switch_receipt_validated": receipt_validated,
        "reasons": tuple(reasons),
        "renderer": renderer,
        "source_hashes_valid": source_hashes_valid,
        "geometry_valid": geometry_valid,
        "pillow_geometry_valid": pillow_geometry_valid,
        "timing_valid": timing_valid,
        "renpy_timing_valid": renpy_timing_valid,
        "interaction_valid": interaction_valid,
        "pixel_proven": pixel_proven,
        "selection_resolved": selection_resolved,
        "conditions_agree": conditions_agree,
        "artifact_bound": artifact_bound,
        "renpy_safe": renpy_safe,
        "proof_count": len(proof_ids),
        "policy": policy,
        "strict_proofs": strict_proofs,
        "source_paths": tuple(source_paths),
    }
    for key in (
        "output_image",
        "declaration_hash",
        "proof_artifact",
        "proof_sha256",
        "source_size",
        "declaration_projection",
        "declaration_projection_disambiguated",
    ):
        if key in source_guards:
            guards[key] = source_guards[key]
    return freeze_mapping(guards)


__all__ = [
    "evaluate_guards",
    "normalize_source_path",
    "normalized_hash_keys",
]
