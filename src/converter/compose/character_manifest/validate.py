"""Strict validation of derived character manifests."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from ...utility.safe_paths import safe_relative_path
from ..errors import ManifestError
from ..runtime_manifest.schema import RuntimeManifest, canonical_hash
from .schema import CharacterManifest

_TOP_LEVEL_KEYS = frozenset(
    {
        "runtime",
        "game",
        "source_manifest_sha256",
        "characters",
        "character_aliases",
        "speaker_observations",
        "associations",
        "diagnostics",
        "stats",
    }
)
_RUNTIME_KEYS = frozenset(
    {"version", "executable", "runtime_hashes", "capabilities"}
)
_GAME_KEYS = frozenset(
    {"root", "game_dir", "script_hashes", "asset_hashes", "active_script_set"}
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
_ASSOCIATION_KEYS = frozenset(
    {
        "character_id",
        "slug",
        "image_tags",
        "image_names",
        "source_paths",
        "recipe_ids",
        "declaration_names",
        "output_images",
        "usage_count",
        "say_count",
        "say_with_image_count",
        "provenance",
        "diagnostics",
    }
)
_COUNT_KEYS = frozenset(
    {
        "characters",
        "character_aliases",
        "speaker_observations",
        "associations",
        "matched_speaker_observations",
        "associated_characters",
    }
)

_CHARACTER_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_CHARACTER_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_DECLARATION_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ]*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ALIAS_CONFIDENCES = frozenset({"runtime", "curated", "ambiguous"})
_OUTPUT_SUFFIXES = frozenset({".png", ".webp"})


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


def _normalize_source(value: str, label: str) -> str:
    raw = value.replace("\\", "/").strip()
    for prefix in ("game/", "../game/"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :]
            break
    try:
        return safe_relative_path(raw, field_name=label).as_posix()
    except ValueError as exc:
        raise ManifestError(f"unsafe character manifest path {value!r} in {label}") from exc


def _validate_unique(values: Sequence[str], label: str) -> None:
    if len(values) != len(set(values)):
        raise ManifestError(f"{label} contains duplicate identifiers")


def _validate_hash(value: str, label: str) -> None:
    if not _SHA256.fullmatch(value):
        raise ManifestError(f"{label} is not a SHA-256 digest: {value!r}")


def _validate_nested_payload(raw: Mapping[str, object]) -> None:
    _require_keys(_require_mapping(raw.get("runtime"), "character manifest runtime"), _RUNTIME_KEYS, "character manifest runtime")
    _require_keys(_require_mapping(raw.get("game"), "character manifest game"), _GAME_KEYS, "character manifest game")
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
        _require_keys(
            _require_mapping(value, label), _SPEAKER_OBSERVATION_KEYS, label
        )
    for index, value in enumerate(_require_list(raw.get("associations"), "associations")):
        label = f"associations[{index}]"
        _require_keys(_require_mapping(value, label), _ASSOCIATION_KEYS, label)


def validate_character_manifest_payload(payload: object) -> CharacterManifest:
    """Validate one raw character manifest payload before parsing it."""

    raw = _require_mapping(payload, "character manifest")
    _require_keys(raw, _TOP_LEVEL_KEYS, "character manifest")
    _validate_nested_payload(raw)
    try:
        manifest = CharacterManifest.from_dict(raw)
    except (TypeError, ValueError) as exc:
        raise ManifestError(f"invalid character manifest: {exc}") from exc
    _validate_manifest(manifest)
    return manifest


def validate_character_manifest(manifest: CharacterManifest) -> CharacterManifest:
    """Validate an already parsed character manifest."""

    _validate_manifest(manifest)
    return manifest


def validate_character_manifest_binding(
    manifest: CharacterManifest, runtime: RuntimeManifest
) -> CharacterManifest:
    """Verify a character manifest is the exact projection of ``runtime``."""

    _validate_manifest(manifest)
    expected = canonical_hash(runtime.to_dict())
    if manifest.source_manifest_sha256 != expected:
        raise ManifestError(
            "character manifest is bound to a different runtime manifest "
            f"({manifest.source_manifest_sha256} != {expected})"
        )
    if (
        manifest.characters != runtime.characters
        or manifest.character_aliases != runtime.character_aliases
        or manifest.speaker_observations != runtime.speaker_observations
    ):
        raise ManifestError("character manifest identity sections differ from runtime manifest")
    if manifest.runtime != runtime.runtime or manifest.game != runtime.game:
        raise ManifestError("character manifest identity differs from runtime manifest")
    return manifest


def _validate_manifest(manifest: CharacterManifest) -> None:
    _validate_hash(manifest.source_manifest_sha256, "source_manifest_sha256")
    if not manifest.runtime.version.strip():
        raise ManifestError("character manifest runtime has no version")
    if not manifest.runtime.executable.strip():
        raise ManifestError("character manifest runtime has no executable")

    active = set(manifest.game.active_script_set)
    if not active:
        raise ManifestError("character manifest has an empty active script set")
    for relative in manifest.game.active_script_set:
        normalized = _normalize_source(relative, "active script set")
        if Path(normalized).suffix not in {".rpy", ".py"}:
            raise ManifestError(f"active script is not a Ren'Py script: {relative!r}")
    for relative, digest in manifest.game.script_hashes.items():
        normalized = _normalize_source(relative, "script hash")
        if normalized not in active:
            raise ManifestError(f"script hash is outside the active script set: {relative!r}")
        _validate_hash(digest, f"script hash {relative}")

    character_ids = [item.character_id for item in manifest.characters]
    _validate_unique(character_ids, "character IDs")
    character_set = set(character_ids)
    slugs = [item.slug for item in manifest.characters]
    _validate_unique(slugs, "character slugs")
    tag_owners: dict[str, set[str]] = {}
    for character in manifest.characters:
        for tag in character.image_tags:
            tag_owners.setdefault(tag.casefold(), set()).add(character.character_id)
    for character in manifest.characters:
        if not _CHARACTER_ID.fullmatch(character.character_id):
            raise ManifestError(f"invalid character id: {character.character_id!r}")
        if not _CHARACTER_SLUG.fullmatch(character.slug):
            raise ManifestError(f"invalid character slug: {character.slug!r}")
        if character.say_count < 0 or character.say_with_image_count < 0:
            raise ManifestError(
                f"character {character.character_id} has a negative say count"
            )
        if character.say_with_image_count > character.say_count:
            raise ManifestError(
                f"character {character.character_id} has more say-with-image "
                "uses than say uses"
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

    alias_keys: set[tuple[str, str, str]] = set()
    for alias in manifest.character_aliases:
        if alias.character_id not in character_set:
            raise ManifestError(
                f"character alias {alias.alias!r} references an unknown character"
            )
        if alias.confidence not in _ALIAS_CONFIDENCES:
            raise ManifestError(
                f"character alias {alias.alias!r} has unknown confidence {alias.confidence!r}"
            )
        if alias.alias_kind == "curated" and (
            alias.confidence != "curated" or alias.source != "curated"
        ):
            raise ManifestError(
                f"curated character alias {alias.alias!r} has invalid provenance"
            )
        key = (alias.alias, alias.alias_kind, alias.character_id)
        if key in alias_keys:
            raise ManifestError(f"duplicate character alias: {key!r}")
        alias_keys.add(key)
        if alias.script and _normalize_source(alias.script, "alias script") not in active:
            raise ManifestError(
                f"character alias {alias.alias!r} is outside the active script set"
            )
        if alias.line < 0:
            raise ManifestError(f"character alias {alias.alias!r} has a negative line")

    character_by_id = {item.character_id: item for item in manifest.characters}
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
                    f"speaker observation {observation.alias!r} does not match a curated alias"
                )

    association_ids = [item.character_id for item in manifest.associations]
    _validate_unique(association_ids, "character associations")
    if set(association_ids) != character_set:
        raise ManifestError("character associations do not cover the character set")
    for association in manifest.associations:
        character = character_by_id[association.character_id]
        if association.slug != character.slug:
            raise ManifestError(
                f"association {association.character_id} has the wrong slug"
            )
        for label, values in (
            ("image_tags", association.image_tags),
            ("image_names", association.image_names),
            ("source_paths", association.source_paths),
            ("recipe_ids", association.recipe_ids),
            ("declaration_names", association.declaration_names),
            ("output_images", association.output_images),
        ):
            _validate_unique(values, f"association {label}")
            for value in values:
                if not value:
                    raise ManifestError(
                        f"association {label} contains an empty value"
                    )
                if label == "source_paths":
                    _normalize_source(value, f"association {label}")
                elif label == "output_images":
                    if Path(_normalize_source(value, label)).suffix.casefold() not in _OUTPUT_SUFFIXES:
                        raise ManifestError(
                            f"association output image has an unsupported suffix: {value!r}"
                        )
                elif (
                    label == "declaration_names"
                    and (
                        not _DECLARATION_NAME.fullmatch(value)
                        or "composite_id" in value.casefold()
                    )
                ):
                    raise ManifestError(
                        f"invalid association declaration name: {value!r}"
                    )
        proven_tags = {tag.casefold() for tag in character.image_tags}
        if not {tag.casefold() for tag in association.image_tags} <= proven_tags:
            raise ManifestError(
                f"association {association.character_id} has an unproven image tag"
            )
        if any(
            len(tag_owners.get(tag.casefold(), ())) > 1
            for tag in association.image_tags
        ):
            raise ManifestError(
                f"association {association.character_id} contains an ambiguous image tag"
            )
        if association.usage_count < 0:
            raise ManifestError(
                f"association {association.character_id} has a negative usage count"
            )
        if association.say_count != character.say_count:
            raise ManifestError(
                f"association {association.character_id} has a stale say count"
            )
        if association.say_with_image_count != character.say_with_image_count:
            raise ManifestError(
                f"association {association.character_id} has a stale say-with-image count"
            )
        if character.provenance not in association.provenance.split("|"):
            raise ManifestError(
                f"association {association.character_id} is missing its character provenance"
            )
        if association.diagnostics != character.diagnostics:
            raise ManifestError(
                f"association {association.character_id} has stale diagnostics"
            )

    expected_counts: dict[str, int] = {
        "characters": len(manifest.characters),
        "character_aliases": len(manifest.character_aliases),
        "speaker_observations": len(manifest.speaker_observations),
        "associations": len(manifest.associations),
        "matched_speaker_observations": sum(
            1
            for item in manifest.speaker_observations
            if item.matched_character_id is not None
        ),
        "associated_characters": sum(
            1
            for item in manifest.associations
            if item.image_names or item.recipe_ids or item.output_images
        ),
    }
    counts = manifest.stats.get("counts")
    if not isinstance(counts, Mapping):
        raise ManifestError("character manifest stats has no counts object")
    if frozenset(counts) != _COUNT_KEYS:
        raise ManifestError("character manifest stats.counts has an invalid field set")
    for count_key, expected in expected_counts.items():
        count_value = counts.get(count_key)
        if (
            isinstance(count_value, bool)
            or not isinstance(count_value, int)
            or count_value != expected
        ):
            raise ManifestError(
                f"character manifest stats.counts.{count_key} is stale"
            )


__all__ = [
    "validate_character_manifest",
    "validate_character_manifest_binding",
    "validate_character_manifest_payload",
]
