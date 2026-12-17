"""Persist atomic application reports in the canonical SQLite run store."""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ..storage.db import canonical_json, stable_hash, transaction

if TYPE_CHECKING:
    from .game import GameApplication


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _matrix_payload(application: GameApplication) -> dict[str, Any]:
    refresh = application.matrix.refresh
    payload: dict[str, Any] = (
        asdict(refresh)
        if is_dataclass(refresh) and not isinstance(refresh, type)
        else {"value": str(refresh)}
    )
    if application.output_resolution:
        payload["output_resolution"] = [
            asdict(item) for item in application.output_resolution
        ]
        payload["output_closure"] = {
            "outputs": len(application.output_resolution),
            "referenced": sum(
                item.referenced for item in application.output_resolution
            ),
            "coverage_gaps": sum(
                item.coverage_gap for item in application.output_resolution
            ),
            "by_resolution": {
                resolution: sum(
                    item.resolution == resolution
                    for item in application.output_resolution
                )
                for resolution in sorted(
                    {item.resolution for item in application.output_resolution}
                )
            },
        }
    return payload


def record_application_report(
    conn: sqlite3.Connection,
    application: GameApplication,
) -> str:
    """Upsert one complete dry-run or written report and its source products."""
    source_rows = [
        {
            "path": str(source.path),
            "before": source.result.source_hash_before,
            "after": source.result.source_hash_after,
            "edits": [asdict(edit) for edit in source.result.edits],
            "blocked": list(source.result.blocked),
            "image_definitions": list(source.result.image_definitions),
        }
        for source in application.sources
    ]
    generated_rows = [
        {
            "path": str(generated.path),
            "hash": _content_hash(generated.content),
        }
        for generated in application.generated
    ]
    identity = {
        "run_id": application.run_id,
        "game_folder": str(application.game_folder),
        "apply_ready": application.apply_ready,
        "written": application.written,
        "blockers": list(application.blockers),
        "unchanged": list(application.unchanged),
        "matrix": [
            (
                record.usage_id,
                record.status,
                record.strategy,
                record.state_id,
                record.output_path,
            )
            for record in application.matrix.records
        ],
        "sources": source_rows,
        "generated": generated_rows,
        "output_resolution": [
            asdict(item) for item in application.output_resolution
        ],
    }
    application_id = stable_hash(identity)
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO application_reports(
                application_id, run_id, game_folder, apply_ready, written,
                matrix_json, blockers_json, unchanged_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(application_id) DO UPDATE SET
                apply_ready = excluded.apply_ready,
                written = excluded.written,
                matrix_json = excluded.matrix_json,
                blockers_json = excluded.blockers_json,
                unchanged_json = excluded.unchanged_json
            """,
            (
                application_id,
                application.run_id,
                str(application.game_folder),
                int(application.apply_ready),
                int(application.written),
                canonical_json(_matrix_payload(application)),
                canonical_json(list(application.blockers)),
                canonical_json(list(application.unchanged)),
                datetime.now(UTC).isoformat(),
            ),
        )
        conn.execute(
            "DELETE FROM application_source_results WHERE application_id = ?",
            (application_id,),
        )
        conn.execute(
            "DELETE FROM application_generated_sources WHERE application_id = ?",
            (application_id,),
        )
        conn.executemany(
            """
            INSERT INTO application_source_results(
                application_id, ordinal, source_path, source_hash_before,
                source_hash_after, edits_json, blocked_json, image_definitions_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    application_id,
                    ordinal,
                    row["path"],
                    row["before"],
                    row["after"],
                    canonical_json(row["edits"]),
                    canonical_json(row["blocked"]),
                    canonical_json(row["image_definitions"]),
                )
                for ordinal, row in enumerate(source_rows)
            ],
        )
        conn.executemany(
            """
            INSERT INTO application_generated_sources(
                application_id, ordinal, source_path, content_hash, content
            ) VALUES (?, ?, ?, ?, ?)
            """,
            [
                (
                    application_id,
                    ordinal,
                    str(generated.path),
                    _content_hash(generated.content),
                    generated.content,
                )
                for ordinal, generated in enumerate(application.generated)
            ],
        )
    return application_id
