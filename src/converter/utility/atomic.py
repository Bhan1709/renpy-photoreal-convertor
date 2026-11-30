"""Atomic file replacement helpers shared by converter stages."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import tempfile
import uuid
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from .safe_paths import portable_path_key


class AtomicWriteError(RuntimeError):
    """Raised when an atomic publication cannot be completed or rolled back."""


_TRANSACTION_JOURNAL_VERSION = 1
_COMPARE_AND_SWAP_JOURNAL_VERSION = 2


def json_payload_bytes(payload: Mapping[str, Any]) -> bytes:
    """Return the exact UTF-8 bytes used for an atomic JSON payload."""

    # Compact, canonical JSON keeps large manifests small. The same serializer
    # is used for publication and byte digests, so verification never depends
    # on whitespace or platform newline conventions.
    return (
        json.dumps(
            payload,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def json_payload_digest(payload: Mapping[str, Any]) -> str:
    """Return the SHA-256 digest of an atomic JSON payload."""
    return hashlib.sha256(json_payload_bytes(payload)).hexdigest()


def _write_temporary_json(path: Path, payload: Mapping[str, Any]) -> Path:
    """Serialize *payload* to a temporary sibling of *path*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(json_payload_bytes(payload).decode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise
    return temporary_path


def _ensure_parent_directories(
    path: Path,
    created_directories: set[Path] | None = None,
) -> None:
    """Create the parent chain for *path* and record directories we created.

    ``mkdir(parents=True, exist_ok=True)`` cannot distinguish a directory that
    already existed from one created by this transaction.  Tracking that
    distinction lets rollback remove only transaction-created empty
    directories without touching pre-existing paths.
    """
    missing: list[Path] = []
    current = path.parent
    while not current.exists():
        missing.append(current)
        parent = current.parent
        if parent == current:  # pragma: no cover - filesystem root always exists
            break
        current = parent

    for directory in reversed(missing):
        try:
            directory.mkdir()
        except FileExistsError:
            if not directory.is_dir():
                raise NotADirectoryError(
                    f"Cannot create transaction parent directory: {directory}"
                ) from None
            continue
        if created_directories is not None:
            created_directories.add(_resolved_path(directory))


def _write_temporary_bytes(path: Path, payload: bytes) -> Path:
    """Write *payload* to a temporary sibling of *path*.

    The caller must ensure that ``path.parent`` exists.  Transaction-aware
    callers create it through :func:`_ensure_parent_directories` so rollback
    can distinguish newly created directories from pre-existing ones.
    """
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise
    return temporary_path


def _restore_previous(target: Path, previous: bytes | None) -> None:
    """Atomically restore one target to its pre-publication contents."""
    if previous is None:
        target.unlink(missing_ok=True)
        return

    _ensure_parent_directories(target)
    temporary_path = _write_temporary_bytes(target, previous)
    try:
        os.replace(temporary_path, target)
        fsync_parent(target)
    finally:
        temporary_path.unlink(missing_ok=True)


def atomic_write_bytes(path: str | Path, payload: bytes) -> Path:
    """Atomically replace one file with *payload* bytes."""
    target = Path(path)
    if target.is_symlink() or getattr(target, "is_junction", lambda: False)():
        raise ValueError(
            f"Atomic write does not support symlink or junction targets: {target}"
        )
    temporary_path: Path | None = None
    try:
        _ensure_parent_directories(target)
        temporary_path = _write_temporary_bytes(target, payload)
        if target.is_file():
            try:
                shutil.copymode(target, temporary_path)
            except OSError:
                pass
        os.replace(temporary_path, target)
        fsync_parent(target)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return target


def atomic_write_text(
    path: str | Path,
    text: str,
    *,
    encoding: str = "utf-8",
    newline: str | None = None,
) -> Path:
    """Atomically replace one text file without exposing partial contents."""
    target = Path(path)
    if target.is_symlink() or getattr(target, "is_junction", lambda: False)():
        raise ValueError(
            f"Atomic write does not support symlink or junction targets: {target}"
        )
    temporary_path: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            newline=newline,
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=target.parent,
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if target.is_file():
            try:
                shutil.copymode(target, temporary_path)
            except OSError:
                pass
        os.replace(temporary_path, target)
        fsync_parent(target)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return target


def atomic_write_json(path: str | Path, payload: Mapping[str, Any]) -> Path:
    """Atomically replace *path* with one JSON document."""
    target = Path(path)
    temporary_path: Path | None = None
    try:
        temporary_path = _write_temporary_json(target, payload)
        os.replace(temporary_path, target)
        fsync_parent(target)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return target


def atomic_copy_file(source: str | Path, target: str | Path) -> Path:
    """Atomically copy one file to *target* without exposing partial bytes."""
    source_path = Path(source)
    target_path = Path(target)
    if not source_path.is_file():
        raise OSError(f"Cannot copy missing file: {source_path}")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{target_path.name}.",
            suffix=".tmp",
            dir=target_path.parent,
            delete=False,
        ) as destination:
            temporary_path = Path(destination.name)
            with source_path.open("rb") as source_handle:
                shutil.copyfileobj(source_handle, destination)
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary_path, target_path)
        fsync_parent(target_path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return target_path


def _resolved_path(path: str | Path) -> Path:
    """Return a normalized absolute path without following its final symlink.

    Bundle replacement uses ``os.replace`` on the named path itself.  Resolving
    that final component would therefore record the symlink target in a
    transaction journal and restore the wrong file after a crash.  Lexical
    normalization keeps ``a/../b.json`` and ``b.json`` equivalent while
    preserving the actual directory entry that the publication replaces.
    """
    return Path(os.path.abspath(os.path.normpath(os.fspath(path))))


def fsync_parent(path: str | Path) -> None:
    """Best-effort fsync of a directory after replacing one of its entries."""
    if os.name == "nt":
        return
    target = Path(path)
    try:
        descriptor = os.open(target.parent, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


_DIRECTORY_TRANSACTION_KIND = "directory-replacement"
_DIRECTORY_TRANSACTION_MARKER = ".converter-directory-transaction"
_DIRECTORY_TRANSACTION_VERSION = 1


def is_link_like(path: Path) -> bool:
    """Return whether one path is a symbolic link or Windows junction."""
    try:
        return path.is_symlink() or getattr(path, "is_junction", lambda: False)()
    except OSError:
        return True


def _transaction_scope(
    allowed_root: str | Path | None,
    allowed_name_suffixes: Iterable[str] | None,
) -> tuple[Path, tuple[str, ...]] | None:
    """Return a validated root-and-filename transaction scope.

    A scope can serve as a standalone recovery boundary or as an additional
    constraint beside an exact ``allowed_paths`` set.  It never broadens a
    separately supplied exact allowlist: a journal target must satisfy both
    boundaries when both are present.
    """
    if allowed_root is None:
        if allowed_name_suffixes is not None:
            raise ValueError(
                "An allowed recovery root is required for filename-scoped recovery"
            )
        return None

    root = _resolved_path(allowed_root)
    if is_link_like(root):
        raise ValueError(
            f"Allowed recovery root is a symlink or junction: {root}"
        )
    if root.exists() and not root.is_dir():
        raise ValueError(f"Allowed recovery root is not a directory: {root}")

    suffixes: tuple[str, ...] = ()
    if allowed_name_suffixes is not None:
        suffixes = tuple(allowed_name_suffixes)
        if any(not isinstance(suffix, str) or not suffix for suffix in suffixes):
            raise ValueError("Allowed recovery filename suffixes must be non-empty strings")
    return root, suffixes


def _transaction_scope_violation(
    path: str | Path,
    scope: tuple[Path, tuple[str, ...]] | None,
    *,
    check_filename: bool = True,
) -> str | None:
    """Return why one path is outside a root-and-filename transaction scope."""
    if scope is None:
        return None

    root, suffixes = scope
    lexical = _resolved_path(path)
    try:
        relative = lexical.relative_to(root)
    except ValueError:
        return "path escapes the allowed root"
    if not relative.parts:
        return "path is the allowed root"
    if check_filename and suffixes and not lexical.name.endswith(suffixes):
        return "filename is outside the allowed suffix set"

    current = root
    for component in relative.parts:
        current /= component
        if is_link_like(current):
            return "path traverses a symlink or junction"

    try:
        resolved_root = root.resolve()
        resolved = lexical.resolve()
    except (OSError, RuntimeError):
        return "path could not be resolved"
    if resolved != resolved_root and not resolved.is_relative_to(resolved_root):
        return "resolved path escapes the allowed root"
    return None


def _remove_path_without_following(path: Path) -> None:
    """Remove one file or directory without traversing a link-like alias."""
    if is_link_like(path):
        if path.is_symlink():
            path.unlink(missing_ok=True)
        else:
            # ``rmdir`` removes a Windows junction itself without traversing
            # the directory it points at.
            path.rmdir()
        return
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink(missing_ok=True)


def remove_path_without_following(path: str | Path) -> None:
    """Remove one path without following a symlink or Windows junction."""

    _remove_path_without_following(Path(path))


def directory_transaction_journal_path(target_directory: str | Path) -> Path:
    """Return the durable journal path for one directory replacement."""
    target = _resolved_path(target_directory)
    return target.parent / f".{target.name}.restore.journal"


def _directory_stage_prefix(target: Path) -> str:
    return f".{target.name}.restore-stage-"


def _directory_backup_prefix(target: Path) -> str:
    return f".{target.name}.restore-backup-"


def recover_orphan_directory_transaction_stages(
    target_directory: str | Path,
    *,
    allowed_root: str | Path | None = None,
) -> tuple[Path, ...]:
    """Remove orphan stage siblings for one directory-replacement target.

    A process can die after creating its staging directory but before the
    durable transaction journal exists.  Such a directory has no journal from
    which normal recovery can remove it.  This helper scavenges only real
    directories whose names use the exact staging prefix for *target_directory*
    and whose sibling path remains inside *allowed_root*.

    Link-like candidates are deliberately left untouched, and non-directory
    entries or paths with unrelated prefixes are never removed.  Callers must
    hold the target's mutation lock so a cooperating transaction cannot have a
    live stage while this cleanup runs.
    """
    target = _resolved_path(target_directory)
    parent = target.parent
    prefix = _directory_stage_prefix(target)
    root = (
        _resolved_path(Path(allowed_root))
        if allowed_root is not None
        else None
    )
    if (
        root is not None
        and (not target.is_relative_to(root) or not parent.is_relative_to(root))
    ):
        raise ValueError(
            "Directory transaction target and stage siblings must remain "
            f"inside the allowed root: {target}, {parent}, {root}"
        )

    try:
        candidates = sorted(parent.iterdir(), key=lambda path: path.name)
    except OSError as exc:
        raise AtomicWriteError(
            f"Could not inspect orphan directory stages for {target}: {exc}"
        ) from exc

    removed: list[Path] = []
    for candidate in candidates:
        if not candidate.name.startswith(prefix) or candidate.parent != parent:
            continue
        if root is not None and not candidate.is_relative_to(root):
            continue
        if is_link_like(candidate):
            # A link-like sibling is not an owned staging directory.  Never
            # follow or delete it during orphan cleanup.
            continue
        try:
            if not candidate.is_dir():
                continue
            if root is not None:
                resolved_root = root.resolve()
                resolved_candidate = candidate.resolve()
                if not resolved_candidate.is_relative_to(resolved_root):
                    continue
            _remove_path_without_following(candidate)
            fsync_parent(candidate)
        except (OSError, RuntimeError) as exc:
            raise AtomicWriteError(
                f"Could not remove orphan directory stage {candidate}: {exc}"
            ) from exc
        removed.append(candidate)
    return tuple(removed)


def _is_valid_directory_transaction_id(value: object) -> bool:
    """Return whether a journal transaction ID has the generated format."""
    return (
        isinstance(value, str)
        and len(value) == 32
        and all(character in "0123456789abcdef" for character in value)
    )


def _validate_directory_transaction_paths(
    target: Path,
    staged: Path,
    backup: Path,
    journal: Path,
    *,
    require_stage: bool = True,
    allowed_root: Path | None = None,
    expected_transaction_id: str | None = None,
) -> None:
    """Validate the sibling-path contract for a directory transaction."""
    if target.parent != staged.parent or target.parent != backup.parent:
        raise ValueError(
            "Directory transaction target, stage, and backup must be siblings: "
            f"{target}, {staged}, {backup}"
        )
    if journal != directory_transaction_journal_path(target):
        raise ValueError(
            f"Unexpected directory transaction journal path: {journal}"
        )
    if allowed_root is not None:
        root = _resolved_path(allowed_root)
        for candidate in (target, staged, backup, journal):
            if candidate != root and not candidate.is_relative_to(root):
                raise ValueError(
                    "Directory transaction path escapes the allowed root: "
                    f"{candidate}"
                )
        try:
            resolved_root = root.resolve()
            for candidate in (target, staged, backup, journal):
                resolved_candidate = candidate.resolve()
                if (
                    resolved_candidate != resolved_root
                    and not resolved_candidate.is_relative_to(resolved_root)
                ):
                    raise ValueError(
                        "Directory transaction path escapes the resolved allowed "
                        f"root: {candidate}"
                    )
        except (OSError, RuntimeError) as exc:
            raise ValueError(
                f"Could not resolve directory transaction allowed root: {exc}"
            ) from exc
    if not staged.name.startswith(_directory_stage_prefix(target)):
        raise ValueError(f"Unexpected directory transaction stage path: {staged}")
    if not backup.name.startswith(_directory_backup_prefix(target)):
        raise ValueError(f"Unexpected directory transaction backup path: {backup}")
    if expected_transaction_id is not None and backup.name != (
        f"{_directory_backup_prefix(target)}{expected_transaction_id}"
    ):
        raise ValueError(
            f"Unexpected directory transaction backup path: {backup}"
        )
    if is_link_like(target) or is_link_like(staged) or is_link_like(backup):
        raise ValueError(
            "Directory transaction does not support symlink or junction paths"
        )
    if require_stage and not staged.is_dir():
        raise OSError(f"Directory transaction stage is missing: {staged}")
    if staged.exists() and not staged.is_dir():
        raise OSError(f"Directory transaction stage is not a directory: {staged}")
    if backup.exists() and not backup.is_dir():
        raise OSError(f"Directory transaction backup is not a directory: {backup}")
    if target.exists() and not target.is_dir():
        raise OSError(f"Directory transaction target is not a directory: {target}")


def _write_directory_transaction_journal(
    journal_path: Path,
    *,
    target: Path,
    staged: Path,
    backup: Path,
    state: str,
    transaction_id: str,
    target_existed: bool,
    metadata: Mapping[str, Any] | None = None,
) -> None:
    """Persist one directory-replacement state transition."""
    payload: dict[str, Any] = {
        "version": _DIRECTORY_TRANSACTION_VERSION,
        "kind": _DIRECTORY_TRANSACTION_KIND,
        "state": state,
        "transaction_id": transaction_id,
        "target": str(_resolved_path(target)),
        "staged": str(_resolved_path(staged)),
        "backup": str(_resolved_path(backup)),
        "target_existed": target_existed,
        "marker": _DIRECTORY_TRANSACTION_MARKER,
    }
    if metadata is not None:
        payload["metadata"] = dict(metadata)
    atomic_write_json(journal_path, payload)


def _read_directory_transaction_journal(
    journal_path: Path,
    *,
    expected_target: Path,
    allowed_root: Path | None = None,
) -> dict[str, Any]:
    """Read and validate one directory-replacement journal."""
    if is_link_like(journal_path):
        raise AtomicWriteError(
            f"Invalid directory transaction journal: {journal_path}"
        )
    try:
        payload = json.loads(journal_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AtomicWriteError(
            f"Could not read directory transaction journal {journal_path}: {exc}"
        ) from exc
    if not isinstance(payload, Mapping):
        raise AtomicWriteError(
            f"Invalid directory transaction journal: {journal_path}"
        )
    if (
        payload.get("version") != _DIRECTORY_TRANSACTION_VERSION
        or payload.get("kind") != _DIRECTORY_TRANSACTION_KIND
        or payload.get("state") not in {"prepared", "published"}
        or not _is_valid_directory_transaction_id(
            payload.get("transaction_id")
        )
        or not isinstance(payload.get("target"), str)
        or not isinstance(payload.get("staged"), str)
        or not isinstance(payload.get("backup"), str)
        or type(payload.get("target_existed")) is not bool
        or payload.get("marker") != _DIRECTORY_TRANSACTION_MARKER
    ):
        raise AtomicWriteError(
            f"Invalid directory transaction journal: {journal_path}"
        )

    target = _resolved_path(expected_target)
    recorded_target = _resolved_path(Path(str(payload["target"])))
    if recorded_target != target:
        raise AtomicWriteError(
            f"Directory transaction journal belongs to a different target: "
            f"{journal_path}"
        )
    staged = _resolved_path(Path(str(payload["staged"])))
    backup = _resolved_path(Path(str(payload["backup"])))
    transaction_id = str(payload["transaction_id"])
    _validate_directory_transaction_paths(
        target,
        staged,
        backup,
        journal_path,
        require_stage=False,
        allowed_root=allowed_root,
        expected_transaction_id=transaction_id,
    )
    return {
        "state": str(payload["state"]),
        "transaction_id": transaction_id,
        "target": target,
        "staged": staged,
        "backup": backup,
        "target_existed": bool(payload["target_existed"]),
    }


def _directory_marker_matches(target: Path, transaction_id: str) -> bool:
    """Return whether *target* contains this transaction's publication marker."""
    marker = target / _DIRECTORY_TRANSACTION_MARKER
    if is_link_like(marker) or not marker.is_file():
        return False
    try:
        return marker.read_bytes() == transaction_id.encode("ascii")
    except OSError:
        return False


def recover_directory_transaction_journal(
    journal_path: str | Path,
    target_directory: str | Path,
    *,
    allowed_root: str | Path | None = None,
) -> bool:
    """Recover one interrupted directory replacement.

    A ``prepared`` transaction is rolled back to the original target.  A
    ``published`` transaction keeps the new target and removes its old backup.
    Recovery is deliberately scoped to the expected target and to sibling
    stage/backup paths, so a journal cannot authorize an arbitrary directory.
    When ``allowed_root`` is provided, every target, stage, backup, and journal
    path must also remain inside that independently approved root.
    """
    path = Path(journal_path)
    target = _resolved_path(target_directory)
    if not path.is_file():
        return False

    payload = _read_directory_transaction_journal(
        path,
        expected_target=target,
        allowed_root=Path(allowed_root) if allowed_root is not None else None,
    )
    state = str(payload["state"])
    staged = Path(payload["staged"])
    backup = Path(payload["backup"])
    transaction_id = str(payload["transaction_id"])
    target_existed = bool(payload["target_existed"])

    try:
        if state == "prepared":
            target_present = target.exists() or is_link_like(target)
            if target_existed:
                if backup.exists() or is_link_like(backup):
                    if target_present:
                        if not _directory_marker_matches(target, transaction_id):
                            raise AtomicWriteError(
                                "Directory transaction recovery refused to replace "
                                f"an unrecognized live target: {target}"
                            )
                        _remove_path_without_following(target)
                    os.replace(backup, target)
                    fsync_parent(target)
                elif not target_present:
                    raise AtomicWriteError(
                        "Directory transaction recovery could not find the "
                        f"original target or backup: {target}"
                    )
            elif target_present:
                if not _directory_marker_matches(target, transaction_id):
                    raise AtomicWriteError(
                        "Directory transaction recovery refused to remove an "
                        f"unrecognized live target: {target}"
                    )
                _remove_path_without_following(target)

            if staged.exists() or is_link_like(staged):
                _remove_path_without_following(staged)
        else:
            if not target.is_dir() or is_link_like(target):
                raise AtomicWriteError(
                    f"Published directory transaction target is missing: {target}"
                )
            marker = target / _DIRECTORY_TRANSACTION_MARKER
            if marker.exists() or is_link_like(marker):
                if not _directory_marker_matches(target, transaction_id):
                    raise AtomicWriteError(
                        "Directory transaction recovery found an unrecognized "
                        f"publication marker: {marker}"
                    )
                marker.unlink(missing_ok=True)
                fsync_parent(marker)
            if backup.exists() or is_link_like(backup):
                _remove_path_without_following(backup)
                fsync_parent(backup)
            if staged.exists() or is_link_like(staged):
                _remove_path_without_following(staged)

        path.unlink(missing_ok=True)
        fsync_parent(path)
    except AtomicWriteError:
        raise
    except OSError as exc:
        raise AtomicWriteError(
            f"Directory transaction recovery was incomplete for {path}: {exc}"
        ) from exc
    return True


def atomic_replace_directory(
    staged_directory: str | Path,
    target_directory: str | Path,
    *,
    journal_path: str | Path | None = None,
    metadata: Mapping[str, Any] | None = None,
    allowed_root: str | Path | None = None,
) -> None:
    """Publish one staged sibling directory with durable rollback semantics.

    The old target is first renamed to a sibling backup, then the staged tree
    is renamed into place.  A durable journal records both transitions so a
    later invocation can roll back an interrupted preparation or finish
    cleanup after a committed publication.  The staged tree is consumed on
    success and is left in place after an in-process failure for its caller to
    clean up.  ``allowed_root`` optionally constrains the target and all
    sibling transaction paths to one independently approved root.

    The two renames are not one simultaneous filesystem operation.  Between
    them, the target path is briefly absent.  This helper provides crash
    recovery and rollback, not live-tree content CAS: callers that copy live
    content into the stage must separately detect third-party edits if they
    need to preserve them.
    """
    target = _resolved_path(target_directory)
    staged = _resolved_path(staged_directory)
    journal = (
        Path(journal_path)
        if journal_path is not None
        else directory_transaction_journal_path(target)
    )
    journal = _resolved_path(journal)
    if journal != directory_transaction_journal_path(target):
        raise ValueError(f"Unexpected directory transaction journal path: {journal}")
    transaction_id = uuid.uuid4().hex
    backup = target.parent / f"{_directory_backup_prefix(target)}{transaction_id}"

    recover_directory_transaction_journal(
        journal,
        target,
        allowed_root=allowed_root,
    )
    _validate_directory_transaction_paths(
        target,
        staged,
        backup,
        journal,
        allowed_root=Path(allowed_root) if allowed_root is not None else None,
        expected_transaction_id=transaction_id,
    )

    marker = staged / _DIRECTORY_TRANSACTION_MARKER
    if marker.exists() or is_link_like(marker):
        raise ValueError(
            f"Directory transaction stage contains a reserved marker: {marker}"
        )
    target_existed = target.exists()
    _write_directory_transaction_journal(
        journal,
        target=target,
        staged=staged,
        backup=backup,
        state="prepared",
        transaction_id=transaction_id,
        target_existed=target_existed,
        metadata=metadata,
    )

    published = False
    old_moved = False
    new_published = False
    try:
        atomic_write_bytes(marker, transaction_id.encode("ascii"))
        if target_existed:
            os.replace(target, backup)
            old_moved = True
            fsync_parent(target)
        os.replace(staged, target)
        new_published = True
        fsync_parent(target)
        _write_directory_transaction_journal(
            journal,
            target=target,
            staged=staged,
            backup=backup,
            state="published",
            transaction_id=transaction_id,
            target_existed=target_existed,
            metadata=metadata,
        )
        published = True

        marker = target / _DIRECTORY_TRANSACTION_MARKER
        marker.unlink(missing_ok=True)
        fsync_parent(marker)
        if backup.exists() or is_link_like(backup):
            _remove_path_without_following(backup)
            fsync_parent(backup)
        journal.unlink(missing_ok=True)
        fsync_parent(journal)
    except BaseException as exc:
        if published:
            raise AtomicWriteError(
                "Directory publication committed, but transaction cleanup failed: "
                f"{journal}: {exc}"
            ) from exc

        rollback_failures: list[str] = []
        backup_restored = False
        try:
            if new_published and (target.exists() or is_link_like(target)):
                if _directory_marker_matches(target, transaction_id):
                    _remove_path_without_following(target)
                else:
                    rollback_failures.append(
                        f"{target}: live target was not recognized"
                    )
            if target_existed and (backup.exists() or is_link_like(backup)):
                os.replace(backup, target)
                backup_restored = True
                fsync_parent(target)
            elif (
                not target_existed
                and new_published
                and target.exists()
            ):
                _remove_path_without_following(target)
            elif target_existed and not old_moved:
                # The original target was never moved and is still authoritative.
                pass
            if target_existed and old_moved and not backup_restored:
                rollback_failures.append(
                    f"{backup}: original target backup could not be restored"
                )
        except OSError as rollback_exc:
            rollback_failures.append(f"{target}: {rollback_exc}")

        if not rollback_failures:
            try:
                journal.unlink(missing_ok=True)
                fsync_parent(journal)
            except OSError as journal_exc:
                rollback_failures.append(f"{journal}: {journal_exc}")

        if rollback_failures:
            details = "; ".join(rollback_failures)
            raise AtomicWriteError(
                f"Directory publication failed ({exc}) and rollback was "
                f"incomplete: {details}"
            ) from exc
        raise AtomicWriteError(
            f"Directory publication failed and was rolled back: {exc}"
        ) from exc


def _remove_temporary_siblings(path: Path) -> None:
    """Remove stale temporary siblings left by an interrupted atomic write."""
    pattern = f".{path.name}.*.tmp"
    try:
        candidates = list(path.parent.glob(pattern))
    except OSError:
        return
    for candidate in candidates:
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            pass


def _write_transaction_journal(
    journal_path: Path,
    targets: Iterable[Path],
    *,
    new_digests: Mapping[Path, str] | None = None,
    previous_contents: Mapping[Path, bytes | None] | None = None,
    metadata: Mapping[str, Any] | None = None,
    compare_and_swap: bool = False,
) -> None:
    """Persist the pre-publication contents needed to undo a transaction.

    New journals also record the digest of every staged payload.  Those
    digests let recovery distinguish a transaction that reached its final
    commit marker from one that was interrupted part-way through publication.
    Compare-and-swap journals additionally mark the recorded previous bytes as
    the only states that recovery may safely replace.
    """
    target_list = [Path(target) for target in targets]
    digest_by_path: dict[Path, str] = {}
    if new_digests is not None:
        digest_by_path = {
            _resolved_path(path): digest for path, digest in new_digests.items()
        }

    entries: list[dict[str, object]] = []
    for target in target_list:
        path = Path(target)
        if path.exists() and not path.is_file():
            raise OSError(f"Cannot journal non-file transaction target: {path}")
        if previous_contents is not None:
            previous = previous_contents.get(path)
        else:
            previous = path.read_bytes() if path.is_file() else None
        entry: dict[str, object] = {
            "path": str(_resolved_path(path)),
            "previous": (
                None
                if previous is None
                else base64.b64encode(previous).decode("ascii")
            ),
        }
        new_digest = digest_by_path.get(_resolved_path(path))
        if new_digest is not None:
            entry["new_digest"] = new_digest
        entries.append(entry)

    payload: dict[str, object] = {
        "version": (
            _COMPARE_AND_SWAP_JOURNAL_VERSION
            if compare_and_swap
            else _TRANSACTION_JOURNAL_VERSION
        ),
        "files": entries,
    }
    if compare_and_swap:
        payload["compare_and_swap"] = True
    if metadata is not None:
        payload["metadata"] = dict(metadata)
    if target_list and new_digests is not None:
        commit_target = target_list[-1]
        payload["commit_path"] = str(_resolved_path(commit_target))
        payload["commit_digest"] = digest_by_path.get(_resolved_path(commit_target))

    atomic_write_json(journal_path, payload)


def recover_transaction_journal(
    journal_path: str | Path,
    *,
    allowed_paths: Iterable[str | Path] | None = None,
    allowed_root: str | Path | None = None,
    allowed_name_suffixes: Iterable[str] | None = None,
) -> bool:
    """Restore files recorded in a pending transaction journal.

    A journal is deliberately retained until every target has been restored.
    If restoration fails, the journal remains available for a later recovery
    attempt and :class:`AtomicWriteError` reports the incomplete recovery.

    Args:
        journal_path: Path to the durable transaction journal.
        allowed_paths: Optional exact set of paths that may be restored.  This
            is used by bundle consumers to reject a tampered or unrelated
            journal.  Stale temporary siblings for these paths are also
            removed during recovery.
        allowed_root: Optional root that may contain recovery targets.  This
            adds a containment boundary and can serve as the complete
            allowlist when no exact target set is supplied.
        allowed_name_suffixes: Optional filename suffixes accepted inside
            ``allowed_root``.  When both an exact allowlist and a scope are
            supplied, a target must satisfy both boundaries.

    Returns:
        ``True`` when a journal was found and fully recovered, otherwise
        ``False``.
    """
    path = Path(journal_path)
    try:
        scope = _transaction_scope(allowed_root, allowed_name_suffixes)
    except ValueError as exc:
        raise AtomicWriteError(str(exc)) from exc
    if scope is not None:
        violation = _transaction_scope_violation(path, scope, check_filename=False)
        if violation is not None:
            raise AtomicWriteError(
                f"Atomic transaction journal is outside the allowed scope: {path}"
            )
    _remove_temporary_siblings(path)

    allowed: set[Path] | None = None
    if allowed_paths is not None:
        allowed = {_resolved_path(candidate) for candidate in allowed_paths}
        # A process can die after staging a payload but before writing the
        # journal.  Remove those stale siblings as part of the next bundle
        # recovery, even when no journal is present.  A path outside the
        # additional scope is never cleaned through this recovery call.
        for candidate in allowed:
            if (
                scope is not None
                and _transaction_scope_violation(candidate, scope) is not None
            ):
                continue
            _remove_temporary_siblings(candidate)

    if not path.is_file():
        return False

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AtomicWriteError(
            f"Could not read atomic transaction journal {path}: {exc}"
        ) from exc

    if not isinstance(payload, Mapping):
        raise AtomicWriteError(f"Invalid atomic transaction journal: {path}")
    version = payload.get("version")
    if type(version) is not int or version not in {
        _TRANSACTION_JOURNAL_VERSION,
        _COMPARE_AND_SWAP_JOURNAL_VERSION,
    }:
        raise AtomicWriteError(f"Invalid atomic transaction journal: {path}")

    compare_and_swap = payload.get("compare_and_swap", False)
    if not isinstance(compare_and_swap, bool):
        raise AtomicWriteError(
            f"Invalid atomic transaction journal compare-and-swap flag: {path}"
        )
    if version == _COMPARE_AND_SWAP_JOURNAL_VERSION and not compare_and_swap:
        raise AtomicWriteError(
            f"Invalid atomic transaction journal compare-and-swap version: {path}"
        )
    if version == _TRANSACTION_JOURNAL_VERSION and compare_and_swap:
        raise AtomicWriteError(
            f"Invalid atomic transaction journal compare-and-swap version: {path}"
        )

    entries = payload.get("files")
    if not isinstance(entries, list):
        raise AtomicWriteError(f"Invalid atomic transaction journal files: {path}")
    if not entries:
        raise AtomicWriteError(f"Invalid atomic transaction journal files: {path}")

    raw_commit_path = payload.get("commit_path")
    raw_commit_digest = payload.get("commit_digest")
    if (raw_commit_path is None) != (raw_commit_digest is None):
        raise AtomicWriteError(
            f"Invalid atomic transaction journal commit metadata: {path}"
        )
    commit_target: Path | None = None
    commit_digest: str | None = None
    if raw_commit_path is not None and raw_commit_digest is not None:
        if not isinstance(raw_commit_path, str) or not raw_commit_path:
            raise AtomicWriteError(
                f"Invalid atomic transaction journal commit metadata: {path}"
            )
        if (
            not isinstance(raw_commit_digest, str)
            or len(raw_commit_digest) != 64
            or any(
                char not in "0123456789abcdef"
                for char in raw_commit_digest.lower()
            )
        ):
            raise AtomicWriteError(
                f"Invalid atomic transaction journal commit metadata: {path}"
            )
        commit_target = _resolved_path(raw_commit_path)
        commit_digest = raw_commit_digest.lower()

    prepared: list[tuple[Path, bytes | None, str | None]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise AtomicWriteError(f"Invalid atomic transaction journal entry: {path}")
        raw_target = entry.get("path")
        if not isinstance(raw_target, str) or not raw_target:
            raise AtomicWriteError(f"Invalid atomic transaction journal target: {path}")
        target = Path(raw_target)
        if scope is not None:
            violation = _transaction_scope_violation(target, scope)
            if violation is not None:
                raise AtomicWriteError(
                    f"Atomic transaction journal target is outside the allowed "
                    f"scope: {target}"
                )
        if allowed is not None and _resolved_path(target) not in allowed:
            raise AtomicWriteError(
                f"Atomic transaction journal contains an unexpected target: {target}"
            )
        previous = entry.get("previous")
        if previous is not None:
            if not isinstance(previous, str):
                raise AtomicWriteError(
                    f"Invalid atomic transaction journal contents: {path}"
                )
            try:
                previous_bytes = base64.b64decode(previous, validate=True)
            except (ValueError, TypeError) as exc:
                raise AtomicWriteError(
                    f"Invalid atomic transaction journal contents: {path}"
                ) from exc
        else:
            previous_bytes = None

        new_digest: str | None = None
        if "new_digest" in entry:
            raw_digest = entry.get("new_digest")
            if (
                not isinstance(raw_digest, str)
                or len(raw_digest) != 64
                or any(char not in "0123456789abcdef" for char in raw_digest.lower())
            ):
                raise AtomicWriteError(
                    f"Invalid atomic transaction journal digest: {path}"
                )
            new_digest = raw_digest.lower()
        prepared.append((target, previous_bytes, new_digest))
        _remove_temporary_siblings(target)

    if commit_target is not None and commit_digest is not None:
        final_target, _final_previous, final_digest = prepared[-1]
        if _resolved_path(final_target) != commit_target:
            raise AtomicWriteError(
                f"Atomic transaction journal commit marker is not the final "
                f"target: {path}"
            )
        if final_digest is None or final_digest != commit_digest:
            raise AtomicWriteError(
                f"Atomic transaction journal commit digest does not match its "
                f"final target: {path}"
            )

    # A journal written by the current transaction format includes the new
    # digest for every target.  If all targets already contain those bytes,
    # the final commit marker was reached and the transaction is complete;
    # retain the published bundle rather than rolling it back merely because
    # the journal could not be unlinked before the process stopped.
    has_all_new_digests = bool(prepared) and all(
        new_digest is not None for _target, _previous, new_digest in prepared
    )
    cas_states: list[tuple[Path, bytes | None, str | None, bool]] | None = None
    if compare_and_swap:
        if not has_all_new_digests:
            raise AtomicWriteError(
                f"Atomic transaction journal is missing compare-and-swap digests: "
                f"{path}"
            )
        cas_states = []
        unauthorized: list[str] = []
        for target, previous, expected_digest in prepared:
            try:
                if target.is_symlink() or getattr(
                    target, "is_junction", lambda: False
                )():
                    unauthorized.append(str(target))
                    continue
                if target.exists() and not target.is_file():
                    unauthorized.append(str(target))
                    continue
                current = target.read_bytes() if target.is_file() else None
            except OSError:
                unauthorized.append(str(target))
                continue
            is_previous = current == previous
            is_new = (
                current is not None
                and expected_digest is not None
                and hashlib.sha256(current).hexdigest() == expected_digest
            )
            if not is_previous and not is_new:
                unauthorized.append(str(target))
                continue
            cas_states.append((target, previous, expected_digest, is_new))
        if unauthorized:
            raise AtomicWriteError(
                f"Atomic transaction recovery refused to overwrite files changed "
                f"outside the transaction: {', '.join(unauthorized)}"
            )

    if has_all_new_digests:
        committed = True
        if cas_states is not None:
            committed = all(is_new for _target, _previous, _digest, is_new in cas_states)
        else:
            for target, _previous, expected_digest in prepared:
                try:
                    current_digest = hashlib.sha256(target.read_bytes()).hexdigest()
                except OSError:
                    committed = False
                    break
                if current_digest != expected_digest:
                    committed = False
                    break
        if committed:
            try:
                path.unlink()
                fsync_parent(path)
            except OSError as exc:
                raise AtomicWriteError(
                    f"Atomic transaction recovery completed but the journal could not be "
                    f"removed: {path}: {exc}"
                ) from exc
            return True

    failures: list[str] = []
    if cas_states is not None:
        for target, previous, _expected_digest, is_new in reversed(cas_states):
            if not is_new:
                continue
            try:
                _restore_previous(target, previous)
            except OSError as exc:
                failures.append(f"{target}: {exc}")
    else:
        for target, previous, _new_digest in reversed(prepared):
            try:
                _restore_previous(target, previous)
            except OSError as exc:
                failures.append(f"{target}: {exc}")
    if failures:
        details = "; ".join(failures)
        raise AtomicWriteError(
            f"Atomic transaction recovery was incomplete for {path}: {details}"
        )

    try:
        path.unlink()
        fsync_parent(path)
    except OSError as exc:
        raise AtomicWriteError(
            f"Atomic transaction recovery completed but the journal could not be "
            f"removed: {path}: {exc}"
        ) from exc
    return True


def _remove_staged_temporary_files(
    staged: Iterable[tuple[Path, Path]],
) -> list[str]:
    """Remove staged temporary payloads and report cleanup failures."""
    failures: list[str] = []
    for _target, temporary_path in staged:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError as exc:
            failures.append(f"{temporary_path}: {exc}")
    return failures


def _remove_created_empty_directories(
    created_directories: Iterable[Path],
) -> tuple[list[str], list[str]]:
    """Remove only empty directories created by a failed transaction.

    Returns ``(failures, retained)``.  A retained directory contains
    third-party content or became link-like; it is never removed recursively.
    """
    failures: list[str] = []
    retained: list[str] = []
    directories = sorted(
        {_resolved_path(path) for path in created_directories},
        key=lambda path: len(path.parts),
        reverse=True,
    )
    for directory in directories:
        if is_link_like(directory):
            retained.append(
                f"{directory}: became link-like and was left untouched"
            )
            continue
        if not directory.exists():
            continue
        if not directory.is_dir():
            failures.append(
                f"{directory}: became a non-directory and was left untouched"
            )
            continue
        try:
            directory.rmdir()
        except OSError as exc:
            try:
                with os.scandir(directory) as entries:
                    has_content = next(entries, None) is not None
            except OSError:
                has_content = True
            if has_content:
                retained.append(
                    f"{directory}: contains third-party content and was left untouched"
                )
            else:
                failures.append(f"{directory}: {exc}")
    return failures, retained


def atomic_write_bytes_files(
    payloads: Mapping[Any, bytes],
    *,
    journal_path: str | Path | None = None,
    allowed_paths: Iterable[str | Path] | None = None,
    journal_metadata: Mapping[str, Any] | None = None,
    expected_contents: Mapping[Any, bytes | None] | None = None,
    allowed_root: str | Path | None = None,
    allowed_name_suffixes: Iterable[str] | None = None,
    write_observer: Callable[[Path, int], None] | None = None,
) -> None:
    """Stage and transactionally replace a group of byte payloads.

    All payloads are serialized/staged before the first live target is
    replaced.  A durable journal records the exact previous bytes captured
    for the transaction, so an interrupted publication can be rolled back to
    the same snapshot that was used for the in-process rollback.  Directories
    created only to hold staged payloads are tracked and removed when a
    rollback leaves them empty.

    When ``expected_contents`` is supplied, every target must still contain
    the recorded bytes (or be absent when the expected value is ``None``)
    before it is replaced.  The check is repeated immediately before each
    replacement.  Rollback refuses to overwrite a third state *observed during
    rollback*; a writer can still change a target after that observation and
    before restoration.  The same uncooperating-writer race remains between
    the final content check and ``os.replace``.

    ``allowed_root`` and ``allowed_name_suffixes`` define an additional
    containment boundary for both publication targets and recovery of an
    interrupted transaction.  When ``allowed_paths`` is also supplied, a
    target must satisfy the exact allowlist and the additional scope.

    Replacements are sequential, not one simultaneous filesystem operation.
    A concurrent reader can therefore observe an intermediate state in which
    only some targets contain their new bytes.  When ``write_observer`` is
    supplied, it is called after each target payload is physically staged;
    this lets current-run accounting include partial work even when a later
    staging or publication step fails.
    """
    journal_target: Path | None = None
    recovery_allowed: tuple[Path, ...] | None = None
    if allowed_paths is not None:
        recovery_allowed = tuple(Path(path) for path in allowed_paths)
    scope = _transaction_scope(allowed_root, allowed_name_suffixes)

    target_paths: dict[tuple[str, ...], Path] = {}
    for raw_target in payloads:
        target_path = Path(raw_target)
        if target_path.is_symlink() or getattr(target_path, "is_junction", lambda: False)():
            raise ValueError(
                "Atomic transaction does not support symlink or junction targets: "
                f"{target_path}"
            )
        portable_key = portable_path_key(_resolved_path(target_path))
        previous_target = target_paths.get(portable_key)
        if previous_target is not None:
            raise ValueError(
                "Atomic transaction contains a duplicate target or portable alias: "
                f"{previous_target} and {target_path}"
            )
        target_paths[portable_key] = target_path

    payload_by_key = {
        portable_path_key(_resolved_path(Path(raw_target))): payload
        for raw_target, payload in payloads.items()
    }

    expected_by_key: dict[tuple[str, ...], tuple[Path, bytes | None]] = {}
    if expected_contents is not None:
        for raw_target, expected in expected_contents.items():
            expected_path = Path(raw_target)
            expected_key = portable_path_key(_resolved_path(expected_path))
            if expected_key in expected_by_key:
                previous_path, _previous = expected_by_key[expected_key]
                raise ValueError(
                    "Atomic transaction contains a duplicate expected target or "
                    f"portable alias: {previous_path} and {expected_path}"
                )
            expected_by_key[expected_key] = (expected_path, expected)
        payload_keys = set(target_paths)
        expected_keys = set(expected_by_key)
        if payload_keys != expected_keys:
            missing = sorted(
                str(target_paths[key]) for key in payload_keys - expected_keys
            )
            extra = sorted(
                str(expected_by_key[key][0]) for key in expected_keys - payload_keys
            )
            expected_details: list[str] = []
            if missing:
                expected_details.append(
                    "missing expected snapshots: " + ", ".join(missing)
                )
            if extra:
                expected_details.append(
                    "unexpected expected snapshots: " + ", ".join(extra)
                )
            raise ValueError(
                "Atomic transaction expected snapshots do not match its targets: "
                + "; ".join(expected_details)
            )

    if journal_path is not None:
        journal_target = Path(journal_path)
        journal_key = portable_path_key(_resolved_path(journal_target))
        if journal_key in target_paths:
            raise ValueError("Transaction journal cannot be a transaction target")
        recover_transaction_journal(
            journal_target,
            allowed_paths=recovery_allowed,
            allowed_root=allowed_root,
            allowed_name_suffixes=allowed_name_suffixes,
        )

    if scope is not None:
        outside_scope = sorted(
            str(path)
            for path in target_paths.values()
            if _transaction_scope_violation(path, scope) is not None
        )
        if outside_scope:
            raise ValueError(
                "Atomic transaction target is outside the allowed scope: "
                + ", ".join(outside_scope)
            )

    if recovery_allowed is not None:
        allowed_targets = {
            _resolved_path(Path(path)) for path in recovery_allowed
        }
        allowed_keys = {
            portable_path_key(path) for path in allowed_targets
        }
        unexpected = sorted(
            str(path)
            for key, path in target_paths.items()
            if _resolved_path(path) not in allowed_targets
            and key not in allowed_keys
        )
        if unexpected:
            raise ValueError(
                "Atomic transaction target is outside the allowed paths: "
                + ", ".join(unexpected)
            )

    if not payloads:
        return

    def _read_snapshot(path: Path) -> bytes | None:
        try:
            if path.is_symlink() or getattr(
                path, "is_junction", lambda: False
            )():
                raise OSError("target became a symbolic link or junction")
            if path.is_file():
                return path.read_bytes()
            if path.exists():
                raise OSError("target is not a regular file")
            return None
        except OSError as exc:
            raise AtomicWriteError(
                f"Could not read atomic transaction target {path}: {exc}"
            ) from exc

    staged: list[tuple[Path, Path]] = []
    created_directories: set[Path] = set()
    backups: dict[Path, bytes | None] = {}
    attempted: list[Path] = []
    journal_created = False
    journal = journal_target

    def _cleanup_failed_preparation(
        exc: BaseException,
    ) -> tuple[list[str], list[str]]:
        temporary_failures = _remove_staged_temporary_files(staged)
        directory_failures, retained = _remove_created_empty_directories(
            created_directories
        )
        for detail in retained:
            exc.add_note(detail)
        return [*temporary_failures, *directory_failures], retained

    try:
        for raw_target, payload in payloads.items():
            path = Path(raw_target)
            key = portable_path_key(_resolved_path(path))
            expected_entry = expected_by_key.get(key)
            if expected_entry is not None:
                expected = expected_entry[1]
                current = _read_snapshot(path)
                if current != expected:
                    raise AtomicWriteError(
                        f"Atomic transaction target changed before publication: "
                        f"{path}"
                    )
                previous = expected
            else:
                previous = _read_snapshot(path)
            backups[path] = previous
            _ensure_parent_directories(path, created_directories)
            temporary_path = _write_temporary_bytes(path, payload)
            staged.append((path, temporary_path))
            if write_observer is not None:
                write_observer(path, len(payload))

        if journal is not None:
            new_digests = {
                Path(target): hashlib.sha256(payload).hexdigest()
                for target, payload in payloads.items()
            }
            _write_transaction_journal(
                journal,
                backups.keys(),
                new_digests=new_digests,
                previous_contents=backups,
                metadata=journal_metadata,
                compare_and_swap=expected_contents is not None,
            )
            journal_created = True
    except BaseException as exc:
        cleanup_failures, retained = _cleanup_failed_preparation(exc)
        if cleanup_failures:
            details = "; ".join(cleanup_failures)
            error = AtomicWriteError(
                "Atomic publication failed "
                f"({exc}) and staging cleanup was incomplete: {details}"
            )
            for detail in retained:
                error.add_note(detail)
            raise error from exc
        raise

    try:
        for target, temporary_path in staged:
            key = portable_path_key(_resolved_path(target))
            expected_entry = expected_by_key.get(key)
            if expected_entry is not None:
                expected = expected_entry[1]
                if _read_snapshot(target) != expected:
                    raise AtomicWriteError(
                        f"Atomic transaction target changed during publication: "
                        f"{target}"
                    )
            attempted.append(target)
            try:
                os.replace(temporary_path, target)
            except OSError:
                previous = backups.get(target)
                current_after_failure: bytes | None | object
                try:
                    current_after_failure = (
                        target.read_bytes() if target.is_file() else None
                    )
                except OSError:
                    current_after_failure = object()
                if current_after_failure == previous:
                    attempted.pop()
                raise
            fsync_parent(target)
    except BaseException as exc:
        rollback_failures: list[str] = []
        for target in reversed(attempted):
            previous = backups.get(target)
            key = portable_path_key(_resolved_path(target))
            new_payload = payload_by_key.get(key)
            try:
                rollback_current = _read_snapshot(target)
                if new_payload is not None and rollback_current != new_payload:
                    rollback_failures.append(
                        f"{target}: changed outside the transaction"
                    )
                    continue
                _restore_previous(target, previous)
            except (AtomicWriteError, OSError) as rollback_exc:
                rollback_failures.append(f"{target}: {rollback_exc}")
        cleanup_failures, retained = _cleanup_failed_preparation(exc)
        rollback_failures.extend(cleanup_failures)
        if rollback_failures:
            details = "; ".join(rollback_failures)
            error = AtomicWriteError(
                "Atomic publication failed "
                f"({exc}) and rollback was incomplete: {details}"
            )
            for detail in retained:
                error.add_note(detail)
            raise error from exc
        if journal_created and journal is not None:
            try:
                journal.unlink(missing_ok=True)
                fsync_parent(journal)
            except OSError as journal_exc:
                exc.add_note(
                    "Atomic transaction journal could not be removed after "
                    f"rollback: {journal}: {journal_exc}"
                )
        raise

    if journal_created and journal is not None:
        try:
            journal.unlink(missing_ok=True)
            fsync_parent(journal)
        except OSError as exc:
            raise AtomicWriteError(
                "Atomic publication completed but the transaction journal "
                f"could not be removed: {journal}: {exc}"
            ) from exc


def atomic_write_json_files(
    payloads: Mapping[Path, Mapping[str, Any]],
    *,
    journal_path: str | Path | None = None,
    allowed_paths: Iterable[str | Path] | None = None,
    journal_metadata: Mapping[str, Any] | None = None,
    expected_contents: Mapping[Path, bytes | None] | None = None,
    write_observer: Callable[[Path, int], None] | None = None,
) -> None:
    """Stage and transactionally replace a group of JSON documents.

    JSON serialization happens before the byte transaction starts, so an
    invalid document cannot leave a partially published bundle.  The final
    entry remains the commit marker for the durable journal.  Replacements are
    sequential, so a concurrent reader can observe intermediate state.

    When ``expected_contents`` is supplied, it must describe the exact
    pre-publication bytes of every JSON target.  Those snapshots are checked
    before staging and again immediately before replacement.  Supplying the
    snapshots lets callers publish data derived from one verified read without
    overwriting a file that changed in the meantime.
    """
    serialized = {
        Path(target): json_payload_bytes(payload)
        for target, payload in payloads.items()
    }
    atomic_write_bytes_files(
        serialized,
        journal_path=journal_path,
        allowed_paths=allowed_paths,
        journal_metadata=journal_metadata,
        expected_contents=expected_contents,
        write_observer=write_observer,
    )


__all__ = [
    "AtomicWriteError",
    "atomic_copy_file",
    "atomic_replace_directory",
    "atomic_write_bytes",
    "atomic_write_bytes_files",
    "atomic_write_json",
    "atomic_write_json_files",
    "atomic_write_text",
    "directory_transaction_journal_path",
    "fsync_parent",
    "is_link_like",
    "json_payload_bytes",
    "json_payload_digest",
    "recover_directory_transaction_journal",
    "recover_orphan_directory_transaction_stages",
    "recover_transaction_journal",
    "remove_path_without_following",
]
