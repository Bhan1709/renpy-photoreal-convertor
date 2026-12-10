"""Ingest actual explorer scene/Say events into the association timeline."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..explorer.protocol import read_records
from ..storage.db import stable_hash
from .characters import _review
from .dialogues import select_scene_dialogues
from .scenes import SceneEvent, apply_scene_events


@dataclass(frozen=True)
class AssociationIngestStats:
    scene_events: int
    say_events: int
    scenes: int
    dialogues: int
    open_reviews: int


def _scene_definition(
    conn: sqlite3.Connection,
    run_id: str,
    record: dict[str, Any],
) -> tuple[str | None, str | None]:
    candidates: set[str] = set()
    for component in record.get("components") or []:
        if not isinstance(component, dict):
            continue
        names = {
            str(component.get("tag") or "").strip(),
            str(component.get("name") or "").strip(),
        }
        for name in names:
            if not name:
                continue
            rows = conn.execute(
                """
                SELECT definition_id FROM definitions
                WHERE run_id = ? AND (tag = ? OR name = ?)
                """,
                (run_id, name, name),
            ).fetchall()
            candidates.update(str(row[0]) for row in rows)
    order = int(record["order"])
    if len(candidates) != 1:
        reason = "ambiguous-scene" if candidates else "unresolved-scene"
        _review(
            conn,
            run_id,
            subject_type="scene",
            subject_id=f"order:{order}",
            reason=reason,
            candidates=sorted(candidates),
            evidence={
                "execution_order": order,
                "components": record.get("components") or [],
                "site": record.get("site"),
            },
        )
        return None, None
    definition_id = next(iter(candidates))
    states = conn.execute(
        """
        SELECT state_id FROM states
        WHERE definition_id = ? AND status IN ('rendered', 'cached')
          AND integrity IN ('valid', 'game-missing') AND output_path IS NOT NULL
        """,
        (definition_id,),
    ).fetchall()
    state_id = str(states[0][0]) if len(states) == 1 else None
    return definition_id, state_id


def _say_site(conn: sqlite3.Connection, site: dict[str, Any]) -> str:
    source_file = str(site.get("file") or "?")
    line = int(site.get("line") or 0)
    label = site.get("label")
    site_id = stable_hash(
        {"file": source_file, "line": line, "label": label, "statement": "say"}
    )
    conn.execute(
        """
        INSERT INTO sites(site_id, source_file, source_line, label, statement)
        VALUES (?, ?, ?, ?, 'say')
        ON CONFLICT(site_id) DO NOTHING
        """,
        (site_id, source_file, line, label),
    )
    return site_id


def ingest_association_shard(
    conn: sqlite3.Connection,
    run_id: str,
    path: Path,
) -> AssociationIngestStats:
    """Apply one complete capture shard; duplicate ingestion is idempotent."""
    records, problems = read_records(path)
    if problems:
        raise ValueError(f"invalid association shard: {problems.to_json()}")
    events: list[SceneEvent] = []
    scene_count = say_count = 0
    for record in records:
        record_type = record.get("type")
        if record_type == "scene_event":
            scene_count += 1
            kind = str(record["kind"])
            definition_id = state_id = None
            if kind in ("scene-open", "scene-change"):
                definition_id, state_id = _scene_definition(conn, run_id, record)
            events.append(
                SceneEvent(
                    kind=kind,
                    execution_order=int(record["order"]),
                    definition_id=definition_id,
                    state_id=state_id,
                    metadata={
                        "components": record.get("components") or [],
                        "site": record.get("site"),
                    },
                )
            )
        elif record_type == "say_event":
            say_count += 1
            speaker = record.get("speaker")
            events.append(
                SceneEvent(
                    kind="say",
                    execution_order=int(record["order"]),
                    speaker=speaker,
                    text=str(record.get("text") or ""),
                    site_id=_say_site(conn, record.get("site") or {}),
                    metadata={
                        "speaker_resolved": record.get("speaker_resolved"),
                        "attributes": record.get("attributes") or [],
                    },
                )
            )
    apply_scene_events(conn, run_id, events)
    scene_rows = conn.execute(
        "SELECT scene_id FROM scenes WHERE run_id = ?", (run_id,)
    ).fetchall()
    for row in scene_rows:
        select_scene_dialogues(conn, run_id, str(row[0]))
    reviews = conn.execute(
        "SELECT COUNT(*) FROM association_reviews WHERE run_id = ? AND status = 'open'",
        (run_id,),
    ).fetchone()[0]
    dialogues = conn.execute(
        "SELECT COUNT(*) FROM dialogues WHERE run_id = ?", (run_id,)
    ).fetchone()[0]
    return AssociationIngestStats(scene_count, say_count, len(scene_rows), dialogues, reviews)
