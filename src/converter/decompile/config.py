"""Decompile configuration generation and loading."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]

from cli import success, warning

from .constants import CONFIG_PATH
from .scan import scan_source_files

PRESERVED_CONFIG_FIELDS = (
    "runtime_version",
    "launcher_name",
    "output_dir",
    "report_dir",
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
    source_path: Path,
    config_path: Path = CONFIG_PATH,
) -> Path:
    """Write the decompile configuration.

    Decompile records only the live root script set.  Extracted archive copies
    are never rewrite targets.  Fields that the decompile stage does not own
    are dropped instead of being carried forward.
    """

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

    config: dict[str, Any] = {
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
        "output_dir": preserved.get(
            "output_dir", _project_relative(game_folder / "composites")
        ),
        "report_dir": preserved.get(
            "report_dir", _project_relative(game_folder / "composites" / "reports")
        ),
    }

    _write_json_atomic(config_path, config)
    success(f"Created the decompile configuration: {config_path}")
    return config_path


def load_config(config_path: Path = CONFIG_PATH) -> dict:
    r"""Load the generated ``config.json``.

    Returns the parsed JSON dict, or an empty dict if the file is missing
    or invalid (so legacy callers can degrade gracefully).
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
