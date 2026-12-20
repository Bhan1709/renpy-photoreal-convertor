"""Configuration for the composite generation stage."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
# NOTE: this assumes the package lives at <root>/src/converter/composite —
# true for this repo's src layout and its mise/uv workflow. A wheel/zip
# install would resolve to site-packages; pass an absolute config_path then.
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "src" / "converter" / "config.json"


@dataclass(frozen=True)
class CompositeConfig:
    config_path: Path
    game_folder: Path
    source_path: Path
    runtime_base: Path
    runtime_executable: Path | None
    runtime_version: str
    launcher_name: str
    active_script_set: tuple[str, ...]
    output_dir: Path
    report_dir: Path
    raw: dict[str, Any]
    # Render composites that no script can consume (no runtime/static usage,
    # no dependency closure, no playthrough witness). Default False: the
    # generation skips them as unused so every emitted output has a
    # consumption path. Set true in config.json to render them anyway.
    render_unused: bool = False

    @property
    def project_root(self) -> Path:
        return PROJECT_ROOT


def _resolve(value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()


def load_composite_config(config_path: Path = DEFAULT_CONFIG_PATH) -> CompositeConfig:
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FileNotFoundError(
            f"Missing config.json at {config_path}. Run decompile first."
        ) from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid config.json at {config_path}: {exc}") from exc

    if not isinstance(payload, dict):
        raise TypeError("config.json must contain an object")

    for key in ("game_folder", "output_dir", "report_dir", "active_script_set"):
        if key not in payload:
            raise ValueError(f"config.json missing required field: {key}")

    active = payload.get("active_script_set")
    if not isinstance(active, list) or not all(isinstance(x, str) for x in active):
        raise ValueError("active_script_set must be a list of strings")

    game_folder = _resolve(str(payload["game_folder"]))
    source_path = _resolve(str(payload.get("source_path") or payload["game_folder"]))
    runtime_base = _resolve(str(payload.get("runtime_base") or source_path))
    runtime_exe_raw = str(payload.get("runtime_executable") or "").strip()
    runtime_executable = _resolve(runtime_exe_raw) if runtime_exe_raw else None

    return CompositeConfig(
        config_path=config_path.resolve(),
        game_folder=game_folder,
        source_path=source_path,
        runtime_base=runtime_base,
        runtime_executable=runtime_executable,
        runtime_version=str(payload.get("runtime_version") or ""),
        launcher_name=str(payload.get("launcher_name") or ""),
        active_script_set=tuple(active),
        output_dir=_resolve(str(payload["output_dir"])),
        report_dir=_resolve(str(payload["report_dir"])),
        raw=dict(payload),
        render_unused=bool(payload.get("render_unused", False)),
    )
