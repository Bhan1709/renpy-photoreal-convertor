"""Restore logic: revert modified Ren'Py ``.rpy`` source files from an archive.

Restores Ren'Py ``.rpy`` and ``*_ren.py`` source files that were modified by a
compose/apply pass, by re-extracting them from the game's ``archive.rpa``.

This subpackage is intentionally independent of :mod:`converter.compose` — it
only needs a ``game_root`` (the Ren'Py ``\\game`` folder) and, optionally, a
manifest path.  This makes it reusable by the decompile/pipeline layers as
well as by compose. Archive members, manifest script references, and destructive
restore roots are containment-checked before live files are modified.

Usage::

    from converter.restore import restore_rpy_files, restore_from_manifest

    # Restore every .rpy stored in archive.rpa back into game_root.
    results = restore_rpy_files(Path("src/renpy_game/MyGame/game"))

    # Restore only the scripts the apply pass touched (per manifest).
    results = restore_from_manifest(
        Path("src/renpy_game/MyGame/game"),
        Path("composites/reports/manifest_index.json"),
    )

    # Undo a full decompile: remove the extracted game folder and config.json.
    results = restore_decompile()
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

from cli import loading

from ..utility.atomic import (
    AtomicWriteError,
    atomic_replace_directory,
    atomic_write_bytes_files,
    directory_transaction_journal_path,
    fsync_parent,
    recover_directory_transaction_journal,
    recover_orphan_directory_transaction_stages,
    recover_transaction_journal,
)
from ..utility.game_scripts import (
    GAME_SCRIPT_FILE_SUFFIXES,
    GENERATED_DECLARATION_NAME,
    game_script_journal_path,
    game_script_transaction_paths,
)
from ..utility.manifest_bundle import (
    LockRegistry,
    ManifestBundlePathError,
    game_script_lock,
    manifest_bundle_lock,
    recover_manifest_bundle,
    validate_manifest_index_path,
)
from ..utility.manifest_paths import (
    ManifestPathError,
    read_verified_category_manifests,
    resolve_category_manifest_paths,
)
from ..utility.safe_paths import (
    UnsafePathError,
    game_script_relative_path,
    portable_path_key,
    safe_relative_path,
)
from .errors import RestoreError


def _is_link_like(path: Path) -> bool:
    """Return whether one path is a symbolic link or Windows junction."""
    try:
        return path.is_symlink() or getattr(path, "is_junction", lambda: False)()
    except OSError:
        return True


def _absolute_lexical(path: Path) -> Path:
    """Return an absolute normalized path without resolving link aliases."""
    return Path(os.path.abspath(os.path.normpath(os.fspath(path))))


def _reject_link_components(path: Path, *, label: str) -> None:
    """Reject a symlink or junction in any component of *path*.

    Resolving a path is not enough for restore operations: a link that points
    back inside an approved root is still an alias, and following it would
    replace a different directory entry than the one the caller selected.
    """
    candidate = _absolute_lexical(path)
    parts = candidate.parts
    if candidate.is_absolute():
        current = Path(candidate.anchor)
        components = parts[1:]
    else:  # pragma: no cover - _absolute_lexical always returns absolute
        current = Path()
        components = parts

    for component in components:
        current /= component
        if _is_link_like(current):
            raise RestoreError(
                f"Refusing to restore through a symlink or junction {label}: "
                f"{current}"
            )


def _validate_restore_root(
    candidate: Path,
    allowed_root: Path,
    *,
    label: str,
) -> tuple[Path, Path]:
    """Validate one restore root against its independent containment root.

    Both the lexical path and its resolved target must remain below the
    approved root.  Link-like components are rejected separately so an alias
    that points back inside the root cannot bypass the boundary.
    """
    candidate_path = _absolute_lexical(candidate)
    allowed_path = _absolute_lexical(allowed_root)
    try:
        relative = candidate_path.relative_to(allowed_path)
    except ValueError as exc:
        raise RestoreError(
            f"Refusing to restore {label} outside {allowed_path}: {candidate_path}"
        ) from exc
    if not relative.parts:
        raise RestoreError(
            f"Refusing to restore {label} at its allowed root: {candidate_path}"
        )

    _reject_link_components(candidate_path, label=label)
    try:
        resolved_allowed = allowed_path.resolve()
        resolved_candidate = candidate_path.resolve()
    except (OSError, RuntimeError) as exc:
        raise RestoreError(
            f"Could not resolve restore {label} {candidate_path}: {exc}"
        ) from exc
    if (
        resolved_candidate == resolved_allowed
        or not resolved_candidate.is_relative_to(resolved_allowed)
    ):
        raise RestoreError(
            f"Refusing to restore {label} outside {resolved_allowed}: "
            f"{candidate_path}"
        )
    return candidate_path, resolved_candidate


def _resolve_restore_target(game_root: Path, relative_path: Path) -> Path:
    """Return one contained live target while rejecting link aliases."""
    root = _absolute_lexical(game_root)
    _reject_link_components(root, label="live game root")
    target = root / relative_path
    _reject_link_components(target, label="archive restore target")
    try:
        resolved_root = root.resolve()
        resolved_target = target.resolve()
    except (OSError, RuntimeError) as exc:
        raise RestoreError(
            f"Could not resolve archive restore target {target}: {exc}"
        ) from exc
    if not resolved_target.is_relative_to(resolved_root):
        raise RestoreError(
            f"Unsafe archive script path escapes {resolved_root}: {relative_path!r}"
        )
    return target


def _is_restore_script(filename: str) -> bool:
    """Return whether an archive member is a Ren'Py script to restore."""
    return filename.endswith((".rpy", "_ren.py"))


def _snapshot_target(path: Path) -> bytes | None:
    """Return the current regular-file bytes used for transaction CAS."""
    if _is_link_like(path):
        raise RestoreError(
            f"Refusing to restore through a symlink or junction: {path}"
        )
    if not path.exists():
        return None
    if not path.is_file():
        raise RestoreError(f"Archive restore target is not a regular file: {path}")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise RestoreError(f"Could not inspect archive restore target {path}: {exc}") from exc


def _validate_tree_has_no_links(root: Path, *, label: str) -> None:
    """Reject symlinks and Windows junctions at every level below *root*."""
    if _is_link_like(root):
        raise RestoreError(
            f"Refusing to restore through a symlink or junction {label}: {root}"
        )
    if not root.is_dir():
        raise RestoreError(f"{label} is not a directory: {root}")

    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError as exc:
            raise RestoreError(f"Could not inspect {label} {directory}: {exc}") from exc
        for entry in entries:
            path = Path(entry.path)
            try:
                is_link = entry.is_symlink() or getattr(
                    path, "is_junction", lambda: False
                )()
            except OSError as exc:
                raise RestoreError(
                    f"Could not inspect {label} entry {path}: {exc}"
                ) from exc
            if is_link:
                raise RestoreError(
                    f"Refusing to restore through a symlink or junction {label}: "
                    f"{path}"
                )
            try:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
            except OSError as exc:
                raise RestoreError(f"Could not inspect {label} entry {path}: {exc}") from exc


def _copy_file_without_links(source: Path, target: Path) -> None:
    """Copy one regular file without following a link-like source alias."""
    if _is_link_like(source):
        raise RestoreError(
            f"Refusing to copy through a symlink or junction: {source}"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(source, target, follow_symlinks=False)
    except OSError as exc:
        raise RestoreError(f"Could not copy {source} to {target}: {exc}") from exc
    if _is_link_like(target) or not target.is_file():
        target.unlink(missing_ok=True)
        raise RestoreError(
            f"Refusing to copy through a symlink or junction: {source}"
        )

    # Flush staged bytes before the directory can be published.  The parent
    # fsync makes the new directory entry durable on platforms that support
    # directory fsync; both operations are best-effort on Windows.
    try:
        with target.open("rb") as handle:
            os.fsync(handle.fileno())
    except OSError:
        pass
    fsync_parent(target)


def _copy_entry_without_links(source: Path, target: Path) -> None:
    """Copy one regular file or directory without traversing a link alias."""
    if _is_link_like(source):
        raise RestoreError(
            f"Refusing to copy through a symlink or junction: {source}"
        )
    if source.is_dir():
        _copy_tree_without_links(source, target)
        return
    if source.is_file():
        _copy_file_without_links(source, target)
        return
    raise RestoreError(f"Refusing to copy unsupported restore source entry: {source}")


def _copy_tree_without_links(
    source: Path,
    target: Path,
    *,
    excluded_root_names: frozenset[str] = frozenset(),
) -> None:
    """Copy a directory tree while rejecting links at every traversed level.

    ``excluded_root_names`` applies only to the immediate children of
    *source*.  Nested calls receive a fresh empty set, so a nested directory
    with the same name is still restored.
    """
    if _is_link_like(source):
        raise RestoreError(
            f"Refusing to copy through a symlink or junction: {source}"
        )
    if _is_link_like(target):
        raise RestoreError(
            f"Refusing to copy through a symlink or junction: {target}"
        )
    target.mkdir(parents=True, exist_ok=True)
    fsync_parent(target)
    try:
        entries = sorted(os.scandir(source), key=lambda entry: entry.name)
    except OSError as exc:
        raise RestoreError(f"Could not inspect restore source {source}: {exc}") from exc
    for entry in entries:
        if entry.name in excluded_root_names:
            continue
        source_path = Path(entry.path)
        target_path = target / entry.name
        try:
            is_link = entry.is_symlink() or getattr(
                source_path, "is_junction", lambda: False
            )()
        except OSError as exc:
            raise RestoreError(
                f"Could not inspect restore source {source_path}: {exc}"
            ) from exc
        if is_link:
            raise RestoreError(
                "Refusing to copy through a symlink or junction: "
                f"{source_path}"
            )
        try:
            is_directory = entry.is_dir(follow_symlinks=False)
            is_file = entry.is_file(follow_symlinks=False)
        except OSError as exc:
            raise RestoreError(
                f"Could not inspect restore source {source_path}: {exc}"
            ) from exc
        if is_directory:
            _copy_tree_without_links(source_path, target_path)
        elif is_file:
            _copy_file_without_links(source_path, target_path)
        else:
            raise RestoreError(
                f"Refusing to copy unsupported restore source entry: {source_path}"
            )


def find_archive(game_root: Path) -> Path | None:
    """Locate ``archive.rpa`` inside ``game_root``.

    Returns the path to the archive, or ``None`` if not found.
    """
    archive = game_root / "archive.rpa"
    if archive.is_file():
        return archive
    # Also check for any .rpa file in the game root as a fallback.
    rpa_files = list(game_root.glob("*.rpa"))
    if rpa_files:
        return rpa_files[0]
    return None


def restore_rpy_files(
    game_root: Path,
    *,
    archive_path: Path | None = None,
    only_files: list[str] | None = None,
    dry_run: bool = False,
    lock_registry: LockRegistry | None = None,
) -> dict[str, str]:
    """Restore archived scripts while holding the game-script lock."""
    registry = lock_registry if lock_registry is not None else LockRegistry()
    with game_script_lock(game_root, lock_registry=registry):
        return _restore_rpy_files_unlocked(
            game_root,
            archive_path=archive_path,
            only_files=only_files,
            dry_run=dry_run,
        )


def _restore_rpy_files_unlocked(
    game_root: Path,
    *,
    archive_path: Path | None = None,
    only_files: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, str]:
    """Restore archived Ren'Py scripts into ``game_root``.

    Re-extracts every ``.rpy`` and ``*_ren.py`` file stored in ``archive.rpa``
    and writes it back to ``game_root``, overwriting any modifications made by
    the apply pass (or any other process).  All archive bytes are prepared
    before one compare-and-swap transaction publishes the complete restore.
    The transaction is optimistic: it rejects edits observed before each
    replacement, but an uncooperating writer can still change a target in the
    final check-to-replace interval.  Multi-file replacements are sequential,
    so a concurrent reader can observe intermediate state.

    The pinned ``rpa-toolkit`` public API exposes one archive path per index
    key.  It does not expose the number of physical index entries behind one
    path, so this function can reject duplicate path spellings and duplicate
    live targets, but cannot detect duplicate physical RPA members that the
    toolkit has already collapsed behind a single path.

    Args:
        game_root: The Ren'Py ``\\game`` folder (contains the ``.rpy`` scripts
            and, typically, an ``archive.rpa``).
        archive_path: Explicit path to the archive.  Defaults to
            ``game_root / archive.rpa``.
        only_files: If provided, only restore these relative paths (e.g.
            ``["script.rpy", "camp.rpy"]``).  Otherwise all ``.rpy`` and
            ``*_ren.py`` files in the archive are restored.
        dry_run: If True, report what would be restored without writing.

    Returns:
        A dict mapping restored relative paths to a status string
        (``"restored"``, ``"would_restore"``, or ``"skipped"``).
    """
    archive = archive_path or find_archive(game_root)
    if archive is None:
        raise RestoreError(
            f"No archive.rpa found in {game_root}; cannot restore scripts"
        )

    try:
        from rpatool.archive import RenPyArchive
    except ImportError as exc:
        raise RestoreError(
            "rpa-toolkit is required to restore .rpy files from archive"
        ) from exc

    results: dict[str, str] = {}
    restore_message = (
        "Inspecting scripts in the game archive..."
        if dry_run
        else "Restoring scripts from the game archive..."
    )
    with (
        RenPyArchive(archive, verbose=False) as rpa,
        loading(restore_message),
    ):
        try:
            selected = (
                {
                    safe_relative_path(
                        filename,
                        field_name="restore script path",
                    ).as_posix()
                    for filename in only_files
                }
                if only_files is not None
                else None
            )
        except UnsafePathError as exc:
            raise RestoreError(str(exc)) from exc

        candidates: list[tuple[str, str, Path]] = []
        seen_names: set[tuple[str, ...]] = set()
        seen_targets: dict[tuple[str, ...], str] = {}
        for raw_filename in sorted(rpa.list()):
            if not _is_restore_script(raw_filename):
                continue
            try:
                relative = safe_relative_path(
                    raw_filename,
                    field_name="archive script path",
                )
            except UnsafePathError as exc:
                raise RestoreError(str(exc)) from exc
            filename = relative.as_posix()
            if selected is not None and filename not in selected:
                continue

            # ``rpa-toolkit.list()`` exposes one path per public index key.
            # Detect duplicates that the API exposes (including portable path
            # aliases), but do not claim to detect physical index entries that
            # the toolkit has already collapsed behind one key.
            portable_name = portable_path_key(relative)
            if portable_name in seen_names:
                raise RestoreError(
                    f"Archive contains a duplicate restore script path: {filename}"
                )
            seen_names.add(portable_name)

            try:
                target = _resolve_restore_target(game_root, relative)
            except UnsafePathError as exc:
                raise RestoreError(str(exc)) from exc
            portable_target = portable_path_key(target)
            previous_target = seen_targets.get(portable_target)
            if previous_target is not None:
                raise RestoreError(
                    "Archive restore scripts resolve to the same live target: "
                    f"{previous_target} and {filename}"
                )
            seen_targets[portable_target] = filename
            candidates.append((filename, raw_filename, target))

        if dry_run:
            return {
                filename: "would_restore"
                for filename, _archive_name, _target in candidates
            }

        journal = game_script_journal_path(game_root)
        allowed_paths = tuple(
            dict.fromkeys(
                (
                    *game_script_transaction_paths(game_root),
                    *(target for _filename, _archive_name, target in candidates),
                )
            )
        )
        try:
            # Recover an interrupted prior transaction before taking the
            # compare-and-swap snapshots.  Recovery may roll a partially
            # published target back to its previous bytes; snapshotting first
            # would compare the new restore against stale recovered state.
            recover_transaction_journal(
                journal,
                allowed_paths=allowed_paths,
                allowed_root=game_root,
                allowed_name_suffixes=GAME_SCRIPT_FILE_SUFFIXES,
            )
        except (AtomicWriteError, OSError) as exc:
            raise RestoreError(
                f"Could not recover an interrupted live-script transaction: {exc}"
            ) from exc

        # Snapshot every live target before reading the archive.  The
        # compare-and-swap transaction then rejects a concurrent edit made
        # while archive bytes are being prepared.
        expected_contents: dict[Path, bytes | None] = {}
        for _filename, _archive_name, target in candidates:
            expected_contents[target] = _snapshot_target(target)

        # Prepare every payload before publishing any live target.  A read
        # failure aborts the whole restore, so one bad archive member cannot
        # leave a partially restored game.
        payloads: dict[Path, bytes] = {}
        for filename, archive_name, target in candidates:
            try:
                data = rpa.read(archive_name)
            except Exception as exc:
                raise RestoreError(
                    f"Could not read archived script {filename}: {exc}"
                ) from exc
            if not isinstance(data, bytes):
                raise RestoreError(
                    f"Archived script {filename} did not contain bytes"
                )
            payloads[target] = data

        if not payloads:
            return results

        try:
            atomic_write_bytes_files(
                payloads,
                journal_path=journal,
                allowed_paths=allowed_paths,
                journal_metadata={
                    "kind": "restore-archive-scripts",
                    "game_root": str(game_root.resolve()),
                },
                expected_contents=expected_contents,
                allowed_root=game_root,
                allowed_name_suffixes=GAME_SCRIPT_FILE_SUFFIXES,
            )
        except (AtomicWriteError, OSError, ValueError) as exc:
            raise RestoreError(
                f"Could not publish archive restore transaction: {exc}"
            ) from exc

        for filename, _archive_name, _target in candidates:
            results[filename] = "restored"

    return results


def restore_from_manifest(
    game_root: Path,
    manifest_path: str | Path | None = None,
    *,
    manifest_index_path: str | Path | None = None,
    report_dir: str | Path | None = None,
    dry_run: bool = False,
    lock_registry: LockRegistry | None = None,
) -> dict[str, str]:
    """Restore only the archived scripts that a compose/apply pass touched.

    Both the split manifest index and the legacy monolithic manifest are
    supported.  Split category references are resolved relative to the index
    directory; categories omitted from a partial index fall back to the
    canonical filenames in ``report_dir``.

    Args:
        game_root: The Ren'Py ``\\game`` folder.
        manifest_path: Legacy manifest path or manifest index path.
        manifest_index_path: Explicit path to ``manifest_index.json``.
        report_dir: Explicit report directory used to locate the index and
            legacy manifest fallback.
        dry_run: If True, report what would be restored without writing.

    Returns:
        A dict mapping restored relative paths to a status string.
    """
    explicit_manifest = manifest_index_path is not None or manifest_path is not None
    if manifest_index_path is not None:
        index_path = Path(manifest_index_path)
    elif manifest_path is not None:
        index_path = Path(manifest_path)
    else:
        category_report_dir = (
            Path(report_dir)
            if report_dir is not None
            else game_root.parent / "composites" / "reports"
        )
        index_path = category_report_dir / "manifest_index.json"

    if manifest_index_path is not None or manifest_path is not None:
        category_report_dir = (
            Path(report_dir) if report_dir is not None else index_path.parent
        )

    registry = lock_registry if lock_registry is not None else LockRegistry()
    with (
        manifest_bundle_lock(
            index_path,
            report_dir=category_report_dir,
            lock_registry=registry,
        ),
        game_script_lock(game_root, lock_registry=registry),
    ):
        if not dry_run:
            try:
                recover_transaction_journal(
                    game_script_journal_path(game_root),
                    allowed_paths=game_script_transaction_paths(game_root),
                    allowed_root=game_root,
                    allowed_name_suffixes=GAME_SCRIPT_FILE_SUFFIXES,
                )
            except (AtomicWriteError, OSError) as exc:
                raise RestoreError(
                    f"Could not recover an interrupted live-script transaction: {exc}"
                ) from exc
        if not explicit_manifest and not index_path.is_file():
            legacy_manifest = category_report_dir / "manifest.json"
            if legacy_manifest.is_file():
                index_path = legacy_manifest
        try:
            validate_manifest_index_path(index_path, category_report_dir)
        except ManifestBundlePathError as exc:
            raise RestoreError(str(exc)) from exc
        try:
            recover_manifest_bundle(
                index_path,
                category_report_dir,
                lock_registry=registry,
            )
        except (OSError, RuntimeError) as exc:
            raise RestoreError(f"Could not recover manifest bundle: {exc}") from exc
        return _restore_from_manifest_unlocked(
            game_root,
            index_path,
            category_report_dir,
            dry_run=dry_run,
            lock_registry=registry,
        )


def _restore_from_manifest_unlocked(
    game_root: Path,
    index_path: Path,
    category_report_dir: Path,
    *,
    dry_run: bool,
    lock_registry: LockRegistry | None = None,
) -> dict[str, str]:
    """Restore from a manifest while the caller holds the bundle lock."""
    try:
        validate_manifest_index_path(index_path, category_report_dir)
    except ManifestBundlePathError as exc:
        raise RestoreError(str(exc)) from exc
    if not index_path.is_file():
        raise RestoreError(f"Manifest not found: {index_path}")

    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RestoreError(f"Could not read manifest {index_path}: {exc}") from exc

    if not isinstance(index, dict):
        raise RestoreError(f"Manifest must contain an object: {index_path}")

    is_split_bundle = any(
        marker in index
        for marker in ("categories", "category_digests", "bundle_version")
    )
    records: list[dict] = []
    if not is_split_bundle:
        # A legacy monolithic manifest is self-contained.  Do not merge
        # stale split category files that happen to live beside it.
        legacy_records = index.get("composites", [])
        if not isinstance(legacy_records, list):
            raise RestoreError("Manifest 'composites' must be a list")
        for record in legacy_records:
            if not isinstance(record, dict):
                raise RestoreError("Manifest contains an invalid composite record")
        records.extend(legacy_records)
    else:
        try:
            category_paths = resolve_category_manifest_paths(
                index,
                index_path,
                category_report_dir,
            )
            verified_categories = read_verified_category_manifests(
                index,
                category_paths,
                report_dir=category_report_dir,
                manifest_index_path=index_path,
            )
        except ManifestPathError as exc:
            raise RestoreError(str(exc)) from exc

        for category_manifest in verified_categories.values():
            category_data = category_manifest.to_dict()
            composites = category_data.get("composites", [])
            if not isinstance(composites, list):
                raise RestoreError(
                    f"Manifest category 'composites' must be a list: "
                    f"{category_manifest.path}"
                )
            for composite in composites:
                if not isinstance(composite, dict):
                    raise RestoreError(
                        f"Manifest category contains an invalid composite: "
                        f"{category_manifest.path}"
                    )
            records.extend(composites)

    scripts_to_restore: set[str] = set()
    for record in records:
        if not isinstance(record, dict):
            continue
        for location in record.get("usage_locations", []):
            if not isinstance(location, dict):
                continue
            script = str(location.get("script") or "")
            if not script:
                continue
            try:
                relative = game_script_relative_path(game_root, script)
            except UnsafePathError as exc:
                raise RestoreError(str(exc)) from exc
            scripts_to_restore.add(relative.as_posix())

    only_files = sorted(scripts_to_restore)
    if not only_files:
        return {}

    registry = lock_registry if lock_registry is not None else LockRegistry()
    return restore_rpy_files(
        game_root,
        only_files=only_files,
        dry_run=dry_run,
        lock_registry=registry,
    )


# --------------------------------------------------------------------------- #
# Decompile restore
# --------------------------------------------------------------------------- #

DEFAULT_CONFIG_PATH: Path = (
    Path(__file__).resolve().parents[3] / "src/converter/config.json"
)
DEFAULT_LIVE_ROOT: Path = Path(__file__).resolve().parents[2] / "renpy_game"


def restore_decompile(
    config_path: str | Path | None = None,
    *,
    allowed_root: str | Path | None = None,
    dry_run: bool = False,
) -> dict[str, str]:
    """Undo a full decompile: remove the extracted game folder and config.json.

    Reads the decompile-generated ``config.json`` to discover the
    ``game_folder`` that was extracted, then removes that directory tree and
    deletes ``config.json`` itself.

    Args:
        config_path: Path to the decompile-generated ``config.json``.
            Defaults to ``src/converter/config.json`` relative to the project
            root.
        allowed_root: Independent root that may contain the extracted game
            folder.  Defaults to ``src/renpy_game``.
        dry_run: If True, report what would be removed without writing.

    Returns:
        A dict mapping removed paths to a status string
        (``"removed"``, ``"would_remove"``, or ``"skipped"``).
    """
    cp = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    if not cp.is_absolute():
        cp = Path(__file__).resolve().parents[3] / cp

    results: dict[str, str] = {}

    if not cp.is_file():
        results[str(cp)] = "skipped: config.json not found"
        return results

    # Read config.json to discover the game_folder before deleting anything.
    try:
        data = json.loads(cp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        results[str(cp)] = f"skipped: cannot read config.json ({exc})"
        return results

    game_folder = data.get("game_folder")
    game_root: Path | None = None
    if game_folder:
        gp = Path(game_folder)
        if not gp.is_absolute():
            gp = cp.parent.parent.parent / gp  # project root / game_folder
        allowed = Path(allowed_root) if allowed_root is not None else DEFAULT_LIVE_ROOT
        allowed_path = allowed.resolve()
        lexical_root = gp
        resolved_root = gp.resolve()
        if (
            resolved_root == allowed_path
            or not resolved_root.is_relative_to(allowed_path)
            or lexical_root.is_symlink()
        ):
            raise RestoreError(
                f"Refusing to remove game folder outside {allowed_path}: {gp}"
            )
        game_root = resolved_root

    # Remove the extracted game folder.
    if game_root is not None and game_root.exists():
        if dry_run:
            results[str(game_root)] = "would_remove"
        else:
            try:
                with loading("Removing decompile artifacts..."):
                    shutil.rmtree(game_root)
                results[str(game_root)] = "removed"
            except OSError as exc:
                results[str(game_root)] = f"skipped: {exc}"
    elif game_root is not None:
        results[str(game_root)] = "skipped: game folder not found"

    # Delete config.json itself.
    if dry_run:
        results[str(cp)] = "would_remove"
    else:
        try:
            cp.unlink()
            results[str(cp)] = "removed"
        except OSError as exc:
            results[str(cp)] = f"skipped: {exc}"

    return results


# --------------------------------------------------------------------------- #
# Compose restore (recover the live game folder from the original source)     #
# --------------------------------------------------------------------------- #

COMPOSITES_DIR_NAME = "composites"
COMPOSITE_DECLARATION_FILE = GENERATED_DECLARATION_NAME
COMPOSITE_DECLARATION_FILES = frozenset({GENERATED_DECLARATION_NAME})
_SOURCE_TRANSACTION_MARKER = ".converter-directory-transaction"


def _remove_staged_tree(path: Path) -> None:
    """Remove one converter-created staging tree without following links."""
    if not path.exists() and not _is_link_like(path):
        return
    if _is_link_like(path):
        if path.is_symlink():
            path.unlink(missing_ok=True)
        else:
            # Removing a Windows junction with ``rmdir`` deletes the reparse
            # point itself and never traverses the linked directory.
            path.rmdir()
        return
    if not path.is_dir():
        path.unlink(missing_ok=True)
        return
    try:
        entries = sorted(os.scandir(path), key=lambda entry: entry.name)
    except OSError as exc:
        raise RestoreError(f"Could not inspect staged restore tree {path}: {exc}") from exc
    for entry in entries:
        child = Path(entry.path)
        try:
            is_link = entry.is_symlink() or getattr(
                child, "is_junction", lambda: False
            )()
            is_directory = entry.is_dir(follow_symlinks=False)
        except OSError as exc:
            raise RestoreError(
                f"Could not inspect staged restore entry {child}: {exc}"
            ) from exc
        if is_link:
            if child.is_symlink():
                child.unlink(missing_ok=True)
            else:
                child.rmdir()
        elif is_directory:
            _remove_staged_tree(child)
        else:
            child.unlink(missing_ok=True)
    path.rmdir()


def _stage_source_restore(source_game: Path, live_root: Path) -> Path:
    """Build the complete replacement tree for a source restore.

    Source files are copied into a sibling staging directory.  Live-only
    entries and the complete live ``composites`` output are preserved, while
    the apply-generated declaration is omitted.  No live path is copied or
    removed directly.
    """
    parent = live_root.parent
    if not parent.is_dir():
        raise RestoreError(f"Live restore parent does not exist: {parent}")
    stage = Path(
        tempfile.mkdtemp(
            prefix=f".{live_root.name}.restore-stage-",
            dir=parent,
        )
    )
    try:
        source_entries = sorted(source_game.iterdir(), key=lambda path: path.name)
        source_names = {entry.name for entry in source_entries}

        # Preserve live-only top-level entries, matching the historical
        # source-restore contract.  Source entries with the same name replace
        # their live counterpart in the stage below.
        if live_root.is_dir():
            live_entries = sorted(live_root.iterdir(), key=lambda path: path.name)
            for entry in live_entries:
                if (
                    entry.name in COMPOSITE_DECLARATION_FILES
                    or entry.name in source_names
                ):
                    continue
                _copy_entry_without_links(entry, stage / entry.name)

        for entry in source_entries:
            if entry.name in {
                COMPOSITES_DIR_NAME,
                *COMPOSITE_DECLARATION_FILES,
            }:
                continue
            _copy_entry_without_links(entry, stage / entry.name)

        for declaration_name in sorted(COMPOSITE_DECLARATION_FILES):
            declaration = stage / declaration_name
            if declaration.exists():
                if not declaration.is_file():
                    raise RestoreError(
                        f"Source declaration is not a regular file: {declaration}"
                    )
                declaration.unlink()

        live_composites = live_root / COMPOSITES_DIR_NAME
        if live_composites.exists():
            if not live_composites.is_dir():
                raise RestoreError(
                    f"Live composites output is not a directory: {live_composites}"
                )
            _copy_tree_without_links(live_composites, stage / COMPOSITES_DIR_NAME)

        marker = stage / _SOURCE_TRANSACTION_MARKER
        if marker.exists():
            raise RestoreError(
                f"Source tree contains a reserved restore marker: {marker}"
            )
        _validate_tree_has_no_links(stage, label="staged restore tree")
    except BaseException as exc:
        try:
            if _is_link_like(stage):
                raise RestoreError(
                    "Staged source restore path became link-like and was left "
                    f"untouched: {stage}"
                )
            _remove_staged_tree(stage)
        except (OSError, RestoreError) as cleanup_exc:
            cleanup_error = RestoreError(
                "Could not clean the staged source restore tree after staging "
                f"failed: {stage}: {cleanup_exc}"
            )
            cleanup_error.add_note(f"Original staging failure: {exc}")
            if isinstance(exc, Exception):
                raise cleanup_error from exc
            exc.add_note(str(cleanup_error))
            raise
        raise
    return stage


def restore_compose_from_source(
    config_path: str | Path | None = None,
    *,
    allowed_live_root: str | Path | None = None,
    allowed_source_root: str | Path | None = None,
    dry_run: bool = False,
    lock_registry: LockRegistry | None = None,
) -> dict[str, str]:
    r"""Restore the live ``game_folder`` from the original source, keeping composites.

    The source tree is copied into a staged sibling of the live game folder.
    The staged tree preserves the live ``composites`` directory, omits the
    apply-generated composite declaration scripts, and is published with
    a durable directory transaction.  A failed copy or rename therefore leaves
    the previous live tree intact instead of exposing a partially restored game.

    This operation is crash-recoverable but does not perform live-tree content
    CAS.  A third-party edit made after the live entries are copied into the
    stage can be discarded when the staged tree is published.  The directory
    transaction briefly moves the old target aside before renaming the stage
    into place, so the target path is absent during that short interval.

    Args:
        config_path: Path to ``config.json``.  Defaults to
            ``src/converter/config.json`` relative to the project root.
        allowed_live_root: Independent root that may contain the live game
            folder.  Defaults to ``src/renpy_game``.
        allowed_source_root: Independent root that may contain the source
            game folder.  Defaults to ``src/renpy_game``.
        dry_run: If True, report what would be done without writing.
        lock_registry: Optional operation-scoped lock registry.  A fresh
            registry is created when omitted.

    Returns:
        A dict mapping affected paths to a status string
        (``"restored"``, ``"would_overwrite"``, ``"removed"``, ``"would_remove"``,
        ``"skipped: ..."``).
    """
    cp = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    if not cp.is_absolute():
        cp = Path(__file__).resolve().parents[3] / cp

    results: dict[str, str] = {}

    if not cp.is_file():
        results[str(cp)] = "skipped: config.json not found"
        return results

    # Read config.json to discover source_path and game_folder before writing.
    try:
        data = json.loads(cp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        results[str(cp)] = f"skipped: cannot read config.json ({exc})"
        return results

    source_path = data.get("source_path")
    game_folder = data.get("game_folder")
    if not source_path or not game_folder:
        results[str(cp)] = "skipped: config.json missing 'source_path' or 'game_folder'"
        return results

    sp = Path(source_path)
    if not sp.is_absolute():
        sp = cp.parent.parent.parent / sp  # project root / source_path
    gp = Path(game_folder)
    if not gp.is_absolute():
        gp = cp.parent.parent.parent / gp  # project root / game_folder

    live_allowed = _absolute_lexical(
        Path(allowed_live_root)
        if allowed_live_root is not None
        else DEFAULT_LIVE_ROOT
    )
    source_allowed = _absolute_lexical(
        Path(allowed_source_root)
        if allowed_source_root is not None
        else DEFAULT_LIVE_ROOT
    )
    lexical_source_game = sp / "game"
    lexical_live_root = gp
    live_root, resolved_live_root = _validate_restore_root(
        lexical_live_root,
        live_allowed,
        label="live game folder",
    )
    source_game, resolved_source_game = _validate_restore_root(
        lexical_source_game,
        source_allowed,
        label="source game folder",
    )
    if (
        resolved_live_root.is_relative_to(resolved_source_game)
        or resolved_source_game.is_relative_to(resolved_live_root)
    ):
        raise RestoreError(
            "Refusing to restore a game folder from an overlapping source path: "
            f"{resolved_source_game} -> {resolved_live_root}"
        )
    if not source_game.is_dir():
        results[str(source_game)] = (
            "skipped: source game folder not found; run decompile first"
        )
        return results

    # Validate both complete trees before any copy.  The custom traversal does
    # not follow symbolic links and recognizes Windows junctions explicitly.
    _validate_tree_has_no_links(source_game, label="source game tree")
    if live_root.exists():
        _validate_tree_has_no_links(live_root, label="live game tree")

    try:
        source_entries = sorted(source_game.iterdir(), key=lambda path: path.name)
    except OSError as exc:
        raise RestoreError(f"Could not inspect restore game trees: {exc}") from exc
    copy_entries = [
        (entry, live_root / entry.name)
        for entry in source_entries
        if entry.name
        not in {COMPOSITES_DIR_NAME, *COMPOSITE_DECLARATION_FILES}
    ]

    registry = lock_registry if lock_registry is not None else LockRegistry()
    with game_script_lock(live_root, lock_registry=registry):
        journal = directory_transaction_journal_path(live_root)
        if not dry_run:
            try:
                recover_directory_transaction_journal(
                    journal,
                    live_root,
                    allowed_root=live_allowed,
                )
            except (AtomicWriteError, OSError, ValueError) as exc:
                raise RestoreError(
                    f"Could not recover an interrupted live restore transaction: {exc}"
                ) from exc
            try:
                # A process can die after creating its stage but before the
                # directory journal exists.  Recover only validated siblings
                # for this exact live target; unrelated and link-like siblings
                # are deliberately left untouched.
                recover_orphan_directory_transaction_stages(
                    live_root,
                    allowed_root=live_allowed,
                )
            except (AtomicWriteError, OSError, ValueError) as exc:
                raise RestoreError(
                    f"Could not recover orphan source restore stages: {exc}"
                ) from exc
            try:
                recover_transaction_journal(
                    game_script_journal_path(live_root),
                    allowed_paths=game_script_transaction_paths(live_root),
                    allowed_root=live_root,
                    allowed_name_suffixes=GAME_SCRIPT_FILE_SUFFIXES,
                )
            except (AtomicWriteError, OSError) as exc:
                raise RestoreError(
                    f"Could not recover an interrupted live-script transaction: {exc}"
                ) from exc

        if not live_root.exists():
            results[str(live_root)] = "would_create" if dry_run else "created"
        live_composites = live_root / COMPOSITES_DIR_NAME
        if live_composites.exists():
            results[str(live_composites)] = "skipped: preserving live composites"

        for declaration_name in sorted(COMPOSITE_DECLARATION_FILES):
            declaration = live_root / declaration_name
            if declaration.exists() or dry_run:
                results[str(declaration)] = (
                    "would_remove" if dry_run else "removed"
                )

        restore_message = (
            "Inspecting source game files..."
            if dry_run
            else "Restoring game files from the source game..."
        )
        with loading(restore_message):
            if dry_run:
                for _entry, target in copy_entries:
                    results[str(target)] = "would_overwrite"
                return results

            stage: Path | None = None

            def _cleanup_unjournalled_stage(candidate: Path) -> None:
                if not candidate.exists() and not _is_link_like(candidate):
                    return
                if journal.exists():
                    # The journal is the recovery record for a committed or
                    # incompletely rolled-back transaction.  Leave its sibling
                    # paths for the next recovery pass.
                    return
                if _is_link_like(candidate):
                    raise RestoreError(
                        "Staged source restore path became link-like and was "
                        f"left untouched: {candidate}"
                    )
                _remove_staged_tree(candidate)

            try:
                stage = _stage_source_restore(source_game, live_root)
                atomic_replace_directory(
                    stage,
                    live_root,
                    journal_path=journal,
                    metadata={
                        "kind": "restore-compose-source",
                        "live_root": str(live_root),
                        "source_root": str(source_game),
                        "allowed_live_root": str(live_allowed),
                        "allowed_source_root": str(source_allowed),
                    },
                    allowed_root=live_allowed,
                )
            except RestoreError as exc:
                if stage is not None:
                    try:
                        _cleanup_unjournalled_stage(stage)
                    except (OSError, RestoreError) as cleanup_exc:
                        raise RestoreError(
                            "Could not clean the failed source restore stage: "
                            f"{cleanup_exc}"
                        ) from exc
                raise
            except (AtomicWriteError, OSError, ValueError) as exc:
                publication_error = RestoreError(
                    f"Could not publish source game restore transaction: {exc}"
                )
                if stage is not None:
                    try:
                        _cleanup_unjournalled_stage(stage)
                    except (OSError, RestoreError) as cleanup_exc:
                        raise RestoreError(
                            "Could not publish and clean the source restore "
                            f"transaction: {cleanup_exc}"
                        ) from exc
                raise publication_error from exc
            else:
                if stage is not None:
                    try:
                        _cleanup_unjournalled_stage(stage)
                    except (OSError, RestoreError) as cleanup_exc:
                        raise RestoreError(
                            f"Could not clean the source restore stage: {cleanup_exc}"
                        ) from cleanup_exc

        for _entry, target in copy_entries:
            results[str(target)] = "restored"

        return results
