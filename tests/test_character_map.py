"""Curated character-map loading contract tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from converter.compose.character_map import (
    CuratedCharacter,
    character_map_payload,
    load_character_map,
)
from converter.compose.errors import ConfigError


def _write_map(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")


def test_bundled_character_map_contains_curated_speaker_identities() -> None:
    entries = load_character_map()

    assert [entry.character_id for entry in entries] == ["narrator", "hidden-identity"]
    assert entries[0].aliases == ("Hint",)
    assert entries[1].aliases == ("???",)
    assert all(entry.provenance.startswith("curated:") for entry in entries)


def test_character_map_payload_matches_loaded_entries() -> None:
    entries = (
        CuratedCharacter(
            character_id="helper",
            slug="helper",
            display_name="Helper",
            aliases=("Hint",),
            provenance="curated: test",
        ),
    )

    payload = character_map_payload(entries)

    assert payload["characters"] == (
        {
            "character_id": "helper",
            "slug": "helper",
            "display_name": "Helper",
            "aliases": ("Hint",),
            "provenance": "curated: test",
        },
    )


def test_character_map_payload_loads_an_explicit_path(tmp_path: Path) -> None:
    path = tmp_path / "configured_map.json"
    _write_map(
        path,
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
        },
    )

    payload = character_map_payload(path=path)

    assert payload["characters"] == (
        {
            "character_id": "helper",
            "slug": "helper",
            "display_name": "Configured Helper",
            "aliases": ("Guide",),
            "provenance": "curated: configured",
        },
    )


def test_character_map_rejects_unknown_fields(tmp_path: Path) -> None:
    path = tmp_path / "character_map.json"
    _write_map(
        path,
        {
            "characters": [
                {
                    "character_id": "helper",
                    "slug": "helper",
                    "display_name": "Helper",
                    "aliases": ["Hint"],
                    "provenance": "curated: test",
                    "legacy": True,
                }
            ]
        },
    )

    with pytest.raises(ConfigError, match="invalid field set"):
        load_character_map(path)


def test_character_map_rejects_duplicate_aliases(tmp_path: Path) -> None:
    path = tmp_path / "character_map.json"
    _write_map(
        path,
        {
            "characters": [
                {
                    "character_id": "one",
                    "slug": "one",
                    "display_name": "One",
                    "aliases": ["Hint"],
                    "provenance": "curated: test",
                },
                {
                    "character_id": "two",
                    "slug": "two",
                    "display_name": "Two",
                    "aliases": ["hint"],
                    "provenance": "curated: test",
                },
            ]
        },
    )

    with pytest.raises(ConfigError, match="duplicate curated character alias"):
        load_character_map(path)
