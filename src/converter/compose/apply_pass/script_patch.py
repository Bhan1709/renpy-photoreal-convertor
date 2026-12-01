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
    -> show compose_xxx_alien_alien3Eye_png_1a2b3c4d

    hide expression "xxx/alien/alien3Eye.png"
    -> hide compose_xxx_alien_alien3Eye_png_1a2b3c4d

The ``hide`` form is rewritten alongside the ``show`` form: Ren'Py keys a
sprite by its tag, so a renamed ``show`` would leave the matching ``hide``
aimed at the original path and the overlay would never be removed.

Only operands that match a published composite are rewritten.  Bare expression
names (``show expression youarebeing``) and statements that do not match a
published composite are left untouched.  The patch is idempotent: a line that
has already been rewritten no longer matches the pattern.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from ...utility.atomic import atomic_write_bytes_files
from ..errors import ApplyError
from ..recipes.adoption import adoption_key_for
from ..recipes.merge import MergeGroup

_EXPRESSION_RE = re.compile(
    r'^(?P<indent>\s*)(?P<verb>show|hide)\s+expression\s+"(?P<path>[^"]+)"(?P<rest>.*)$'
)

_RENDERED_RENDERERS = frozenset({"pillow", "renpy"})


def _patched_line(line: str, key: str) -> str | None:
    """Return the patched form of one ``show``/``hide expression "path"`` line.

    The original line ending is preserved so patching does not convert
    ``CRLF`` to ``LF`` on Windows.
    """

    match = _EXPRESSION_RE.match(line.rstrip("\r\n"))
    if match is None:
        return None
    rest = match.group("rest")
    ending = "\r\n" if line.endswith("\r\n") else "\n"
    return f'{match.group("indent")}{match.group("verb")} {key}{rest}{ending}'


def _merged_line(line: str, key: str, path: str, primary: bool) -> str | None:
    """Return the patched form of one statement of a merged overlay group.

    The first statement of a group becomes the merged show or hide; the
    other statements are replaced by a comment, so the line numbering of the
    script stays stable and the change stays auditable.
    """

    match = _EXPRESSION_RE.match(line.rstrip("\r\n"))
    if match is None:
        return None
    ending = "\r\n" if line.endswith("\r\n") else "\n"
    indent = match.group("indent")
    verb = match.group("verb")
    if not primary:
        return f"{indent}# compose-merge: {path} merged into {key}{ending}"
    return f"{indent}{verb} {key}{ending}"


def _published_paths(recipes: Iterable[object], registered: set[str]) -> set[str]:
    """Return the asset paths that have a published composite."""

    paths: set[str] = set()
    for recipe in recipes:
        renderer = getattr(recipe, "renderer", "")
        declaration_name = getattr(recipe, "declaration_name", "")
        image_name = getattr(recipe, "image_name", "")
        guards = getattr(recipe, "guards", {})
        if renderer not in _RENDERED_RENDERERS or not declaration_name:
            continue
        if not isinstance(image_name, str) or not image_name:
            continue
        if isinstance(guards, Mapping) and guards.get("merged_stack") is True:
            # A merged overlay composite is published under its own registry
            # key and is adopted by the merged show, not by an expression
            # operand.
            continue
        if image_name in registered:
            # A registered image keeps its own declaration name and is already
            # reachable through the registry.
            continue
        paths.add(image_name)
    return paths


def plan_expression_patches(
    scripts: Sequence[str | Path],
    adoption_keys: Mapping[str, str],
    game_root: str | Path,
    *,
    sources: Mapping[Path, bytes] | None = None,
    expected_contents: Mapping[Path, bytes | None] | None = None,
) -> tuple[dict[Path, bytes], dict[Path, bytes | None], tuple[str, ...]]:
    """Plan expression operand patches without writing any file.

    Returns ``(targets, expected_contents, patched_statements)`` where
    ``targets`` maps each script to its rewritten bytes and
    ``expected_contents`` records the pre-patch bytes for compare-and-swap.
    ``adoption_keys`` maps an asset path to the registry key that publishes
    its composite.

    ``sources`` supplies the bytes of a script that another patch already
    rewrote, and ``expected_contents`` supplies the bytes that were on disk
    before that patch.  Both are used when a merged overlay group and an
    expression operand are patched in one transaction.
    """

    game_root = Path(game_root).resolve()
    targets: dict[Path, bytes] = {}
    expected: dict[Path, bytes | None] = {}
    patched: list[str] = []

    for script in scripts:
        script_path = (game_root / Path(script)).resolve()
        if not script_path.is_file():
            continue
        if sources is not None and script_path in sources:
            original_bytes = sources[script_path]
        else:
            try:
                original_bytes = script_path.read_bytes()
            except OSError:
                continue
        try:
            lines = original_bytes.decode("utf-8").splitlines(keepends=True)
        except UnicodeDecodeError:
            continue
        modified = False
        for index, line in enumerate(lines):
            match = _EXPRESSION_RE.match(line.rstrip("\r\n"))
            if match is None:
                continue
            key = adoption_keys.get(match.group("path"))
            if key is None:
                continue
            patched_line = _patched_line(line, key)
            if patched_line is None or patched_line == line:
                continue
            lines[index] = patched_line
            modified = True
            patched.append(f"{script_path.name}:{index + 1}")
        if modified:
            targets[script_path] = "".join(lines).encode("utf-8")
            if expected_contents is not None and script_path in expected_contents:
                expected[script_path] = expected_contents[script_path]
            else:
                expected[script_path] = original_bytes

    if not targets:
        return {}, {}, ()

    return targets, expected, tuple(sorted(set(patched)))


def plan_merge_patches(
    groups: Sequence[MergeGroup],
    game_root: str | Path,
) -> tuple[dict[Path, bytes], dict[Path, bytes | None], tuple[str, ...]]:
    """Plan the script rewrite of every merged overlay group.

    The first show of a group becomes the merged show, the other shows of the
    group become comments, and the same happens for the hides.  The merged
    sprite keeps the position of the first member, so the sprite order in the
    scene does not change.
    """

    game_root = Path(game_root).resolve()
    targets: dict[Path, bytes] = {}
    expected: dict[Path, bytes | None] = {}
    patched: list[str] = []

    by_script: dict[str, dict[int, tuple[str, str, bool]]] = {}
    for group in groups:
        for block in (*group.shows, *group.hides):
            for index, statement in enumerate(block):
                entry = by_script.setdefault(statement.script, {})
                entry[statement.line] = (
                    statement.path,
                    group.merged_key,
                    index == 0,
                )

    for script, statements in sorted(by_script.items()):
        script_path = (game_root / Path(script)).resolve()
        if not script_path.is_file():
            continue
        try:
            original_bytes = script_path.read_bytes()
        except OSError:
            continue
        try:
            lines = original_bytes.decode("utf-8").splitlines(keepends=True)
        except UnicodeDecodeError:
            continue
        modified = False
        for number, (path, key, primary) in sorted(statements.items()):
            index = number - 1
            if index < 0 or index >= len(lines):
                continue
            patched_line = _merged_line(lines[index], key, path, primary)
            if patched_line is None or patched_line == lines[index]:
                continue
            lines[index] = patched_line
            modified = True
            patched.append(f"{script_path.name}:{number}")
        if modified:
            targets[script_path] = "".join(lines).encode("utf-8")
            expected[script_path] = original_bytes

    if not targets:
        return {}, {}, ()

    return targets, expected, tuple(sorted(set(patched)))


def apply_expression_patches(
    scripts: Sequence[str | Path],
    adoption_keys: Mapping[str, str],
    game_root: str | Path,
    *,
    journal_path: str | Path | None = None,
) -> tuple[str, ...]:
    """Rewrite ``show``/``hide expression "path"`` operands to registry keys.

    Returns the sorted, deduplicated set of patched statement locations.
    """

    targets, expected, patched = plan_expression_patches(
        scripts, adoption_keys, game_root
    )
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

    return patched


def adoption_keys_for_manifest(manifest: object) -> Mapping[str, str]:
    """Return the registry key of every file-loaded composite in *manifest*.

    A composite whose source is an asset file was never a registered Ren'Py
    image: the original ``show expression "path"`` statement loaded the file
    directly.  Such a composite publishes under a synthetic key.
    """

    images = getattr(manifest, "images", ())
    registered = {
        image.name for image in images if isinstance(getattr(image, "name", None), str)
    }
    recipes = getattr(manifest, "recipes", ())
    keys: dict[str, str] = {}
    for path in sorted(_published_paths(recipes, registered)):
        keys[path] = adoption_key_for(path)
    return keys

__all__ = [
    "adoption_keys_for_manifest",
    "apply_expression_patches",
    "plan_expression_patches",
]
