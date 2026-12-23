"""Batched NDJSON -> SQLite ingestion for composite runs.

The NDJSON shard remains the raw worker journal and the crash-recovery source.
Only this host-side ingestion path writes SQLite, in bounded transactions, with
a resumable byte offset. Nothing here claims an output is valid; states retain
``integrity="unknown"`` until the dedicated integrity pass classifies them.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from ..fingerprint import ordered_visual_components
from .db import canonical_json, stable_hash, transaction

DEFAULT_BATCH_SIZE = 100
_INTEGRITY_VALUES = frozenset(
    {
        "valid",
        "game-missing",
        "invalid-incomplete",
        "invalid-unreachable",
        "unsupported",
        "filtered",
        "unresolved",
        "unknown",
    }
)
_STATUS_VALUES = frozenset(
    {
        "pending",
        "rendered",
        "cached",
        "skipped",
        "error",
        "filtered",
        "suppressed-incomplete",
        "suppressed-unreachable",
    }
)
_FRONTIER_FLAGS = (
    "carried_total_cap_exceeded",
    "walk_step_budget_exceeded",
    "walk_time_budget_exceeded",
    "walk_driver_error",
)


@dataclass(frozen=True)
class IngestStats:
    records_read: int = 0
    definitions: int = 0
    states: int = 0
    usages: int = 0
    characters: int = 0
    errors: int = 0
    byte_offset: int = 0
    complete: bool = False
    already_complete: bool = False


@dataclass
class IngestContext:
    """Transient caches for one ingestion attempt across related shards."""

    conn: sqlite3.Connection
    run_id: str
    source_root: Path | None
    source_hashes: dict[Path, str | None] = field(default_factory=dict)
    definition_candidates: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    site_hashes: dict[str, str | None] = field(default_factory=dict)
    witness_existence: dict[str, bool] = field(default_factory=dict)
    state_rows: list[tuple[Any, ...]] = field(default_factory=list)
    usage_rows: list[tuple[Any, ...]] = field(default_factory=list)
    state_site_rows: list[tuple[str, str, str]] = field(default_factory=list)
    state_source_rows: list[tuple[str, int, str, Any, str]] = field(default_factory=list)
    active: bool = True

    def __post_init__(self) -> None:
        if self.source_root is not None:
            self.source_root = self.source_root.resolve()

    def validate(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        source_root: Path | None,
    ) -> None:
        """Reject cross-run reuse and reuse after a rolled-back attempt."""
        if not self.active:
            raise RuntimeError("Ingest context is invalid after a failed ingestion")
        normalized_root = source_root.resolve() if source_root is not None else None
        if (
            self.conn is not conn
            or self.run_id != run_id
            or self.source_root != normalized_root
        ):
            raise ValueError("Ingest context must stay bound to its connection, run, and source root")

    def invalidate(self) -> None:
        self.active = False
        self.source_hashes.clear()
        self.definition_candidates.clear()
        self.site_hashes.clear()
        self.witness_existence.clear()
        self.state_rows.clear()
        self.usage_rows.clear()
        self.state_site_rows.clear()
        self.state_source_rows.clear()


@dataclass(frozen=True)
class _DefinitionRow:
    definition_id: str
    key: str
    tag: str | None


@dataclass(frozen=True)
class _SiteRow:
    site_id: str
    source_file: str
    source_line: int
    label: str | None
    statement: str
    source_hash: str | None = None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalise_tag(name: str) -> str:
    return str(name or "").strip().split()[0] if str(name or "").strip() else ""


def _definition_id(run_id: str, definition_key: str) -> str:
    return stable_hash({"kind": "definition", "run_id": run_id, "key": definition_key})


def _state_payload(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "assumed_dims": state.get("assumed_dims") or [],
        "assumptions": state.get("assumptions") or 0,
        "attrs": state.get("attrs"),
        "components": state.get("components"),
        "coverage": state.get("coverage"),
        "state_tag": state.get("state_tag"),
        "symbolic_overrides": state.get("symbolic_overrides") or {},
    }


def _integrity_of(state: dict[str, Any]) -> str:
    value = state.get("integrity")
    if value in _INTEGRITY_VALUES:
        return str(value)
    if state.get("renderable") is False:
        return "unresolved"
    return "unknown"


def _status_of(state: dict[str, Any], *, integrity: str) -> str:
    value = state.get("status")
    if value not in _STATUS_VALUES:
        return "pending"
    status = str(value)
    if integrity in ("invalid-incomplete", "invalid-unreachable") and status in (
        "rendered",
        "cached",
    ):
        # Never trust a legacy bad output as canonical. The integrity pass will
        # change it to its explicit suppressed value; ingestion keeps it inert.
        return "pending"
    return status


def _definition_standalone_role(definition: dict[str, Any]) -> str:
    value = definition.get("standalone_role") or (
        definition.get("metadata") or {}
    ).get("standalone_role")
    if value in ("part-only", "dormant-part"):
        return str(value)
    if definition.get("part_of"):
        return "part-only"
    return "unknown"


def _upsert_meta(conn: sqlite3.Connection, run_id: str, meta: dict[str, Any]) -> None:
    lifecycle: str | None = None
    if meta.get("partial"):
        lifecycle = "partial"
    metrics = {k: v for k, v in meta.items() if k not in {"type", "partial"}}
    if "coverage" not in metrics:
        existing = conn.execute(
            "SELECT metrics_json FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        try:
            previous = json.loads((existing or {})["metrics_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            previous = {}
        if previous.get("coverage"):
            metrics["coverage"] = previous["coverage"]
    conn.execute(
        """
        UPDATE runs
        SET model_hash = COALESCE(model_hash, ?),
            hook_hash = COALESCE(hook_hash, ?),
            lifecycle = COALESCE(?, lifecycle),
            metrics_json = ?
        WHERE run_id = ?
        """,
        (
            meta.get("model_hash"),
            meta.get("hook_hash"),
            lifecycle,
            canonical_json(metrics),
            run_id,
        ),
    )
    coverage = meta.get("coverage") or {}
    for flag in _FRONTIER_FLAGS:
        if coverage.get(flag):
            checkpoint_id = "meta:" + flag
            conn.execute(
                """
                INSERT INTO frontiers(run_id, checkpoint_id, status, reason, metadata_json)
                VALUES (?, ?, 'open', ?, ?)
                ON CONFLICT(run_id, checkpoint_id) DO NOTHING
                """,
                (run_id, checkpoint_id, flag, canonical_json({"source": "meta", "flag": flag})),
            )


def _upsert_definition(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    ordinal: int,
    definition: dict[str, Any],
    context: IngestContext,
) -> tuple[str, str]:
    name = str(definition.get("name") or "?")
    key = stable_hash(
        {
            "name": name,
            "tag": definition.get("tag"),
            "kind": definition.get("kind"),
            "source_file": definition.get("source_file"),
            "source_line": definition.get("line"),
            "ordinal": ordinal,
        }
    )
    definition_id = _definition_id(run_id, key)
    raw_json = canonical_json(definition)
    metadata = {k: v for k, v in definition.items() if k not in {"states", "components"}}
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind,
            source_file, source_line, standalone_role, metadata_json, raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(definition_id) DO UPDATE SET
            metadata_json = excluded.metadata_json,
            raw_json = excluded.raw_json
        """,
        (
            definition_id,
            key,
            run_id,
            name,
            definition.get("tag"),
            str(definition.get("kind") or "unknown"),
            definition.get("source_file"),
            definition.get("line"),
            _definition_standalone_role(definition),
            canonical_json(metadata),
            raw_json,
        ),
    )
    # A write can turn a cached negative/ambiguous lookup into a match.
    context.definition_candidates.clear()
    return definition_id, key


def visual_components(components: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Normalize with the same pixel semantics as planner and playthrough."""
    return ordered_visual_components(components or [])


def _upsert_state(
    conn: sqlite3.Connection,
    *,
    definition_id: str,
    standalone_role: str,
    state: dict[str, Any],
    context: IngestContext,
) -> str:
    payload = _state_payload(state)
    state_key = stable_hash(payload)
    state_id = stable_hash({"kind": "state", "definition_id": definition_id, "key": state_key})
    integrity = _integrity_of(state)
    status = _status_of(state, integrity=integrity)
    witness_id = state.get("witness_id")
    if witness_id is not None:
        witness_key = str(witness_id)
        exists = context.witness_existence.get(witness_key)
        if exists is None:
            exists = (
                conn.execute(
                    "SELECT 1 FROM witnesses WHERE witness_id = ?", (witness_id,)
                ).fetchone()
                is not None
            )
            context.witness_existence[witness_key] = exists
        if not exists:
            witness_id = None
    metadata = {k: v for k, v in state.items() if k != "components"}
    context.state_rows.append(
        (
            state_id,
            definition_id,
            state_key,
            state.get("execution_key"),
            stable_hash(visual_components(state.get("components"))),
            canonical_json(state.get("attrs") or []),
            canonical_json(state.get("components") or []),
            str(state.get("coverage") or "unknown"),
            integrity,
            standalone_role,
            witness_id,
            state.get("output_path"),
            status,
            state.get("error"),
            canonical_json(metadata),
        )
    )

    for provenance in state.get("produced_by") or []:
        site = _site_from_provenance(provenance)
        if site is None:
            continue
        _upsert_site(conn, site, context=context)
        context.state_site_rows.append(
            (state_id, site.site_id, canonical_json(provenance))
        )
    for ordinal, component in enumerate(state.get("components") or []):
        if not isinstance(component, dict):
            continue
        source = str(component.get("source") or "")
        if not source:
            continue
        context.state_source_rows.append(
            (
                state_id,
                ordinal,
                source,
                component.get("group") or component.get("layer"),
                canonical_json(component),
            )
        )
    return state_id


def _site_from_provenance(provenance: Any) -> _SiteRow | None:
    if not isinstance(provenance, dict):
        return None
    source_file = provenance.get("file") or provenance.get("source_file")
    line = provenance.get("line")
    if not source_file or not isinstance(line, int):
        return None
    label = provenance.get("label")
    statement = str(provenance.get("statement") or "unknown")
    return _SiteRow(
        site_id=stable_hash(
            {
                "file": str(source_file),
                "line": int(line),
                "label": label,
                "statement": statement,
            }
        ),
        source_file=str(source_file),
        source_line=int(line),
        label=label,
        statement=statement,
    )


def _decompiled_source(source_file: str, source_root: Path) -> Path:
    pure = PurePosixPath(source_file.replace("\\", "/"))
    if pure.is_absolute() or ".." in pure.parts:
        raise ValueError(f"unsafe usage source path: {source_file}")
    parts = list(pure.parts)
    if parts and parts[0].lower() == "game":
        parts.pop(0)
    if not parts:
        raise ValueError(f"empty usage source path: {source_file}")
    name = parts[-1]
    for suffix in (".rpymc", ".rpyc"):
        if name.endswith(suffix):
            name = name[: -len(suffix)] + ".rpy"
            break
    parts[-1] = name
    return source_root / Path(*parts)


def _usage_source_hash(usage: dict[str, Any], context: IngestContext) -> str | None:
    supplied = usage.get("source_hash")
    if supplied:
        return str(supplied)
    if context.source_root is None:
        return None
    path = _decompiled_source(
        str(usage.get("source_file") or "?"), context.source_root
    )
    if path not in context.source_hashes:
        source_hash = None
        if path.is_file() and path.suffix == ".rpy":
            source_hash = _sha256_file(path)
        context.source_hashes[path] = source_hash
    return context.source_hashes[path]


def _upsert_site(
    conn: sqlite3.Connection,
    site: _SiteRow,
    *,
    context: IngestContext,
) -> None:
    if site.site_id in context.site_hashes:
        existing_hash = context.site_hashes[site.site_id]
    else:
        existing = conn.execute(
            "SELECT source_hash FROM sites WHERE site_id = ?", (site.site_id,)
        ).fetchone()
        if existing is not None:
            existing_hash = existing[0]
            context.site_hashes[site.site_id] = existing_hash
        else:
            existing_hash = None
    if existing_hash and site.source_hash and existing_hash != site.source_hash:
        raise ValueError(f"source hash changed for {site.source_file}")
    if site.site_id in context.site_hashes and (
        existing_hash is not None or site.source_hash is None
    ):
        return
    conn.execute(
        """
        INSERT INTO sites(site_id, source_file, source_line, label, statement, source_hash)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(site_id) DO UPDATE SET
            source_hash = COALESCE(sites.source_hash, excluded.source_hash)
        """,
        (
            site.site_id,
            site.source_file,
            site.source_line,
            site.label,
            site.statement,
            site.source_hash,
        ),
    )
    context.site_hashes[site.site_id] = existing_hash or site.source_hash


def _usage_site(usage: dict[str, Any], context: IngestContext) -> _SiteRow:
    statement = str(usage.get("statement") or "unknown")
    source_file = str(usage.get("source_file") or "?")
    line_value = usage.get("line")
    try:
        line = int(line_value or 0)
    except (TypeError, ValueError):
        line = 0
    label = usage.get("label")
    return _SiteRow(
        site_id=stable_hash(
            {"file": source_file, "line": line, "label": label, "statement": statement}
        ),
        source_file=source_file,
        source_line=line,
        label=label,
        statement=statement,
        source_hash=_usage_source_hash(usage, context),
    )


def _upsert_character(conn: sqlite3.Connection, run_id: str, record: dict[str, Any]) -> str:
    variable = record.get("variable")
    display_name = str(record.get("name") or variable or "?")
    character_id = "character:" + stable_hash(
        {"run_id": run_id, "variable": variable, "name": display_name, "tag": record.get("image_tag")}
    )
    conn.execute(
        """
        INSERT INTO characters(
            character_id, run_id, variable, display_name, image_tag,
            is_system, source_file, source_line, metadata_json
        ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
        ON CONFLICT(run_id, character_id) DO NOTHING
        """,
        (
            character_id,
            run_id,
            variable,
            display_name,
            record.get("image_tag"),
            record.get("source_file"),
            record.get("line"),
            canonical_json(record),
        ),
    )
    aliases = record.get("aliases") or ()
    speaker_variables = record.get("speaker_variables") or ()
    # Lazy import avoids storage.__init__ <-> associate.__init__ cycles.
    from ..associate.characters import CharacterInput, register_character

    register_character(
        conn,
        run_id,
        CharacterInput(
            variable=variable,
            display_name=display_name,
            image_tag=record.get("image_tag"),
            aliases=tuple(str(alias) for alias in aliases),
            speaker_variables=tuple(str(alias) for alias in speaker_variables),
            source_file=record.get("source_file"),
            source_line=record.get("line"),
            metadata=record,
        ),
    )
    return character_id


def _match_definition(
    conn: sqlite3.Connection,
    run_id: str,
    usage: dict[str, Any],
    context: IngestContext,
) -> tuple[str | None, list[dict[str, Any]]]:
    candidates: list[dict[str, Any]] = []
    for raw in (usage.get("tag"), usage.get("name")):
        tag = _normalise_tag(str(raw or ""))
        if not tag:
            continue
        if tag not in context.definition_candidates:
            # Tie-break by definition_id: duplicate names (one tag defined as
            # both a layeredimage and a screen) otherwise order by SQLite scan
            # order, which varies between rebuilds and gets frozen into the
            # ambiguous-definition reason payload.
            rows = conn.execute(
                "SELECT definition_id, name, tag, kind FROM definitions WHERE run_id = ? AND tag = ? ORDER BY name, definition_id",
                (run_id, tag),
            ).fetchall()
            context.definition_candidates[tag] = [dict(row) for row in rows]
        candidates = context.definition_candidates[tag]
        if candidates:
            break
    if len(candidates) == 1:
        return str(candidates[0]["definition_id"]), candidates
    return None, candidates


def _upsert_usage(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    ordinal: int,
    usage: dict[str, Any],
    context: IngestContext,
) -> int:
    site = _usage_site(usage, context)
    _upsert_site(conn, site, context=context)
    definition_id, candidates = _match_definition(conn, run_id, usage, context)
    raw_name = str(usage.get("name") or usage.get("tag") or "")
    usage_id = stable_hash(
        {
            "run_id": run_id,
            "site": site.site_id,
            "raw_name": raw_name,
            "definition": definition_id,
            "ordinal": ordinal,
        }
    )
    if definition_id is not None:
        status, reason = "pending", {}
    elif candidates:
        status, reason = "ambiguous-definition", {"candidates": candidates}
    else:
        status, reason = "unmapped-definition", {}
    context.usage_rows.append(
        (
            usage_id,
            run_id,
            definition_id,
            site.site_id,
            raw_name,
            usage.get("layer"),
            usage.get("zorder"),
            canonical_json(usage.get("behind") or []),
            canonical_json(usage.get("at_list") or []),
            usage.get("expression"),
            usage.get("transition") or usage.get("with_expr") or usage.get("with"),
            canonical_json(usage.get("attributes") or []),
            canonical_json(usage.get("cumulative_attrs") or []),
            status,
            canonical_json(reason),
        )
    )
    return 1


def _upsert_error(conn: sqlite3.Connection, run_id: str, record: dict[str, Any]) -> None:
    error_id = stable_hash(
        {
            "run_id": run_id,
            "where": record.get("where"),
            "message": record.get("error") or record.get("message"),
            "details": record,
        }
    )
    conn.execute(
        """
        INSERT INTO errors(error_id, run_id, where_text, message, details_json)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(error_id) DO NOTHING
        """,
        (
            error_id,
            run_id,
            str(record.get("where") or "unknown"),
            str(record.get("error") or record.get("message") or ""),
            canonical_json(record),
        ),
    )


def _process_record(
    conn: sqlite3.Connection,
    *,
    record: dict[str, Any],
    counts: dict[str, int],
    ordinals: dict[str, int],
    context: IngestContext,
) -> None:
    run_id = context.run_id
    record_type = record.get("type")
    if record_type == "meta":
        _upsert_meta(conn, run_id, record)
        counts["meta"] += 1
    elif record_type == "image_def":
        if "definitions" not in ordinals:
            ordinals["definitions"] = int(
                conn.execute(
                    "SELECT COUNT(*) FROM definitions WHERE run_id = ?", (run_id,)
                ).fetchone()[0]
            )
        ordinal = ordinals["definitions"]
        ordinals["definitions"] += 1
        definition_id, _key = _upsert_definition(
            conn,
            run_id=run_id,
            ordinal=ordinal,
            definition=record,
            context=context,
        )
        role = _definition_standalone_role(record)
        for state in record.get("states") or []:
            _upsert_state(
                conn,
                definition_id=definition_id,
                standalone_role=role,
                state=state,
                context=context,
            )
            counts["states"] += 1
        counts["image_def"] = ordinal + 1
        counts["definitions"] += 1
    elif record_type == "usage":
        if "usages" not in ordinals:
            ordinals["usages"] = int(
                conn.execute(
                    "SELECT COUNT(*) FROM definition_usages WHERE run_id = ?", (run_id,)
                ).fetchone()[0]
            )
        ordinal = ordinals["usages"]
        ordinals["usages"] += 1
        counts["usages"] += _upsert_usage(
            conn,
            run_id=run_id,
            ordinal=ordinal,
            usage=record,
            context=context,
        )
        counts["usage"] = counts["usage"] + 1
    elif record_type == "state":
        counts["witness_states"] = counts.get("witness_states", 0) + 1
    elif record_type == "character":
        _upsert_character(conn, run_id, record)
        counts["characters"] += 1
    elif record_type == "error":
        _upsert_error(conn, run_id, record)
        counts["errors"] += 1


def _ensure_source(
    conn: sqlite3.Connection, run_id: str, path: Path, source_hash: str
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM ingest_sources WHERE run_id = ? AND path = ?", (run_id, str(path))
    ).fetchone()
    with transaction(conn):
        if row is None:
            conn.execute(
                """
                INSERT INTO ingest_sources(run_id, path, sha256, byte_offset, records_read, complete)
                VALUES (?, ?, ?, 0, 0, 0)
                """,
                (run_id, str(path), source_hash),
            )
        elif row["sha256"] != source_hash:
            raise ValueError(f"Shard changed since previous ingest: {path}")
    return conn.execute(
        "SELECT * FROM ingest_sources WHERE run_id = ? AND path = ?", (run_id, str(path))
    ).fetchone()


def _flush_record_rows(conn: sqlite3.Connection, context: IngestContext) -> None:
    """Write buffered rows inside the current record batch's transaction."""
    if context.state_rows:
        conn.executemany(
            """
            INSERT INTO states(
                state_id, definition_id, state_key, execution_key, visual_key,
                attrs_json, components_json, coverage, integrity,
                standalone_eligibility, witness_id, output_path, status,
                error, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(state_id) DO NOTHING
            """,
            context.state_rows,
        )
        context.state_rows.clear()
    if context.state_site_rows:
        conn.executemany(
            """
            INSERT INTO state_sites(state_id, site_id, role, provenance_json)
            VALUES (?, ?, 'produced_by', ?)
            ON CONFLICT(state_id, site_id, role) DO NOTHING
            """,
            context.state_site_rows,
        )
        context.state_site_rows.clear()
    if context.state_source_rows:
        conn.executemany(
            """
            INSERT INTO state_sources(
                state_id, ordinal, source, group_name, resolution_status, evidence_json
            ) VALUES (?, ?, ?, ?, 'unknown', ?)
            ON CONFLICT(state_id, ordinal, source) DO NOTHING
            """,
            context.state_source_rows,
        )
        context.state_source_rows.clear()
    if context.usage_rows:
        conn.executemany(
            """
            INSERT INTO definition_usages(
                usage_id, run_id, definition_id, site_id, raw_name,
                layer, zorder, behind_json, at_list_json, dynamic_expression, transition_expr,
                attributes_json, cumulative_attrs_json, status, reason_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(usage_id) DO NOTHING
            """,
            context.usage_rows,
        )
        context.usage_rows.clear()


def _ingest_shard(
    conn: sqlite3.Connection,
    run_id: str,
    shard_path: Path,
    *,
    batch_size: int,
    context: IngestContext,
) -> IngestStats:
    """Ingest or resume one NDJSON shard in bounded transactions."""
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    if conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone() is None:
        raise ValueError(f"Unknown run_id: {run_id}")
    shard_path = shard_path.resolve()
    source_hash = _sha256_file(shard_path)
    source = _ensure_source(conn, run_id, shard_path, source_hash)
    if source["complete"]:
        return IngestStats(byte_offset=int(source["byte_offset"]), already_complete=True)

    counts: dict[str, int] = {
        "meta": 0,
        "image_def": 0,
        "usage": 0,
        "states": 0,
        "characters": 0,
        "errors": 0,
        "definitions": 0,
        "usages": 0,
    }
    offset = int(source["byte_offset"])
    records_read = int(source["records_read"])
    batch: list[dict[str, Any]] = []
    target_label: str | None = None
    complete = False
    with shard_path.open("rb") as fh:
        fh.seek(offset)
        while True:
            raw_line = fh.readline()
            if not raw_line:
                complete = True
                break
            offset = fh.tell()
            try:
                batch.append(json.loads(raw_line.decode("utf-8", errors="replace")))
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass  # Preserve host readability; the raw journal remains evidence.
            if len(batch) >= batch_size:
                with transaction(conn):
                    ordinals: dict[str, int] = {}
                    for record in batch:
                        if record.get("type") == "meta" and record.get("target_label"):
                            target_label = str(record["target_label"])
                        _process_record(
                            conn,
                            record=record,
                            counts=counts,
                            ordinals=ordinals,
                            context=context,
                        )
                    _flush_record_rows(conn, context)
                    conn.execute(
                        """
                        UPDATE ingest_sources
                        SET byte_offset = ?, records_read = records_read + ?
                        WHERE run_id = ? AND path = ?
                        """,
                        (offset, len(batch), run_id, str(shard_path)),
                    )
                records_read += len(batch)
                batch.clear()

    if batch:
        with transaction(conn):
            ordinals = {}
            for record in batch:
                if record.get("type") == "meta" and record.get("target_label"):
                    target_label = str(record["target_label"])
                _process_record(
                    conn,
                    record=record,
                    counts=counts,
                    ordinals=ordinals,
                    context=context,
                )
            _flush_record_rows(conn, context)
            conn.execute(
                """
                UPDATE ingest_sources
                SET byte_offset = ?, records_read = records_read + ?
                WHERE run_id = ? AND path = ?
                """,
                (offset, len(batch), run_id, str(shard_path)),
            )
        records_read += len(batch)
    if complete:
        with transaction(conn):
            if target_label:
                status = (
                    "exhausted" if counts.get("witness_states", 0) else "open"
                )
                conn.execute(
                    """
                    INSERT INTO frontiers(run_id, checkpoint_id, status, reason, metadata_json)
                    VALUES (?, ?, ?, 'target-witness', ?)
                    ON CONFLICT(run_id, checkpoint_id) DO UPDATE SET
                        status = excluded.status,
                        metadata_json = excluded.metadata_json
                    """,
                    (
                        run_id,
                        "target:" + target_label,
                        status,
                        canonical_json(
                            {
                                "target_label": target_label,
                                "states": counts.get("witness_states", 0),
                                "source": str(shard_path),
                            }
                        ),
                    ),
                )
            conn.execute(
                "UPDATE ingest_sources SET complete = 1 WHERE run_id = ? AND path = ?",
                (run_id, str(shard_path)),
            )
    return IngestStats(
        records_read=records_read,
        definitions=counts["definitions"],
        states=counts["states"],
        usages=counts["usages"],
        characters=counts["characters"],
        errors=counts["errors"],
        byte_offset=offset,
        complete=complete,
    )


def ingest_shard(
    conn: sqlite3.Connection,
    run_id: str,
    shard_path: Path,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    source_root: Path | None = None,
    context: IngestContext | None = None,
) -> IngestStats:
    """Ingest one shard with an optional run-attempt cache context."""
    if context is None:
        context = IngestContext(conn, run_id, source_root)
    else:
        context.validate(conn, run_id, source_root)
    try:
        return _ingest_shard(
            conn,
            run_id,
            shard_path,
            batch_size=batch_size,
            context=context,
        )
    except BaseException:
        # A rolled-back batch may have populated caches with uncommitted rows.
        context.invalidate()
        raise
