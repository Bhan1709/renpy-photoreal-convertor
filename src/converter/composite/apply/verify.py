"""Output and integrity verification before .rpy application."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .matrix import ApplicationMatrix
from .model import SubstitutionRecord


@dataclass(frozen=True)
class RenpyCompileResult:
    returncode: int
    output: str
    command: tuple[str, ...]


def compile_renpy_project(
    project_dir: Path,
    *,
    runtime_python: Path,
    launcher: Path,
    runtime_base: Path,
    savedir: Path | None = None,
    timeout_s: float = 120.0,
) -> RenpyCompileResult:
    """Compile a disposable project with its real Ren'Py runtime.

    ``project_dir`` contains a ``game`` directory and must not be the runtime's
    own game. Compilation artifacts and isolated saves stay in that project.
    """
    project = project_dir.resolve()
    base = runtime_base.resolve()
    if project in (base, (base / "game").resolve()):
        raise ValueError("refusing to compile into the runtime's own game directory")
    if not (project / "game").is_dir():
        raise ValueError(f"project has no game directory: {project}")
    saves = (savedir or project / "saves").resolve()
    command = (
        str(runtime_python.resolve()),
        str(launcher.resolve()),
        str(project),
        "compile",
        "--savedir",
        str(saves),
    )
    env = os.environ.copy()
    env.update(
        {
            "SDL_AUDIODRIVER": "dummy",
            "RENPY_LESS_UPDATES": "1",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    try:
        completed = subprocess.run(
            command,
            cwd=base,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        return RenpyCompileResult(124, output, command)
    return RenpyCompileResult(completed.returncode, completed.stdout, command)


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
