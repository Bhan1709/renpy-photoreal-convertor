"""Execution-event scene timeline (no lexical scene carryover)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

from ..storage.db import transaction
from .characters import _review
from .dialogues import DialogueInput, SceneInput, add_dialogue, create_scene_instance


@dataclass(frozen=True)
class SceneEvent:
    kind: str  # scene-open | scene-change | scene-close | say
    execution_order: int
    definition_id: str | None = None
    state_id: str | None = None
    witness_id: str | None = None
    speaker: Any = None
    text: str | None = None
    site_id: str | None = None
    role: str = "full-composite"
    metadata: dict[str, Any] = field(default_factory=dict)
    member_definition_ids: tuple[str, ...] = ()


class SceneTimeline:
    """Apply actual engine events to explicit scene instances."""

    def __init__(self, conn: sqlite3.Connection, run_id: str) -> None:
        self.conn = conn
        self.run_id = run_id
        self.active: tuple[str, str] | None = None
        self.last_order = -1

    def _close(self, order: int) -> None:
        if self.active is None:
            return
        _, instance_id = self.active
        self.conn.execute(
            "UPDATE scene_instances SET end_order = ? WHERE scene_instance_id = ?",
            (order, instance_id),
        )
        self.active = None

    def _open(self, event: SceneEvent) -> None:
        self._close(event.execution_order)
        if event.definition_id is None and not event.member_definition_ids:
            return
        self.active = create_scene_instance(
            self.conn,
            self.run_id,
            SceneInput(
                scene_definition_id=event.definition_id,
                state_id=event.state_id,
                member_definition_ids=event.member_definition_ids,
                witness_id=event.witness_id,
                start_order=event.execution_order,
                role=event.role,
                metadata=event.metadata,
            ),
        )

    def apply(self, event: SceneEvent) -> None:
        if event.execution_order <= self.last_order:
            raise ValueError("scene events must be strictly ordered")
        self.last_order = event.execution_order
        if event.kind in ("scene-open", "scene-change"):
            self._open(event)
            return
        if event.kind == "scene-close":
            self._close(event.execution_order)
            return
        if event.kind != "say":
            raise ValueError(f"unknown scene event kind: {event.kind}")
        if self.active is None:
            _review(
                self.conn,
                self.run_id,
                subject_type="dialogue",
                subject_id=event.site_id or f"order:{event.execution_order}",
                reason="orphaned-dialogue",
                candidates=[],
                evidence={"execution_order": event.execution_order, "text": event.text},
            )
            return
        add_dialogue(
            self.conn,
            self.run_id,
            DialogueInput(
                scene_instance_id=self.active[1],
                speaker=event.speaker,
                text=event.text or "",
                execution_order=event.execution_order,
                site_id=event.site_id,
                metadata=event.metadata,
            ),
        )

    def finish(self, order: int) -> None:
        self._close(order)


def apply_scene_events(conn: sqlite3.Connection, run_id: str, events: list[SceneEvent]) -> SceneTimeline:
    """Apply an ordered event stream and close the final scene instance."""
    timeline = SceneTimeline(conn, run_id)
    with transaction(conn):
        for event in events:
            timeline.apply(event)
        timeline.finish(timeline.last_order + 1)
    return timeline
