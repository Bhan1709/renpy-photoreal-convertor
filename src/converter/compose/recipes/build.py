"""Build canonical recipes and rewrites from a validated runtime manifest."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from PIL import Image

from ...utility.immutability import JsonValue, freeze_mapping, thaw_json
from ..compose_pass.validation_receipt import (
    probe_inputs_fingerprint_from_contract,
    receipt_is_current,
)
from ..declaration_projection import bindings_are_mutually_exclusive, common_projection
from ..errors import ResolutionError
from ..render.guards import evaluate_guards, normalize_source_path
from ..render.hashes import sha256_bytes
from ..render.pillow import resolve_source
from ..resolution import (
    ResolutionResult,
    resolve_expression,
    resolve_layered_proof,
    resolve_screen,
)
from ..resolution.layered import _parse_size
from ..runtime_manifest.schema import (
    Compositor,
    ImageDefinition,
    ProofRecord,
    RecipeLayer,
    RecipeRecord,
    Renderer,
    RewriteRecord,
    RuntimeManifest,
    UsageRecord,
    canonical_hash,
)
from .adoption import adoption_keys_for
from .merge import (
    MergeGroup,
    analyze_merge_groups,
    groups_from_manifest,
    plan_for_group,
)
from .normalize import (
    declaration_name_for,
    generated_image_relative,
    normalize_layers,
    recipe_id_for,
)
from .proxy import generated_declaration_text, rendered_declaration_text

_RENDERED_RENDERERS = frozenset({"pillow", "renpy"})


@dataclass(frozen=True)
class _StackGroup:
    layers: tuple[RecipeLayer, ...]
    size: tuple[int, int]
    compositor: Compositor
    image_name: str
    attributes: tuple[str, ...]
    proof_ids: tuple[str, ...]
    usage_ids: tuple[str, ...]
    character_ids: tuple[str, ...]
    guards: Mapping[str, JsonValue]
    diagnostics: tuple[str, ...]
    pixel_hash: str | None
    stack_hash: str
    renderer: Renderer


def _mutable_guards(value: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """Detach immutable guard mappings before records cross a process boundary."""

    return {key: cast(JsonValue, thaw_json(item)) for key, item in value.items()}


def _append_unique(values: tuple[str, ...], additions: tuple[str, ...]) -> tuple[str, ...]:
    result = list(values)
    for value in additions:
        if value not in result:
            result.append(value)
    return tuple(result)


def _reason_strings(value: JsonValue) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, tuple):
        return tuple(str(item) for item in value)
    return ()


def _declaration_projection(
    proof_ids: Sequence[str],
    proofs: Mapping[str, ProofRecord],
) -> dict[str, JsonValue]:
    """Return the store values every proof for one stack agrees on."""

    return common_projection(
        [proofs[item].store_projection for item in proof_ids if item in proofs]
    )


def _mark_declaration_conflicts(
    recipes: Sequence[RecipeRecord],
    diagnostics: list[str],
) -> tuple[RecipeRecord, ...]:
    """Fail closed unless one image name has exclusive runtime bindings."""

    by_name: dict[str, list[int]] = {}
    for index, recipe in enumerate(recipes):
        if recipe.renderer not in _RENDERED_RENDERERS or not recipe.declaration_name:
            continue
        by_name.setdefault(recipe.declaration_name, []).append(index)

    result = list(recipes)
    for name in sorted(by_name):
        indices = by_name[name]
        recipe_ids = {recipes[index].recipe_id for index in indices}
        if len(recipe_ids) < 2:
            continue
        projections = [
            result[index].guards.get("declaration_projection") for index in indices
        ]
        if bindings_are_mutually_exclusive(projections):
            for index in indices:
                recipe = result[index]
                result[index] = replace(
                    recipe,
                    guards={
                        **recipe.guards,
                        "declaration_projection_disambiguated": True,
                    },
                )
            continue
        diagnostics.append(
            f"generated declaration {name!r} is ambiguous across recipes "
            + ", ".join(sorted(recipe_ids))
            + "; runtime projections do not distinguish them"
        )
        for index in indices:
            recipe = result[index]
            result[index] = replace(
                recipe,
                renderer="unresolved",
                declaration_name="",
                guards={**recipe.guards, "renderer": "unresolved"},
            )
    return tuple(result)


def _proof_artifact_guards(
    proof: ProofRecord,
    game_root: Path,
    diagnostics: list[str],
) -> dict[str, JsonValue]:
    """Return the guards that bind one recipe to the runtime's own bytes.

    The runtime proof PNG is the ground truth for a composite.  The host
    publishes those exact bytes instead of re-deriving them, so the recipe
    records the artifact path and its byte hash.  A missing artifact is a
    hard failure: the recipe may not claim a runtime proof it cannot show.
    """

    if not proof.proof_image:
        return {}
    try:
        relative = normalize_source_path(proof.proof_image)
    except ValueError as exc:
        diagnostics.append(
            f"proof {proof.proof_id} has an unsafe proof image: {exc}"
        )
        return {}
    artifact = game_root / Path(*relative.split("/"))
    if not artifact.is_file():
        diagnostics.append(f"proof {proof.proof_id} proof artifact is unavailable")
        return {}
    # The probe hashes the PNG bytes while they are still in memory.  The
    # renderer re-reads the artifact and verifies this hash before using it,
    # so re-reading and re-hashing here would only duplicate multi-GB I/O.
    digest = proof.proof_sha256
    valid_digest = (
        digest is not None
        and len(digest) == 64
        and all(char in "0123456789abcdef" for char in digest)
    )
    if not valid_digest:
        try:
            digest = sha256_bytes(artifact.read_bytes())
        except OSError as exc:
            diagnostics.append(
                f"proof {proof.proof_id} proof artifact is unavailable: {exc}"
            )
            return {}
    return {
        "proof_artifact": relative,
        "proof_sha256": digest,
    }


def _build_rewrites(
    recipes: Sequence[RecipeRecord],
    usages: Mapping[str, UsageRecord],
    active_scripts: Mapping[str, str],
    diagnostics: list[str],
) -> list[RewriteRecord]:
    """Bind published declarations to active script usages only."""

    rewrites: list[RewriteRecord] = []
    for recipe in recipes:
        if recipe.renderer not in _RENDERED_RENDERERS or not recipe.declaration_name:
            continue
        for statement_id in recipe.usage_ids:
            usage = usages.get(statement_id)
            if usage is None:
                continue
            try:
                normalized_script = normalize_source_path(usage.script)
            except ValueError:
                continue
            available_script = active_scripts.get(normalized_script)
            if available_script is None:
                diagnostics.append(
                    f"usage {statement_id} is outside the active script set"
                )
                continue
            attributes = tuple(
                item
                for item in usage.attributes
                if "composite_id" not in item.casefold()
            )
            raw_hash = recipe.guards.get("declaration_hash", "")
            declaration_hash = raw_hash if isinstance(raw_hash, str) else ""
            rewrites.append(
                RewriteRecord(
                    statement_id=statement_id,
                    image_name=recipe.image_name,
                    declaration_name=recipe.declaration_name,
                    recipe_id=recipe.recipe_id,
                    source_script=available_script,
                    source_line=usage.line,
                    attributes=attributes,
                    guard="pillow_exact" if recipe.renderer == "pillow" else "renpy_proof",
                    kind="override",
                    declaration_hash=declaration_hash,
                    character_ids=recipe.character_ids,
                    metadata={
                        "proof_ids": recipe.proof_ids,
                        "renderer": recipe.renderer,
                    },
                )
            )
    return rewrites


def _number(value: JsonValue, default: float) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def _merge_groups_from_manifest(
    manifest: RuntimeManifest,
    published: Mapping[str, RecipeRecord],
) -> tuple[MergeGroup, ...]:
    """Return the merge groups recorded in a previous manifest."""

    return groups_from_manifest(manifest, published)


def _asset_opacity(game_root: str | Path, path: str) -> str:
    """Return ``"opaque"``, ``"transparent"``, or ``"unreadable"`` for one asset.

    A merged overlay composite draws its members into one canvas.  When the
    bottom member is fully opaque, that canvas holds exactly the pixels the
    runtime drew when it stacked the members as separate sprites.  A
    transparent bottom member would blend the upper member against the raw
    bottom member instead of against the background, so such a group is not
    merged.
    """

    source = resolve_source(Path(game_root).resolve(), path)
    if source is None:
        return "unreadable"
    try:
        with Image.open(source) as opened:
            if opened.mode == "RGB":
                return "opaque"
            if opened.mode != "RGBA":
                return "transparent"
            alpha = opened.getchannel("A")
            return "opaque" if alpha.getextrema() == (255, 255) else "transparent"
    except (OSError, ValueError):
        return "unreadable"


def _merge_usage(group: MergeGroup, image_name: str) -> UsageRecord | None:
    """Return the synthetic usage that binds one merged group.

    A merged composite has no runtime proof of its own, so it needs a usage
    to bind its declaration to.  The usage names the first statement of the
    group: that statement is the one the merged show replaces.
    """

    for block in group.shows:
        if not block:
            continue
        statement = block[0]
        return UsageRecord(
            statement_id=f"merge-{group.group_id}",
            script=statement.script,
            line=statement.line,
            kind="show",
            image_name=image_name,
            compositor="expression",
        )
    return None


def _merged_recipes(
    recipes: Sequence[RecipeRecord],
    manifest: RuntimeManifest,
    *,
    game_root: str | Path,
    output_dir: str | Path,
    suffix: str,
    character_slugs: Mapping[str, str],
    asset_hashes: Mapping[str, str],
    diagnostics: list[str],
    policy: str,
    strict_proofs: bool,
    hash_keys: frozenset[str],
    proof_pixel_ids: frozenset[str],
    proofs: Mapping[str, ProofRecord],
    validated_stacks: frozenset[str],
) -> tuple[tuple[RecipeRecord, ...], frozenset[str], tuple[UsageRecord, ...]]:
    """Return one merged composite for every mergeable overlay group.

    A merged composite carries the layers of every member of the group in
    show order, so the host renders one image where the game used to stack
    several.  The merged stack has no runtime proof of its own: the host
    composites the same manifest-proven assets the runtime resolved, so the
    stack is host-capable by construction.  The guards are evaluated exactly
    like the guards of an ordinary recipe, so the capability policy decides
    whether the merged stack may be published at all.

    The second return value holds the recipe IDs of the members.  A member is
    only ever shown inside its merged group, so its own composite is not
    rendered any more.  The third return value holds the synthetic usages
    that bind the merged declarations to their statements.
    """

    published = {
        recipe.image_name: recipe
        for recipe in recipes
        if recipe.renderer in _RENDERED_RENDERERS and recipe.declaration_name
    }
    groups = _merge_groups_from_manifest(manifest, published)
    if not groups:
        groups = analyze_merge_groups(
            manifest.game.active_script_set,
            game_root,
            published,
        )
    merged: list[RecipeRecord] = []
    merge_usages: list[UsageRecord] = []
    suppressed: set[str] = set()
    for group in groups:
        members = [published.get(path) for path in group.paths]
        if any(member is None for member in members):
            continue
        member_recipes = [member for member in members if member is not None]
        opacity = _asset_opacity(game_root, group.paths[0])
        if opacity != "opaque":
            reason = (
                "has no readable bottom overlay"
                if opacity == "unreadable"
                else "has a transparent bottom overlay"
            )
            diagnostics.append(
                f"merge group {group.group_id} {reason} and stays unmerged"
            )
            continue
        sizes = {member.size for member in member_recipes}
        if len(sizes) != 1:
            diagnostics.append(
                f"merge group {group.group_id} has members with different canvases"
            )
            continue
        layers = tuple(
            layer for member in member_recipes for layer in member.layers
        )
        if not layers:
            continue
        size = member_recipes[0].size
        usage_id = f"merge-{group.group_id}"
        image_name = f"composites/merged/{group.group_id}"
        usage = _merge_usage(group, image_name)
        if usage is None:
            diagnostics.append(
                f"merge group {group.group_id} has no show statement and stays unmerged"
            )
            continue
        try:
            recipe_id = recipe_id_for(layers, size, "pillow", (), (usage_id,))
        except ResolutionError as exc:
            diagnostics.append(f"merge group {group.group_id} has no identity: {exc}")
            continue
        source_paths = tuple(layer.path for layer in layers)
        preliminary = RecipeRecord(
            recipe_id=recipe_id,
            renderer="pillow",
            size=size,
            layers=layers,
            compositor="expression",
            image_name=image_name,
            declaration_name=group.merged_key,
            usage_ids=(usage_id,),
            proof_ids=(),
            source_hashes=_normalized_source_hashes(asset_hashes, layers),
            guards={
                "canvas_known": True,
                "host_capable": True,
                "placement_valid": True,
                "no_animations": True,
                "interaction_valid": True,
                "selection_resolved": True,
                "condition_switch_resolved": False,
                "output_image": generated_image_relative(
                    recipe_id,
                    output_dir,
                    game_root,
                    suffix=suffix,
                    source_paths=source_paths,
                    image_name="merged",
                    character_ids=(),
                    character_slugs=character_slugs,
                ),
                "declaration_hash": "",
                "declaration_projection": {},
            },
            stack_hash=canonical_hash(
                {
                    "merge": group.group_id,
                    "layers": [layer.to_dict() for layer in layers],
                    "size": list(size),
                }
            ),
        )
        evaluated = evaluate_guards(
            preliminary,
            manifest,
            policy,
            strict_proofs,
            hash_keys,
            proof_pixel_ids,
            proofs_by_id=proofs,
            validated_stacks=validated_stacks,
        )
        renderer_value = evaluated.get("renderer")
        if renderer_value != "pillow":
            diagnostics.append(
                f"merge group {group.group_id} stays unmerged: the merged stack "
                "is not host-exact"
            )
            diagnostics.extend(_reason_strings(evaluated.get("reasons", ())))
            continue
        guards = _mutable_guards(evaluated)
        # The merge-specific guards describe the group, not the render, so
        # they are restored after the guard evaluation replaced the mapping.
        guards.update(
            {
                "merged_stack": True,
                "fallback_image": group.fallback_path,
                "merge_members": tuple(group.paths),
                "merge_plan": plan_for_group(group),
                # The runtime stacked the members as separate sprites, so the
                # merged raster has to use the same pygame blit arithmetic.
                "blend_policy": "proof_exact",
            }
        )
        recipe = RecipeRecord(
            recipe_id=recipe_id,
            renderer="pillow",
            size=size,
            layers=layers,
            compositor="expression",
            image_name=image_name,
            declaration_name=group.merged_key,
            usage_ids=(usage_id,),
            proof_ids=(),
            source_hashes=preliminary.source_hashes,
            guards=guards,
            stack_hash=preliminary.stack_hash,
            character_ids=(),
            diagnostics=_append_unique(
                (), _reason_strings(guards.get("reasons", ()))
            ),
        )
        merged.append(recipe)
        merge_usages.append(usage)
        suppressed.update(member.recipe_id for member in member_recipes)
    return tuple(merged), frozenset(suppressed), tuple(merge_usages)


def _layers_from_proof(proof: ProofRecord, image_name: str) -> tuple[RecipeLayer, ...]:
    """Return the resolved static stack, not a guessed origin-only stack."""

    resolved_layers = proof.resolved_stack.get("layers")
    if isinstance(resolved_layers, (list, tuple)) and resolved_layers:
        layers: list[RecipeLayer] = []
        for index, raw in enumerate(resolved_layers):
            if not isinstance(raw, Mapping):
                raise ResolutionError("resolved stack layer is not an object")
            source = raw.get("path")
            if not isinstance(source, str) or not source:
                raise ResolutionError("resolved stack layer has no source path")
            pos = raw.get("pos", [0.0, 0.0])
            if not isinstance(pos, (list, tuple)) or len(pos) != 2:
                raise ResolutionError("resolved stack layer has an invalid position")
            crop = raw.get("crop")
            if crop is not None and (
                not isinstance(crop, (list, tuple)) or len(crop) != 4
            ):
                raise ResolutionError("resolved stack layer has an invalid crop")
            layer_id = (
                proof.selected_layer_ids[index]
                if index < len(proof.selected_layer_ids)
                else None
            )
            raw_blend = raw.get("blend")
            blend = raw_blend if isinstance(raw_blend, str) else None
            raw_matrixcolor = raw.get("matrixcolor")
            matrixcolor = (
                raw_matrixcolor if isinstance(raw_matrixcolor, str) else None
            )
            layers.append(
                RecipeLayer(
                    path=source,
                    pos=(_number(pos[0], 0.0), _number(pos[1], 0.0)),
                    crop=tuple(int(item) for item in crop) if crop is not None else None,  # type: ignore[arg-type]
                    alpha=_number(raw.get("alpha"), 1.0),
                    zoom=_number(raw.get("zoom"), 1.0),
                    matrixcolor=matrixcolor,
                    blend=blend,
                    image_id=image_name,
                    layer_id=layer_id,
                )
            )
        return normalize_layers(layers)

    # A proven v2 proof always carries a resolved stack.  The fallback exists
    # only for hand-built review fixtures; it never guesses geometry.
    return normalize_layers(
        RecipeLayer(path=source, image_id=image_name)
        for source in proof.selected_sources
    )


def _resolve(
    manifest: RuntimeManifest,
    proof: ProofRecord,
    *,
    size_hint: tuple[int, int] | None = None,
    images_by_name: Mapping[str, ImageDefinition] | None = None,
) -> ResolutionResult:
    if proof.compositor == "layeredimage":
        return resolve_layered_proof(manifest, proof, images_by_name=images_by_name)
    if proof.compositor == "screen":
        return resolve_screen(manifest, proof.image_name, proof.store_projection)
    if proof.compositor == "expression" and proof.selected_sources:
        return resolve_expression(
            proof.selected_sources[0],
            manifest,
            size=proof.output_size or size_hint,
        )
    return ResolutionResult()


def _manifest_size(
    proof: ProofRecord,
    images_by_name: Mapping[str, ImageDefinition],
) -> tuple[int, int] | None:
    image = images_by_name.get(proof.image_name)
    if image is None:
        return None
    parsed = _parse_size(image.metadata.get("size"))
    if parsed is not None:
        return parsed
    for layer in image.layers:
        if layer.size is not None:
            return layer.size
        parsed = _parse_size(layer.metadata.get("size"))
        if parsed is not None:
            return parsed
    return None


def _proof_size(proof: ProofRecord) -> tuple[int, int] | None:
    """Use the runtime-observed output size captured by the probe."""

    return proof.output_size


def _source_image_size(
    proof: ProofRecord,
    *,
    game_root: str | Path,
    hash_keys: frozenset[str],
) -> tuple[tuple[int, int] | None, str | None, str | None]:
    """Return `(size, provenance note, error)` for one selected asset.

    This is intentionally narrow: a single, manifest-proven source with no
    crop or transform can only produce an output the size of that source.
    Multiple sources or an unproven path stay unresolved instead of guessing a
    canvas.
    """

    if len(proof.selected_sources) != 1:
        return None, None, None
    try:
        relative = normalize_source_path(
            proof.selected_sources[0], field_name="source asset"
        )
    except ValueError as exc:
        return None, None, f"unsafe source asset path: {exc}"
    if relative not in hash_keys:
        return None, None, f"source asset {relative} is not manifest-proven"
    source = resolve_source(Path(game_root).resolve(), relative)
    if source is None:
        return None, None, f"source asset {relative} is unavailable"
    try:
        with Image.open(source) as opened:
            width, height = opened.size
    except (OSError, ValueError) as exc:
        return None, None, f"cannot read source asset {relative}: {exc}"
    if width <= 0 or height <= 0:
        return None, None, f"source asset {relative} has an invalid size"
    note = f"output size derived from source asset {relative} ({width}x{height})"
    return (width, height), note, None


def _stack_key(group: _StackGroup) -> tuple[object, ...]:
    """Return the pre-render deduplication key for one resolved stack.

    The runtime hashes ``(canvas_size, normalized_layer_stack)`` before any
    pixel is rendered.  Host recipes must deduplicate on that same identity:
    a decoded pixel hash is an output, not a resolution, and must never decide
    whether two stacks are the same work item.
    """

    if group.stack_hash:
        return (group.size, group.stack_hash)
    return (
        group.size,
        canonical_hash(
            {
                "layers": [layer.to_dict() for layer in group.layers],
                "size": list(group.size),
            }
        ),
    )


def _merge_groups(
    groups: Mapping[tuple[object, ...], _StackGroup],
    diagnostics: list[str],
) -> tuple[_StackGroup, ...]:
    merged: list[_StackGroup] = []
    for key in sorted(groups, key=lambda item: repr(item)):
        group = groups[key]
        guards = dict(group.guards)
        if guards.get("pixel_conflict") is True:
            diagnostics.append(
                f"stack {group.stack_hash or key!r} maps to conflicting pixel proofs"
            )
        for boolean_key in (
            "pillow_exact",
            "source_hashes_valid",
            "geometry_valid",
            "timing_valid",
            "interaction_valid",
        ):
            if boolean_key in guards:
                guards[boolean_key] = bool(guards[boolean_key])
        merged.append(
            replace(
                group,
                proof_ids=tuple(sorted(set(group.proof_ids))),
                usage_ids=tuple(sorted(set(group.usage_ids))),
                character_ids=tuple(sorted(set(group.character_ids))),
                attributes=tuple(sorted(set(group.attributes))),
                guards=guards,
                diagnostics=tuple(dict.fromkeys(group.diagnostics)),
            )
        )
    return tuple(merged)


def _normalized_asset_hashes(manifest: RuntimeManifest) -> dict[str, str]:
    """Normalize the manifest's asset hashes once for the whole build."""

    hashes: dict[str, str] = {}
    for key, value in manifest.game.asset_hashes.items():
        try:
            hashes[normalize_source_path(key)] = value
        except ValueError:
            continue
    return hashes


def _normalized_source_hashes(
    hashes: Mapping[str, str],
    layers: tuple[RecipeLayer, ...],
) -> dict[str, str]:
    """Select the precomputed hash entries used by one stack group."""

    return {layer.path: hashes[layer.path] for layer in layers if layer.path in hashes}


def _finalize_guard_reasons(
    guards: Mapping[str, JsonValue],
    old_id: str,
    new_id: str,
) -> tuple[JsonValue, ...]:
    """Retarget guard reasons after the final recipe id is known."""

    reasons = guards.get("reasons", ())
    if not isinstance(reasons, tuple):
        return ()
    return tuple(
        reason.replace(old_id, new_id) if isinstance(reason, str) else reason
        for reason in reasons
    )


def build_recipe_records(
    manifest: RuntimeManifest,
    *,
    game_root: str | Path,
    output_dir: str | Path,
    strict_proofs: bool = True,
    output_format: str = "webp",
) -> RuntimeManifest:
    """Return a copy of *manifest* with proven recipes and rewrites populated."""

    diagnostics = list(manifest.diagnostics)
    proofs = {proof.proof_id: proof for proof in manifest.proofs}
    usages = {usage.statement_id: usage for usage in manifest.usages}
    images_by_name: dict[str, ImageDefinition] = {}
    for image in manifest.images:
        images_by_name.setdefault(image.name, image)
    usages_by_proof: dict[str, list[UsageRecord]] = {}
    for usage in manifest.usages:
        if usage.proof_id is None:
            continue
        usages_by_proof.setdefault(usage.proof_id, []).append(usage)
    policy = str(manifest.guards.get("renderer_policy", "capability"))
    suffix = ".webp" if output_format.casefold() == "webp" else ".png"
    asset_hashes = _normalized_asset_hashes(manifest)
    hash_keys = frozenset(asset_hashes)
    proof_pixel_ids = frozenset(
        proof.proof_id
        for proof in manifest.proofs
        if proof.proof_id and proof.pixel_hash is not None
    )
    receipt = manifest.guards.get("condition_switch_validation")
    validated_stacks: frozenset[str] = frozenset()
    if receipt_is_current(
        receipt, probe_inputs_fingerprint_from_contract(manifest.probe_inputs)
    ):
        receipt_mapping = cast(Mapping[str, object], receipt)
        validated_stacks = frozenset(
            item
            for item in cast(Sequence[object], receipt_mapping["validated_stack_hashes"])
            if isinstance(item, str)
        )
    active_scripts: dict[str, str] = {}
    for script in manifest.game.active_script_set:
        try:
            active_scripts[normalize_source_path(script)] = script
        except ValueError:
            diagnostics.append(f"unsafe active script path in manifest: {script!r}")
    character_slugs = {
        character.character_id: character.slug
        for character in manifest.characters
        if character.status != "ambiguous"
    }

    groups: dict[tuple[object, ...], _StackGroup] = {}
    references = sorted(manifest.candidates, key=lambda item: item.candidate_id)
    for candidate in references:
        label = f"candidate {candidate.candidate_id}"
        if not candidate.proven:
            diagnostics.append(f"{label} is unproven and was not turned into a recipe")
            continue
        proof = proofs.get(candidate.proof_id or "")
        if proof is None:
            diagnostics.append(f"{label} references a missing proof")
            continue
        if not proof.selected_sources:
            diagnostics.append(f"proof {proof.proof_id} has no selected sources")
            continue

        proof_size = _proof_size(proof)
        manifest_size = _manifest_size(proof, images_by_name)
        source_size: tuple[int, int] | None = None
        source_note: str | None = None
        source_error: str | None = None
        if proof_size is None and manifest_size is None:
            source_size, source_note, source_error = _source_image_size(
                proof,
                game_root=game_root,
                hash_keys=hash_keys,
            )
        resolved = _resolve(
            manifest,
            proof,
            size_hint=source_size,
            images_by_name=images_by_name,
        )
        try:
            layers = _layers_from_proof(proof, proof.image_name)
        except ResolutionError as exc:
            diagnostics.append(f"{label} has an unsafe source stack: {exc}")
            continue
        size = resolved.size or proof_size or manifest_size or source_size
        size_diagnostics: tuple[str, ...] = ()
        if size is None:
            if source_error is not None:
                diagnostics.append(f"{label} {source_error}")
            diagnostics.append(f"{label} has no proven output size")
            continue
        if source_note is not None and size == source_size:
            note = f"{label} {source_note}"
            diagnostics.append(note)
            size_diagnostics = (note,)

        guards = dict(resolved.guards)
        if size_diagnostics:
            guards["canvas_known"] = True
            guards["source_size"] = True
        guards.update(_proof_artifact_guards(proof, Path(game_root), diagnostics))
        resolved_stack = proof.resolved_stack
        canvas = resolved_stack.get("canvas")
        if isinstance(canvas, (list, tuple)) and len(canvas) == 2:
            guards["canvas_known"] = True
        guards["host_capable"] = resolved_stack.get("host_capable") is True
        guards["placement_valid"] = (
            resolved_stack.get("placement_valid", True) is True
        )
        condition_count = resolved_stack.get("condition_switch_resolved", 0)
        guards["condition_switch_resolved"] = (
            isinstance(condition_count, int)
            and not isinstance(condition_count, bool)
            and condition_count > 0
        )
        guards["selection_resolved"] = proof.selection_resolved
        if proof.compositor == "screen":
            guards.setdefault("no_animations", guards.get("no_interaction", False))
        if proof.compositor == "expression":
            guards.setdefault("no_animations", guards.get("animation_framed", False))
        preliminary_renderer = (
            resolved.renderer
            if resolved.renderer in _RENDERED_RENDERERS
            else "unresolved"
        )
        pixel_hash = proof.pixel_hash
        linked_usages = tuple(usages_by_proof.get(proof.proof_id, ()))
        usage_ids = tuple(usage.statement_id for usage in linked_usages)
        character_ids = tuple(
            sorted({item for usage in linked_usages for item in usage.character_ids})
        )
        group = _StackGroup(
            layers=layers,
            size=size,
            compositor=proof.compositor,
            image_name=proof.image_name,
            attributes=tuple(sorted({*candidate.attributes, *proof.attributes})),
            proof_ids=(proof.proof_id,),
            usage_ids=usage_ids,
            character_ids=character_ids,
            guards=guards,
            diagnostics=_append_unique((), (*resolved.diagnostics, *size_diagnostics)),
            pixel_hash=pixel_hash,
            stack_hash=proof.stack_hash,
            renderer=preliminary_renderer,
        )
        key = _stack_key(group)
        existing = groups.get(key)
        if existing is None:
            groups[key] = group
            continue
        groups[key] = replace(
            existing,
            proof_ids=tuple(sorted({*existing.proof_ids, *group.proof_ids})),
            usage_ids=tuple(sorted({*existing.usage_ids, *group.usage_ids})),
            character_ids=tuple(
                sorted({*existing.character_ids, *group.character_ids})
            ),
            attributes=tuple(sorted({*existing.attributes, *group.attributes})),
            diagnostics=_append_unique(existing.diagnostics, group.diagnostics),
            guards={
                **existing.guards,
                "pixel_conflict": existing.pixel_hash not in (None, group.pixel_hash),
            },
        )

    recipes: list[RecipeRecord] = []
    rewrites: list[RewriteRecord] = []
    merged_groups = _merge_groups(groups, diagnostics)
    # A composite whose source is an asset file was never a registered Ren'Py
    # image: the original ``show expression "path"`` statement loaded the file
    # directly.  Such a composite publishes under a synthetic registry key
    # whose first token is unique per asset, so independent overlays keep
    # their own sprite tag instead of replacing one another.
    adoption_keys = adoption_keys_for(
        group.image_name
        for group in merged_groups
        if group.image_name not in images_by_name
    )
    for group in merged_groups:
        source_hashes = _normalized_source_hashes(asset_hashes, group.layers)
        source_paths = tuple(layer.path for layer in group.layers)
        preliminary_id = recipe_id_for(
            group.layers,
            group.size,
            group.renderer,
            group.proof_ids,
            group.usage_ids,
        )
        preliminary = RecipeRecord(
            recipe_id=preliminary_id,
            renderer=group.renderer,
            size=group.size,
            layers=group.layers,
            compositor=group.compositor,
            image_name=group.image_name,
            declaration_name=(
                adoption_keys[group.image_name]
                if group.image_name in adoption_keys
                else declaration_name_for(
                    group.image_name, group.attributes, preliminary_id
                )
            ),
            usage_ids=group.usage_ids,
            proof_ids=group.proof_ids,
            source_hashes=source_hashes,
            guards={
                **group.guards,
                "output_image": generated_image_relative(
                    preliminary_id,
                    output_dir,
                    game_root,
                    suffix=suffix,
                    source_paths=source_paths,
                    image_name=group.image_name,
                    character_ids=group.character_ids,
                    character_slugs=character_slugs,
                ),
                "declaration_hash": "",
                "declaration_projection": _declaration_projection(
                    group.proof_ids, proofs
                ),
            },
            pixel_hash=group.pixel_hash,
            stack_hash=group.stack_hash,
            character_ids=group.character_ids,
            diagnostics=group.diagnostics,
        )
        evaluated = evaluate_guards(
            preliminary,
            manifest,
            policy,
            strict_proofs,
            hash_keys,
            proof_pixel_ids,
            proofs_by_id=proofs,
            validated_stacks=validated_stacks,
        )
        renderer_value = evaluated.get("renderer")
        renderer: Renderer = (
            cast(Renderer, renderer_value)
            if renderer_value in _RENDERED_RENDERERS
            else "unresolved"
        )
        if renderer == "unresolved":
            diagnostics.append(
                f"source stack for {group.image_name!r} is unresolved and was not rendered"
            )
            # Keep the guard reasons: they say exactly which guard kept the
            # composite from being published.
            diagnostics.extend(_reason_strings(evaluated.get("reasons", ())))
            continue

        recipe_id = recipe_id_for(
            group.layers, group.size, renderer, group.proof_ids, group.usage_ids
        )
        if recipe_id != preliminary_id:
            # The guard decision does not depend on the recipe id; only the
            # diagnostic text and output path do.  Rewriting them avoids a
            # second full guard evaluation for every stack group.
            final_guards = dict(evaluated)
            final_guards["output_image"] = generated_image_relative(
                recipe_id,
                output_dir,
                game_root,
                suffix=suffix,
                source_paths=source_paths,
                image_name=group.image_name,
                character_ids=group.character_ids,
                character_slugs=character_slugs,
            )
            final_guards["reasons"] = _finalize_guard_reasons(
                evaluated, preliminary_id, recipe_id
            )
            evaluated = freeze_mapping(final_guards)
        guards = _mutable_guards(evaluated)
        try:
            declaration_name = (
                adoption_keys[group.image_name]
                if group.image_name in adoption_keys
                else declaration_name_for(
                    group.image_name, group.attributes, recipe_id
                )
            )
        except ResolutionError as exc:
            diagnostics.append(
                f"source stack for {group.image_name!r} has no override name: {exc}"
            )
            declaration_name = ""
            renderer = "unresolved"
        recipe = RecipeRecord(
            recipe_id=recipe_id,
            renderer=renderer,
            size=group.size,
            layers=group.layers,
            compositor=group.compositor,
            image_name=group.image_name,
            declaration_name=declaration_name,
            usage_ids=group.usage_ids,
            proof_ids=group.proof_ids,
            source_hashes=source_hashes,
            guards=guards,
            pixel_hash=group.pixel_hash,
            stack_hash=group.stack_hash,
            character_ids=group.character_ids,
            diagnostics=_append_unique(
                group.diagnostics,
                _reason_strings(guards.get("reasons", ())),
            ),
        )
        recipes.append(recipe)

    recipes = list(_mark_declaration_conflicts(tuple(recipes), diagnostics))
    merged_recipes, suppressed_members, merge_usages = _merged_recipes(
        recipes,
        manifest,
        game_root=game_root,
        output_dir=output_dir,
        suffix=suffix,
        character_slugs=character_slugs,
        asset_hashes=asset_hashes,
        diagnostics=diagnostics,
        policy=policy,
        strict_proofs=strict_proofs,
        hash_keys=hash_keys,
        proof_pixel_ids=proof_pixel_ids,
        proofs=proofs,
        validated_stacks=validated_stacks,
    )
    for usage in merge_usages:
        usages[usage.statement_id] = usage
    if suppressed_members:
        # A merged member is only ever shown inside its merged group, so its
        # own composite is never rendered.
        recipes = [
            replace(
                recipe,
                renderer="unresolved",
                diagnostics=_append_unique(
                    recipe.diagnostics,
                    ("merged into a merged overlay composite",),
                ),
            )
            if recipe.recipe_id in suppressed_members
            else recipe
            for recipe in recipes
        ]
    recipes.extend(merged_recipes)
    published = replace(manifest, recipes=tuple(recipes))
    finalized: list[RecipeRecord] = []
    for recipe in recipes:
        if recipe.renderer in _RENDERED_RENDERERS and recipe.declaration_name:
            declaration_hash = sha256_bytes(
                rendered_declaration_text(recipe, published).encode("utf-8")
            )
            recipe = replace(
                recipe,
                guards={**recipe.guards, "declaration_hash": declaration_hash},
            )
        finalized.append(recipe)
    recipes = finalized
    rewrites = _build_rewrites(recipes, usages, active_scripts, diagnostics)
    recipes.sort(key=lambda item: item.recipe_id)
    rewrites.sort(key=lambda item: item.statement_id)
    return replace(
        manifest,
        recipes=tuple(recipes),
        usages=tuple(usages.values()),
        rewrites=tuple(rewrites),
        diagnostics=tuple(dict.fromkeys(diagnostics)),
    )


__all__ = [
    "build_recipe_records",
    "generated_declaration_text",
    "rendered_declaration_text",
]
