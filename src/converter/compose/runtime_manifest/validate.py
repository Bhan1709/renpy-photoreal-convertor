"""Strict validation of runtime-derived compose manifests."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from ...utility.safe_paths import safe_relative_path
from ..declaration_projection import bindings_are_mutually_exclusive
from ..errors import ManifestError
from .schema import RecipeRecord, RuntimeManifest

_TOP_LEVEL_KEYS = frozenset(
    {
        "runtime",
        "game",
        "probe_inputs",
        "determinism",
        "guards",
        "images",
        "screens",
        "characters",
        "character_aliases",
        "speaker_observations",
        "usages",
        "candidates",
        "proofs",
        "recipes",
        "rewrites",
        "diagnostics",
        "stats",
    }
)
_RUNTIME_KEYS = frozenset(
    {
        "version",
        "executable",
        "runtime_hashes",
        "capabilities",
    }
)
_GAME_KEYS = frozenset(
    {"root", "game_dir", "script_hashes", "asset_hashes", "active_script_set"}
)
_DISPLAYABLE_KEYS = frozenset(
    {"kind", "value", "identity", "size", "class_name", "metadata"}
)
_CONDITION_KEYS = frozenset(
    {
        "condition",
        "image",
        "if_all",
        "if_any",
        "if_not",
        "at",
        "transform_args",
        "group_args",
        "metadata",
    }
)
_LAYER_KEYS = frozenset(
    {
        "layer_id",
        "layer_type",
        "source",
        "group",
        "attribute",
        "raw_attribute",
        "variant",
        "default",
        "conditions",
        "defaults",
        "banned",
        "attribute_function",
        "at",
        "transform_args",
        "group_args",
        "fixed_args",
        "if_all",
        "if_any",
        "if_not",
        "size",
        "source_file",
        "source_line",
        "identity",
        "metadata",
    }
)
_IMAGE_KEYS = frozenset(
    {
        "name",
        "kind",
        "class_name",
        "source_file",
        "source_line",
        "attributes",
        "groups",
        "layers",
        "asset_paths",
        "attribute_to_groups",
        "group_to_attributes",
        "at",
        "transform_args",
        "fixed_args",
        "offer_screen",
        "image_format",
        "format_function",
        "attribute_function",
        "identity",
        "metadata",
    }
)
_SCREEN_NODE_KEYS = frozenset(
    {
        "node_id",
        "kind",
        "source_file",
        "source_line",
        "displayable",
        "expression",
        "dependencies",
        "metadata",
    }
)
_SCREEN_KEYS = frozenset(
    {
        "name",
        "source_file",
        "source_line",
        "arguments",
        "add_count",
        "displayables",
        "dependencies",
        "nodes",
        "identity",
        "metadata",
    }
)
_CHARACTER_KEYS = frozenset(
    {
        "character_id",
        "slug",
        "display_name",
        "status",
        "aliases",
        "image_tags",
        "say_count",
        "say_with_image_count",
        "source_file",
        "source_line",
        "class_name",
        "primary_alias",
        "provenance",
        "diagnostics",
    }
)
_CHARACTER_ALIAS_KEYS = frozenset(
    {"alias", "alias_kind", "character_id", "confidence", "source", "script", "line"}
)
_SPEAKER_OBSERVATION_KEYS = frozenset(
    {
        "alias",
        "count",
        "script",
        "line",
        "resolution",
        "matched_character_id",
        "say_with_image_count",
    }
)
_PROOF_KEYS = frozenset(
    {
        "proof_id",
        "candidate_id",
        "compositor",
        "image_name",
        "attributes",
        "store_projection",
        "resolved_attributes",
        "selected_layer_ids",
        "selected_sources",
        "displayable_identity",
        "output_size",
        "layer_sizes",
        "selection_resolved",
        "stack_hash",
        "resolved_stack",
        "pixel_hash",
        "proof_image",
        "proof_sha256",
        "diagnostics",
    }
)
_USAGE_KEYS = frozenset(
    {
        "statement_id",
        "script",
        "line",
        "kind",
        "image_name",
        "tag",
        "attributes",
        "layer",
        "zorder",
        "at_list",
        "visible_tags",
        "visible_stack",
        "store_fingerprint",
        "determinism_context",
        "compositor",
        "proof_id",
        "character_ids",
        "store",
        "metadata",
    }
)
_RECIPE_LAYER_KEYS = frozenset(
    {
        "path",
        "pos",
        "crop",
        "alpha",
        "zoom",
        "matrixcolor",
        "blend",
        "image_id",
        "layer_id",
    }
)
_RECIPE_KEYS = frozenset(
    {
        "recipe_id",
        "renderer",
        "size",
        "layers",
        "compositor",
        "image_name",
        "declaration_name",
        "usage_ids",
        "proof_ids",
        "source_hashes",
        "guards",
        "stack_hash",
        "pixel_hash",
        "character_ids",
        "diagnostics",
    }
)
_CANDIDATE_KEYS = frozenset(
    {
        "candidate_id",
        "source",
        "compositor",
        "image_name",
        "attributes",
        "store_projection",
        "proof_id",
        "proven",
        "diagnostics",
    }
)
_REWRITE_KEYS = frozenset(
    {
        "statement_id",
        "image_name",
        "declaration_name",
        "recipe_id",
        "source_script",
        "source_line",
        "attributes",
        "guard",
        "kind",
        "declaration_hash",
        "character_ids",
        "metadata",
    }
)

_DECLARATION_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ]*$")
_CHARACTER_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_CHARACTER_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_ALIAS_CONFIDENCES = frozenset({"runtime", "curated", "ambiguous"})
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_OUTPUT_SUFFIXES = frozenset({".png", ".webp"})
_ASSET_EXTENSIONS = frozenset(
    {"png", "jpg", "jpeg", "gif", "webp", "bmp", "tga", "avif"}
)
_VALIDATION_MODES = frozenset({"validate", "optimized"})
_PROBE_INPUTS_KEYS = frozenset({"fingerprint", "assets_fingerprint"})
_CONDITION_SWITCH_VALIDATION_KEYS = frozenset(
    {
        "accepted",
        "validation_mode",
        "probe_inputs_fingerprint",
        "validated_stack_hashes",
        "proof_backed_host_matches",
        "mismatches",
        "outcomes",
    }
)


def _require_keys(
    payload: Mapping[str, object], expected: frozenset[str], label: str
) -> None:
    actual = frozenset(payload)
    if actual == expected:
        return
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    details: list[str] = []
    if missing:
        details.append("missing: " + ", ".join(missing))
    if extra:
        details.append("unexpected: " + ", ".join(extra))
    raise ManifestError(f"{label} has an invalid field set ({'; '.join(details)})")


def _require_mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ManifestError(f"{label} must be an object")
    return cast(Mapping[str, object], value)


def _require_list(value: object, label: str) -> Sequence[object]:
    if not isinstance(value, (list, tuple)):
        raise ManifestError(f"{label} must be a list")
    return cast(Sequence[object], value)


def _validate_descriptor(value: object, label: str) -> None:
    _require_keys(_require_mapping(value, label), _DISPLAYABLE_KEYS, label)


def _validate_condition(value: object, label: str) -> None:
    raw = _require_mapping(value, label)
    _require_keys(raw, _CONDITION_KEYS, label)
    _validate_descriptor(raw.get("image"), f"{label}.image")
    condition = raw.get("condition")
    if condition is not None:
        if not isinstance(condition, str):
            raise ManifestError(f"{label}.condition must be a string or null")
        if "\n" in condition or "\r" in condition or "\x00" in condition:
            raise ManifestError(f"{label}.condition must be a single-line source string")
        if len(condition) > 2000:
            raise ManifestError(f"{label}.condition is longer than 2000 characters")


def _validate_nested_payload(raw: Mapping[str, object]) -> None:
    for index, value in enumerate(_require_list(raw.get("images"), "images")):
        label = f"images[{index}]"
        image = _require_mapping(value, label)
        _require_keys(image, _IMAGE_KEYS, label)
        for layer_index, layer_value in enumerate(
            _require_list(image.get("layers"), f"{label}.layers")
        ):
            layer_label = f"{label}.layers[{layer_index}]"
            layer = _require_mapping(layer_value, layer_label)
            _require_keys(layer, _LAYER_KEYS, layer_label)
            for condition_index, condition in enumerate(
                _require_list(layer.get("conditions"), f"{layer_label}.conditions")
            ):
                _validate_condition(
                    condition, f"{layer_label}.conditions[{condition_index}]"
                )

    for index, value in enumerate(_require_list(raw.get("screens"), "screens")):
        label = f"screens[{index}]"
        screen = _require_mapping(value, label)
        _require_keys(screen, _SCREEN_KEYS, label)
        for node_index, node_value in enumerate(
            _require_list(screen.get("nodes"), f"{label}.nodes")
        ):
            node_label = f"{label}.nodes[{node_index}]"
            node = _require_mapping(node_value, node_label)
            _require_keys(node, _SCREEN_NODE_KEYS, node_label)
            if node.get("displayable") is not None:
                _validate_descriptor(node.get("displayable"), f"{node_label}.displayable")

    for index, value in enumerate(_require_list(raw.get("characters"), "characters")):
        label = f"characters[{index}]"
        _require_keys(_require_mapping(value, label), _CHARACTER_KEYS, label)
    for index, value in enumerate(
        _require_list(raw.get("character_aliases"), "character_aliases")
    ):
        label = f"character_aliases[{index}]"
        _require_keys(_require_mapping(value, label), _CHARACTER_ALIAS_KEYS, label)
    for index, value in enumerate(
        _require_list(raw.get("speaker_observations"), "speaker_observations")
    ):
        label = f"speaker_observations[{index}]"
        _require_keys(_require_mapping(value, label), _SPEAKER_OBSERVATION_KEYS, label)
    for index, value in enumerate(_require_list(raw.get("usages"), "usages")):
        _require_keys(_require_mapping(value, f"usages[{index}]"), _USAGE_KEYS, f"usages[{index}]")
    for index, value in enumerate(_require_list(raw.get("candidates"), "candidates")):
        _require_keys(
            _require_mapping(value, f"candidates[{index}]"),
            _CANDIDATE_KEYS,
            f"candidates[{index}]",
        )
    for index, value in enumerate(_require_list(raw.get("proofs"), "proofs")):
        _require_keys(_require_mapping(value, f"proofs[{index}]"), _PROOF_KEYS, f"proofs[{index}]")
    for index, value in enumerate(_require_list(raw.get("recipes"), "recipes")):
        label = f"recipes[{index}]"
        recipe = _require_mapping(value, label)
        _require_keys(recipe, _RECIPE_KEYS, label)
        for layer_index, layer_value in enumerate(
            _require_list(recipe.get("layers"), f"{label}.layers")
        ):
            layer_label = f"{label}.layers[{layer_index}]"
            _require_keys(
                _require_mapping(layer_value, layer_label),
                _RECIPE_LAYER_KEYS,
                layer_label,
            )
    for index, value in enumerate(_require_list(raw.get("rewrites"), "rewrites")):
        _require_keys(
            _require_mapping(value, f"rewrites[{index}]"),
            _REWRITE_KEYS,
            f"rewrites[{index}]",
        )


def _normalize_source(value: str, label: str) -> str:
    raw = value.replace("\\", "/").strip()
    for prefix in ("game/", "../game/"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :]
            break
    try:
        return safe_relative_path(raw, field_name=label).as_posix()
    except ValueError as exc:
        raise ManifestError(f"unsafe manifest source path {value!r} in {label}") from exc


def _is_asset_reference(value: str) -> bool:
    """Return whether a screen displayable string names an asset, not UI text."""

    raw = value.replace("\\", "/").strip()
    if raw.startswith("_(") or any(character.isspace() for character in raw):
        return False
    tail = raw.rsplit("/", 1)[-1]
    if "." not in tail or tail.startswith("."):
        return False
    return tail.rsplit(".", 1)[-1].casefold() in _ASSET_EXTENSIONS


def _is_expression_path(value: str | None) -> bool:
    """Return whether one name is an asset path rather than an image name.

    ``show expression "some/file.png"`` names an asset, not a name that the
    image registry holds, so an expression candidate may legitimately carry a
    path.
    """

    if not value:
        return False
    raw = value.replace("\\", "/").strip()
    if "/" not in raw:
        return False
    if not _is_asset_reference(raw):
        return False
    try:
        safe_relative_path(raw, field_name="expression path")
    except ValueError:
        return False
    return True


def _normalized_active_scripts(values: Sequence[str]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = _normalize_source(value, "active script set")
        if Path(normalized).suffix not in {".rpy", ".py"}:
            raise ManifestError(f"active script is not a Ren'Py script: {value!r}")
        if normalized in seen:
            raise ManifestError(
                f"active script set contains duplicate normalized paths: {normalized!r}"
            )
        seen.add(normalized)
        result.append(normalized)
    return tuple(result)


def _validate_unique(values: Sequence[str], label: str) -> None:
    if len(values) != len(set(values)):
        raise ManifestError(f"{label} contains duplicate identifiers")


def _validate_validation_mode(value: object, label: str) -> None:
    """Validate the additive validation-mode field when it is present."""

    if value is None:
        return
    if value not in _VALIDATION_MODES:
        raise ManifestError(f"{label} has an unknown validation mode: {value!r}")


def _validate_condition_switch_validation(value: object, label: str) -> None:
    """Validate the additive validation receipt shape without accepting it."""

    if value is None:
        return
    payload = _require_mapping(value, label)
    _require_keys(payload, _CONDITION_SWITCH_VALIDATION_KEYS, label)
    if not isinstance(payload["accepted"], bool):
        raise ManifestError(f"{label} accepted must be a boolean")
    _validate_validation_mode(payload["validation_mode"], f"{label} validation mode")
    fingerprint = payload["probe_inputs_fingerprint"]
    if not isinstance(fingerprint, str):
        raise ManifestError(f"{label} probe inputs fingerprint must be a string")
    for count_key in ("proof_backed_host_matches", "mismatches"):
        value = payload[count_key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ManifestError(f"{label} {count_key} must be a non-negative integer")
    outcomes = _require_mapping(payload["outcomes"], f"{label} outcomes")
    for key, count in outcomes.items():
        if not isinstance(key, str) or not key:
            raise ManifestError(f"{label} outcome keys must be non-empty strings")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ManifestError(f"{label} outcome {key!r} must be a non-negative integer")
    for digest in _require_list(
        payload["validated_stack_hashes"], f"{label} validated stack hashes"
    ):
        if not isinstance(digest, str) or not digest:
            raise ManifestError(f"{label} contains an invalid stack hash")
        _validate_hash(digest, f"{label} stack hash")


def _validate_probe_inputs(value: object, label: str) -> None:
    """Validate the additive probe-validity and asset-input fingerprints."""

    payload = _require_mapping(value, label)
    _require_keys(payload, _PROBE_INPUTS_KEYS, label)
    for key in ("fingerprint", "assets_fingerprint"):
        fingerprint = payload.get(key)
        if not isinstance(fingerprint, str):
            raise ManifestError(f"{label} {key} must be a string")
        _validate_hash(fingerprint, f"{label} {key}")


def _validate_hash(value: str | None, label: str) -> None:
    if value is not None and not _SHA256.fullmatch(value):
        raise ManifestError(f"{label} is not a SHA-256 digest: {value!r}")


def validate_runtime_manifest_payload(payload: object) -> RuntimeManifest:
    """Validate one raw manifest payload before it becomes a domain object."""
    raw = _require_mapping(payload, "runtime manifest")
    _require_keys(raw, _TOP_LEVEL_KEYS, "runtime manifest")
    _require_keys(_require_mapping(raw.get("runtime"), "runtime manifest runtime"), _RUNTIME_KEYS, "runtime manifest runtime")
    _require_keys(_require_mapping(raw.get("game"), "runtime manifest game"), _GAME_KEYS, "runtime manifest game")
    _validate_nested_payload(raw)

    manifest = RuntimeManifest.from_dict(raw)
    _validate_manifest(manifest)
    return manifest


def validate_runtime_manifest(manifest: RuntimeManifest) -> RuntimeManifest:
    """Validate an already parsed manifest."""
    _validate_manifest(manifest)
    return manifest


def _validate_manifest(manifest: RuntimeManifest) -> None:
    active = set(_normalized_active_scripts(manifest.game.active_script_set))
    if not active:
        raise ManifestError("runtime manifest has an empty active script set")

    _validate_probe_inputs(manifest.probe_inputs, "manifest probe inputs")

    for relative, digest in manifest.game.script_hashes.items():
        normalized = _normalize_source(relative, "script hash")
        if normalized not in active:
            raise ManifestError(f"script hash is outside the active script set: {relative!r}")
        _validate_hash(digest, f"script hash {relative}")
    for relative, digest in manifest.game.asset_hashes.items():
        _normalize_source(relative, "asset hash")
        _validate_hash(digest, f"asset hash {relative}")
    context_id = manifest.determinism.get("context_id")
    _validate_hash(
        context_id if isinstance(context_id, str) else None,
        "determinism context_id",
    )
    _validate_validation_mode(
        manifest.determinism.get("validation_mode"), "determinism validation mode"
    )
    _validate_validation_mode(
        manifest.guards.get("validation_mode"), "guard validation mode"
    )
    _validate_condition_switch_validation(
        manifest.guards.get("condition_switch_validation"),
        "condition switch validation",
    )

    image_names = [image.name for image in manifest.images]
    _validate_unique(image_names, "image names")
    screen_names = [screen.name for screen in manifest.screens]
    _validate_unique(screen_names, "screen names")

    for image in manifest.images:
        layer_ids = [layer.layer_id for layer in image.layers]
        _validate_unique(layer_ids, f"layers of {image.name}")
        for source in image.asset_paths:
            _normalize_source(source, f"image {image.name} asset path")
        if not image.identity:
            raise ManifestError(f"image identity is empty: {image.name}")
        _validate_hash(image.identity, f"image {image.name} identity")
        for layer in image.layers:
            if layer.source is not None:
                _normalize_source(layer.source, f"layer {layer.layer_id}")
            for condition in layer.conditions:
                if condition.condition is not None and (
                    "\n" in condition.condition or "\r" in condition.condition
                ):
                    raise ManifestError(
                        f"condition source for layer {layer.layer_id} is not single-line"
                    )

    for screen in manifest.screens:
        node_ids = [node.node_id for node in screen.nodes]
        _validate_unique(node_ids, f"screen nodes of {screen.name}")
        for source in screen.displayables:
            if _is_asset_reference(source):
                _normalize_source(source, f"screen {screen.name} displayable")
        if not screen.identity:
            raise ManifestError(f"screen identity is empty: {screen.name}")
        _validate_hash(screen.identity, f"screen {screen.name} identity")

    character_ids = [character.character_id for character in manifest.characters]
    _validate_unique(character_ids, "character IDs")
    character_set = set(character_ids)
    slugs = [character.slug for character in manifest.characters]
    _validate_unique(slugs, "character slugs")
    for character in manifest.characters:
        if not _CHARACTER_ID.fullmatch(character.character_id):
            raise ManifestError(f"invalid character id: {character.character_id!r}")
        if not _CHARACTER_SLUG.fullmatch(character.slug):
            raise ManifestError(f"invalid character slug: {character.slug!r}")
        if character.say_count < 0 or character.say_with_image_count < 0:
            raise ManifestError(
                f"character {character.character_id} has a negative say count"
            )
        if character.source_file and _normalize_source(
            character.source_file, "character source"
        ) not in active:
            raise ManifestError(
                f"character {character.character_id} is outside the active script set"
            )
        if character.status == "ambiguous" and not character.diagnostics:
            raise ManifestError(
                f"ambiguous character {character.character_id} has no diagnostics"
            )
        if character.status == "curated":
            if not character.provenance.startswith("curated:"):
                raise ManifestError(
                    f"curated character {character.character_id} has no curated provenance"
                )
        elif not character.provenance.startswith("runtime:"):
            raise ManifestError(
                f"runtime character {character.character_id} has no runtime provenance"
            )
        if character.say_with_image_count > character.say_count:
            raise ManifestError(
                f"character {character.character_id} has more say-with-image "
                "uses than say uses"
            )

    alias_keys: set[tuple[str, str, str]] = set()
    aliases_by_identity: set[tuple[str, str]] = set()
    ambiguous_aliases: set[tuple[str, str]] = set()
    alias_owners: dict[tuple[str, str], set[str]] = {}
    for alias in manifest.character_aliases:
        if alias.character_id not in character_set:
            raise ManifestError(
                f"character alias {alias.alias!r} references an unknown character"
            )
        if alias.confidence not in _ALIAS_CONFIDENCES:
            raise ManifestError(
                f"character alias {alias.alias!r} has unknown confidence "
                f"{alias.confidence!r}"
            )
        if (
            alias.alias_kind == "curated"
            and (alias.confidence != "curated" or alias.source != "curated")
        ):
            raise ManifestError(
                f"curated character alias {alias.alias!r} has invalid provenance"
            )
        key = (alias.alias, alias.alias_kind, alias.character_id)
        if key in alias_keys:
            raise ManifestError(f"duplicate character alias: {key!r}")
        alias_keys.add(key)
        identity = (alias.alias.casefold(), alias.alias_kind)
        if identity in aliases_by_identity:
            alias_owners.setdefault(identity, set()).add(alias.character_id)
        aliases_by_identity.add(identity)
        alias_owners.setdefault(identity, set()).add(alias.character_id)
        if alias.script and _normalize_source(alias.script, "alias script") not in active:
            raise ManifestError(
                f"character alias {alias.alias!r} is outside the active script set"
            )
        if alias.line < 0:
            raise ManifestError(f"character alias {alias.alias!r} has a negative line")
    ambiguous_aliases = {
        identity for identity, owners in alias_owners.items() if len(owners) > 1
    }

    character_by_id = {
        character.character_id: character for character in manifest.characters
    }
    for alias_text, alias_kind in sorted(ambiguous_aliases):
        for character_id in alias_owners[(alias_text, alias_kind)]:
            character = character_by_id[character_id]
            expected = f"ambiguous_alias:{alias_text}"
            if character.status != "ambiguous":
                raise ManifestError(
                    f"ambiguous alias {alias_text!r} maps to non-ambiguous "
                    f"character {character_id}"
                )
            if not any(
                item.casefold() == expected.casefold()
                for item in character.diagnostics
            ):
                raise ManifestError(
                    f"ambiguous alias {alias_text!r} is missing a diagnostic on "
                    f"character {character_id}"
                )

    for observation in manifest.speaker_observations:
        if observation.count <= 0:
            raise ManifestError(
                f"speaker observation {observation.alias!r} has a non-positive count"
            )
        if observation.script and _normalize_source(
            observation.script, "speaker observation"
        ) not in active:
            raise ManifestError(
                f"speaker observation {observation.alias!r} is outside the active script set"
            )
        if observation.line < 0:
            raise ManifestError(
                f"speaker observation {observation.alias!r} has a negative line"
            )
        if observation.say_with_image_count > observation.count:
            raise ManifestError(
                f"speaker observation {observation.alias!r} has more say-with-image "
                "uses than say uses"
            )
        if observation.matched_character_id is not None:
            if observation.matched_character_id not in character_set:
                raise ManifestError(
                    f"speaker observation {observation.alias!r} references an unknown character"
                )
            if observation.resolution != "character":
                raise ManifestError(
                    f"speaker observation {observation.alias!r} has an invalid resolution"
                )
            matching_alias_kinds = {
                alias.alias_kind
                for alias in manifest.character_aliases
                if alias.character_id == observation.matched_character_id
                and alias.alias.casefold() == observation.alias.casefold()
            }
            if not matching_alias_kinds:
                raise ManifestError(
                    f"speaker observation {observation.alias!r} has no matching alias "
                    "for its character"
                )
            if (
                character_by_id[observation.matched_character_id].status == "curated"
                and "curated" not in matching_alias_kinds
            ):
                raise ManifestError(
                    f"speaker observation {observation.alias!r} does not match a "
                    "curated alias"
                )

    candidate_ids = [candidate.candidate_id for candidate in manifest.candidates]
    _validate_unique(candidate_ids, "candidate IDs")
    proof_ids = [proof.proof_id for proof in manifest.proofs]
    _validate_unique(proof_ids, "proof IDs")
    candidate_set = set(candidate_ids)
    proof_set = set(proof_ids)
    image_name_set = set(image_names)
    screen_name_set = set(screen_names)

    for candidate in manifest.candidates:
        if candidate.proof_id is not None and candidate.proof_id not in proof_set:
            raise ManifestError(
                f"candidate {candidate.candidate_id} references an unknown proof"
            )
        if candidate.proven and candidate.proof_id is None:
            raise ManifestError(
                f"candidate {candidate.candidate_id} is proven without a proof"
            )
        if not candidate.proven:
            continue
        if candidate.compositor == "screen":
            if candidate.image_name not in screen_name_set:
                raise ManifestError(
                    f"screen candidate {candidate.candidate_id} references an unknown screen"
                )
        elif candidate.compositor == "expression":
            if (
                candidate.image_name not in image_name_set
                and not _is_expression_path(candidate.image_name)
            ):
                raise ManifestError(
                    f"candidate {candidate.candidate_id} ({candidate.compositor}, "
                    f"image {candidate.image_name!r}) references an unknown image"
                )
        elif (
            candidate.compositor == "layeredimage"
            and candidate.image_name not in image_name_set
        ):
            raise ManifestError(
                f"candidate {candidate.candidate_id} ({candidate.compositor}, "
                f"image {candidate.image_name!r}) references an unknown image"
            )

    for proof in manifest.proofs:
        if proof.candidate_id not in candidate_set:
            raise ManifestError(
                f"proof {proof.proof_id} references an unknown candidate"
            )
        for source in proof.selected_sources:
            _normalize_source(source, f"proof {proof.proof_id} source")
        candidate = next(
            item for item in manifest.candidates if item.candidate_id == proof.candidate_id
        )
        if candidate.proven:
            if proof.compositor == "screen":
                if proof.image_name not in screen_name_set:
                    raise ManifestError(
                        f"screen proof {proof.proof_id} references unknown screen "
                        f"{proof.image_name!r}"
                    )
            elif proof.compositor == "expression":
                if (
                    proof.image_name not in image_name_set
                    and not _is_expression_path(proof.image_name)
                ):
                    raise ManifestError(
                        f"proof {proof.proof_id} ({proof.compositor}) references unknown "
                        f"image {proof.image_name!r}"
                    )
            elif proof.image_name not in image_name_set:
                raise ManifestError(
                    f"proof {proof.proof_id} ({proof.compositor}) references unknown "
                    f"image {proof.image_name!r}"
                )
            if not proof.selected_sources:
                raise ManifestError(
                    f"proven proof {proof.proof_id} has no selected sources"
                )
            if not proof.displayable_identity:
                raise ManifestError(
                    f"proven proof {proof.proof_id} has no displayable identity"
                )
        if proof.stack_hash:
            _validate_hash(proof.stack_hash, f"proof {proof.proof_id} stack hash")
        elif candidate.proven:
            raise ManifestError(
                f"proven proof {proof.proof_id} has no resolved stack hash"
            )
        _validate_hash(proof.pixel_hash, f"proof {proof.proof_id} pixel hash")
        if proof.proof_image is not None:
            normalized_proof = _normalize_source(
                proof.proof_image, f"proof {proof.proof_id} proof image"
            )
            if Path(normalized_proof).suffix.casefold() != ".png":
                raise ManifestError(
                    f"proof {proof.proof_id} proof image is not a PNG: "
                    f"{proof.proof_image!r}"
                )

    usage_ids = [usage.statement_id for usage in manifest.usages]
    _validate_unique(usage_ids, "usage IDs")
    usage_set = set(usage_ids)
    for usage in manifest.usages:
        if usage.proof_id is not None and usage.proof_id not in proof_set:
            raise ManifestError(
                f"usage {usage.statement_id} references an unknown proof"
            )
        if usage.script and _normalize_source(usage.script, "usage script") not in active:
            raise ManifestError(
                f"usage {usage.statement_id} is outside the active script set"
            )
        if usage.determinism_context and usage.determinism_context != manifest.determinism.get(
            "context_id"
        ):
            raise ManifestError(
                f"usage {usage.statement_id} has a different determinism context"
            )
        for character_id in usage.character_ids:
            if character_id not in character_set:
                raise ManifestError(
                    f"usage {usage.statement_id} references an unknown character"
                )

    recipe_ids = [recipe.recipe_id for recipe in manifest.recipes]
    _validate_unique(recipe_ids, "recipe IDs")
    recipe_set = set(recipe_ids)
    declarations: dict[str, list[RecipeRecord]] = {}
    for recipe in manifest.recipes:
        if recipe.declaration_name:
            declarations.setdefault(recipe.declaration_name, []).append(recipe)
    for name, group in declarations.items():
        unique_ids = {item.recipe_id for item in group}
        if len(unique_ids) < 2:
            continue
        projections = [
            item.guards.get("declaration_projection") for item in group
        ]
        if not bindings_are_mutually_exclusive(projections):
            raise ManifestError(
                f"generated declaration {name!r} is ambiguous across recipes "
                + ", ".join(sorted(unique_ids))
            )
    for recipe in manifest.recipes:
        if recipe.declaration_name and not _DECLARATION_NAME.fullmatch(
            recipe.declaration_name
        ):
            raise ManifestError(
                f"invalid generated declaration name: {recipe.declaration_name!r}"
            )
        if recipe.declaration_name and "composite_id" in recipe.declaration_name.casefold():
            raise ManifestError("generated declarations cannot use composite_id")
        raw_output = recipe.guards.get("output_image")
        if not isinstance(raw_output, str) or not raw_output:
            raise ManifestError(
                f"recipe {recipe.recipe_id} has no generated output image"
            )
        normalized_output = _normalize_source(
            raw_output, f"recipe {recipe.recipe_id} output image"
        )
        if Path(normalized_output).suffix.casefold() not in _OUTPUT_SUFFIXES:
            raise ManifestError(
                f"recipe {recipe.recipe_id} output image has an unsupported "
                f"suffix: {raw_output!r}"
            )
        for usage_id in recipe.usage_ids:
            if usage_id not in usage_set:
                raise ManifestError(
                    f"recipe {recipe.recipe_id} references an unknown usage"
                )
        for proof_id in recipe.proof_ids:
            if proof_id not in proof_set:
                raise ManifestError(
                    f"recipe {recipe.recipe_id} references an unknown proof"
                )
        for character_id in recipe.character_ids:
            if character_id not in character_set:
                raise ManifestError(
                    f"recipe {recipe.recipe_id} references an unknown character"
                )
        for source, digest in recipe.source_hashes.items():
            normalized = _normalize_source(source, f"recipe {recipe.recipe_id} hash")
            if normalized not in manifest.game.asset_hashes:
                raise ManifestError(
                    f"recipe {recipe.recipe_id} records an unhashed source: {source!r}"
                )
            if manifest.game.asset_hashes[normalized] != digest:
                raise ManifestError(
                    f"recipe {recipe.recipe_id} has a stale source hash: {source!r}"
                )
        for recipe_layer in recipe.layers:
            path = _normalize_source(
                recipe_layer.path, f"recipe {recipe.recipe_id} layer"
            )
            if path not in manifest.game.asset_hashes:
                raise ManifestError(
                    f"recipe {recipe.recipe_id} uses unhashed source "
                    f"{recipe_layer.path!r}"
                )
        if recipe.stack_hash:
            _validate_hash(recipe.stack_hash, f"recipe {recipe.recipe_id} stack hash")
        else:
            raise ManifestError(
                f"recipe {recipe.recipe_id} has no resolved stack hash"
            )
        if recipe.renderer == "pillow":
            if recipe.guards.get("pillow_exact") is not True:
                raise ManifestError(
                    f"pillow recipe {recipe.recipe_id} lacks an exactness proof guard"
                )
            if recipe.pixel_hash is None:
                raise ManifestError(
                    f"pillow recipe {recipe.recipe_id} lacks a decoded pixel proof"
                )
            _validate_hash(recipe.pixel_hash, f"recipe {recipe.recipe_id} pixel hash")

    rewrite_ids = [rewrite.statement_id for rewrite in manifest.rewrites]
    _validate_unique(rewrite_ids, "rewrite statement IDs")
    for rewrite in manifest.rewrites:
        if rewrite.recipe_id not in recipe_set:
            raise ManifestError(
                f"rewrite {rewrite.statement_id} references an unknown recipe"
            )
        for character_id in rewrite.character_ids:
            if character_id not in character_set:
                raise ManifestError(
                    f"rewrite {rewrite.statement_id} references an unknown character"
                )
        if not rewrite.source_script:
            raise ManifestError(
                f"rewrite {rewrite.statement_id} has no source script"
            )
        if _normalize_source(rewrite.source_script, "rewrite script") not in active:
            raise ManifestError(
                f"rewrite {rewrite.statement_id} is outside the active script set"
            )
        if "composite_id" in rewrite.attributes:
            raise ManifestError("rewrites cannot add a composite_id image attribute")
        if "composite_id" in rewrite.declaration_name.casefold():
            raise ManifestError("rewrites cannot use a composite_id declaration")
        if not _DECLARATION_NAME.fullmatch(rewrite.declaration_name):
            raise ManifestError(
                f"invalid generated declaration name: {rewrite.declaration_name!r}"
            )


__all__ = [
    "validate_runtime_manifest",
    "validate_runtime_manifest_payload",
]
