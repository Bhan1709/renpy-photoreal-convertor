"""Strict loader for the curated character/alias map.

Runtime ``Character(...)`` objects and Ren'Py AST evidence remain authoritative.
This file only supplies identities that have no runtime object, such as the
narration label ``Hint`` and the deliberately hidden speaker ``???``.  Every
curated identity is copied into the runtime manifest with its provenance.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from ..utility.immutability import JsonValue
from .errors import ConfigError

CHARACTER_MAP_PATH = Path(__file__).parent / "character_map.json"

_CHARACTER_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")


@dataclass(frozen=True)
class CuratedCharacter:
    """One curated character identity and its accepted speaker aliases."""

    character_id: str
    slug: str
    display_name: str
    aliases: tuple[str, ...]
    provenance: str

    def to_dict(self) -> dict[str, JsonValue]:
        """Return the probe-facing JSON form of this curated identity."""

        return {
            "character_id": self.character_id,
            "slug": self.slug,
            "display_name": self.display_name,
            "aliases": tuple(self.aliases),
            "provenance": self.provenance,
        }


def _require_mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{label} must be an object")
    if not all(isinstance(key, str) for key in value):
        raise ConfigError(f"{label} keys must be strings")
    return cast(Mapping[str, object], value)


def _require_keys(
    value: Mapping[str, object], expected: frozenset[str], label: str
) -> None:
    actual = frozenset(value)
    if actual == expected:
        return
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    details: list[str] = []
    if missing:
        details.append("missing: " + ", ".join(missing))
    if extra:
        details.append("unexpected: " + ", ".join(extra))
    raise ConfigError(f"{label} has an invalid field set ({'; '.join(details)})")


def _require_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{label} must be a non-empty string")
    return value


def _require_aliases(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise ConfigError(f"{label} must be a list of non-empty strings")
    aliases: list[str] = []
    seen: set[str] = set()
    for item in cast(Sequence[object], value):
        alias = _require_str(item, label)
        key = alias.casefold()
        if key in seen:
            raise ConfigError(f"{label} contains a duplicate alias: {alias!r}")
        seen.add(key)
        aliases.append(alias)
    if not aliases:
        raise ConfigError(f"{label} cannot be empty")
    return tuple(aliases)


def load_character_map(
    path: str | Path | None = None,
) -> tuple[CuratedCharacter, ...]:
    """Load and strictly validate the curated character map."""

    source = Path(path) if path is not None else CHARACTER_MAP_PATH
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"could not load character map at {source}: {exc}") from exc
    raw = _require_mapping(payload, "character map")
    _require_keys(raw, frozenset({"characters"}), "character map")
    entries = raw.get("characters")
    if not isinstance(entries, (list, tuple)):
        raise ConfigError("character map 'characters' must be a list")

    expected_keys = frozenset(
        {"character_id", "slug", "display_name", "aliases", "provenance"}
    )
    result: list[CuratedCharacter] = []
    ids: set[str] = set()
    slugs: set[str] = set()
    aliases: set[str] = set()
    for index, item in enumerate(cast(Sequence[object], entries)):
        label = f"character map characters[{index}]"
        record = _require_mapping(item, label)
        _require_keys(record, expected_keys, label)
        character_id = _require_str(record["character_id"], f"{label}.character_id")
        slug = _require_str(record["slug"], f"{label}.slug")
        if not _CHARACTER_ID.fullmatch(character_id):
            raise ConfigError(f"{label}.character_id is not a valid id: {character_id!r}")
        if not _SLUG.fullmatch(slug):
            raise ConfigError(f"{label}.slug is not a valid slug: {slug!r}")
        if character_id in ids:
            raise ConfigError(f"duplicate curated character id: {character_id!r}")
        if slug in slugs:
            raise ConfigError(f"duplicate curated character slug: {slug!r}")
        ids.add(character_id)
        slugs.add(slug)
        aliases_for_character = _require_aliases(record["aliases"], f"{label}.aliases")
        for alias in aliases_for_character:
            key = alias.casefold()
            if key in aliases:
                raise ConfigError(f"duplicate curated character alias: {alias!r}")
            aliases.add(key)
        result.append(
            CuratedCharacter(
                character_id=character_id,
                slug=slug,
                display_name=_require_str(record["display_name"], f"{label}.display_name"),
                aliases=aliases_for_character,
                provenance=_require_str(record["provenance"], f"{label}.provenance"),
            )
        )
    return tuple(result)


def character_map_payload(
    characters: Sequence[CuratedCharacter] | None = None,
    *,
    path: str | Path | None = None,
) -> dict[str, JsonValue]:
    """Return the immutable probe payload for the curated character map."""

    entries = load_character_map(path) if characters is None else characters
    return {
        "characters": tuple(
            {
                "character_id": item.character_id,
                "slug": item.slug,
                "display_name": item.display_name,
                "aliases": tuple(item.aliases),
                "provenance": item.provenance,
            }
            for item in entries
        )
    }


__all__ = [
    "CHARACTER_MAP_PATH",
    "CuratedCharacter",
    "character_map_payload",
    "load_character_map",
]
