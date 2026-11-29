"""Shared paths for atomic live-game script transactions."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

GAME_SCRIPT_JOURNAL_NAME = ".compose-game-scripts.journal"
GENERATED_DECLARATION_NAME = "zz_generated_composites.rpy"
GAME_SCRIPT_FILE_SUFFIXES = (".rpy", "_ren.py")
# Default for callers that have no compose configuration (for example the
# restore pass).  Compose passes its configured archive/cache roots instead.
DEFAULT_SCRIPT_EXCLUDED_DIRS: frozenset[Path] = frozenset(
    {Path("archive"), Path("cache")}
)


def game_script_journal_path(game_root: str | Path) -> Path:
    """Return the durable journal path for one live game folder."""
    return Path(game_root).resolve() / GAME_SCRIPT_JOURNAL_NAME


def _journal_transaction_paths(journal_path: Path) -> tuple[Path, ...]:
    """Return safe script targets recorded by one game-script journal.

    The journal is not trusted to authorize arbitrary filesystem paths.  This
    helper therefore extracts only absolute ``.rpy`` and ``*_ren.py`` target
    names.  The caller still validates each candidate against the live game
    root and rejects link-like path components.
    """
    try:
        payload = json.loads(journal_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()

    if not isinstance(payload, dict):
        return ()
    entries = payload.get("files")
    if not isinstance(entries, list):
        return ()

    paths: list[Path] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_target = entry.get("path")
        if not isinstance(raw_target, str) or not raw_target:
            continue
        target = Path(raw_target)
        if not target.is_absolute():
            continue
        if not target.name.endswith(GAME_SCRIPT_FILE_SUFFIXES):
            continue
        paths.append(target)
    return tuple(paths)


def _excluded_script_dirs(
    root: Path,
    excluded_dirs: Iterable[Path] | None,
) -> frozenset[Path]:
    """Normalize exclusion roots to game-root-relative paths."""
    if excluded_dirs is None:
        return DEFAULT_SCRIPT_EXCLUDED_DIRS
    result: set[Path] = set()
    for value in excluded_dirs:
        candidate = Path(value)
        if candidate.is_absolute():
            try:
                candidate = candidate.resolve().relative_to(root)
            except (OSError, RuntimeError, ValueError):
                continue
        if candidate.parts:
            result.add(candidate)
    return frozenset(result)


def _is_excluded_script(relative: Path, excluded_dirs: frozenset[Path]) -> bool:
    """Return whether a game-root-relative script lives under an excluded root."""
    return any(relative.is_relative_to(directory) for directory in excluded_dirs)


def _safe_game_script_target(
    root: Path,
    target: Path,
    excluded_dirs: frozenset[Path],
) -> Path | None:
    """Return one contained, non-link-like game-script target."""
    try:
        relative = target.relative_to(root)
    except ValueError:
        return None
    if not relative.parts:
        return None
    if not target.name.endswith(GAME_SCRIPT_FILE_SUFFIXES):
        return None
    if _is_excluded_script(relative, excluded_dirs):
        return None

    current = root
    for component in relative.parts:
        current /= component
        try:
            if current.is_symlink() or getattr(
                current, "is_junction", lambda: False
            )():
                return None
        except OSError:
            return None
    try:
        resolved = target.resolve()
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(root):
        return None
    if target.exists() and not target.is_file():
        return None
    return resolved


def game_script_transaction_paths(
    game_root: str | Path,
    *,
    excluded_dirs: Iterable[Path] | None = None,
) -> tuple[Path, ...]:
    """Return paths that a live-script transaction may replace.

    The set is intentionally limited to Ren'Py source files in the game root.
    The generated declaration is included even before it exists so a journal
    created for a first-time declaration can still be recovered.  Targets
    recorded by the durable journal are also included when they are safe,
    even if the target was absent when the interrupted transaction started.

    ``excluded_dirs`` lets the compose pass supply its configured extracted
    archive and cache roots.  Callers without a compose configuration use the
    default ``archive``/``cache`` exclusions.
    """
    root = Path(game_root).resolve()
    excluded = _excluded_script_dirs(root, excluded_dirs)
    candidates: set[Path] = {root / GENERATED_DECLARATION_NAME}
    try:
        scripts = (*root.rglob("*.rpy"), *root.rglob("*_ren.py"))
        for script in scripts:
            try:
                relative = script.relative_to(root)
            except ValueError:
                continue
            if _is_excluded_script(relative, excluded):
                continue
            safe = _safe_game_script_target(root, script, excluded)
            if safe is None or not safe.is_file():
                continue
            candidates.add(safe)
    except OSError:
        pass

    for target in _journal_transaction_paths(game_script_journal_path(root)):
        safe = _safe_game_script_target(root, target, excluded)
        if safe is not None:
            candidates.add(safe)

    return tuple(sorted(candidates, key=lambda path: str(path).casefold()))


__all__ = [
    "DEFAULT_SCRIPT_EXCLUDED_DIRS",
    "GAME_SCRIPT_FILE_SUFFIXES",
    "GAME_SCRIPT_JOURNAL_NAME",
    "GENERATED_DECLARATION_NAME",
    "game_script_journal_path",
    "game_script_transaction_paths",
]
