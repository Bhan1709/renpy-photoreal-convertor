"""Transactional patching of ``show expression "path"`` operands.

Generated composites are adopted through an image-registry proxy installed by
the generated declaration file.  That proxy only intercepts lookups through
``renpy.store.images``.  A ``show expression "path"`` statement bypasses the
registry: Ren'Py's ``easy.displayable`` converts a quoted path containing a
dot directly into ``renpy.store.Image(path)``, which loads the file and never
consults registered images.

This module rewrites those operands to the registered image key so the proxy
can intercept them:

    show expression "xxx/alien/alien3Eye.png"
    -> show xxx alien alien3Eye png

Only operands that match a published recipe's image name are rewritten.  Bare
expression names (``show expression youarebeing``) and statements that do not
match a published composite are left untouched.  The patch is idempotent: a
line that has already been rewritten no longer matches the pattern.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from ...utility.atomic import atomic_write_bytes_files
from ..errors import ApplyError
from ..runtime_manifest.schema import RewriteRecord

_EXPRESSION_SHOW_RE = re.compile(
    r"^(?P<indent>\s*)show\s+expression\s+\"(?P<path>[^\"]+)\"(?P<rest>.*)$"
)


def _patched_line(line: str, declaration_name: str) -> str | None:
    """Return the patched form of one ``show expression "path"`` line.

    The original line ending is preserved so patching does not convert
    ``CRLF`` to ``LF`` on Windows.
    """

    match = _EXPRESSION_SHOW_RE.match(line.rstrip("\r\n"))
    if match is None:
        return None
    rest = match.group("rest")
    ending = "\r\n" if line.endswith("\r\n") else "\n"
    return f'{match.group("indent")}show {declaration_name}{rest}{ending}'


def plan_expression_patches(
    rewrites: Sequence[RewriteRecord],
    game_root: str | Path,
) -> tuple[dict[Path, bytes], dict[Path, bytes | None], tuple[str, ...]]:
    """Plan expression operand patches without writing any file.

    Returns ``(targets, expected_contents, patched_statement_ids)`` where
    ``targets`` maps each script to its rewritten bytes and
    ``expected_contents`` records the pre-patch bytes for compare-and-swap.
    """

    game_root = Path(game_root).resolve()
    targets: dict[Path, bytes] = {}
    expected: dict[Path, bytes | None] = {}
    patched_ids: list[str] = []

    scripts_to_patch: dict[Path, list[tuple[int, RewriteRecord]]] = {}
    for rewrite in rewrites:
        if rewrite.kind != "override":
            continue
        if not rewrite.source_script or not rewrite.source_line:
            continue
        try:
            script_path = (game_root / Path(rewrite.source_script)).resolve()
        except (OSError, ValueError):
            continue
        if not script_path.is_file():
            continue
        scripts_to_patch.setdefault(script_path, []).append(
            (rewrite.source_line, rewrite)
        )

    for script_path, entries in scripts_to_patch.items():
        try:
            original_bytes = script_path.read_bytes()
        except OSError:
            continue
        lines = original_bytes.decode("utf-8").splitlines(keepends=True)
        modified = False
        for line_number, rewrite in entries:
            zero_based = line_number - 1
            if zero_based < 0 or zero_based >= len(lines):
                continue
            current = lines[zero_based]
            patched = _patched_line(current, rewrite.declaration_name)
            if patched is None or patched == current:
                continue
            lines[zero_based] = patched
            modified = True
            patched_ids.append(rewrite.statement_id)
        if modified:
            new_bytes = "".join(lines).encode("utf-8")
            targets[script_path] = new_bytes
            expected[script_path] = original_bytes

    if not targets:
        return {}, {}, ()

    return targets, expected, tuple(sorted(set(patched_ids)))


def apply_expression_patches(
    rewrites: Sequence[RewriteRecord],
    game_root: str | Path,
    *,
    journal_path: str | Path | None = None,
) -> tuple[str, ...]:
    """Rewrite ``show expression "path"`` operands to registered image keys.

    Returns the sorted, deduplicated set of statement IDs that were patched.
    """

    targets, expected, patched_ids = plan_expression_patches(rewrites, game_root)
    if not targets:
        return ()

    game_root = Path(game_root).resolve()
    if journal_path is None:
        journal_path = game_root / ".script_patch_journal.json"

    try:
        atomic_write_bytes_files(
            targets,
            journal_path=journal_path,
            allowed_paths=sorted(targets),
            allowed_root=game_root,
            allowed_name_suffixes=(".rpy",),
            expected_contents=expected,
        )
    except (OSError, ValueError) as exc:
        raise ApplyError(f"could not patch expression operands: {exc}") from exc

    return patched_ids


__all__ = ["apply_expression_patches", "plan_expression_patches"]
