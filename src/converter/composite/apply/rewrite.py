"""Idempotent direct-site .rpy rewriting (no global regex substitution).

Only single-line ``show``/``scene`` statements are handled. Interactive
screens, multi-line statements, and unsupported constructs become explicit
blockers instead of being rewritten incorrectly.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..storage.paths import output_path_identity
from .dispatch import DispatchState
from .model import SubstitutionRecord
from .renpy_emit import emit_image_definition, emit_site_statement, image_name
from .screens import emit_screen_wrapper_from_body, find_screen_definitions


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
    candidates_by_line: dict[int, list[SubstitutionRecord]] = {}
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
        candidates_by_line.setdefault(record.source_line, []).append(record)

    for source_line, candidates in candidates_by_line.items():
        outcomes = {
            (
                output_path_identity(candidate.output_path)
                if candidate.output_path
                else None,
                candidate.render_origin,
                candidate.statement,
            )
            for candidate in candidates
        }
        if len(outcomes) > 1:
            blocked.append(
                f"{candidates[0].source_file}:{source_line}: "
                "conflicting site variants require definition dispatch"
            )
            continue
        by_line[source_line] = candidates[0]

    for record in by_line.values():
        name = image_name(record)
        if any(name in line for line in lines):
            # Our own declarations may have shifted the original source line.
            # Stable generated identity makes repeated application a no-op.
            definitions[name] = emit_image_definition(record, game_folder=game_folder)
            continue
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
        emitted = emit_site_statement(record)
        if before.rstrip().endswith(":"):
            # The original statement owns an ATL/transform child block below
            # it. Retain that block exactly by replacing only the header and
            # keeping its colon.
            emitted += ":"
        after = before[: len(before) - len(stripped)] + emitted + (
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


def rewrite_screen_source(
    source: str,
    *,
    source_file: str,
    screen_name: str,
    states: tuple[DispatchState, ...],
    game_folder: Path | None = None,
    nested_states: Mapping[str, tuple[DispatchState, ...]] | None = None,
) -> RewriteResult:
    """Replace one screen definition while leaving all call/show sites intact."""
    interaction_name = f"ce_{screen_name}_interactions"
    if find_screen_definitions(source, interaction_name):
        return RewriteResult(
            source=source,
            edits=(),
            image_definitions=(),
            source_hash_before=_sha(source),
            source_hash_after=_sha(source),
        )

    definitions = find_screen_definitions(source, screen_name)
    if len(definitions) != 1:
        detail = "not found" if not definitions else "multiple definitions found"
        return RewriteResult(
            source=source,
            edits=(),
            image_definitions=(),
            blocked=(f"{source_file}: screen {screen_name}: {detail}",),
            source_hash_before=_sha(source),
            source_hash_after=_sha(source),
        )

    definition = definitions[0]
    try:
        generated = emit_screen_wrapper_from_body(
            definition.header,
            definition.body,
            states,
            game_folder=game_folder,
            nested_states=nested_states,
        )
    except (TypeError, ValueError) as exc:
        return RewriteResult(
            source=source,
            edits=(),
            image_definitions=(),
            blocked=(f"{source_file}:{definition.start_line + 1}: {exc}",),
            source_hash_before=_sha(source),
            source_hash_after=_sha(source),
        )

    lines = source.splitlines(keepends=True)
    end = definition.end_line
    while end > definition.start_line + 1 and not lines[end - 1].strip():
        end -= 1
    before = "".join(lines[definition.start_line : end])
    after = generated
    lines[definition.start_line : end] = after.splitlines(keepends=True)
    new_source = "".join(lines)
    edit = SourceEdit(source_file, definition.start_line + 1, before, after)
    return RewriteResult(
        source=new_source,
        edits=(edit,),
        image_definitions=tuple(
            line for line in generated.splitlines() if line.startswith("image ")
        ),
        source_hash_before=_sha(source),
        source_hash_after=_sha(new_source),
    )


def rewrite_screen_file(
    path: Path,
    *,
    screen_name: str,
    states: tuple[DispatchState, ...],
    game_folder: Path | None = None,
    nested_states: Mapping[str, tuple[DispatchState, ...]] | None = None,
    write: bool = False,
) -> RewriteResult:
    """Atomically wrap one screen in a source file, retaining a backup."""
    original = path.read_text(encoding="utf-8")
    result = rewrite_screen_source(
        original,
        source_file=str(path),
        screen_name=screen_name,
        states=states,
        game_folder=game_folder,
        nested_states=nested_states,
    )
    if not write or result.source == original:
        return result
    backup = path.with_name(path.name + ".bak")
    if not backup.exists():
        backup.write_text(original, encoding="utf-8", newline="\n")
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(result.source, encoding="utf-8", newline="\n")
    os.replace(temporary, path)
    return result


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
