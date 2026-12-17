"""Execution-witness evidence shared by substitution and finalization."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

_MAX_SITE_LINE_DISTANCE = 12
_ALIAS_PROVENANCE_KEYS = ("produced_by", "file", "source_file", "line", "label")


def _symbolic_overrides(metadata: dict[str, Any]) -> dict[str, Any] | None:
    values = metadata.get("symbolic_overrides", {})
    if values is None:
        return {}
    return values if isinstance(values, dict) else None


def _known_override_values_agree(
    raw: dict[str, Any],
    candidate: dict[str, Any],
    *,
    unresolved: set[str],
) -> bool:
    return all(
        key in candidate and str(candidate[key]) == str(value)
        for key, value in raw.items()
        if key not in unresolved
    )


def _unresolved_dimensions(metadata: dict[str, Any]) -> set[str]:
    dimensions: set[str] = set()
    for key in ("assumed_dims", "unresolved_dimensions"):
        values = metadata.get(key)
        if isinstance(values, list):
            dimensions.update(str(value) for value in values)
    return dimensions


def _has_control_only_evidence(metadata: dict[str, Any]) -> bool:
    if any(
        metadata.get(key) is True
        for key in ("interaction_only", "control_only", "nonvisual", "non_visual")
    ):
        return True
    captured = metadata.get("captured_component_count")
    stripped = metadata.get("interactive_components_stripped")
    return type(captured) is int and captured > 0 and captured == stripped


def _execution_dimensions_match(
    raw_metadata: dict[str, Any], candidate_metadata: dict[str, Any]
) -> bool:
    raw = _symbolic_overrides(raw_metadata)
    candidate = _symbolic_overrides(candidate_metadata)
    unresolved = _unresolved_dimensions(raw_metadata)
    if (
        raw is None
        or candidate is None
        or not _known_override_values_agree(raw, candidate, unresolved=unresolved)
    ):
        return False
    extra = set(candidate) - set(raw)
    return not extra - unresolved or _has_control_only_evidence(raw_metadata)


def merge_output_alias_metadata(
    metadata: dict[str, Any],
    target_metadata: dict[str, Any],
    *,
    target_id: str,
) -> dict[str, Any]:
    """Merge only output evidence supplied by the selected alias target.

    Known raw dispatch conditions remain source-owned, so exact-visual aliases
    may represent different conditions with identical pixels. Missing raw
    conditions are inherited exclusively from the selected output target.
    """
    merged = dict(metadata)
    merged["output_alias_state_id"] = target_id
    merged.pop("dispatch_override_alias_state_id", None)
    for key in _ALIAS_PROVENANCE_KEYS:
        merged.pop(key, None)
        if key in target_metadata:
            merged[key] = target_metadata[key]
    if "render_origin" in target_metadata:
        merged["render_origin"] = target_metadata["render_origin"]
    else:
        merged.pop("render_origin", None)

    raw = _symbolic_overrides(metadata)
    target = _symbolic_overrides(target_metadata)
    if raw is not None and target is not None:
        resolved = dict(raw)
        inherited = raw == {}
        for key in _unresolved_dimensions(metadata):
            if key in target and str(resolved.get(key)) != str(target[key]):
                resolved[key] = target[key]
                inherited = True
        if inherited:
            merged["symbolic_overrides"] = resolved
            merged["dispatch_override_alias_state_id"] = target_id
    return merged


def is_gui_emptied_state(
    definition_metadata: dict[str, Any],
    state_metadata: dict[str, Any],
) -> bool:
    """Match a raw state to the final planner's declared GUI-empty verdict."""
    suffix = str(state_metadata.get("suffix") or "")
    state_tag = state_metadata.get("state_tag")
    for entry in definition_metadata.get("gui_states_emptied") or []:
        if not isinstance(entry, dict):
            continue
        entry_tag = entry.get("state_tag")
        if entry_tag is not None:
            if entry_tag == state_tag:
                return True
        elif state_tag is None and str(entry.get("suffix") or "") == suffix:
            return True
    return False


def execution_witness_aliases(
    conn: sqlite3.Connection,
    definition_id: str,
) -> dict[str, tuple[str, str]]:
    """Map an unresolved state to a nearby same-attribute execution witness.

    A visual twin is not always possible: abstract walking can omit layers
    whose values were unknown. A runtime-resolved state or live playthrough at
    the same source site and attribute set is direct execution evidence.
    Matching is deliberately bounded by file and line distance to avoid
    borrowing a sibling branch's output.
    """
    rows = conn.execute(
        """
        SELECT state_id, coverage, attrs_json, metadata_json, status,
               integrity, output_path
        FROM states WHERE definition_id = ? ORDER BY state_id
        """,
        (definition_id,),
    ).fetchall()
    candidates: list[tuple[sqlite3.Row, set[str], dict[str, Any]]] = []
    for row in rows:
        if (
            row["coverage"] not in ("playthrough", "runtime-resolved")
            or row["status"] not in ("rendered", "cached")
            or row["integrity"] not in ("valid", "game-missing")
            or not row["output_path"]
        ):
            continue
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
            attrs = set(json.loads(row["attrs_json"] or "[]"))
        except json.JSONDecodeError:
            continue
        candidates.append((row, attrs, metadata))

    aliases: dict[str, tuple[str, str]] = {}
    for row in rows:
        if (
            row["output_path"]
            or row["coverage"] == "playthrough"
            or row["integrity"] != "unresolved"
        ):
            continue
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
            attrs = set(json.loads(row["attrs_json"] or "[]"))
        except json.JSONDecodeError:
            continue
        produced_by = metadata.get("produced_by") or []
        best: tuple[int, str, sqlite3.Row] | None = None
        for provenance in produced_by:
            if not isinstance(provenance, dict):
                continue
            source_file = provenance.get("file") or provenance.get("source_file")
            line = provenance.get("line")
            if not source_file or not isinstance(line, int):
                continue
            for candidate, candidate_attrs, candidate_meta in candidates:
                if attrs != candidate_attrs or not _execution_dimensions_match(
                    metadata, candidate_meta
                ):
                    continue
                candidate_sites = candidate_meta.get("produced_by") or [candidate_meta]
                for candidate_site in candidate_sites:
                    if not isinstance(candidate_site, dict):
                        continue
                    if candidate_site.get("file") != source_file:
                        continue
                    candidate_line = candidate_site.get("line")
                    if not isinstance(candidate_line, int):
                        continue
                    distance = abs(candidate_line - line)
                    if distance > _MAX_SITE_LINE_DISTANCE:
                        continue
                    candidate_id = str(candidate["state_id"])
                    if (
                        best is None
                        or distance < best[0]
                        or (distance == best[0] and candidate_id < best[1])
                    ):
                        best = (distance, candidate_id, candidate)
        if best is not None:
            target = best[2]
            aliases[str(row["state_id"])] = (
                str(target["output_path"]),
                str(target["state_id"]),
            )
    return aliases


def execution_witness_dispatch_overrides(
    conn: sqlite3.Connection,
    definition_id: str,
) -> dict[str, dict[str, Any]]:
    """Return actual dispatch values supplied by each bounded execution witness."""
    aliases = execution_witness_aliases(conn, definition_id)
    overrides: dict[str, dict[str, Any]] = {}
    for state_id, (_output_path, target_id) in aliases.items():
        row = conn.execute(
            "SELECT metadata_json FROM states WHERE state_id = ?", (target_id,)
        ).fetchone()
        if row is None:
            continue
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            continue
        values = metadata.get("symbolic_overrides")
        if isinstance(values, dict):
            overrides[state_id] = dict(values)
    return overrides
