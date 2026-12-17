"""Classify every rendered output against the final application products."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..storage.evidence import merge_output_alias_metadata
from ..storage.matrix import output_aliases
from ..storage.paths import output_path_identity
from .dispatch import _relpath
from .model import SubstitutionRecord


@dataclass(frozen=True)
class OutputResolution:
    output_path: str
    relative_path: str
    definition_ids: tuple[str, ...]
    definition_names: tuple[str, ...]
    state_ids: tuple[str, ...]
    referenced: bool
    resolution: str
    coverage_gap: bool
    reason: str


def _overrides(metadata: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    values = metadata.get("symbolic_overrides") or {}
    if not isinstance(values, dict):
        return ()
    return tuple(sorted((str(key), str(value)) for key, value in values.items()))


def _conflicting_attribute_groups(
    rows: list[dict[str, Any]], metadata: dict[str, dict[str, Any]]
) -> set[tuple[str, ...]]:
    seen: dict[tuple[Any, ...], tuple[Any, ...]] = {}
    conflicts: set[tuple[Any, ...]] = set()
    for row in rows:
        state_metadata = metadata[str(row["state_id"])]
        attributes = tuple(sorted(set(json.loads(row["attrs_json"] or "[]"))))
        key = (attributes, _overrides(state_metadata))
        render_origin = state_metadata.get("render_origin") or {}
        outcome = (
            str(row["visual_key"]),
            output_path_identity(str(row["output_path"])),
            int(render_origin.get("x", 0) or 0),
            int(render_origin.get("y", 0) or 0),
        )
        if key not in seen:
            seen[key] = outcome
            continue
        previous = seen[key]
        same_visual = previous[0] == outcome[0]
        same_output = previous[1] == outcome[1]
        if previous[2:] != outcome[2:] or not (same_visual or same_output):
            conflicts.add(key)
    return {attributes for attributes, _identity in conflicts}


def build_output_resolution(
    conn: sqlite3.Connection,
    run_id: str,
    game_folder: Path,
    records: tuple[SubstitutionRecord, ...],
    final_texts: list[str],
) -> tuple[OutputResolution, ...]:
    rows = conn.execute(
        """
        SELECT d.definition_id, d.name, d.metadata_json AS definition_metadata_json,
               s.state_id, s.output_path, s.visual_key, s.attrs_json,
               s.metadata_json, s.integrity, s.status
        FROM states s JOIN definitions d ON d.definition_id = s.definition_id
        WHERE d.run_id = ? ORDER BY d.definition_id, s.state_key
        """,
        (run_id,),
    ).fetchall()
    by_definition: dict[str, list[dict[str, Any]]] = {}
    by_output: dict[str, list[dict[str, Any]]] = {}
    metadata: dict[str, dict[str, Any]] = {}
    definition_metadata: dict[str, dict[str, Any]] = {}
    aliases_by_definition: dict[str, dict[str, tuple[str, str]]] = {}
    for row in rows:
        definition_id = str(row["definition_id"])
        state_id = str(row["state_id"])
        raw = dict(row)
        try:
            state_metadata = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            state_metadata = {}
        try:
            definition_metadata[definition_id] = json.loads(
                row["definition_metadata_json"] or "{}"
            )
        except json.JSONDecodeError:
            definition_metadata[definition_id] = {}
        aliases = aliases_by_definition.setdefault(
            definition_id, output_aliases(conn, definition_id)
        )
        alias = aliases.get(state_id)
        if alias is not None:
            raw["output_path"], target_id = alias
            target = conn.execute(
                "SELECT metadata_json FROM states WHERE state_id = ?", (target_id,)
            ).fetchone()
            target_metadata: dict[str, Any] = {}
            if target is not None:
                try:
                    target_metadata = json.loads(target["metadata_json"] or "{}")
                except json.JSONDecodeError:
                    target_metadata = {}
            state_metadata = merge_output_alias_metadata(
                state_metadata, target_metadata, target_id=target_id
            )
        metadata[state_id] = state_metadata
        if raw["output_path"]:
            by_definition.setdefault(definition_id, []).append(raw)
        if row["output_path"] and row["status"] in ("rendered", "cached"):
            by_output.setdefault(output_path_identity(str(row["output_path"])), []).append(raw)
    conflicts = {
        definition_id: _conflicting_attribute_groups(definition_rows, metadata)
        for definition_id, definition_rows in by_definition.items()
    }
    invalid_definitions = {
        str(row["definition_id"])
        for row in conn.execute(
            """
            SELECT definition_id, integrity, status, metadata_json FROM states
            WHERE definition_id IN (
                SELECT definition_id FROM definitions WHERE run_id = ?
            )
            """,
            (run_id,),
        )
        if row["integrity"] in ("invalid-incomplete", "invalid-unreachable")
        or row["status"] == "error"
        or row["integrity"] == "game-missing"
    }
    missing_definitions = {
        str(row["definition_id"])
        for row in conn.execute(
            """
            SELECT definition_id, integrity, status FROM states
            WHERE definition_id IN (
                SELECT definition_id FROM definitions WHERE run_id = ?
            )
            """,
            (run_id,),
        )
        if row["status"] == "error" or row["integrity"] == "game-missing"
    }
    resolved: list[OutputResolution] = []
    for identity, output_rows in sorted(by_output.items()):
        first = output_rows[0]
        definition_ids = tuple(sorted({str(row["definition_id"]) for row in output_rows}))
        definition_names = tuple(sorted({str(row["name"]) for row in output_rows}))
        state_ids = tuple(sorted(str(row["state_id"]) for row in output_rows))
        output_path = str(first["output_path"])
        relative_path = _relpath(output_path, game_folder)
        referenced = any(relative_path in text for text in final_texts)
        usage = [
            record
            for record in records
            if record.definition_id in definition_ids
        ]
        native_reasons = sorted(
            {
                str(record.reason.get("reason") or "")
                for record in usage
                if record.status == "native-retained"
            }
        )
        reason_text = " ".join(native_reasons).lower()
        state_conflict = any(
            tuple(sorted(set(json.loads(row["attrs_json"] or "[]"))))
            in conflicts.get(str(row["definition_id"]), set())
            for row in output_rows
        )
        metadata_values = [definition_metadata.get(definition_id, {}) for definition_id in definition_ids]
        animation = any(
            (metadata.get("animation") or {})
            and not (metadata.get("animation") or {}).get("full_animation_exported", False)
            for metadata in metadata_values
        )
        nested_or_dynamic = any(
            metadata.get("dynamic_name")
            or metadata.get("part_of")
            or (metadata.get("standalone") or {}).get("standalone") is False
            for metadata in metadata_values
        )
        if referenced:
            resolution = "emitted"
            reason = "referenced by the final generated sources or source edits"
        elif any(definition_id in missing_definitions for definition_id in definition_ids):
            resolution = "native-missing-art"
            reason = "definition has missing source art; native retention avoids fabricated layers"
        elif animation:
            resolution = "native-animation"
            reason = "static output is representative evidence, not a replacement for the full animation"
        elif state_conflict or "conflict" in reason_text or "duplicate" in reason_text:
            resolution = "native-conflict"
            reason = "exact condition has conflicting execution visuals; the original displayable or viewport is retained"
        elif "unsafe screen extraction" in reason_text or "layout" in reason_text:
            resolution = "native-layout"
            reason = "mixed or unproven screen layout is retained natively"
        elif any(definition_id in invalid_definitions for definition_id in definition_ids):
            resolution = "native-incomplete"
            reason = "definition contains incomplete or suppressed scene states"
        elif not usage or nested_or_dynamic or all(
            record.status in (
                "direct-file",
                "gui-filtered",
                "native-retained",
                "non-visual-noop",
            )
            for record in usage
        ):
            resolution = "inventory-native"
            reason = "nested, dynamic-file, GUI/nonvisual, or native-witness inventory has no standalone application usage"
        else:
            resolution = "application-gap"
            reason = "valid rendered output is not referenced and has no evidence-backed native/inventory classification"
        resolved.append(
            OutputResolution(
                output_path=output_path,
                relative_path=relative_path,
                definition_ids=definition_ids,
                definition_names=definition_names,
                state_ids=state_ids,
                referenced=referenced,
                resolution=resolution,
                coverage_gap=resolution == "application-gap",
                reason=reason,
            )
        )
    return tuple(resolved)
