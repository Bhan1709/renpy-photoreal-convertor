"""Decompile configuration generation and loading."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]

from cli import success, warning

from .constants import CONFIG_PATH
from .extract import ArchiveExtraction
from .scan import scan_source_files

PRESERVED_CONFIG_FIELDS = (
    "runtime_version",
    "launcher_name",
    "probe",
    "determinism_profiles",
    "active_determinism_profile",
    "render",
    "output_dir",
    "report_dir",
    "runtime_manifest_path",
    "character_manifest_path",
    "declaration_path",
    "report_path",
)

DEFAULT_PROBE: Mapping[str, object] = MappingProxyType(
    {
        "timeout_seconds": 300.0,
        "max_usages": 20000,
        "max_candidates": 512,
        "max_output_bytes": 64 * 1024 * 1024,
        "script_play_audit": False,
        "script_play_audit_max_statements": 64,
        "workspace_root": None,
    }
)
DEFAULT_DETERMINISM_PROFILES: Mapping[str, Mapping[str, object]] = MappingProxyType(
    {
        "default": {
            "seed": 1,
            "language": "english",
            "platform": "windows",
            "variant": None,
            "input_responses": [],
            "menu_choices": [],
            "persistent": {},
            "label_entries": [],
        }
    }
)
DEFAULT_RENDER: Mapping[str, object] = MappingProxyType(
    {
        "policy": "capability",
        "cache_enabled": True,
        "workers": 4,
        "output_format": "webp",
        "blend_policy": "premultiplied",
        "strict_proofs": True,
    }
)


def _load_existing_config(config_path: Path) -> dict[str, Any]:
    """Load an existing config for preserving user-controlled fields."""
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _preserved_fields(config_path: Path) -> dict[str, Any]:
    """Return supported user-controlled fields from an existing config."""
    existing = _load_existing_config(config_path)
    return {
        key: existing[key]
        for key in PRESERVED_CONFIG_FIELDS
        if key in existing
    }


def _archive_metadata(
    entry: ArchiveExtraction | Mapping[str, str],
    game_folder: Path,
) -> dict[str, str]:
    """Normalize one archive metadata entry."""
    if isinstance(entry, ArchiveExtraction):
        return entry.metadata(game_folder)

    archive = str(entry.get("archive", ""))
    extracted_folder = str(entry.get("extracted_folder", ""))
    if not archive or not extracted_folder:
        raise ValueError("archive metadata requires 'archive' and 'extracted_folder'")
    return {"archive": archive, "extracted_folder": extracted_folder}


def _write_json_atomic(config_path: Path, payload: Mapping[str, Any]) -> None:
    """Write JSON through a temporary file and atomically replace the target."""
    config_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{config_path.name}.",
            suffix=".tmp",
            dir=config_path.parent,
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(temporary_path, config_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _project_relative(path: Path) -> str:
    """Return one path relative to the repository root with forward slashes."""
    absolute = path if path.is_absolute() else (PROJECT_ROOT / path)
    return os.path.relpath(absolute.resolve(), PROJECT_ROOT).replace("\\", "/")


def _runtime_executable(runtime_base: Path) -> Path | None:
    """Find the bundled Python interpreter for one Ren'Py project."""
    candidates = sorted((runtime_base / "lib").glob("py3-*/python.exe"))
    candidates.extend(sorted((runtime_base / "lib").glob("py3-*/python")))
    return candidates[0] if candidates else None


def write_config(
    game_folder: Path,
    source_game: str,
    source_path: Path,
    extracted_archives: Sequence[ArchiveExtraction | Mapping[str, str]] | None = None,
    image_categories: dict | None = None,
    config_path: Path = CONFIG_PATH,
) -> Path:
    """Write the strict runtime compose configuration.

    Decompile records only the live root script set.  Extracted archive copies
    are never rewrite targets.  Obsolete compose fields are dropped instead of
    being carried forward.
    """
    del extracted_archives, image_categories
    source_files = scan_source_files(game_folder)
    active_scripts = [
        relative
        for relative in source_files["rpy"] + source_files["ren_py"]
        if "/" not in relative
    ]
    runtime_base = source_path if source_path.is_dir() else game_folder.parent
    executable = _runtime_executable(runtime_base)
    launchers = sorted(runtime_base.glob("*.py"))

    preserved = _preserved_fields(config_path)
    probe = dict(DEFAULT_PROBE)
    probe.update(preserved.get("probe") or {})
    profiles = dict(DEFAULT_DETERMINISM_PROFILES)
    profiles.update(preserved.get("determinism_profiles") or {})
    render = dict(DEFAULT_RENDER)
    render.update(preserved.get("render") or {})

    config: dict[str, Any] = {
        "source_game": source_game,
        "game_folder": _project_relative(game_folder),
        "source_path": _project_relative(source_path),
        "runtime_base": _project_relative(runtime_base),
        "runtime_executable": (
            _project_relative(executable) if executable is not None else ""
        ),
        "runtime_version": preserved.get("runtime_version", ""),
        "launcher_name": preserved.get(
            "launcher_name", launchers[0].name if launchers else ""
        ),
        "active_script_set": active_scripts,
        "probe": probe,
        "determinism_profiles": profiles,
        "active_determinism_profile": preserved.get(
            "active_determinism_profile", "default"
        ),
        "render": render,
        "output_dir": preserved.get(
            "output_dir", _project_relative(game_folder / "composites")
        ),
        "report_dir": preserved.get(
            "report_dir", _project_relative(game_folder / "composites" / "reports")
        ),
        "runtime_manifest_path": preserved.get(
            "runtime_manifest_path",
            _project_relative(
                game_folder / "composites" / "reports" / "runtime_manifest.json"
            ),
        ),
        "character_manifest_path": preserved.get(
            "character_manifest_path",
            _project_relative(
                game_folder / "composites" / "reports" / "character_manifest.json"
            ),
        ),
        "declaration_path": preserved.get(
            "declaration_path",
            _project_relative(game_folder / "zz_generated_composites.rpy"),
        ),
        "report_path": preserved.get(
            "report_path",
            _project_relative(
                game_folder / "composites" / "reports" / "compose_report.json"
            ),
        ),
    }

    _write_json_atomic(config_path, config)
    success(f"Created the runtime compose configuration: {config_path}")
    return config_path


def load_config(config_path: Path = CONFIG_PATH) -> dict:
    r"""Load the generated ``config.json``.

    Returns the parsed JSON dict, or an empty dict if the file is missing
    or invalid (so legacy callers can degrade gracefully).  New code that
    requires a valid config should use
    :func:`converter.compose.config.load_config` instead.
    """
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError) as exc:
        warning(f"Could not load the game configuration from {config_path}: {exc}")
        return {}
    return payload if isinstance(payload, dict) else {}


__all__ = [
    "PRESERVED_CONFIG_FIELDS",
    "load_config",
    "write_config",
]
