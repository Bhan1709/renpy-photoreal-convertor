"""Dry-run-first application of a SQLite substitution matrix to a game copy."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from ..storage.db import stable_hash
from .attributes import emit_attribute_dispatch
from .closure import OutputResolution, build_output_resolution
from .dispatch import (
    DispatchState,
    _relpath,
    emit_definition_dispatch,
    load_definition_states,
)
from .matrix import ApplicationMatrix, load_application_matrix
from .model import SubstitutionRecord
from .renpy_emit import output_relpath
from .rewrite import RewriteResult, rewrite_screen_source, rewrite_source
from .screens import find_screen_definitions


@dataclass(frozen=True)
class SourceApplication:
    path: Path
    result: RewriteResult


def _retain_native_definition(
    matrix: ApplicationMatrix,
    definition_id: str,
    detail: tuple[str, ...] | list[str],
) -> ApplicationMatrix:
    """Convert one unresolvable definition to explicit native retention."""
    reason = {
        "reason": "conflicting execution evidence; native definition retained",
        "detail": list(detail),
    }
    records = tuple(
        replace(
            record,
            status="native-retained",
            strategy="scene-group",
            output_path=None,
            reason=reason,
        )
        if record.definition_id == definition_id and record.status == "definition-dispatch"
        else record
        for record in matrix.records
    )
    return replace(matrix, records=records)


@dataclass(frozen=True)
class GeneratedSource:
    path: Path
    content: str


@dataclass(frozen=True)
class GameApplication:
    run_id: str
    game_folder: Path
    matrix: ApplicationMatrix
    sources: tuple[SourceApplication, ...]
    generated: tuple[GeneratedSource, ...]
    blockers: tuple[str, ...]
    unchanged: tuple[str, ...]
    apply_ready: bool
    written: bool
    output_resolution: tuple[OutputResolution, ...] = ()
    report_id: str | None = None


def _source_path(game_folder: Path, source_file: str) -> Path:
    normalized = source_file.replace("\\", "/")
    pure = PurePosixPath(normalized)
    if pure.is_absolute() or ".." in pure.parts:
        raise ValueError(f"unsafe source path: {source_file}")
    parts = list(pure.parts)
    if parts and parts[0].lower() == "game":
        parts.pop(0)
    if not parts:
        raise ValueError(f"empty source path: {source_file}")
    name = parts[-1]
    for suffix in (".rpymc", ".rpyc"):
        if name.endswith(suffix):
            name = name[: -len(suffix)] + ".rpy"
            break
    parts[-1] = name
    if not name.endswith(".rpy"):
        raise ValueError(f"source is not a decompiled .rpy file: {source_file}")
    path = (game_folder / Path(*parts)).resolve()
    try:
        path.relative_to(game_folder.resolve())
    except ValueError as exc:
        raise ValueError(f"source escapes game folder: {source_file}") from exc
    return path


def _target_output(game_folder: Path, relpath: str) -> Path:
    path = (game_folder / relpath).resolve()
    try:
        path.relative_to(game_folder.resolve())
    except ValueError as exc:
        raise ValueError(f"output escapes game folder: {relpath}") from exc
    return path


def _definition_name(conn: sqlite3.Connection, definition_id: str) -> str:
    row = conn.execute(
        "SELECT name FROM definitions WHERE definition_id = ?", (definition_id,)
    ).fetchone()
    if row is None:
        raise ValueError(f"unknown definition: {definition_id}")
    return str(row[0])


def _nested_screen_states(
    conn: sqlite3.Connection,
    screen_definition_id: str,
    states_cache: dict[str, tuple[DispatchState, ...]],
) -> dict[str, tuple[DispatchState, ...]]:
    """Resolve unique, eligible registered controls referenced by one screen.

    Nested controls have no statement-level usage row, so application discovers
    them from the parent's runtime metadata instead of inventing usages. Any
    ambiguity or ineligibility simply keeps that child native; the parent
    background remains safe because control pixels were excluded upstream.
    """
    screen = conn.execute(
        "SELECT run_id, name, metadata_json FROM definitions WHERE definition_id = ?",
        (screen_definition_id,),
    ).fetchone()
    if screen is None:
        return {}
    try:
        metadata = json.loads(screen["metadata_json"] or "{}")
    except json.JSONDecodeError:
        return {}
    names = set(metadata.get("control_assets") or ()) & set(
        metadata.get("uses_images") or ()
    )
    nested: dict[str, tuple[DispatchState, ...]] = {}
    for name in sorted(names):
        rows = conn.execute(
            """
            SELECT definition_id, metadata_json FROM definitions
            WHERE run_id = ? AND name = ? ORDER BY rowid
            """,
            (screen["run_id"], name),
        ).fetchall()
        if len(rows) != 1:
            continue
        row = rows[0]
        try:
            child_metadata = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            continue
        standalone = child_metadata.get("standalone") or {}
        animation = child_metadata.get("animation") or {}
        if (
            child_metadata.get("gui_filtered")
            or standalone.get("standalone") is False
            or (
                animation
                and not animation.get("full_animation_exported", False)
            )
            or screen["name"] not in (child_metadata.get("part_of") or ())
        ):
            continue
        definition_id = str(row["definition_id"])
        try:
            states = states_cache.get(definition_id)
            if states is None:
                states = load_definition_states(conn, definition_id)
                states_cache[definition_id] = states
        except (TypeError, ValueError):
            continue
        if states:
            nested[name] = states
    return nested


def _atomic_text_write(path: Path, content: str) -> None:
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return
    if path.exists():
        backup = path.with_name(path.name + ".bak")
        if not backup.exists():
            backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(content, encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def _stale_source_blockers(
    conn: sqlite3.Connection,
    run_id: str,
    game_folder: Path,
    texts: dict[Path, str],
) -> list[str]:
    blockers: list[str] = []
    rows = conn.execute(
        """
        SELECT DISTINCT s.source_file, s.source_hash
        FROM sites s JOIN definition_usages u ON u.site_id = s.site_id
        WHERE u.run_id = ? AND s.source_hash IS NOT NULL
        ORDER BY s.source_file
        """,
        (run_id,),
    ).fetchall()
    for row in rows:
        try:
            path = _source_path(game_folder, str(row["source_file"]))
        except ValueError as exc:
            blockers.append(str(exc))
            continue
        if path not in texts or not path.is_file():
            blockers.append(f"missing source for recorded hash: {path}")
            continue
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != row["source_hash"]:
            blockers.append(f"stale source hash: {path}")
    return blockers


def _check_state_outputs(
    game_folder: Path,
    definition_id: str,
    states: tuple[DispatchState, ...],
) -> list[str]:
    blockers: list[str] = []
    for state in states:
        if state.empty:
            continue
        target = _target_output(game_folder, _relpath(state.output_path, game_folder))
        if not target.is_file():
            blockers.append(f"{definition_id}: missing target output for {state.state_id}: {target}")
    return blockers


def apply_to_game(
    conn: sqlite3.Connection,
    run_id: str,
    game_folder: Path,
    *,
    write: bool = False,
    record_report: bool = True,
) -> GameApplication:
    """Plan every edit, then write only when the complete application is ready."""
    game_folder = game_folder.resolve()
    matrix = load_application_matrix(conn, run_id, game_folder=game_folder)
    blockers = list(matrix.blockers)
    if not matrix.apply_ready:
        blockers.append("run or substitution matrix is not apply-ready")
    unchanged: list[str] = []
    direct: dict[Path, list[SubstitutionRecord]] = {}
    dispatch_definitions: set[str] = set()
    screen_definitions: set[str] = set()

    for record in matrix.records:
        if record.status in ("non-visual-noop", "gui-filtered", "direct-file", "nested-parent") or record.strategy == "scene-group":
            unchanged.append(f"{record.usage_id}: {record.strategy or record.status}")
            continue
        if not record.apply_eligible:
            continue
        if record.strategy == "screen-wrapper" and record.definition_id:
            screen_definitions.add(record.definition_id)
        elif record.status == "definition-dispatch" and record.definition_id:
            if record.statement not in ("show", "scene", "say"):
                blockers.append(
                    f"{record.source_file}:{record.source_line}: "
                    f"{record.statement} needs a dedicated dispatch adapter"
                )
            else:
                dispatch_definitions.add(record.definition_id)
        elif (
            record.strategy == "site-image"
            and record.status in ("covered", "game-missing")
            and record.statement in ("show", "scene")
        ):
            try:
                path = _source_path(game_folder, record.source_file)
            except ValueError as exc:
                blockers.append(str(exc))
                continue
            direct.setdefault(path, []).append(record)
        else:
            blockers.append(
                f"{record.source_file}:{record.source_line}: "
                f"unsupported application strategy {record.strategy}/{record.statement}"
            )

    texts: dict[Path, str] = {}
    for path in sorted(game_folder.glob("*.rpy")):
        texts[path.resolve()] = path.read_text(encoding="utf-8")
    for path in direct:
        if not path.is_file():
            blockers.append(f"missing decompiled source: {path}")
            continue
        if path not in texts:
            texts[path] = path.read_text(encoding="utf-8")
    blockers.extend(_stale_source_blockers(conn, run_id, game_folder, texts))

    sources: list[SourceApplication] = []
    for path, records in sorted(direct.items(), key=lambda item: str(item[0])):
        if path not in texts:
            continue
        for record in records:
            assert record.output_path is not None  # narrowed by apply_eligible
            target = _target_output(
                game_folder, output_relpath(record, game_folder=game_folder)
            )
            if not target.is_file():
                blockers.append(f"{record.usage_id}: missing target output: {target}")
        result = rewrite_source(texts[path], records, game_folder=game_folder)
        texts[path] = result.source
        blockers.extend(result.blocked)
        sources.append(SourceApplication(path, result))

    generated: list[GeneratedSource] = []
    states_cache: dict[str, tuple[DispatchState, ...]] = {}
    for definition_id in sorted(dispatch_definitions | screen_definitions):
        try:
            states = load_definition_states(
                conn,
                definition_id,
                include_interaction_empty=definition_id in screen_definitions,
            )
        except (TypeError, ValueError) as exc:
            blockers.append(f"{definition_id}: {exc}")
            continue
        states_cache[definition_id] = states
        blockers.extend(_check_state_outputs(game_folder, definition_id, states))

    for definition_id in sorted(dispatch_definitions):
        definition_states = states_cache.get(definition_id)
        if definition_states is None:
            continue
        try:
            name = _definition_name(conn, definition_id)
            if any(state.attributes for state in definition_states) or all(
                not state.overrides for state in definition_states
            ):
                content = emit_attribute_dispatch(
                    name,
                    definition_states,
                    game_folder=game_folder,
                    allow_native_conflicts=True,
                )
            else:
                content = emit_definition_dispatch(name, definition_states, game_folder=game_folder)
        except (TypeError, ValueError) as exc:
            if "duplicate" not in str(exc):
                blockers.append(f"{definition_id}: {exc}")
                continue
            matrix = _retain_native_definition(matrix, definition_id, (str(exc),))
            for record in matrix.records:
                if (
                    record.definition_id == definition_id
                    and record.status == "native-retained"
                ):
                    unchanged.append(f"{record.usage_id}: scene-group")
            continue
        if not content:
            matrix = _retain_native_definition(
                matrix,
                definition_id,
                ("all attribute groups have conflicting execution evidence",),
            )
            for record in matrix.records:
                if (
                    record.definition_id == definition_id
                    and record.status == "native-retained"
                ):
                    unchanged.append(f"{record.usage_id}: scene-group")
            continue
        filename = "zzzz_ce_" + stable_hash({"definition": definition_id})[:16] + ".rpy"
        generated.append(GeneratedSource(game_folder / filename, content))

    for definition_id in sorted(screen_definitions):
        definition_states = states_cache.get(definition_id)
        if definition_states is None:
            continue
        nested_states = _nested_screen_states(conn, definition_id, states_cache)
        for child_name, child_states in sorted(nested_states.items()):
            blockers.extend(
                _check_state_outputs(game_folder, child_name, child_states)
            )
        try:
            name = _definition_name(conn, definition_id)
        except ValueError as exc:
            blockers.append(str(exc))
            continue
        locations = [path for path, text in texts.items() if find_screen_definitions(text, name)]
        if len(locations) != 1:
            blockers.append(
                f"{name}: expected one decompiled screen definition, found {len(locations)}"
            )
            continue
        path = locations[0]
        result = rewrite_screen_source(
            texts[path],
            source_file=str(path),
            screen_name=name,
            states=definition_states,
            game_folder=game_folder,
            nested_states=nested_states,
        )
        if result.blocked:
            # A screen whose conservative extractor cannot safely separate art
            # from interactions stays native. Do not suppress or partially
            # rewrite the original source body.
            screen_records = tuple(
                replace(
                    record,
                    status="native-retained",
                    strategy="scene-group",
                    output_path=None,
                    reason={
                        "reason": "unsafe screen extraction; native screen retained",
                        "detail": list(result.blocked),
                    },
                )
                if record.definition_id == definition_id and record.strategy == "screen-wrapper"
                else record
                for record in matrix.records
            )
            matrix = replace(matrix, records=screen_records)
            for record in screen_records:
                if (
                    record.definition_id == definition_id
                    and record.status == "native-retained"
                ):
                    unchanged.append(f"{record.usage_id}: scene-group")
            continue
        texts[path] = result.source
        blockers.extend(result.blocked)
        sources.append(SourceApplication(path, result))

    blockers = list(dict.fromkeys(blockers))
    ready = matrix.apply_ready and not blockers
    if write and ready:
        for source in sources:
            if source.result.source_hash_before != source.result.source_hash_after:
                _atomic_text_write(source.path, source.result.source)
        for item in generated:
            _atomic_text_write(item.path, item.content)

    final_texts = [source.result.source for source in sources]
    final_texts.extend(item.content for item in generated)
    output_resolution = build_output_resolution(
        conn,
        run_id,
        game_folder,
        matrix.records,
        final_texts,
    )
    application = GameApplication(
        run_id=run_id,
        game_folder=game_folder,
        matrix=matrix,
        sources=tuple(sources),
        generated=tuple(generated),
        blockers=tuple(blockers),
        unchanged=tuple(unchanged),
        apply_ready=ready,
        written=bool(write and ready),
        output_resolution=output_resolution,
    )
    if not record_report:
        return application
    from .report import record_application_report

    report_id = record_application_report(conn, application)
    return replace(application, report_id=report_id)
