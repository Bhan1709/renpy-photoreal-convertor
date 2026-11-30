"""Host-side request contract for one disposable Ren'Py runtime probe."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ...utility.immutability import JsonValue, thaw_json
from ..runtime_manifest.schema import CandidateRecord


def _freeze_string_mapping(value: Mapping[str, str]) -> Mapping[str, str]:
    """Return a detached, read-only string mapping."""
    return MappingProxyType(dict(value))


def _freeze_json_mapping(value: Mapping[str, JsonValue]) -> Mapping[str, JsonValue]:
    """Return a detached, read-only JSON mapping."""
    frozen: dict[str, JsonValue] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise TypeError("probe mapping keys must be strings")
        frozen[key] = thaw_json(item)  # type: ignore[assignment]
    return MappingProxyType(frozen)


@dataclass(frozen=True)
class ProbeRequest:
    """Describe one disposable runtime probe invocation."""

    game_base: Path
    game_dir: Path
    manifest_path: Path | None = None
    character_manifest_path: Path | None = None
    workspace_root: Path | None = None
    proof_dir: Path | None = None
    python_executable: Path | None = None
    launcher_name: str = ""
    timeout_seconds: float = 300.0
    max_usages: int = 20000
    max_candidates: int = 512
    max_output_bytes: int = 64 * 1024 * 1024
    script_play_audit: bool = False
    script_play_audit_max_statements: int = 64
    determinism: Mapping[str, JsonValue] = field(default_factory=dict)
    active_script_set: tuple[str, ...] = ()
    candidates: tuple[CandidateRecord, ...] = ()
    guards: Mapping[str, JsonValue] = field(default_factory=dict)
    profile: Mapping[str, JsonValue] = field(default_factory=dict)
    source_bindings: Mapping[str, str] = field(default_factory=dict)
    store_defaults: Mapping[str, JsonValue] = field(default_factory=dict)
    strict_proofs: bool = True
    renderer_policy: str = "capability"
    validation_mode: str = "validate"
    validation_receipt: Mapping[str, JsonValue] = field(default_factory=dict)
    validation_fingerprint: str = ""
    probe_inputs: Mapping[str, JsonValue] = field(default_factory=dict)
    scope: Mapping[str, JsonValue] = field(default_factory=dict)
    character_map: Mapping[str, JsonValue] = field(default_factory=dict)
    harvest_ast_usages: bool = True
    copy_assets: bool = True
    keep_workspace: bool = False

    def __post_init__(self) -> None:
        if not self.game_base.is_dir():
            raise ValueError(f"game base directory does not exist: {self.game_base}")
        if not self.game_dir.is_dir():
            raise ValueError(f"game directory does not exist: {self.game_dir}")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.max_usages < 0:
            raise ValueError("max_usages cannot be negative")
        if self.max_candidates < 0:
            raise ValueError("max_candidates cannot be negative")
        if self.max_output_bytes <= 0:
            raise ValueError("max_output_bytes must be positive")
        if self.script_play_audit_max_statements < 0:
            raise ValueError("script_play_audit_max_statements cannot be negative")
        if self.validation_mode not in {"validate", "optimized"}:
            raise ValueError(f"invalid validation mode: {self.validation_mode!r}")
        object.__setattr__(self, "active_script_set", tuple(self.active_script_set))
        object.__setattr__(self, "candidates", tuple(self.candidates))
        object.__setattr__(self, "determinism", _freeze_json_mapping(self.determinism))
        object.__setattr__(self, "guards", _freeze_json_mapping(self.guards))
        object.__setattr__(self, "profile", _freeze_json_mapping(self.profile))
        object.__setattr__(
            self, "validation_receipt", _freeze_json_mapping(self.validation_receipt)
        )
        object.__setattr__(
            self, "probe_inputs", _freeze_json_mapping(self.probe_inputs)
        )
        object.__setattr__(
            self, "source_bindings", _freeze_string_mapping(self.source_bindings)
        )
        object.__setattr__(
            self, "store_defaults", _freeze_json_mapping(self.store_defaults)
        )
        object.__setattr__(self, "scope", _freeze_json_mapping(self.scope))
        object.__setattr__(
            self, "character_map", _freeze_json_mapping(self.character_map)
        )

    @property
    def determinism_context(self) -> str:
        """Return the stable identity of this probe's determinism context."""
        payload = thaw_json(self.determinism)
        encoded = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return encoded

    def payload(self) -> dict[str, Any]:
        """Return the deterministic JSON payload consumed by the injected probe."""
        payload: dict[str, Any] = {
            "game_base": str(self.game_base.resolve()),
            "game_dir": str(self.game_dir.resolve()),
            "manifest_path": None if self.manifest_path is None else str(self.manifest_path),
            "workspace_root": (
                None if self.workspace_root is None else str(self.workspace_root)
            ),
            "proof_dir": None if self.proof_dir is None else str(self.proof_dir),
            "python_executable": (
                None if self.python_executable is None else str(self.python_executable)
            ),
            "launcher_name": self.launcher_name,
            "timeout_seconds": self.timeout_seconds,
            "max_usages": self.max_usages,
            "max_candidates": self.max_candidates,
            "max_output_bytes": self.max_output_bytes,
            "script_play_audit": self.script_play_audit,
            "script_play_audit_max_statements": (
                self.script_play_audit_max_statements
            ),
            "determinism": thaw_json(self.determinism),
            "determinism_context": self.determinism_context,
            "active_script_set": list(self.active_script_set),
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "guards": thaw_json(self.guards),
            "profile": thaw_json(self.profile),
            "source_bindings": dict(self.source_bindings),
            "store_defaults": thaw_json(self.store_defaults),
            "strict_proofs": self.strict_proofs,
            "renderer_policy": self.renderer_policy,
            "validation_mode": self.validation_mode,
            "validation_receipt": thaw_json(self.validation_receipt),
            "validation_fingerprint": self.validation_fingerprint,
            "probe_inputs": thaw_json(self.probe_inputs),
            "scope": thaw_json(self.scope),
            "character_map": thaw_json(self.character_map),
            "harvest_ast_usages": self.harvest_ast_usages,
            "copy_assets": self.copy_assets,
            "keep_workspace": self.keep_workspace,
            "source_game_root": str(self.game_dir.resolve()),
            "source_game_dir": str(self.game_dir.resolve()),
        }
        return thaw_json(payload)  # type: ignore[return-value]


__all__ = ["CandidateRecord", "ProbeRequest"]
