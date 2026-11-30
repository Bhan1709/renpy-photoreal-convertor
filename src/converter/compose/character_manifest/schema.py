"""Immutable schema for the downstream character manifest.

This manifest is a strict projection of the runtime manifest.  It has no
version field and no compatibility aliases: consumers either accept this exact
shape or reject it.  Character identities, aliases, and speaker observations are
copied verbatim; associations are derived deterministically from the runtime
manifest's images, usages, recipes, and rewrites.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import cast

from ...utility.immutability import JsonValue
from ..runtime_manifest.schema import (
    CharacterAliasRecord,
    CharacterRecord,
    GameInfo,
    RuntimeInfo,
    SpeakerObservationRecord,
)


def _require_mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{label} must be an object")
    if not all(isinstance(key, str) for key in value):
        raise TypeError(f"{label} keys must be strings")
    return cast(Mapping[str, object], value)


def _require_str(value: object, label: str, *, nonempty: bool = True) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string")
    if nonempty and not value.strip():
        raise ValueError(f"{label} cannot be empty")
    return value


def _require_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    return value


def _require_tuple_str(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{label} must be a list")
    return tuple(_require_str(item, label) for item in cast(Sequence[object], value))


def _freeze_json_mapping(value: object, label: str) -> Mapping[str, JsonValue]:
    raw = _require_mapping(value, label)
    frozen: dict[str, JsonValue] = {}
    for key, item in raw.items():
        if isinstance(item, (str, int, float, bool)) or item is None:
            frozen[key] = item
        elif isinstance(item, Mapping):
            frozen[key] = _freeze_json_mapping(item, f"{label}.{key}")
        elif isinstance(item, (list, tuple)):
            frozen[key] = tuple(
                cast(JsonValue, _freeze_json_value(child, f"{label}.{key}"))
                for child in cast(Sequence[object], item)
            )
        else:
            raise TypeError(f"{label}.{key} is not a JSON value")
    return MappingProxyType(frozen)


def _freeze_json_value(value: object, label: str) -> object:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, Mapping):
        return _freeze_json_mapping(value, label)
    if isinstance(value, (list, tuple)):
        return tuple(
            _freeze_json_value(item, label) for item in cast(Sequence[object], value)
        )
    raise TypeError(f"{label} is not a JSON value")


@dataclass(frozen=True)
class CharacterAssociationRecord:
    """The output and usage identity attached to one character."""

    character_id: str
    slug: str
    image_tags: tuple[str, ...] = ()
    image_names: tuple[str, ...] = ()
    source_paths: tuple[str, ...] = ()
    recipe_ids: tuple[str, ...] = ()
    declaration_names: tuple[str, ...] = ()
    output_images: tuple[str, ...] = ()
    usage_count: int = 0
    say_count: int = 0
    say_with_image_count: int = 0
    provenance: str = ""
    diagnostics: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: object) -> CharacterAssociationRecord:
        raw = _require_mapping(data, "character association")
        return cls(
            character_id=_require_str(raw.get("character_id"), "association character_id"),
            slug=_require_str(raw.get("slug"), "association slug"),
            image_tags=_require_tuple_str(raw.get("image_tags", []), "association image_tags"),
            image_names=_require_tuple_str(raw.get("image_names", []), "association image_names"),
            source_paths=_require_tuple_str(raw.get("source_paths", []), "association source_paths"),
            recipe_ids=_require_tuple_str(raw.get("recipe_ids", []), "association recipe_ids"),
            declaration_names=_require_tuple_str(
                raw.get("declaration_names", []), "association declaration_names"
            ),
            output_images=_require_tuple_str(
                raw.get("output_images", []), "association output_images"
            ),
            usage_count=_require_int(raw.get("usage_count", 0), "association usage_count"),
            say_count=_require_int(raw.get("say_count", 0), "association say_count"),
            say_with_image_count=_require_int(
                raw.get("say_with_image_count", 0), "association say_with_image_count"
            ),
            provenance=_require_str(raw.get("provenance"), "association provenance"),
            diagnostics=_require_tuple_str(
                raw.get("diagnostics", []), "association diagnostics"
            ),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "character_id": self.character_id,
            "slug": self.slug,
            "image_tags": tuple(self.image_tags),
            "image_names": tuple(self.image_names),
            "source_paths": tuple(self.source_paths),
            "recipe_ids": tuple(self.recipe_ids),
            "declaration_names": tuple(self.declaration_names),
            "output_images": tuple(self.output_images),
            "usage_count": self.usage_count,
            "say_count": self.say_count,
            "say_with_image_count": self.say_with_image_count,
            "provenance": self.provenance,
            "diagnostics": tuple(self.diagnostics),
        }


@dataclass(frozen=True)
class CharacterManifest:
    """A self-contained character/alias/output map for downstream consumers."""

    runtime: RuntimeInfo
    game: GameInfo
    source_manifest_sha256: str
    characters: tuple[CharacterRecord, ...]
    character_aliases: tuple[CharacterAliasRecord, ...]
    speaker_observations: tuple[SpeakerObservationRecord, ...]
    associations: tuple[CharacterAssociationRecord, ...]
    diagnostics: tuple[str, ...]
    stats: Mapping[str, JsonValue] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: object) -> CharacterManifest:
        raw = _require_mapping(data, "character manifest")
        return cls(
            runtime=RuntimeInfo.from_dict(raw.get("runtime")),
            game=GameInfo.from_dict(raw.get("game")),
            source_manifest_sha256=_require_str(
                raw.get("source_manifest_sha256"), "source_manifest_sha256"
            ),
            characters=tuple(
                CharacterRecord.from_dict(item)
                for item in cast(Sequence[object], raw.get("characters", []))
            ),
            character_aliases=tuple(
                CharacterAliasRecord.from_dict(item)
                for item in cast(Sequence[object], raw.get("character_aliases", []))
            ),
            speaker_observations=tuple(
                SpeakerObservationRecord.from_dict(item)
                for item in cast(Sequence[object], raw.get("speaker_observations", []))
            ),
            associations=tuple(
                CharacterAssociationRecord.from_dict(item)
                for item in cast(Sequence[object], raw.get("associations", []))
            ),
            diagnostics=_require_tuple_str(raw.get("diagnostics", []), "manifest diagnostics"),
            stats=_freeze_json_mapping(raw.get("stats", {}), "manifest stats"),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "runtime": self.runtime.to_dict(),
            "game": self.game.to_dict(),
            "source_manifest_sha256": self.source_manifest_sha256,
            "characters": tuple(item.to_dict() for item in self.characters),
            "character_aliases": tuple(item.to_dict() for item in self.character_aliases),
            "speaker_observations": tuple(
                item.to_dict() for item in self.speaker_observations
            ),
            "associations": tuple(item.to_dict() for item in self.associations),
            "diagnostics": tuple(self.diagnostics),
            "stats": dict(self.stats),
        }


__all__ = ["CharacterAssociationRecord", "CharacterManifest"]
