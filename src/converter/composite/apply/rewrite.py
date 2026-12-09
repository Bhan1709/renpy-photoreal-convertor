"""Idempotent direct-site .rpy rewriting (no global regex substitution).

Only single-line ``show``/``scene`` statements are handled. Interactive
screens, multi-line statements, and unsupported constructs become explicit
blockers instead of being rewritten incorrectly.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

from .model import SubstitutionRecord
from .renpy_emit import emit_image_definition, emit_site_statement, image_name


@dataclass(frozen=True)
class SourceEdit:
    source_file: str
    source_line: int
    before: str
    after: str


@dataclass(frozen=True)
class RewriteResult:
    source: str
    edits: tuple[SourceEdit, ...]
    image_definitions: tuple[str, ...]
    blocked: tuple[str, ...] = field(default_factory=tuple)
    source_hash_before: str = ""
    source_hash_after: str = ""


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def rewrite_source(
    source: str,
    records: list[SubstitutionRecord],
    *,
    game_folder: Path | None = None,
) -> RewriteResult:
    """Rewrite supported direct statements and return the complete new source."""
    lines = source.splitlines(keepends=True)
    edits: list[SourceEdit] = []
    definitions: dict[str, str] = {}
    blocked: list[str] = []
    by_line: dict[int, SubstitutionRecord] = {}
    for record in records:
        if record.statement not in ("show", "scene"):
            blocked.append(f"{record.source_file}:{record.source_line}: unsupported statement {record.statement}")
            continue
        if not record.apply_eligible:
            blocked.append(f"{record.source_file}:{record.source_line}: {record.status}")
            continue
        if not record.output_path:
            blocked.append(f"{record.source_file}:{record.source_line}: missing output")
            continue
        by_line[record.source_line] = record

    for record in by_line.values():
        index = record.source_line - 1
        if index < 0 or index >= len(lines):
            blocked.append(f"{record.source_file}:{record.source_line}: source line out of range")
            continue
        before = lines[index]
        stripped = before.lstrip()
        statement = stripped.split(None, 1)[0] if stripped else ""
        if statement not in ("show", "scene"):
            blocked.append(f"{record.source_file}:{record.source_line}: not a single-line show/scene statement")
            continue
        if statement != record.statement:
            blocked.append(
                f"{record.source_file}:{record.source_line}: statement mismatch "
                f"({statement} != {record.statement})"
            )
            continue
        name = image_name(record)
        if name in before:
            # Already rewritten: idempotent no-op, but keep the declaration.
            definitions[name] = emit_image_definition(record, game_folder=game_folder)
            continue
        after = before[: len(before) - len(stripped)] + emit_site_statement(record) + (
            "\n" if before.endswith("\n") else ""
        )
        edits.append(SourceEdit(record.source_file, record.source_line, before, after))
        definitions[name] = emit_image_definition(record, game_folder=game_folder)
        lines[index] = after

    if edits:
        # Top-level image declarations are valid anywhere. Put generated images
        # before the first label when possible, without changing other code.
        declaration_lines = [definitions[name] + "\n" for name in sorted(definitions)]
        insertion = next((i for i, line in enumerate(lines) if line.lstrip().startswith("label ")), len(lines))
        lines[insertion:insertion] = declaration_lines
    new_source = "".join(lines)
    return RewriteResult(
        source=new_source,
        edits=tuple(edits),
        image_definitions=tuple(sorted(definitions.values())),
        blocked=tuple(blocked),
        source_hash_before=_sha(source),
        source_hash_after=_sha(new_source),
    )


def rewrite_file(
    path: Path,
    records: list[SubstitutionRecord],
    *,
    game_folder: Path | None = None,
    write: bool = False,
) -> RewriteResult:
    """Rewrite a source file, optionally replacing it atomically with a backup."""
    original = path.read_text(encoding="utf-8")
    result = rewrite_source(original, records, game_folder=game_folder)
    if not write or result.source == original:
        return result
    backup = path.with_name(path.name + ".bak")
    if not backup.exists():
        backup.write_text(original, encoding="utf-8", newline="\n")
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(result.source, encoding="utf-8", newline="\n")
    os.replace(temporary, path)
    return result
