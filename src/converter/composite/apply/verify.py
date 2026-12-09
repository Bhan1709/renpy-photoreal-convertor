"""Output and integrity verification before .rpy application."""

from __future__ import annotations

from pathlib import Path

from .matrix import ApplicationMatrix
from .model import SubstitutionRecord


def missing_outputs(matrix: ApplicationMatrix, *, root: Path | None = None) -> tuple[str, ...]:
    """Return required output paths that do not exist on disk."""
    missing: list[str] = []
    for record in matrix.records:
        if not record.requires_output:
            continue
        if record.output_path is None:
            missing.append(record.usage_id)
            continue
        path = Path(record.output_path)
        if root is not None and not path.is_absolute():
            path = root / path
        if not path.exists():
            missing.append(record.usage_id)
    return tuple(missing)


def verify_application_matrix(matrix: ApplicationMatrix, *, root: Path | None = None) -> tuple[str, ...]:
    """Return application blockers; an empty tuple means outputs are ready."""
    blockers = list(matrix.blockers)
    missing = missing_outputs(matrix, root=root)
    blockers.extend(f"missing output for usage: {usage_id}" for usage_id in missing)
    return tuple(blockers)


def records_for_definition(matrix: ApplicationMatrix, definition_id: str) -> tuple[SubstitutionRecord, ...]:
    return tuple(record for record in matrix.records if record.definition_id == definition_id)
