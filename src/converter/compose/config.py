"""Strict configuration for the runtime-backed compose pipeline.

There are no compatibility aliases in this module.  A config that contains an
obsolete compose field is rejected so a stale decompile output cannot silently
select legacy behavior.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

from ..utility.game_scripts import GENERATED_DECLARATION_NAME
from ..utility.immutability import JsonValue, freeze_mapping
from ..utility.safe_paths import UnsafePathError, safe_relative_path
from .character_map import CuratedCharacter, load_character_map
from .character_map import character_map_payload as build_character_map_payload
from .errors import ConfigError
from .reachability.cfg import CandidateScope

PROJECT_ROOT: Path = Path(__file__).resolve().parents[3]
RENDERER_POLICIES: frozenset[str] = frozenset({"capability"})
VALIDATION_MODES: frozenset[str] = frozenset({"validate", "optimized"})
OUTPUT_FORMATS: frozenset[str] = frozenset({"webp", "png"})
BLEND_POLICIES: frozenset[str] = frozenset({"premultiplied", "proof_exact"})
DEFAULT_DETERMINISM_PROFILE = "default"


def _resolve_project(value: str) -> Path:
    """Resolve one config path against the repository root."""
    path = Path(value)
    return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def _require_object(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ConfigError(f"'{label}' must be an object")
    return cast(dict[str, object], value)


def _read_config(config_path: Path) -> dict[str, object]:
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(
            f"could not load config.json at {config_path}: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise ConfigError(f"config.json at {config_path} must contain an object")
    return cast(dict[str, object], payload)


def _reject_obsolete_fields(data: Mapping[str, object]) -> None:
    """Reject every field that belonged to the deleted compose pipeline."""
    obsolete = {
        "schema",
        "compose_modes",
        "fallback_enabled",
        "fallback_command",
        "fallback_max_usages",
        "fallback_timeout_seconds",
        "fallback_max_output_bytes",
        "fallback_max_workspace_bytes",
        "manifest_index_path",
        "manifest_path",
        "path_aliases",
        "native_cache_enabled",
        "image_categories",
        "extracted_archives",
        "rpy_files",
        "ren_py_files",
    }
    found = sorted(set(data) & obsolete)
    if found:
        raise ConfigError(
            "config.json uses deleted compose fields: " + ", ".join(found)
        )


def _required_str(data: Mapping[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"'{key}' must be a non-empty string")
    return value


def _optional_str(data: Mapping[str, object], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"'{key}' must be a string or null")
    return value or None


def _path(data: Mapping[str, object], key: str) -> Path:
    return _resolve_project(_required_str(data, key))


def _optional_path(data: Mapping[str, object], key: str) -> Path | None:
    value = _optional_str(data, key)
    return None if value is None else _resolve_project(value)


def _string_tuple(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise ConfigError(f"'{label}' must be a list of strings")
    result: list[str] = []
    for item in cast(Sequence[object], value):
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"'{label}' must contain non-empty strings")
        result.append(item.replace("\\", "/").strip())
    if len(set(result)) != len(result):
        raise ConfigError(f"'{label}' contains duplicate entries")
    return tuple(result)


def _relative_script(value: str) -> str:
    try:
        path = safe_relative_path(value, field_name="active script")
    except UnsafePathError as exc:
        raise ConfigError(f"unsafe active script path: {value!r}") from exc
    if path.suffix not in {".rpy", ".py"}:
        raise ConfigError(f"active script must be .rpy or _ren.py: {value!r}")
    if path.name.endswith(".py") and not path.name.endswith("_ren.py"):
        raise ConfigError(f"active Python script must end in _ren.py: {value!r}")
    return path.as_posix()


def _int(data: Mapping[str, object], key: str, *, minimum: int = 0) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ConfigError(f"'{key}' must be an integer >= {minimum}")
    return value


def _float(data: Mapping[str, object], key: str, *, minimum: float = 0.0) -> float:
    value = data.get(key)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) < minimum
    ):
        raise ConfigError(f"'{key}' must be a finite number >= {minimum}")
    return float(value)


def _bool(data: Mapping[str, object], key: str) -> bool:
    value = data.get(key)
    if not isinstance(value, bool):
        raise ConfigError(f"'{key}' must be a boolean")
    return value


def _json_mapping(value: object, label: str) -> dict[str, JsonValue]:
    raw = _require_object(value, label)
    result: dict[str, JsonValue] = {}
    for key, item in raw.items():
        try:
            result[key] = cast(JsonValue, item)
        except TypeError as exc:  # pragma: no cover - defensive
            raise ConfigError(f"'{label}.{key}' is not a JSON value") from exc
    return result


def _scope(data: Mapping[str, object]) -> CandidateScope:
    """Read the optional composite scope from a render configuration."""

    raw = data.get("scope")
    if raw is None:
        return CandidateScope()
    scope = _require_object(raw, "render.scope")
    include_layered = scope.get("include_layered", True)
    if not isinstance(include_layered, bool):
        raise ConfigError("'render.scope.include_layered' must be a boolean")
    prefixes = scope.get("background_prefixes", ("bgs/",))
    if not isinstance(prefixes, list) or not all(
        isinstance(item, str) for item in prefixes
    ):
        raise ConfigError("'render.scope.background_prefixes' must be a list of strings")
    return CandidateScope(
        include_layered=include_layered,
        background_prefixes=tuple(prefixes),
    )


@dataclass(frozen=True)
class GameConfig:
    """The authoritative configuration for one runtime-backed compose run."""

    name: str
    game_root: Path
    runtime_base: Path
    runtime_executable: Path
    active_script_set: tuple[str, ...]
    source_path: Path | None = None
    character_map_path: Path | None = None
    runtime_version: str = ""
    launcher_name: str = ""
    probe_timeout_seconds: float = 300.0
    probe_max_usages: int = 20000
    probe_max_candidates: int = 512
    probe_max_output_bytes: int = 64 * 1024 * 1024
    probe_script_play_audit: bool = False
    probe_script_play_audit_max_statements: int = 64
    probe_workspace_root: Path | None = None
    determinism_profiles: Mapping[str, Mapping[str, JsonValue]] = field(
        default_factory=dict
    )
    active_determinism_profile: str = DEFAULT_DETERMINISM_PROFILE
    renderer_policy: Literal["capability"] = "capability"
    validation_mode: Literal["validate", "optimized"] = "validate"
    render_scope: CandidateScope = field(default_factory=CandidateScope)
    render_cache_enabled: bool = True
    render_cache_dir: Path | None = None
    render_workers: int = 1
    output_format: Literal["webp", "png"] = "webp"
    blend_policy: Literal["premultiplied", "proof_exact"] = "premultiplied"
    strict_proofs: bool = True
    output_dir: Path | None = None
    report_dir: Path | None = None
    runtime_manifest_path: Path | None = None
    character_manifest_path: Path | None = None
    declaration_path: Path | None = None
    report_path: Path | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "active_script_set", tuple(self.active_script_set)
        )
        if not self.active_script_set:
            raise ConfigError("'active_script_set' cannot be empty")
        object.__setattr__(
            self,
            "determinism_profiles",
            freeze_mapping(
                {
                    name: dict(profile)
                    for name, profile in self.determinism_profiles.items()
                }
            ),
        )
        if self.active_determinism_profile not in self.determinism_profiles:
            raise ConfigError(
                "unknown active determinism profile: "
                f"{self.active_determinism_profile!r}"
            )
        if self.renderer_policy not in RENDERER_POLICIES:
            raise ConfigError(f"unknown renderer policy: {self.renderer_policy!r}")
        if self.validation_mode not in VALIDATION_MODES:
            raise ConfigError(
                f"unknown validation mode: {self.validation_mode!r}"
            )
        if self.output_format not in OUTPUT_FORMATS:
            raise ConfigError(f"unknown output format: {self.output_format!r}")
        if self.blend_policy not in BLEND_POLICIES:
            raise ConfigError(f"unknown blend policy: {self.blend_policy!r}")
        for field_name in ("probe_timeout_seconds",):
            if not math.isfinite(float(getattr(self, field_name))):
                raise ConfigError(f"'{field_name}' must be finite")
        if self.probe_timeout_seconds <= 0:
            raise ConfigError("'probe_timeout_seconds' must be positive")
        if self.probe_max_usages < 0:
            raise ConfigError("'probe_max_usages' cannot be negative")
        if self.probe_max_candidates < 0:
            raise ConfigError("'probe_max_candidates' cannot be negative")
        if self.probe_max_output_bytes < 0:
            raise ConfigError("'probe_max_output_bytes' cannot be negative")
        if self.probe_script_play_audit_max_statements < 0:
            raise ConfigError(
                "'probe_script_play_audit_max_statements' cannot be negative"
            )
        if self.render_workers < 1:
            raise ConfigError("'render_workers' must be at least 1")

    @property
    def determinism(self) -> Mapping[str, JsonValue]:
        """Return the selected determinism context."""
        return self.determinism_profiles[self.active_determinism_profile]

    def curated_characters(self) -> tuple[CuratedCharacter, ...]:
        """Load the curated identities configured for this compose run."""

        return load_character_map(self.character_map_path)

    def character_map_payload(self) -> dict[str, JsonValue]:
        """Return the probe payload for the configured curated character map."""

        return build_character_map_payload(self.curated_characters())

    def resolved_paths(self) -> dict[str, Path]:
        """Return output paths resolved to absolute locations."""
        output = self.output_dir or (self.game_root / "composites")
        report = self.report_dir or (output / "reports")
        cache = self.render_cache_dir or (output / "cache")
        return {
            "output_dir": output,
            "report_dir": report,
            "cache_dir": cache,
            "manifest_path": self.runtime_manifest_path
            or (report / "runtime_manifest.json"),
            "character_manifest_path": self.character_manifest_path
            or (report / "character_manifest.json"),
            "declaration_path": self.declaration_path
            or (self.game_root / GENERATED_DECLARATION_NAME),
            "report_path": self.report_path or (report / "compose_report.json"),
        }

    def to_dict(self) -> dict[str, object]:
        """Serialize the config to its canonical JSON shape."""
        paths = self.resolved_paths()
        return {
            "game_folder": str(self.game_root),
            "source_game": self.name,
            "source_path": None if self.source_path is None else str(self.source_path),
            "character_map_path": (
                None
                if self.character_map_path is None
                else str(self.character_map_path)
            ),
            "runtime_base": str(self.runtime_base),
            "runtime_executable": str(self.runtime_executable),
            "runtime_version": self.runtime_version,
            "launcher_name": self.launcher_name,
            "active_script_set": list(self.active_script_set),
            "probe": {
                "timeout_seconds": self.probe_timeout_seconds,
                "max_usages": self.probe_max_usages,
                "max_candidates": self.probe_max_candidates,
                "max_output_bytes": self.probe_max_output_bytes,
                "script_play_audit": self.probe_script_play_audit,
                "script_play_audit_max_statements": (
                    self.probe_script_play_audit_max_statements
                ),
                "workspace_root": (
                    None
                    if self.probe_workspace_root is None
                    else str(self.probe_workspace_root)
                ),
            },
            "determinism_profiles": {
                name: dict(profile)
                for name, profile in self.determinism_profiles.items()
            },
            "active_determinism_profile": self.active_determinism_profile,
            "render": {
                "policy": self.renderer_policy,
                "validation_mode": self.validation_mode,
                "scope": {
                    "include_layered": self.render_scope.include_layered,
                    "background_prefixes": list(
                        self.render_scope.background_prefixes
                    ),
                },
                "cache_enabled": self.render_cache_enabled,
                "cache_dir": str(paths["cache_dir"]),
                "workers": self.render_workers,
                "output_format": self.output_format,
                "blend_policy": self.blend_policy,
                "strict_proofs": self.strict_proofs,
            },
            "output_dir": str(paths["output_dir"]),
            "report_dir": str(paths["report_dir"]),
            "runtime_manifest_path": str(paths["manifest_path"]),
            "character_manifest_path": str(paths["character_manifest_path"]),
            "declaration_path": str(paths["declaration_path"]),
            "report_path": str(paths["report_path"]),
        }


def load_config(config_path: str | Path) -> GameConfig:
    """Load a strict runtime compose configuration."""
    path = Path(config_path)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    data = _read_config(path.resolve())
    _reject_obsolete_fields(data)

    game_root = _path(data, "game_folder")
    if not game_root.is_dir():
        raise ConfigError(f"game folder does not exist: {game_root}")
    runtime_base = _path(data, "runtime_base")
    if not runtime_base.is_dir():
        raise ConfigError(f"runtime base does not exist: {runtime_base}")
    runtime_executable = _path(data, "runtime_executable")
    if not runtime_executable.is_file():
        raise ConfigError(
            f"runtime executable does not exist: {runtime_executable}"
        )

    active_scripts = tuple(
        _relative_script(value)
        for value in _string_tuple(
            data.get("active_script_set"), "active_script_set"
        )
    )
    for relative in active_scripts:
        script = game_root / Path(*relative.split("/"))
        if not script.is_file():
            raise ConfigError(f"active script does not exist: {script}")

    character_map_path = _optional_path(data, "character_map_path")
    if character_map_path is not None and not character_map_path.is_file():
        raise ConfigError(f"character map does not exist: {character_map_path}")

    probe = _require_object(data.get("probe"), "probe")
    render = _require_object(data.get("render"), "render")
    profiles = _require_object(
        data.get("determinism_profiles"), "determinism_profiles"
    )
    determinism_profiles: dict[str, dict[str, JsonValue]] = {}
    for name, profile in profiles.items():
        if not isinstance(name, str) or not name:
            raise ConfigError("determinism profile names must be non-empty strings")
        determinism_profiles[name] = _json_mapping(profile, f"determinism_profiles.{name}")
    if DEFAULT_DETERMINISM_PROFILE not in determinism_profiles:
        raise ConfigError(
            f"'determinism_profiles' must define {DEFAULT_DETERMINISM_PROFILE!r}"
        )
    policy = render.get("policy")
    if policy not in RENDERER_POLICIES:
        raise ConfigError(f"invalid render policy: {policy!r}")
    validation_mode = render.get("validation_mode", "validate")
    if validation_mode not in VALIDATION_MODES:
        raise ConfigError(f"invalid validation mode: {validation_mode!r}")

    workspace = _optional_path(probe, "workspace_root")
    if workspace is not None:
        workspace.mkdir(parents=True, exist_ok=True)
    script_play_audit = (
        _bool(probe, "script_play_audit")
        if "script_play_audit" in probe
        else False
    )
    script_play_audit_max_statements = (
        _int(probe, "script_play_audit_max_statements")
        if "script_play_audit_max_statements" in probe
        else 64
    )

    return GameConfig(
        name=_required_str(data, "source_game"),
        game_root=game_root,
        runtime_base=runtime_base,
        runtime_executable=runtime_executable,
        active_script_set=active_scripts,
        source_path=_optional_path(data, "source_path"),
        character_map_path=character_map_path,
        runtime_version=_optional_str(data, "runtime_version") or "",
        launcher_name=_optional_str(data, "launcher_name") or "",
        probe_timeout_seconds=_float(
            probe, "timeout_seconds", minimum=0.0
        )
        or 300.0,
        probe_max_usages=_int(probe, "max_usages"),
        probe_max_candidates=_int(probe, "max_candidates"),
        probe_max_output_bytes=_int(probe, "max_output_bytes"),
        probe_script_play_audit=script_play_audit,
        probe_script_play_audit_max_statements=script_play_audit_max_statements,
        probe_workspace_root=workspace,
        determinism_profiles=determinism_profiles,
        active_determinism_profile=_required_str(
            data, "active_determinism_profile"
        ),
        renderer_policy=cast(Literal["capability"], policy),
        validation_mode=cast(Literal["validate", "optimized"], validation_mode),
        render_scope=_scope(render),
        render_cache_enabled=_bool(render, "cache_enabled"),
        render_cache_dir=_optional_path(render, "cache_dir"),
        render_workers=_int(render, "workers", minimum=1),
        output_format=cast(
            Literal["webp", "png"],
            render.get("output_format", "webp"),
        ),
        blend_policy=cast(
            Literal["premultiplied", "proof_exact"],
            render.get("blend_policy", "premultiplied"),
        ),
        strict_proofs=_bool(render, "strict_proofs"),
        output_dir=_optional_path(data, "output_dir"),
        report_dir=_optional_path(data, "report_dir"),
        runtime_manifest_path=_optional_path(data, "runtime_manifest_path"),
        character_manifest_path=_optional_path(data, "character_manifest_path"),
        declaration_path=_optional_path(data, "declaration_path"),
        report_path=_optional_path(data, "report_path"),
    )


__all__ = [
    "DEFAULT_DETERMINISM_PROFILE",
    "PROJECT_ROOT",
    "GameConfig",
    "load_config",
]
