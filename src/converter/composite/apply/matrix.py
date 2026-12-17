"""Load and validate the downstream substitution matrix."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..storage.matrix import refresh_substitution_matrix, substitution_matrix
from .model import SubstitutionRecord


@dataclass(frozen=True)
class ApplicationMatrix:
    records: tuple[SubstitutionRecord, ...]
    apply_ready: bool
    blockers: tuple[str, ...] = field(default_factory=tuple)
    refresh: Any = None


def load_application_matrix(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    game_folder: Path | None = None,
) -> ApplicationMatrix:
    """Refresh and type the public matrix without applying any source edits."""
    refresh = refresh_substitution_matrix(conn, run_id, game_folder=game_folder)
    raw = substitution_matrix(conn, run_id, include_evidence=False)
    records = tuple(SubstitutionRecord.from_json(row) for row in raw)
    blockers = tuple(
        f"{record.source_file}:{record.source_line}: {record.status}"
        for record in records
        if not record.apply_eligible
    )
    apply_ready = bool(records) and not blockers and refresh.apply_ready
    return ApplicationMatrix(records=records, apply_ready=apply_ready, blockers=blockers, refresh=refresh)
