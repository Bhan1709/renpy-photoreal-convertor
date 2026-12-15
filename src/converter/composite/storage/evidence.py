"""Execution-witness evidence shared by substitution and finalization."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

_MAX_SITE_LINE_DISTANCE = 12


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
        FROM states WHERE definition_id = ?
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
        best: tuple[int, sqlite3.Row] | None = None
        for provenance in produced_by:
            if not isinstance(provenance, dict):
                continue
            source_file = provenance.get("file") or provenance.get("source_file")
            line = provenance.get("line")
            if not source_file or not isinstance(line, int):
                continue
            for candidate, candidate_attrs, candidate_meta in candidates:
                if attrs != candidate_attrs:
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
                    if best is None or distance < best[0]:
                        best = (distance, candidate)
        if best is not None:
            target = best[1]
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
