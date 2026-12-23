"""Ingest generated composite manifests into the SQLite run store."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..fingerprint import composite_identity, pixel_fp
from ..integrity import registered_sources, validate_state
from .db import canonical_json, stable_hash, transaction
from .ingest import visual_components

_RENDERED_STATUSES = frozenset({"rendered", "cached"})
_SUPPRESSED_STATUSES = frozenset(
    {"suppressed-incomplete", "suppressed-unreachable", "part-only", "dormant-part"}
)


@dataclass(frozen=True)
class ManifestIngestStats:
    records: int = 0
    states_seen: int = 0
    states_matched: int = 0
    states_created: int = 0
    outputs_updated: int = 0
    findings: int = 0


def _state_identity(
    state: dict[str, Any],
    components: list[dict[str, Any]] | None = None,
) -> str:
    """Identity shared by shard states and manifest states.

    Component lists are absent for planned states because schema-2 manifests
    keep them on the definition. Playthrough states are different: their static
    visual fingerprint distinguishes execution sites that share attributes and
    overrides. Recompute it from components when available so historical shard
    hash versions and control-stripped parents still match correctly.
    """
    coverage = state.get("coverage")
    fingerprint = None
    if coverage == "playthrough":
        fingerprint = (
            pixel_fp(components)
            if components is not None
            else state.get("fingerprint")
        )
    return stable_hash(
        {
            "assumed_dims": state.get("assumed_dims") or [],
            "assumptions": state.get("assumptions") or 0,
            "attrs": state.get("attrs") or [],
            "coverage": coverage,
            "fingerprint": fingerprint,
            "state_tag": state.get("state_tag"),
            "symbolic_overrides": state.get("symbolic_overrides") or {},
        }
    )


def _metadata_of(row: sqlite3.Row) -> dict[str, Any]:
    try:
        return json.loads(row["metadata_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}


def _static_playthrough_components(
    components: list[dict[str, Any]],
    definition_metadata: dict[str, Any],
) -> list[dict[str, Any]]:
    """Apply the parent's recorded control policy to a raw witness stack."""
    if definition_metadata.get("kind") != "screen":
        return components
    controls = set(definition_metadata.get("interaction_control_sources") or ())
    ambiguous = set(definition_metadata.get("interaction_ambiguous_sources") or ())
    return [
        component
        for component in components
        if not component.get("interactive")
        and str(component.get("source") or "") not in controls
        and str(component.get("source") or "") not in ambiguous
    ]


def _add_finding(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    code: str,
    message: str,
    evidence: dict[str, Any],
) -> None:
    finding_id = stable_hash({"run_id": run_id, "code": code, "evidence": evidence})
    conn.execute(
        """
        INSERT INTO integrity_findings(
            finding_id, run_id, code, severity, message, evidence_json
        ) VALUES (?, ?, ?, 'warning', ?, ?)
        ON CONFLICT(finding_id) DO NOTHING
        """,
        (finding_id, run_id, code, message, canonical_json(evidence)),
    )


def _update_definition_metadata(
    conn: sqlite3.Connection,
    definition_id: str,
    manifest_metadata: dict[str, Any],
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT metadata_json FROM definitions WHERE definition_id = ?",
        (definition_id,),
    ).fetchone()
    metadata = _metadata_of(row)
    metadata.update(manifest_metadata or {})
    conn.execute(
        "UPDATE definitions SET metadata_json = ? WHERE definition_id = ?",
        (canonical_json(metadata), definition_id),
    )
    return metadata


def _insert_playthrough_definition(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    record: dict[str, Any],
) -> str:
    """Create a definition proven only by actual playthrough capture."""
    name = str(record.get("name") or "?")
    tag = record.get("tag")
    kind = str(record.get("kind") or "playthrough")
    definition_key = stable_hash(
        {
            "run_id": run_id,
            "name": name,
            "tag": tag,
            "kind": kind,
            "composite_id": record.get("composite_id"),
        }
    )
    definition_id = stable_hash(
        {"kind": "manifest-definition", "run_id": run_id, "key": definition_key}
    )
    defined_at = record.get("defined_at") or (record.get("metadata") or {}).get(
        "defined_at"
    ) or {}
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind,
            source_file, source_line, standalone_role, metadata_json, raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'unknown', ?, ?)
        """,
        (
            definition_id,
            definition_key,
            run_id,
            name,
            tag,
            kind,
            defined_at.get("file"),
            defined_at.get("line"),
            canonical_json(record.get("metadata") or {}),
            canonical_json(record),
        ),
    )
    return definition_id


def _normalized_rendered_component(path: str, game_folder: Path | None) -> dict[str, Any]:
    """Convert a rendered absolute path back to the game-relative source."""
    if not game_folder:
        return {"source": path, "kind": "file"}
    rendered = Path(path)
    try:
        relative = rendered.resolve().relative_to(game_folder.resolve())
    except (OSError, ValueError):
        relative = rendered
    parts = list(relative.parts)
    if parts and parts[0] == "archive":
        parts = parts[1:]
    return {"source": "/".join(parts), "kind": "file"}


def _insert_manifest_state(
    conn: sqlite3.Connection,
    *,
    definition_id: str,
    manifest_state: dict[str, Any],
    components: list[dict[str, Any]],
) -> str:
    """Create a host-planned state absent from the worker shard.

    Registry-default states and static fallback states are produced after the
    worker finishes. They still belong in the run store when the manifest
    proves the planned state exists.
    """
    state_meta = manifest_state.get("state") or {}
    state_key = _state_identity(state_meta, components)
    state_id = stable_hash(
        {"kind": "state", "definition_id": definition_id, "key": state_key}
    )
    components_json = canonical_json(components)
    standalone = conn.execute(
        "SELECT standalone_role FROM definitions WHERE definition_id = ?",
        (definition_id,),
    ).fetchone()[0]
    metadata = dict(state_meta)
    conn.execute(
        """
        INSERT INTO states(
            state_id, definition_id, state_key, execution_key, visual_key,
            attrs_json, components_json, coverage, integrity,
            standalone_eligibility, witness_id, output_path, status,
            error, metadata_json
        ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, 'unknown', ?, NULL, ?, 'pending', ?, ?)
        ON CONFLICT(state_id) DO NOTHING
        """,
        (
            state_id,
            definition_id,
            state_key,
            stable_hash(visual_components(components)),
            canonical_json(state_meta.get("attrs") or []),
            components_json,
            str(state_meta.get("coverage") or "registry-default"),
            standalone,
            manifest_state.get("output_path"),
            manifest_state.get("error"),
            canonical_json(metadata),
        ),
    )
    for ordinal, component in enumerate(components):
        source = str(component.get("source") or "")
        if not source:
            continue
        conn.execute(
            """
            INSERT INTO state_sources(state_id, ordinal, source, group_name, resolution_status, evidence_json)
            VALUES (?, ?, ?, ?, 'unknown', ?)
            ON CONFLICT(state_id, ordinal, source) DO NOTHING
            """,
            (
                state_id,
                ordinal,
                source,
                component.get("group") or component.get("layer"),
                canonical_json(component),
            ),
        )
    for provenance in state_meta.get("produced_by") or ():
        if not isinstance(provenance, dict):
            continue
        source_file = provenance.get("file") or provenance.get("source_file")
        line = provenance.get("line")
        if not source_file or not isinstance(line, int):
            continue
        label = provenance.get("label")
        statement = str(provenance.get("statement") or "unknown")
        site_id = stable_hash(
            {"file": source_file, "line": line, "label": label, "statement": statement}
        )
        conn.execute(
            """
            INSERT INTO sites(site_id, source_file, source_line, label, statement)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(site_id) DO NOTHING
            """,
            (site_id, source_file, line, label, statement),
        )
        conn.execute(
            """
            INSERT INTO state_sites(state_id, site_id, role, provenance_json)
            VALUES (?, ?, 'produced_by', ?)
            ON CONFLICT(state_id, site_id, role) DO NOTHING
            """,
            (state_id, site_id, canonical_json(provenance)),
        )
    return state_id


def _update_state(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    state: sqlite3.Row,
    manifest_state: dict[str, Any],
    components: list[dict[str, Any]] | None = None,
    raw_definition: dict[str, Any] | None = None,
    raw_state: dict[str, Any] | None = None,
    definition_registered_sources: list[str] | None = None,
) -> bool:
    metadata = _metadata_of(state)
    metadata.update(
        {
            key: value
            for key, value in manifest_state.items()
            if key not in ("state", "status", "output_path", "rendered_components")
        }
    )
    manifest_meta = manifest_state.get("state") or {}
    metadata.update(manifest_meta)
    if raw_definition is None:
        raw_definition = json.loads(state["definition_raw_json"])
    raw_state = dict(raw_state) if raw_state is not None else json.loads(state["metadata_json"])
    # states.components_json is the canonical ordered payload; metadata_json
    # intentionally excludes components to avoid duplicating them. A matched
    # playthrough witness may have a newly stripped static stack, so canonicalize
    # both it and the visual key alongside the output path.
    raw_state["components"] = (
        components
        if components is not None
        else json.loads(state["components_json"] or "[]")
    )
    verdict = validate_state(
        raw_definition, raw_state, registered_sources_list=definition_registered_sources
    )
    integrity = str(verdict.get("status"))
    manifest_status = str(manifest_state.get("status") or "pending")
    standalone = str(state["standalone_eligibility"])
    output_path = manifest_state.get("output_path")
    invalid = integrity in ("invalid-incomplete", "invalid-unreachable")
    part_only = standalone in ("part-only", "dormant-part")
    if invalid or part_only:
        if manifest_status == "suppressed-incomplete":
            status = "suppressed-incomplete"
        elif integrity == "invalid-unreachable":
            status = "suppressed-unreachable"
        elif integrity == "invalid-incomplete":
            status = "suppressed-incomplete"
        else:
            status = "skipped"
        output_path = None
    elif manifest_status in _SUPPRESSED_STATUSES:
        status = "skipped"
        output_path = None
    elif manifest_status == "rendered":
        status = "rendered"
    elif manifest_status == "cached":
        status = "cached"
    elif manifest_status == "filtered":
        status = "filtered"
        output_path = None
    elif manifest_status == "error":
        status = "error"
        output_path = None
    else:
        status = "skipped"
        output_path = None
    if status not in _RENDERED_STATUSES:
        output_path = None
    metadata["integrity"] = verdict
    component_update = ", components_json = ?, visual_key = ?" if components is not None else ""
    parameters: list[Any] = [
        integrity,
        status,
        output_path,
        manifest_state.get("error"),
        canonical_json(metadata),
    ]
    if components is not None:
        parameters.extend(
            [canonical_json(components), stable_hash(visual_components(components))]
        )
    parameters.append(state["state_id"])
    conn.execute(
        f"""
        UPDATE states
        SET integrity = ?, status = ?, output_path = ?,
            error = ?, metadata_json = ?{component_update}
        WHERE state_id = ?
        """,
        parameters,
    )
    return status in _RENDERED_STATUSES and output_path is not None


def _ingest_composites_payload(
    conn: sqlite3.Connection,
    run_id: str,
    payload: dict[str, Any] | list[Any],
    *,
    game_folder: Path | None = None,
) -> ManifestIngestStats:
    """Merge an in-memory schema-2 composites payload into an existing run."""
    records = payload.get("composites", payload) if isinstance(payload, dict) else payload
    if not isinstance(records, list):
        raise TypeError("composites manifest must contain a list of records")
    stats = ManifestIngestStats()
    counts = stats.__dict__
    # Per-DEFINITION candidate cache: the previous per-definition-TUPLE key
    # re-fetched every state (plus full definition raw/metadata JSON) for each
    # distinct definition combination — the single largest manifest-ingest
    # cost on the production payload.
    candidate_cache: dict[str, list[tuple[sqlite3.Row, str]]] = {}
    raw_definitions: dict[str, dict[str, Any]] = {}
    registered_by_definition: dict[str, list[str]] = {}
    raw_states: dict[str, dict[str, Any]] = {}

    def _load_candidates(definition_id: str) -> list[tuple[sqlite3.Row, str]]:
        cached = candidate_cache.get(definition_id)
        if cached is not None:
            return cached
        rows = conn.execute(
            """
            SELECT s.state_id, s.definition_id, s.metadata_json, s.components_json,
                   s.standalone_eligibility, d.raw_json AS definition_raw_json,
                   d.metadata_json AS definition_metadata_json
            FROM states s JOIN definitions d ON d.definition_id = s.definition_id
            WHERE s.definition_id = ?
            """,
            (definition_id,),
        ).fetchall()
        cached = []
        for row in rows:
            state_id = str(row["state_id"])
            if definition_id not in raw_definitions:
                raw_definition = json.loads(row["definition_raw_json"] or "{}")
                raw_definitions[definition_id] = raw_definition
                # One registered-source walk per definition, reused by every
                # state verdict of this definition below.
                registered_by_definition[definition_id] = registered_sources(
                    raw_definition
                )
            try:
                components = json.loads(row["components_json"] or "[]")
                definition_metadata = json.loads(
                    row["definition_metadata_json"] or "{}"
                )
            except json.JSONDecodeError:
                components = []
                definition_metadata = {}
            state_metadata = _metadata_of(row)
            raw_states[state_id] = state_metadata
            components = _static_playthrough_components(
                components, definition_metadata
            )
            cached.append((row, _state_identity(state_metadata, components)))
        candidate_cache[definition_id] = cached
        return cached

    def _candidates(definition_ids: list[str]) -> list[tuple[sqlite3.Row, str]]:
        result: list[tuple[sqlite3.Row, str]] = []
        for definition_id in dict.fromkeys(definition_ids):
            result.extend(_load_candidates(definition_id))
        return result

    for record in records:
        counts["records"] += 1
        name = str(record.get("name") or record.get("tag") or "")
        if not name:
            continue
        definitions = conn.execute(
            """
            SELECT definition_id, kind, raw_json FROM definitions
            WHERE run_id = ? AND name = ? ORDER BY rowid
            """,
            (run_id, name),
        ).fetchall()
        record_identity = record.get("composite_id")
        if definitions and record_identity:
            identity_matches = []
            for definition_ordinal, definition in enumerate(definitions):
                try:
                    raw_definition = json.loads(definition["raw_json"] or "{}")
                except json.JSONDecodeError:
                    raw_definition = {}
                candidate_identity = composite_identity(
                    name,
                    str(raw_definition.get("kind") or definition["kind"] or "displayable"),
                    raw_definition.get("defined_at"),
                    definition_ordinal,
                )
                if candidate_identity == record_identity:
                    identity_matches.append(definition)
            if not identity_matches:
                _add_finding(
                    conn,
                    run_id,
                    code="manifest-identity-unmatched",
                    message=f"manifest definition identity has no shard match: {name}",
                    evidence={"name": name, "composite_id": record_identity},
                )
                counts["findings"] += 1
                continue
            definitions = identity_matches
        if not definitions:
            if any(
                (state.get("state") or {}).get("coverage") == "playthrough"
                for state in record.get("states") or []
            ):
                definition_id = _insert_playthrough_definition(
                    conn, run_id=run_id, record=record
                )
                definitions = [{"definition_id": definition_id}]
            else:
                _add_finding(
                    conn,
                    run_id,
                    code="manifest-definition-unmatched",
                    message=f"manifest definition has no shard definition: {name}",
                    evidence={"name": name},
                )
                counts["findings"] += 1
                continue
        definition_ids = [str(row["definition_id"]) for row in definitions]
        for definition_id in definition_ids:
            _update_definition_metadata(
                conn, definition_id, record.get("metadata") or {}
            )
        for manifest_state in record.get("states") or []:
            counts["states_seen"] += 1
            state_meta = manifest_state.get("state") or {}
            state_components = record.get("components") or []
            if state_meta.get("coverage") == "playthrough":
                if "components" in manifest_state:
                    # An empty list is authoritative for interaction-only states;
                    # falling back to the definition would invent static artwork.
                    state_components = list(manifest_state["components"] or [])
                elif manifest_state.get("rendered_components"):
                    state_components = [
                        _normalized_rendered_component(str(path), game_folder)
                        for path in manifest_state["rendered_components"]
                    ]
            identity = _state_identity(state_meta, state_components)
            matches = [
                row
                for row, candidate_identity in _candidates(definition_ids)
                if candidate_identity == identity
            ]
            if len(matches) != 1:
                target_definition_id = definition_ids[0]
                if state_meta.get("coverage") == "playthrough" and len(definition_ids) > 1:
                    source_file = state_meta.get("file")
                    source_line = state_meta.get("line")
                    if source_file and isinstance(source_line, int):
                        best: tuple[int, str] | None = None
                        for candidate_id in definition_ids:
                            for row, _identity in _candidates([candidate_id]):
                                metadata = _metadata_of(row)
                                for provenance in metadata.get("produced_by") or []:
                                    if not isinstance(provenance, dict):
                                        continue
                                    if provenance.get("file") != source_file:
                                        continue
                                    line = provenance.get("line")
                                    if not isinstance(line, int):
                                        continue
                                    distance = abs(line - source_line)
                                    if best is None or distance < best[0]:
                                        best = (distance, candidate_id)
                        if best is not None:
                            target_definition_id = best[1]
                host_planned_coverage = state_meta.get("coverage") in (
                    "registry-default",
                    "registry-variant",
                    "empty",
                )
                nonvisual_manifest_state = (
                    not manifest_state.get("output_path")
                    and (
                        not state_components
                        or (record.get("metadata") or {}).get("gui_emptied")
                    )
                )
                if (
                    not matches
                    and (
                        (len(definition_ids) == 1 and not _candidates(definition_ids))
                        or state_meta.get("coverage") == "playthrough"
                        or (
                            len(definition_ids) == 1
                            and (host_planned_coverage or nonvisual_manifest_state)
                        )
                    )
                ):
                    if state_meta.get("coverage") == "playthrough":
                        output_path = manifest_state.get("output_path")
                        # A visual twin alone is NOT an execution duplicate:
                        # another symbolic value may need the same pixels in a
                        # different exact-dispatch branch. Only the output-row
                        # check below, which also compares attrs and overrides,
                        # may suppress a manifest state as redundant.
                        visual_twin = None
                        if output_path:
                            output_rows = conn.execute(
                                """
                                SELECT attrs_json, metadata_json FROM states
                                WHERE definition_id = ?
                                  AND output_path = ?
                                  AND integrity IN ('valid', 'game-missing')
                                  AND status IN ('rendered', 'cached')
                                """,
                                (target_definition_id, output_path),
                            ).fetchall()
                            expected_attrs = set(state_meta.get("attrs") or [])
                            expected_overrides = state_meta.get("symbolic_overrides") or {}
                            for output_row in output_rows:
                                try:
                                    output_attrs = set(
                                        json.loads(output_row["attrs_json"] or "[]")
                                    )
                                    output_metadata = json.loads(
                                        output_row["metadata_json"] or "{}"
                                    )
                                except json.JSONDecodeError:
                                    continue
                                if (
                                    output_attrs == expected_attrs
                                    and (output_metadata.get("symbolic_overrides") or {})
                                    == expected_overrides
                                ):
                                    visual_twin = output_row
                                    break
                        if visual_twin is not None:
                            unresolved = conn.execute(
                                """
                                SELECT 1 FROM states
                                WHERE definition_id = ?
                                  AND integrity IN ('unknown', 'unresolved', 'unsupported')
                                LIMIT 1
                                """,
                                (target_definition_id,),
                            ).fetchone()
                            if unresolved is None:
                                # A rendered raw state already draws this exact
                                # content and no unresolved state needs the
                                # execution witness. Avoid duplicate dispatch.
                                continue
                    state_id = _insert_manifest_state(
                        conn,
                        definition_id=target_definition_id,
                        manifest_state=manifest_state,
                        components=state_components,
                    )
                    counts["states_created"] += 1
                    created = conn.execute(
                        """
                        SELECT s.*, d.raw_json AS definition_raw_json
                        FROM states s JOIN definitions d ON d.definition_id = s.definition_id
                        WHERE s.state_id = ?
                        """,
                        (state_id,),
                    ).fetchone()
                    updated = _update_state(
                        conn,
                        run_id=run_id,
                        state=created,
                        manifest_state=manifest_state,
                        components=(
                            state_components
                            if state_meta.get("coverage") == "playthrough"
                            else None
                        ),
                        raw_definition=raw_definitions.get(target_definition_id),
                        definition_registered_sources=registered_by_definition.get(
                            target_definition_id
                        ),
                    )
                    counts["outputs_updated"] += int(updated)
                    continue
                _add_finding(
                    conn,
                    run_id,
                    code="manifest-state-unmatched" if not matches else "manifest-state-ambiguous",
                    message=(
                        f"{name}: manifest state has {len(matches)} matching shard states"
                    ),
                    evidence={"name": name, "state_tag": state_meta.get("state_tag")},
                )
                counts["findings"] += 1
                continue
            updated = _update_state(
                conn,
                run_id=run_id,
                state=matches[0],
                manifest_state=manifest_state,
                components=(
                    state_components
                    if state_meta.get("coverage") == "playthrough"
                    else None
                ),
                raw_definition=raw_definitions.get(str(matches[0]["definition_id"])),
                raw_state=raw_states.get(str(matches[0]["state_id"])),
                definition_registered_sources=registered_by_definition.get(
                    str(matches[0]["definition_id"])
                ),
            )
            counts["states_matched"] += 1
            counts["outputs_updated"] += int(updated)
    return ManifestIngestStats(**counts)


def ingest_composites_payload(
    conn: sqlite3.Connection,
    run_id: str,
    payload: dict[str, Any] | list[Any],
    *,
    game_folder: Path | None = None,
) -> ManifestIngestStats:
    """Atomically merge an in-memory schema-2 composites payload."""
    with transaction(conn):
        return _ingest_composites_payload(conn, run_id, payload, game_folder=game_folder)


def ingest_composites_manifest(
    conn: sqlite3.Connection,
    run_id: str,
    path: Path,
    *,
    game_folder: Path | None = None,
) -> ManifestIngestStats:
    """Atomically merge a schema-2 composites manifest into an existing run."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    return ingest_composites_payload(conn, run_id, payload, game_folder=game_folder)


def validate_run_integrity(conn: sqlite3.Connection, run_id: str) -> int:
    """Validate every pending state before substitution or finalization.

    Raw shard ingestion is intentionally conservative and marks states unknown.
    This pass attaches the real verdict to every state without assuming that a
    registry-default or a selected component is valid.
    """
    rows = conn.execute(
        """
        SELECT s.state_id, s.definition_id, s.metadata_json, s.components_json,
               d.raw_json AS definition_raw_json
        FROM states s JOIN definitions d ON d.definition_id = s.definition_id
        WHERE d.run_id = ? AND s.integrity = 'unknown'
        """,
        (run_id,),
    ).fetchall()
    updated = 0
    raw_definitions: dict[str, dict[str, Any]] = {}
    registered_by_definition: dict[str, list[str]] = {}
    with transaction(conn):
        for row in rows:
            definition_id = str(row["definition_id"])
            if definition_id not in raw_definitions:
                raw_definition = json.loads(row["definition_raw_json"])
                raw_definitions[definition_id] = raw_definition
                registered_by_definition[definition_id] = registered_sources(
                    raw_definition
                )
            raw_definition = raw_definitions[definition_id]
            raw_state = json.loads(row["metadata_json"])
            raw_state["components"] = json.loads(row["components_json"] or "[]")
            verdict = validate_state(
                raw_definition,
                raw_state,
                registered_sources_list=registered_by_definition[definition_id],
            )
            if raw_state.get("renderable") is False and verdict.get("status") not in (
                "invalid-incomplete",
                "invalid-unreachable",
            ):
                verdict["status"] = "unresolved"
            metadata = dict(raw_state)
            metadata["integrity"] = verdict
            conn.execute(
                "UPDATE states SET integrity = ?, metadata_json = ? WHERE state_id = ?",
                (verdict["status"], canonical_json(metadata), row["state_id"]),
            )
            updated += 1
    return updated
