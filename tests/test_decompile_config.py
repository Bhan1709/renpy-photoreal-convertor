"""Strict decompile config generation and preservation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from converter.decompile import (
    CATEGORY_FOLDER_PATTERNS,
    COPY_EXTENSIONS,
    COPY_FILENAMES,
    IMAGE_EXTENSIONS,
)
from converter.decompile import config as config_module
from converter.decompile.config import load_config, write_config

EXPECTED_CONFIG_FIELDS = {
    "game_folder",
    "source_path",
    "runtime_base",
    "runtime_executable",
    "runtime_version",
    "launcher_name",
    "active_script_set",
    "output_dir",
    "report_dir",
}


def test_write_config_preserves_only_runtime_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(config_module, "PROJECT_ROOT", tmp_path)
    game_folder = tmp_path / "game"
    game_folder.mkdir()
    (game_folder / "script.rpy").write_text("label start:\n    pass\n", encoding="utf-8")
    (game_folder / "archive").mkdir()
    (game_folder / "archive" / "script.rpy").write_text("stale\n", encoding="utf-8")

    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "schema": 1,
                "compose_modes": ["cfg"],
                "path_aliases": {"chars/a/a.png": "chars/a/b.png"},
                "probe": {
                    "max_candidates": 17,
                    "script_play_audit": True,
                    "script_play_audit_max_statements": 9,
                },
                "determinism_profiles": {"custom": {"seed": 9}},
                "render": {"policy": "unresolved-only"},
                "output_dir": "custom/composites",
                "report_dir": "custom/reports",
                "runtime_manifest_path": "custom/reports/manifest.json",
                "character_manifest_path": "custom/reports/characters.json",
                "declaration_path": "game/zz_generated_composites.rpy",
                "report_path": "custom/reports/report.json",
                "runtime_version": "8.3.1",
                "launcher_name": "Example.py",
            }
        ),
        encoding="utf-8",
    )

    written = write_config(
        game_folder,
        source_path=tmp_path / "runtime",
        config_path=config_path,
    )

    payload = json.loads(written.read_text(encoding="utf-8"))
    assert set(payload) == EXPECTED_CONFIG_FIELDS
    assert payload["active_script_set"] == ["script.rpy"]
    assert payload["runtime_version"] == "8.3.1"
    assert payload["launcher_name"] == "Example.py"
    assert payload["output_dir"] == "custom/composites"
    assert payload["report_dir"] == "custom/reports"
    for obsolete in (
        "compose_modes",
        "path_aliases",
        "extracted_archives",
        "source_game",
        "probe",
        "determinism_profiles",
        "active_determinism_profile",
        "render",
        "runtime_manifest_path",
        "character_manifest_path",
        "declaration_path",
        "report_path",
        "image_categories",
    ):
        assert obsolete not in payload
    assert not list(config_path.parent.glob("*.tmp"))


def test_write_config_emits_exactly_the_documented_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(config_module, "PROJECT_ROOT", tmp_path)
    game_folder = tmp_path / "game"
    game_folder.mkdir()
    (game_folder / "script.rpy").write_text("label start:\n    pass\n", encoding="utf-8")

    config_path = tmp_path / "config.json"
    written = write_config(
        game_folder,
        source_path=tmp_path / "runtime",
        config_path=config_path,
    )

    payload = json.loads(written.read_text(encoding="utf-8"))
    assert set(payload) == EXPECTED_CONFIG_FIELDS


def test_load_config_returns_empty_dict_for_non_object_json(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    config_path.write_text("[]", encoding="utf-8")

    assert load_config(config_path) == {}


def test_write_config_keeps_existing_file_when_serialisation_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(config_module, "PROJECT_ROOT", tmp_path)
    game_folder = tmp_path / "game"
    game_folder.mkdir()
    config_path = tmp_path / "config.json"
    original = '{"existing": true}\n'
    config_path.write_text(original, encoding="utf-8")

    def fail_dump(*_args: object, **_kwargs: object) -> None:
        raise TypeError("cannot serialise config")

    monkeypatch.setattr(config_module.json, "dump", fail_dump)
    with pytest.raises(TypeError):
        write_config(
            game_folder,
            source_path=tmp_path / "runtime",
            config_path=config_path,
        )

    assert config_path.read_text(encoding="utf-8") == original
    assert not list(config_path.parent.glob("*.tmp"))


def test_exported_extension_sets_are_read_only() -> None:
    assert ".rpy" in COPY_EXTENSIONS
    assert "_ren.py" in COPY_FILENAMES
    assert ".png" in IMAGE_EXTENSIONS

    with pytest.raises(AttributeError):
        COPY_EXTENSIONS.add(".txt")
    with pytest.raises(AttributeError):
        COPY_FILENAMES.add("other.py")
    with pytest.raises(AttributeError):
        IMAGE_EXTENSIONS.add(".gif")


def test_exported_category_patterns_are_read_only() -> None:
    assert "bgs" in CATEGORY_FOLDER_PATTERNS["bg"]

    with pytest.raises(TypeError):
        CATEGORY_FOLDER_PATTERNS["bg"] = frozenset({"backgrounds"})
    with pytest.raises(AttributeError):
        CATEGORY_FOLDER_PATTERNS["bg"].add("backdrop")
