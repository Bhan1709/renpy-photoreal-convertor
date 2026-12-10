"""Scene instances and deterministic dialogue association."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

from ..storage.db import canonical_json, stable_hash, transaction
from .characters import SpeakerResolution, resolve_speaker


@dataclass(frozen=True)
class SceneInput:
    scene_definition_id: str | None
    state_id: str | None = None
    witness_id: str | None = None
    start_order: int = 0
    end_order: int | None = None
    role: str = "full-composite"
    metadata: dict[str, Any] = field(default_factory=dict)
    member_definition_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class DialogueInput:
    scene_instance_id: str
    speaker: Any
    text: str
    execution_order: int
    site_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


def create_scene_instance(conn: sqlite3.Connection, run_id: str, scene: SceneInput) -> tuple[str, str]:
    """Register a scene and one actual execution interval."""
    members = tuple(sorted(set(scene.member_definition_ids)))
    if members and scene.scene_definition_id is not None:
        raise ValueError("a scene group cannot also have a single definition")
    if members:
        scene_id = "scene-group:" + stable_hash(
            {"run_id": run_id, "member_definition_ids": members}
        )
        definition_id = None
        state_id = None
    else:
        if scene.scene_definition_id is None:
            raise ValueError("a single scene requires a definition")
        scene_id = "scene:" + stable_hash(
            {
                "run_id": run_id,
                "definition_id": scene.scene_definition_id,
                "state_id": scene.state_id,
            }
        )
        definition_id = scene.scene_definition_id
        state_id = scene.state_id
    scene_instance_id = "scene-instance:" + stable_hash(
        {
            "scene_id": scene_id,
            "witness_id": scene.witness_id,
            "start_order": scene.start_order,
        }
    )
    status = "not-applicable" if scene.role in ("character-sprite", "character-part") else "review-required"
    metadata = dict(scene.metadata)
    metadata["role"] = scene.role
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO scenes(scene_id, run_id, definition_id, state_id, association_status, metadata_json)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(scene_id) DO UPDATE SET metadata_json = excluded.metadata_json
            """,
            (scene_id, run_id, definition_id, state_id, status, canonical_json(metadata)),
        )
        conn.execute(
            """
            INSERT INTO scene_instances(scene_instance_id, scene_id, witness_id, start_order, end_order, metadata_json)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(scene_instance_id) DO UPDATE SET
                end_order = excluded.end_order,
                metadata_json = excluded.metadata_json
            """,
            (
                scene_instance_id,
                scene_id,
                scene.witness_id,
                scene.start_order,
                scene.end_order,
                canonical_json(scene.metadata),
            ),
        )
        if members:
            conn.execute("DELETE FROM scene_members WHERE scene_id = ?", (scene_id,))
            evidence_by_definition = scene.metadata.get("member_evidence") or {}
            for ordinal, member_id in enumerate(members):
                conn.execute(
                    """
                    INSERT INTO scene_members(scene_id, definition_id, ordinal, evidence_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        scene_id,
                        member_id,
                        ordinal,
                        canonical_json(evidence_by_definition.get(member_id) or {}),
                    ),
                )
    return scene_id, scene_instance_id


def add_dialogue(conn: sqlite3.Connection, run_id: str, dialogue: DialogueInput) -> tuple[str, SpeakerResolution]:
    """Attach one actual Say event to its scene instance and speaker."""
    if not dialogue.text.strip():
        raise ValueError("dialogue text must not be empty")
    resolution = resolve_speaker(conn, run_id, dialogue.speaker)
    character_id = resolution.character_id
    is_narrator = int(character_id == "narrator")
    dialogue_id = "dialogue:" + stable_hash(
        {
            "scene_instance_id": dialogue.scene_instance_id,
            "execution_order": dialogue.execution_order,
            "speaker": dialogue.speaker,
            "text": dialogue.text,
        }
    )
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO dialogues(
                dialogue_id, run_id, scene_instance_id, site_id, character_id,
                speaker_raw, text, execution_order, is_narrator, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dialogue_id) DO NOTHING
            """,
            (
                dialogue_id,
                run_id,
                dialogue.scene_instance_id,
                dialogue.site_id,
                character_id,
                str(dialogue.speaker) if dialogue.speaker is not None else None,
                dialogue.text,
                dialogue.execution_order,
                is_narrator,
                canonical_json(dialogue.metadata),
            ),
        )
    return dialogue_id, resolution


def select_scene_dialogues(conn: sqlite3.Connection, run_id: str, scene_id: str, *, limit: int = 3) -> list[dict[str, Any]]:
    """Select distinct speakers first, then actual execution order, capped at three."""
    if limit < 1 or limit > 3:
        raise ValueError("scene dialogue limit must be between 1 and 3")
    rows = conn.execute(
        """
        SELECT d.*, i.scene_id FROM dialogues d
        JOIN scene_instances i ON i.scene_instance_id = d.scene_instance_id
        WHERE i.scene_id = ? AND d.run_id = ?
        ORDER BY i.scene_instance_id, d.execution_order, d.dialogue_id
        """,
        (scene_id, run_id),
    ).fetchall()
    unique: list[sqlite3.Row] = []
    seen: set[tuple[Any, str]] = set()
    for row in rows:
        normalized = " ".join(str(row["text"]).split()).casefold()
        key = (row["character_id"], normalized)
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    by_speaker: dict[Any, sqlite3.Row] = {}
    for row in unique:
        by_speaker.setdefault(row["character_id"], row)
    chosen = list(by_speaker.values())
    chosen_set = {row["dialogue_id"] for row in chosen}
    chosen.extend(row for row in unique if row["dialogue_id"] not in chosen_set)
    chosen.sort(key=lambda row: (row["execution_order"], row["dialogue_id"]))
    chosen = chosen[:limit]
    with transaction(conn):
        conn.execute("DELETE FROM scene_dialogues WHERE scene_id = ?", (scene_id,))
        for rank, row in enumerate(chosen, start=1):
            reason = "speaker-diversity" if rank <= len(by_speaker) else "execution-order"
            conn.execute(
                """
                INSERT INTO scene_dialogues(scene_id, dialogue_id, selection_rank, selection_reason)
                VALUES (?, ?, ?, ?)
                """,
                (scene_id, row["dialogue_id"], rank, reason),
            )
    return [dict(row) for row in chosen]
