"""Restore: undo a previous decompile of a game folder."""

from __future__ import annotations

import shutil
from pathlib import Path


def restore_decompile(
    target_folder: Path, *, dry_run: bool = False
) -> dict[str, str]:
    r"""Undo a previous decompile of a game folder.

    Removes generated ``.rpy``/``.rpym`` files that have a ``.rpyc``/``.rpymc``
    sibling and removes extracted archive directories (sibling dirs named after
    ``.rpa`` stems). Empty directories under the target are then pruned. The
    target folder itself and link-like directories are never removed.

    Returns a dict mapping path -> status
    (``"removed"``, ``"would_remove"``, or ``"skipped: ..."``).
    """

    results: dict[str, str] = {}
    root = target_folder.resolve()
    removed: set[Path] = set()

    def remove_generated(compiled_suffix: str, generated_suffix: str) -> None:
        pattern = f"*{compiled_suffix}"
        for compiled_file in sorted(target_folder.rglob(pattern)):
            generated_file = compiled_file.with_suffix(generated_suffix)
            if not generated_file.is_file():
                continue
            key = str(generated_file)
            if dry_run:
                results[key] = "would_remove"
                removed.add(generated_file.resolve())
                continue
            try:
                generated_file.unlink()
                results[key] = "removed"
                removed.add(generated_file.resolve())
            except Exception as exc:  # noqa: BLE001
                results[key] = f"skipped: {exc}"

    remove_generated(".rpyc", ".rpy")
    remove_generated(".rpymc", ".rpym")

    # Remove extracted archive directories (sibling dirs named after .rpa stems).
    for rpa_file in sorted(target_folder.rglob("*.rpa")):
        extract_dir = rpa_file.parent / rpa_file.stem
        if extract_dir.is_dir():
            key = str(extract_dir)
            if dry_run:
                results[key] = "would_remove"
                removed.add(extract_dir.resolve())
            else:
                try:
                    shutil.rmtree(extract_dir)
                    results[key] = "removed"
                    removed.add(extract_dir.resolve())
                except Exception as exc:  # noqa: BLE001
                    results[key] = f"skipped: {exc}"

    # Prune empty directories deepest first so parents can become empty too.
    directories = sorted(
        (
            candidate
            for candidate in target_folder.rglob("*")
            if candidate.is_dir()
        ),
        key=lambda candidate: len(candidate.parts),
        reverse=True,
    )
    for directory in directories:
        resolved = directory.resolve()
        if resolved == root:
            continue
        if directory.is_symlink() or getattr(
            directory, "is_junction", lambda: False
        )():
            continue
        try:
            remaining = [
                child
                for child in directory.iterdir()
                if child.resolve() not in removed
            ]
        except OSError as exc:
            results[str(directory)] = f"skipped: {exc}"
            continue
        if remaining:
            continue

        key = str(directory)
        if dry_run:
            results[key] = "would_remove"
            removed.add(resolved)
        else:
            try:
                directory.rmdir()
                results[key] = "removed"
                removed.add(resolved)
            except OSError as exc:
                results[key] = f"skipped: {exc}"

    return results
