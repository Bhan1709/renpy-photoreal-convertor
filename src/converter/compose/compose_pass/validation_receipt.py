"""Fail-closed validation receipt contract for ConditionSwitch host proofs.

A receipt is evidence, not permission.  It can only be created by a
``validate`` run whose host composites matched retained runtime proofs for at
least one resolved stack and produced zero mismatches.  ``optimized`` runs may
carry that receipt forward, but only while the probe-validity inputs and the
game assets still hash to the same fingerprint.  Any drift or missing evidence
fails closed.

The fingerprint deliberately excludes ``validation_mode``: switching from
``validate`` to ``optimized`` is the intended transition that consumes an
accepted receipt.  The mode is checked separately by the probe gate and by
manifest validation.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from ...utility.atomic import json_payload_digest
from ...utility.immutability import JsonValue, thaw_json
from ..config import GameConfig
from ..reachability import collect_store_defaults
from ..render.guards import normalize_source_path
from ..render.hashes import memoized_sha256_file
from ..runtime_manifest.schema import RuntimeManifest

VALIDATION_RECEIPT_KEYS = frozenset(
    {
        "accepted",
        "validation_mode",
        "probe_inputs_fingerprint",
        "validated_stack_hashes",
        "proof_backed_host_matches",
        "mismatches",
        "outcomes",
    }
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ASSET_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tga", ".avif"}
)
_EXCLUDED_DIRS = frozenset({"saves", "cache", "composites"})
_CONTRACT_FILES = (
    "config.py",
    "runtime_probe/injected_probe.py",
    "runtime_probe/runner.py",
    "runtime_probe/schema.py",
    "compose_pass/validation_receipt.py",
    "compose_pass/orchestrate.py",
    "compose_pass/verify.py",
    "recipes/build.py",
    "recipes/normalize.py",
    "render/encoding.py",
    "render/guards.py",
    "render/hashes.py",
    "render/host_compose.py",
    "render/pillow.py",
    "render/pygame_blend.py",
    "render/renpy_renderer.py",
    "runtime_manifest/validate.py",
)


def _resolve_asset(root: Path, relative: str) -> Path | None:
    """Resolve a game-relative asset, including extracted archive copies."""

    resolved_root = root.resolve()
    for candidate in (root / relative, root / "archive" / relative):
        try:
            resolved = candidate.resolve()
            resolved.relative_to(resolved_root)
        except (OSError, ValueError):
            continue
        if resolved.is_file():
            return candidate
    return None


def _script_hashes(config: GameConfig) -> dict[str, str]:
    """Hash every authoritative active script, keyed by normalized path."""

    result: dict[str, str] = {}
    for relative in config.active_script_set:
        try:
            normalized = normalize_source_path(relative)
        except (TypeError, ValueError):
            result[relative] = "missing"
            continue
        script = _resolve_asset(config.game_root, normalized)
        result[normalized] = (
            memoized_sha256_file(script) if script is not None else "missing"
        )
    return result


def _runtime_hashes(config: GameConfig) -> dict[str, str]:
    """Hash the runtime executable and launcher named by the configuration."""

    result: dict[str, str] = {}
    executable = config.runtime_executable
    result["executable"] = (
        memoized_sha256_file(executable) if executable.is_file() else "missing"
    )
    if config.launcher_name:
        launcher = config.runtime_base / config.launcher_name
        result["launcher"] = (
            memoized_sha256_file(launcher) if launcher.is_file() else "missing"
        )
    return result


def _asset_hashes(config: GameConfig) -> dict[str, str]:
    """Hash all mutable source assets under the configured game folder."""

    result: dict[str, str] = {}
    game_root = config.game_root
    if not game_root.is_dir():
        return result
    excluded = set(_EXCLUDED_DIRS)
    try:
        output_relative = config.resolved_paths()["output_dir"].resolve().relative_to(
            game_root.resolve()
        )
    except (OSError, ValueError):
        output_relative = None
    if output_relative is not None and output_relative.parts:
        excluded.add(output_relative.parts[0])
    for current_root, dirnames, filenames in os.walk(game_root, followlinks=False):
        dirnames[:] = sorted(name for name in dirnames if name not in excluded)
        base = Path(current_root)
        for filename in sorted(filenames):
            if filename.endswith("_ren.py") or Path(filename).suffix.lower() in {
                ".rpy",
                ".rpyc",
            }:
                continue
            path = base / filename
            if path.suffix.lower() not in _ASSET_SUFFIXES:
                continue
            try:
                relative = path.relative_to(game_root).as_posix()
            except ValueError:
                continue
            relative = relative.removeprefix("archive/")
            preferred = _resolve_asset(game_root, relative)
            if preferred is None or path != preferred:
                continue
            result[relative] = memoized_sha256_file(preferred)
    return result


def _contract_hashes() -> dict[str, str]:
    """Hash the code files that define the proof and receipt contract."""

    compose_dir = Path(__file__).resolve().parents[1]
    result: dict[str, str] = {}
    for relative in _CONTRACT_FILES:
        path = compose_dir / relative
        result[relative] = (
            memoized_sha256_file(path) if path.is_file() else "missing"
        )
    return result


def _scope_payload(config: GameConfig) -> dict[str, JsonValue]:
    return {
        "include_layered": config.render_scope.include_layered,
        "background_prefixes": tuple(config.render_scope.background_prefixes),
    }


def _budget_payload(config: GameConfig) -> dict[str, JsonValue]:
    return {
        "timeout_seconds": float(config.probe_timeout_seconds),
        "max_usages": config.probe_max_usages,
        "max_candidates": config.probe_max_candidates,
        "max_output_bytes": config.probe_max_output_bytes,
        "script_play_audit": config.probe_script_play_audit,
        "script_play_audit_max_statements": (
            config.probe_script_play_audit_max_statements
        ),
    }


def _digest(payload: Mapping[str, JsonValue]) -> str:
    return json_payload_digest(
        cast(dict[str, Any], thaw_json(dict(payload)))
    )


def _probe_validity_payload(config: GameConfig) -> dict[str, JsonValue]:
    """Return every probe-validity input except mutable asset bytes."""

    determinism = thaw_json(dict(config.determinism))
    determinism_digest = json_payload_digest(
        cast(dict[str, Any], determinism)
    )
    return {
        "active_script_set": tuple(config.active_script_set),
        "script_hashes": _script_hashes(config),
        "runtime_hashes": _runtime_hashes(config),
        "determinism_profile": config.active_determinism_profile,
        "determinism": determinism_digest,
        "renderer_policy": config.renderer_policy,
        "strict_proofs": config.strict_proofs,
        "output_format": config.output_format,
        "blend_policy": config.blend_policy,
        "scope": _scope_payload(config),
        "character_map": config.character_map_payload(),
        "budgets": _budget_payload(config),
        "store_defaults": collect_store_defaults(
            config.active_script_set, config.game_root
        ),
        "harvest_ast_usages": True,
        "contract_code": _contract_hashes(),
    }


def _asset_inputs_payload(config: GameConfig) -> dict[str, JsonValue]:
    """Return the mutable asset inputs separately from probe validity."""

    return {"asset_hashes": _asset_hashes(config)}


def probe_validity_fingerprint(config: GameConfig) -> str:
    """Return the fingerprint of inputs that make a probe result reusable."""

    return _digest(_probe_validity_payload(config))


def asset_inputs_fingerprint(config: GameConfig) -> str:
    """Return the fingerprint of the current mutable source assets."""

    return _digest(_asset_inputs_payload(config))


def manifest_probe_inputs(config: GameConfig) -> dict[str, JsonValue]:
    """Return the additive manifest contract that drives incremental reuse."""

    return {
        "fingerprint": probe_validity_fingerprint(config),
        "assets_fingerprint": asset_inputs_fingerprint(config),
    }


def probe_inputs_fingerprint_from_contract(
    probe_inputs: Mapping[str, JsonValue],
) -> str:
    """Return the receipt fingerprint for an already computed contract."""

    return _digest(dict(probe_inputs))


def probe_inputs_fingerprint(config: GameConfig) -> str:
    """Return the canonical validation-receipt fingerprint for this game.

    The receipt binds both probe validity and current asset bytes, so a changed
    source asset invalidates evidence.  It is intentionally independent of
    validation mode so an accepted ``validate`` receipt can be consumed by
    ``optimized`` mode.
    """

    return probe_inputs_fingerprint_from_contract(manifest_probe_inputs(config))


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def receipt_is_current(
    receipt: object,
    fingerprint: str,
) -> bool:
    """Return whether a receipt carries usable, drift-free evidence."""

    if not isinstance(receipt, Mapping):
        return False
    payload = cast(Mapping[str, object], receipt)
    if frozenset(payload) != VALIDATION_RECEIPT_KEYS:
        return False
    if payload.get("accepted") is not True:
        return False
    if payload.get("validation_mode") != "validate":
        return False
    recorded_fingerprint = payload.get("probe_inputs_fingerprint")
    if (
        not isinstance(recorded_fingerprint, str)
        or _SHA256.fullmatch(recorded_fingerprint) is None
        or recorded_fingerprint != fingerprint
    ):
        return False
    stacks = payload.get("validated_stack_hashes")
    if not isinstance(stacks, (list, tuple)) or not stacks:
        return False
    if any(
        not isinstance(item, str) or _SHA256.fullmatch(item) is None for item in stacks
    ):
        return False
    if _count(payload.get("proof_backed_host_matches")) <= 0:
        return False
    if _count(payload.get("mismatches")) != 0:
        return False
    outcomes = payload.get("outcomes")
    if not isinstance(outcomes, Mapping):
        return False
    return all(
        not isinstance(value, bool)
        and isinstance(value, int)
        and value >= 0
        for value in outcomes.values()
    )


def build_validation_receipt(
    outcomes: Mapping[str, JsonValue],
    config: GameConfig,
    fingerprint: str,
    previous_receipt: object,
) -> dict[str, JsonValue]:
    """Build the receipt to persist after one completed compose run."""

    raw_stacks = outcomes.get("condition_switch_validated_stacks", ())
    stacks = (
        tuple(
            item
            for item in raw_stacks
            if isinstance(item, str) and _SHA256.fullmatch(item) is not None
        )
        if isinstance(raw_stacks, (list, tuple))
        else ()
    )
    matches = _count(outcomes.get("condition_switch_proof_backed_host_matches"))
    mismatches = _count(outcomes.get("condition_switch_proof_mismatches"))
    cs_outcomes = {
        key: _count(outcomes.get(key))
        for key in (
            "condition_switch_proof_backed_host_matches",
            "condition_switch_host_only_renders",
            "condition_switch_renpy_proof_transcodes",
            "condition_switch_unresolved",
            "condition_switch_proof_mismatches",
        )
    }

    if config.validation_mode == "validate":
        accepted = matches > 0 and mismatches == 0 and bool(stacks)
        return {
            "accepted": accepted,
            "validation_mode": "validate",
            "probe_inputs_fingerprint": fingerprint,
            "validated_stack_hashes": tuple(sorted(set(stacks))),
            "proof_backed_host_matches": matches,
            "mismatches": mismatches,
            "outcomes": cs_outcomes,
        }

    if mismatches == 0 and receipt_is_current(previous_receipt, fingerprint):
        previous = cast(Mapping[str, object], previous_receipt)
        return {
            "accepted": True,
            "validation_mode": "validate",
            "probe_inputs_fingerprint": fingerprint,
            "validated_stack_hashes": tuple(
                cast(Sequence[str], previous["validated_stack_hashes"])
            ),
            "proof_backed_host_matches": _count(
                previous.get("proof_backed_host_matches")
            ),
            "mismatches": _count(previous.get("mismatches")),
            "outcomes": dict(
                cast(Mapping[str, JsonValue], previous.get("outcomes", {}))
            ),
        }

    return {
        "accepted": False,
        "validation_mode": "optimized",
        "probe_inputs_fingerprint": fingerprint,
        "validated_stack_hashes": (),
        "proof_backed_host_matches": 0,
        "mismatches": 0,
        "outcomes": cs_outcomes,
    }


def previous_validation_receipt(
    manifest: RuntimeManifest | None,
    fingerprint: str,
) -> Mapping[str, JsonValue]:
    """Return a usable prior receipt, or an empty mapping when none applies."""

    if manifest is None:
        return {}
    receipt = manifest.guards.get("condition_switch_validation")
    if not receipt_is_current(receipt, fingerprint):
        return {}
    return cast(Mapping[str, JsonValue], receipt)


__all__ = [
    "VALIDATION_RECEIPT_KEYS",
    "asset_inputs_fingerprint",
    "build_validation_receipt",
    "manifest_probe_inputs",
    "previous_validation_receipt",
    "probe_inputs_fingerprint",
    "probe_inputs_fingerprint_from_contract",
    "probe_validity_fingerprint",
    "receipt_is_current",
]
