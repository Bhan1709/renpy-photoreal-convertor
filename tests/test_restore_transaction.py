"""Transactional archive/source restore regressions."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
from pathlib import Path
from types import TracebackType
from typing import Any, ClassVar, Self

import pytest

import converter.restore.restore as restore_module
import converter.utility.atomic as atomic_module
from converter.restore import restore_compose_from_source, restore_rpy_files
from converter.restore.errors import RestoreError
from converter.utility.atomic import (
    AtomicWriteError,
    atomic_replace_directory,
    atomic_write_bytes_files,
    directory_transaction_journal_path,
    recover_directory_transaction_journal,
    recover_transaction_journal,
)
from converter.utility.game_scripts import (
    GAME_SCRIPT_FILE_SUFFIXES,
    GENERATED_DECLARATION_NAME,
    game_script_journal_path,
)
from converter.utility.manifest_bundle import LockRegistry


class _FakeArchive:
    members: ClassVar[dict[str, bytes]] = {}
    read_error: ClassVar[str | None] = None

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def list(self) -> list[str]:
        return list(self.members)

    def read(self, filename: str) -> bytes:
        if self.read_error == filename:
            raise OSError("simulated archive read failure")
        return self.members[filename]

def _install_fake_archive(
    monkeypatch: pytest.MonkeyPatch,
    members: dict[str, bytes],
    *,
    read_error: str | None = None,
) -> None:
    import rpatool.archive

    class FakeArchive(_FakeArchive):
        pass

    FakeArchive.members = members
    FakeArchive.read_error = read_error
    monkeypatch.setattr(rpatool.archive, "RenPyArchive", FakeArchive)

def _write_cas_journal(
    journal: Path,
    entries: list[tuple[Path, bytes | None, bytes]],
) -> None:
    """Write one valid schema-2 journal fixture."""
    files = [
        {
            "path": str(target.resolve()),
            "previous": (
                None
                if previous is None
                else base64.b64encode(previous).decode("ascii")
            ),
            "new_digest": hashlib.sha256(new).hexdigest(),
        }
        for target, previous, new in entries
    ]
    journal.write_text(
        json.dumps(
            {
                "version": 2,
                "compare_and_swap": True,
                "files": files,
            }
        ),
        encoding="utf-8",
    )

def test_archive_restore_publishes_rpy_and_safe_ren_py_as_one_transaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    (game_root / "archive.rpa").write_bytes(b"placeholder")
    script = game_root / "script.rpy"
    script.write_bytes(b"modified-rpy")
    translated = game_root / "labels_ren.py"
    translated.write_bytes(b"modified-ren")
    _install_fake_archive(
        monkeypatch,
        {
            "script.rpy": b"original-rpy",
            "labels_ren.py": b"original-ren",
            "ignored.txt": b"ignored",
        },
    )
    calls: list[dict[str, Any]] = []
    original = restore_module.atomic_write_bytes_files

    def recording_transaction(payloads: Any, **kwargs: Any) -> None:
        calls.append({"payloads": dict(payloads), **kwargs})
        original(payloads, **kwargs)

    monkeypatch.setattr(
        restore_module,
        "atomic_write_bytes_files",
        recording_transaction,
    )

    result = restore_rpy_files(game_root)

    assert result == {
        "labels_ren.py": "restored",
        "script.rpy": "restored",
    }
    assert script.read_bytes() == b"original-rpy"
    assert translated.read_bytes() == b"original-ren"
    assert len(calls) == 1
    call = calls[0]
    assert set(call["payloads"].values()) == {b"original-rpy", b"original-ren"}
    assert call["expected_contents"] == {
        script: b"modified-rpy",
        translated: b"modified-ren",
    }
    assert call["journal_path"] == restore_module.game_script_journal_path(game_root)

def test_archive_restore_recovers_a_partial_prior_transaction_before_snapshotting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    (game_root / "archive.rpa").write_bytes(b"placeholder")
    script = game_root / "script.rpy"
    script.write_bytes(b"partially-published")
    untouched = game_root / "second.rpy"
    untouched.write_bytes(b"second-original")
    journal = restore_module.game_script_journal_path(game_root)
    _write_cas_journal(
        journal,
        [
            (script, b"script-original", b"partially-published"),
            (untouched, b"second-original", b"second-new"),
        ],
    )
    _install_fake_archive(monkeypatch, {"script.rpy": b"archive-final"})

    result = restore_rpy_files(game_root)

    assert result == {"script.rpy": "restored"}
    assert script.read_bytes() == b"archive-final"
    assert untouched.read_bytes() == b"second-original"
    assert not journal.exists()

def test_archive_restore_rejects_a_target_changed_after_the_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    (game_root / "archive.rpa").write_bytes(b"placeholder")
    script = game_root / "script.rpy"
    script.write_bytes(b"modified-rpy")
    _install_fake_archive(monkeypatch, {"script.rpy": b"original-rpy"})
    original_transaction = restore_module.atomic_write_bytes_files

    def change_target_before_publication(
        payloads: Any,
        **kwargs: Any,
    ) -> None:
        script.write_bytes(b"external-edit")
        original_transaction(payloads, **kwargs)

    monkeypatch.setattr(
        restore_module,
        "atomic_write_bytes_files",
        change_target_before_publication,
    )

    with pytest.raises(
        RestoreError,
        match="Could not publish archive restore transaction",
    ):
        restore_rpy_files(game_root)

    assert script.read_bytes() == b"external-edit"
    assert not (game_root / ".compose-game-scripts.journal").exists()

def test_archive_restore_fails_before_publication_when_a_member_cannot_be_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    (game_root / "archive.rpa").write_bytes(b"placeholder")
    first = game_root / "first.rpy"
    second = game_root / "second.rpy"
    first.write_bytes(b"modified-first")
    second.write_bytes(b"modified-second")
    _install_fake_archive(
        monkeypatch,
        {
            "first.rpy": b"original-first",
            "second.rpy": b"original-second",
        },
        read_error="second.rpy",
    )

    with pytest.raises(RestoreError, match="Could not read archived script"):
        restore_rpy_files(game_root)

    assert first.read_bytes() == b"modified-first"
    assert second.read_bytes() == b"modified-second"

def test_archive_restore_failure_removes_only_newly_created_parent_directories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    (game_root / "archive.rpa").write_bytes(b"placeholder")
    preexisting = game_root / "existing"
    preexisting.mkdir()
    _install_fake_archive(
        monkeypatch,
        {
            "existing/first.rpy": b"first",
            "new/second.rpy": b"second",
        },
    )
    original_replace = os.replace

    def fail_second_publication(source: str | Path, destination: str | Path) -> None:
        if Path(destination) == game_root / "new" / "second.rpy":
            raise OSError("simulated second archive restore write failure")
        original_replace(source, destination)

    monkeypatch.setattr(atomic_module.os, "replace", fail_second_publication)

    with pytest.raises(
        RestoreError,
        match="Could not publish archive restore transaction",
    ):
        restore_rpy_files(game_root)

    assert preexisting.is_dir()
    assert not (game_root / "new").exists()
    assert not (game_root / "existing" / "first.rpy").exists()
    assert not (game_root / "new" / "second.rpy").exists()
    assert not (game_root / ".compose-game-scripts.journal").exists()
    assert not list(game_root.rglob("*.tmp"))

def test_archive_restore_rejects_unsafe_ren_py_member_before_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    (game_root / "archive.rpa").write_bytes(b"placeholder")
    safe = game_root / "safe.rpy"
    safe.write_bytes(b"modified-safe")
    _install_fake_archive(
        monkeypatch,
        {
            "safe.rpy": b"original-safe",
            "../outside_ren.py": b"outside",
        },
    )

    with pytest.raises(RestoreError, match="Unsafe archive script path"):
        restore_rpy_files(game_root)

    assert safe.read_bytes() == b"modified-safe"

def test_archive_transaction_recovery_allows_a_selected_missing_target(
    tmp_path: Path,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    target = game_root / "nested" / "missing.rpy"
    target.parent.mkdir()
    journal = game_script_journal_path(game_root)
    journal.write_text(
        json.dumps(
            {
                "version": 2,
                "compare_and_swap": True,
                "files": [
                    {
                        "path": str(target.resolve()),
                        "previous": None,
                        "new_digest": hashlib.sha256(b"restored").hexdigest(),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    allowed_paths = restore_module.game_script_transaction_paths(game_root)

    assert target in allowed_paths
    assert recover_transaction_journal(journal, allowed_paths=allowed_paths)
    assert not target.exists()
    assert not journal.exists()

def test_archive_transaction_recovery_rejects_an_unsafe_missing_target(
    tmp_path: Path,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    outside = tmp_path / "outside.rpy"
    journal = game_script_journal_path(game_root)
    journal.write_text(
        json.dumps(
            {
                "version": 2,
                "compare_and_swap": True,
                "files": [
                    {
                        "path": str(outside.resolve()),
                        "previous": None,
                        "new_digest": hashlib.sha256(b"restored").hexdigest(),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    allowed_paths = restore_module.game_script_transaction_paths(game_root)

    assert outside not in allowed_paths
    with pytest.raises(AtomicWriteError, match="unexpected target"):
        recover_transaction_journal(journal, allowed_paths=allowed_paths)
    assert not outside.exists()
    assert journal.exists()

def test_archive_restore_recovers_a_prior_transaction_for_a_missing_selected_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    (game_root / "archive.rpa").write_bytes(b"placeholder")
    target = game_root / "nested" / "missing.rpy"
    journal = game_script_journal_path(game_root)
    _write_cas_journal(journal, [(target, None, b"interrupted-new")])
    _install_fake_archive(monkeypatch, {"nested/missing.rpy": b"archive-final"})

    result = restore_rpy_files(game_root)

    assert result == {"nested/missing.rpy": "restored"}
    assert target.read_bytes() == b"archive-final"
    assert not journal.exists()

@pytest.mark.parametrize(
    ("inside_game_root", "target_name", "allowed_name", "error_match"),
    [
        (True, "missing.rpy", "other.rpy", "unexpected target"),
        (True, "ordinary.py", "ordinary.py", "outside the allowed scope"),
        (False, "outside.rpy", "outside.rpy", "outside the allowed scope"),
    ],
    ids=["unlisted-target", "ordinary-python", "outside-root"],
)
def test_archive_transaction_recovery_rejects_forbidden_target(
    tmp_path: Path,
    inside_game_root: bool,
    target_name: str,
    allowed_name: str,
    error_match: str,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    scope = game_root if inside_game_root else tmp_path
    target = scope / target_name
    allowed_path = scope / allowed_name
    journal = game_script_journal_path(game_root)
    _write_cas_journal(journal, [(target, None, b"restored")])

    with pytest.raises(AtomicWriteError, match=error_match):
        recover_transaction_journal(
            journal,
            allowed_paths=(allowed_path,),
            allowed_root=game_root,
            allowed_name_suffixes=GAME_SCRIPT_FILE_SUFFIXES,
        )

    assert not target.exists()
    assert journal.exists()



def test_atomic_byte_transaction_threads_the_game_script_recovery_scope(
    tmp_path: Path,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    target = game_root / "missing.rpy"
    journal = game_script_journal_path(game_root)
    _write_cas_journal(journal, [(target, None, b"interrupted-new")])

    atomic_write_bytes_files(
        {target: b"final"},
        journal_path=journal,
        allowed_paths=(target,),
        allowed_root=game_root,
        allowed_name_suffixes=GAME_SCRIPT_FILE_SUFFIXES,
    )

    assert target.read_bytes() == b"final"
    assert not journal.exists()

def test_archive_restore_rejects_duplicate_paths_exposed_by_the_archive_api(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rpatool.archive

    game_root = tmp_path / "game"
    game_root.mkdir()
    (game_root / "archive.rpa").write_bytes(b"placeholder")
    script = game_root / "script.rpy"
    script.write_bytes(b"live")

    class DuplicateArchive:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def list(self) -> list[str]:
            return ["script.rpy", "script.rpy"]

        def read(self, _filename: str) -> bytes:
            return b"archived"

    monkeypatch.setattr(rpatool.archive, "RenPyArchive", DuplicateArchive)

    with pytest.raises(RestoreError, match="duplicate restore script path"):
        restore_rpy_files(game_root)

    assert script.read_bytes() == b"live"

def test_archive_restore_rejects_a_link_like_intermediate_parent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    (game_root / "archive.rpa").write_bytes(b"placeholder")
    nested = game_root / "nested"
    nested.mkdir()
    outside = tmp_path / "outside.rpy"
    outside.write_bytes(b"outside")
    original_is_junction = Path.is_junction

    def fake_is_junction(self: Path) -> bool:
        if self == nested:
            return True
        return original_is_junction(self)

    monkeypatch.setattr(Path, "is_junction", fake_is_junction)
    _install_fake_archive(monkeypatch, {"nested/script.rpy": b"overwritten"})

    with pytest.raises(RestoreError, match="symlink or junction"):
        restore_rpy_files(game_root)

    assert outside.read_bytes() == b"outside"
    assert not (nested / "script.rpy").exists()

def test_archive_restore_uses_the_supplied_lock_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    (game_root / "archive.rpa").write_bytes(b"placeholder")
    _install_fake_archive(monkeypatch, {"script.rpy": b"original"})
    registry = LockRegistry()
    observed: list[LockRegistry | None] = []

    original_lock = restore_module.game_script_lock

    def recording_lock(*_args: Any, **kwargs: Any) -> Any:
        observed.append(kwargs.get("lock_registry"))
        return original_lock(*_args, **kwargs)

    monkeypatch.setattr(restore_module, "game_script_lock", recording_lock)

    restore_rpy_files(game_root, lock_registry=registry)

    assert observed == [registry]

def _write_source_config(
    tmp_path: Path,
    *,
    source_game: Path,
    live_game: Path,
) -> Path:
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "source_path": str(source_game.parent),
                "game_folder": str(live_game),
            }
        ),
        encoding="utf-8",
    )
    return config_path

def _write_directory_transaction_journal(
    target: Path,
    stage: Path,
    backup: Path,
    *,
    state: str,
    transaction_id: str,
) -> Path:
    """Write one valid directory-replacement journal fixture."""
    journal = directory_transaction_journal_path(target)
    journal.write_text(
        json.dumps(
            {
                "version": 1,
                "kind": "directory-replacement",
                "state": state,
                "transaction_id": transaction_id,
                "target": str(target.resolve()),
                "staged": str(stage.resolve()),
                "backup": str(backup.resolve()),
                "target_existed": True,
                "marker": ".converter-directory-transaction",
            }
        ),
        encoding="utf-8",
    )
    return journal

def test_source_restore_preserves_live_composites_and_removes_declaration(
    tmp_path: Path,
) -> None:
    source_parent = tmp_path / "source"
    source_game = source_parent / "game"
    source_game.mkdir(parents=True)
    (source_game / "script.rpy").write_text("original\n", encoding="utf-8")
    (source_game / "composites").mkdir()
    (source_game / "composites" / "source.png").write_bytes(b"source")

    live_parent = tmp_path / "live"
    live_game = live_parent / "game"
    live_game.mkdir(parents=True)
    (live_game / "script.rpy").write_text("modified\n", encoding="utf-8")
    (live_game / "composites").mkdir()
    (live_game / "composites" / "generated.png").write_bytes(b"generated")
    (live_game / GENERATED_DECLARATION_NAME).write_text(
        "image generated = 'x.png'\n",
        encoding="utf-8",
    )
    config_path = _write_source_config(
        tmp_path,
        source_game=source_game,
        live_game=live_game,
    )

    result = restore_compose_from_source(
        config_path,
        allowed_live_root=live_parent,
        allowed_source_root=source_parent,
    )

    assert (live_game / "script.rpy").read_text(encoding="utf-8") == "original\n"
    assert (live_game / "composites" / "generated.png").read_bytes() == b"generated"
    assert not (live_game / "composites" / "source.png").exists()
    assert not (live_game / GENERATED_DECLARATION_NAME).exists()
    assert result[str(live_game / "script.rpy")] == "restored"
    assert result[str(live_game / GENERATED_DECLARATION_NAME)] == "removed"

def test_source_restore_rejects_a_nested_symlink_without_copying_through_it(
    tmp_path: Path,
) -> None:
    source_parent = tmp_path / "source"
    source_game = source_parent / "game"
    source_game.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    nested = source_game / "nested"
    nested.mkdir()
    link = nested / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation is not available on this platform")

    live_parent = tmp_path / "live"
    live_game = live_parent / "game"
    live_game.mkdir(parents=True)
    (live_game / "script.rpy").write_text("live\n", encoding="utf-8")
    config_path = _write_source_config(
        tmp_path,
        source_game=source_game,
        live_game=live_game,
    )

    with pytest.raises(RestoreError, match="symlink or junction"):
        restore_compose_from_source(
            config_path,
            allowed_live_root=live_parent,
            allowed_source_root=source_parent,
        )

    assert (live_game / "script.rpy").read_text(encoding="utf-8") == "live\n"
    assert (outside / "secret.txt").read_text(encoding="utf-8") == "secret"

def test_source_restore_rejects_a_nested_windows_junction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_parent = tmp_path / "source"
    source_game = source_parent / "game"
    source_game.mkdir(parents=True)
    nested = source_game / "nested"
    nested.mkdir()
    (nested / "junction").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    original_is_junction = Path.is_junction

    def fake_is_junction(self: Path) -> bool:
        if self == nested / "junction":
            return True
        return original_is_junction(self)

    monkeypatch.setattr(Path, "is_junction", fake_is_junction)
    live_parent = tmp_path / "live"
    live_game = live_parent / "game"
    live_game.mkdir(parents=True)
    (live_game / "script.rpy").write_text("live\n", encoding="utf-8")
    config_path = _write_source_config(
        tmp_path,
        source_game=source_game,
        live_game=live_game,
    )

    with pytest.raises(RestoreError, match="symlink or junction"):
        restore_compose_from_source(
            config_path,
            allowed_live_root=live_parent,
            allowed_source_root=source_parent,
        )

    assert (live_game / "script.rpy").read_text(encoding="utf-8") == "live\n"

def test_source_restore_rejects_a_nested_link_in_the_live_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_parent = tmp_path / "source"
    source_game = source_parent / "game"
    source_game.mkdir(parents=True)
    (source_game / "script.rpy").write_text("source\n", encoding="utf-8")

    live_parent = tmp_path / "live"
    live_game = live_parent / "game"
    nested = live_game / "nested"
    nested.mkdir(parents=True)
    (nested / "live.rpy").write_text("live\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    linked = nested / "linked"
    linked.mkdir()
    original_is_junction = Path.is_junction

    def fake_is_junction(self: Path) -> bool:
        if self == linked:
            return True
        return original_is_junction(self)

    monkeypatch.setattr(Path, "is_junction", fake_is_junction)
    config_path = _write_source_config(
        tmp_path,
        source_game=source_game,
        live_game=live_game,
    )

    with pytest.raises(RestoreError, match="symlink or junction"):
        restore_compose_from_source(
            config_path,
            allowed_live_root=live_parent,
            allowed_source_root=source_parent,
        )

    assert (nested / "live.rpy").read_text(encoding="utf-8") == "live\n"
    assert (outside / "secret.txt").read_text(encoding="utf-8") == "secret"

def test_source_restore_copy_failure_leaves_the_live_tree_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_parent = tmp_path / "source"
    source_game = source_parent / "game"
    source_game.mkdir(parents=True)
    (source_game / "first.rpy").write_text("new-first\n", encoding="utf-8")
    (source_game / "second.rpy").write_text("new-second\n", encoding="utf-8")

    live_parent = tmp_path / "live"
    live_game = live_parent / "game"
    live_game.mkdir(parents=True)
    (live_game / "first.rpy").write_text("old-first\n", encoding="utf-8")
    (live_game / "second.rpy").write_text("old-second\n", encoding="utf-8")
    config_path = _write_source_config(
        tmp_path,
        source_game=source_game,
        live_game=live_game,
    )

    original_copy = restore_module._copy_file_without_links

    def fail_second(source: Path, target: Path) -> None:
        if source.name == "second.rpy":
            raise RestoreError("simulated staged copy failure")
        original_copy(source, target)

    monkeypatch.setattr(restore_module, "_copy_file_without_links", fail_second)

    with pytest.raises(RestoreError, match="simulated staged copy failure"):
        restore_compose_from_source(
            config_path,
            allowed_live_root=live_parent,
            allowed_source_root=source_parent,
        )

    assert (live_game / "first.rpy").read_text(encoding="utf-8") == "old-first\n"
    assert (live_game / "second.rpy").read_text(encoding="utf-8") == "old-second\n"
    assert not list(live_parent.glob(".game.restore-stage-*"))

def test_source_restore_scavenges_only_validated_orphan_stages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_parent = tmp_path / "source"
    source_game = source_parent / "game"
    source_game.mkdir(parents=True)
    (source_game / "script.rpy").write_text("source\n", encoding="utf-8")

    live_parent = tmp_path / "live"
    live_game = live_parent / "game"
    live_game.mkdir(parents=True)
    (live_game / "script.rpy").write_text("live\n", encoding="utf-8")

    orphan = live_parent / ".game.restore-stage-orphan"
    orphan.mkdir()
    (orphan / "partial.txt").write_text("partial", encoding="utf-8")
    unrelated = live_parent / ".other.restore-stage-keep"
    unrelated.mkdir()
    (unrelated / "keep.txt").write_text("keep", encoding="utf-8")
    link_like = live_parent / ".game.restore-stage-link-like"
    link_like.mkdir()
    (link_like / "keep.txt").write_text("keep", encoding="utf-8")
    original_is_junction = Path.is_junction

    def fake_is_junction(self: Path) -> bool:
        if self == link_like:
            return True
        return original_is_junction(self)

    monkeypatch.setattr(Path, "is_junction", fake_is_junction)
    config_path = _write_source_config(
        tmp_path,
        source_game=source_game,
        live_game=live_game,
    )

    restore_compose_from_source(
        config_path,
        allowed_live_root=live_parent,
        allowed_source_root=source_parent,
    )

    assert not orphan.exists()
    assert (unrelated / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert (link_like / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert [path.name for path in live_parent.glob(".game.restore-stage-*")] == [
        link_like.name
    ]
    assert not list(live_parent.glob(".game.restore-backup-*"))
    assert not directory_transaction_journal_path(live_game).exists()
    assert not (live_game / ".converter-directory-transaction").exists()
    assert not list(live_game.rglob("*.tmp"))

def test_source_restore_surfaces_a_staging_cleanup_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_parent = tmp_path / "source"
    source_game = source_parent / "game"
    source_game.mkdir(parents=True)
    (source_game / "script.rpy").write_text("source\n", encoding="utf-8")

    live_parent = tmp_path / "live"
    live_game = live_parent / "game"
    live_game.mkdir(parents=True)
    (live_game / "script.rpy").write_text("live\n", encoding="utf-8")
    config_path = _write_source_config(
        tmp_path,
        source_game=source_game,
        live_game=live_game,
    )

    def fail_copy(source: Path, target: Path) -> None:
        raise RestoreError("simulated staged copy failure")

    def fail_cleanup(path: Path) -> None:
        raise OSError("simulated cleanup failure")

    monkeypatch.setattr(restore_module, "_copy_file_without_links", fail_copy)
    monkeypatch.setattr(restore_module, "_remove_staged_tree", fail_cleanup)

    with pytest.raises(
        RestoreError,
        match="Could not clean the staged source restore tree",
    ):
        restore_compose_from_source(
            config_path,
            allowed_live_root=live_parent,
            allowed_source_root=source_parent,
        )

    assert (live_game / "script.rpy").read_text(encoding="utf-8") == "live\n"

def test_source_restore_publication_failure_leaves_the_live_tree_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_parent = tmp_path / "source"
    source_game = source_parent / "game"
    source_game.mkdir(parents=True)
    (source_game / "script.rpy").write_text("new\n", encoding="utf-8")

    live_parent = tmp_path / "live"
    live_game = live_parent / "game"
    live_game.mkdir(parents=True)
    (live_game / "script.rpy").write_text("old\n", encoding="utf-8")
    config_path = _write_source_config(
        tmp_path,
        source_game=source_game,
        live_game=live_game,
    )

    def fail_publication(*_args: Any, **_kwargs: Any) -> None:
        raise AtomicWriteError("simulated directory publication failure")

    monkeypatch.setattr(restore_module, "atomic_replace_directory", fail_publication)

    with pytest.raises(
        RestoreError,
        match="Could not publish source game restore transaction",
    ):
        restore_compose_from_source(
            config_path,
            allowed_live_root=live_parent,
            allowed_source_root=source_parent,
        )

    assert (live_game / "script.rpy").read_text(encoding="utf-8") == "old\n"
    assert not list(live_parent.glob(".game.restore-stage-*"))
    assert not directory_transaction_journal_path(live_game).exists()

def test_source_restore_recovers_a_prepared_directory_transaction_end_to_end(
    tmp_path: Path,
) -> None:
    source_parent = tmp_path / "source"
    source_game = source_parent / "game"
    source_game.mkdir(parents=True)
    (source_game / "script.rpy").write_text("source\n", encoding="utf-8")

    live_parent = tmp_path / "live"
    live_game = live_parent / "game"
    transaction_id = "1" * 32
    backup = live_parent / f".game.restore-backup-{transaction_id}"
    backup.mkdir(parents=True)
    (backup / "script.rpy").write_text("old\n", encoding="utf-8")
    stage = live_parent / ".game.restore-stage-prepared"
    stage.mkdir()
    (stage / "partial.rpy").write_text("partial\n", encoding="utf-8")
    journal = _write_directory_transaction_journal(
        live_game,
        stage,
        backup,
        state="prepared",
        transaction_id=transaction_id,
    )
    config_path = _write_source_config(
        tmp_path,
        source_game=source_game,
        live_game=live_game,
    )

    restore_compose_from_source(
        config_path,
        allowed_live_root=live_parent,
        allowed_source_root=source_parent,
    )

    assert (live_game / "script.rpy").read_text(encoding="utf-8") == "source\n"
    assert not (live_game / "partial.rpy").exists()
    assert not stage.exists()
    assert not backup.exists()
    assert not journal.exists()
    assert not list(live_parent.glob(".game.restore-stage-*"))
    assert not list(live_parent.glob(".game.restore-backup-*"))

def test_source_restore_recovers_a_published_directory_transaction_end_to_end(
    tmp_path: Path,
) -> None:
    source_parent = tmp_path / "source"
    source_game = source_parent / "game"
    source_game.mkdir(parents=True)
    (source_game / "script.rpy").write_text("source\n", encoding="utf-8")

    live_parent = tmp_path / "live"
    live_game = live_parent / "game"
    live_game.mkdir(parents=True)
    (live_game / "published.txt").write_text("published\n", encoding="utf-8")
    transaction_id = "2" * 32
    marker = live_game / ".converter-directory-transaction"
    marker.write_text(transaction_id, encoding="ascii")
    backup = live_parent / f".game.restore-backup-{transaction_id}"
    backup.mkdir()
    (backup / "script.rpy").write_text("old\n", encoding="utf-8")
    stage = live_parent / ".game.restore-stage-published"
    stage.mkdir()
    (stage / "partial.rpy").write_text("partial\n", encoding="utf-8")
    journal = _write_directory_transaction_journal(
        live_game,
        stage,
        backup,
        state="published",
        transaction_id=transaction_id,
    )
    config_path = _write_source_config(
        tmp_path,
        source_game=source_game,
        live_game=live_game,
    )

    restore_compose_from_source(
        config_path,
        allowed_live_root=live_parent,
        allowed_source_root=source_parent,
    )

    assert (live_game / "script.rpy").read_text(encoding="utf-8") == "source\n"
    assert (live_game / "published.txt").read_text(encoding="utf-8") == "published\n"
    assert not marker.exists()
    assert not stage.exists()
    assert not backup.exists()
    assert not journal.exists()
    assert not list(live_parent.glob(".game.restore-stage-*"))
    assert not list(live_parent.glob(".game.restore-backup-*"))

def test_directory_transaction_rolls_back_when_stage_publication_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "game"
    target.mkdir()
    (target / "old.txt").write_text("old", encoding="utf-8")
    stage = tmp_path / ".game.restore-stage-test"
    stage.mkdir()
    (stage / "new.txt").write_text("new", encoding="utf-8")
    original_replace = os.replace

    def fail_stage_publish(source: str | Path, destination: str | Path) -> None:
        if Path(source) == stage and Path(destination) == target:
            raise OSError("simulated stage publication failure")
        original_replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_stage_publish)

    with pytest.raises(AtomicWriteError, match="rolled back"):
        atomic_replace_directory(stage, target)

    assert (target / "old.txt").read_text(encoding="utf-8") == "old"
    assert not (target / "new.txt").exists()
    assert not directory_transaction_journal_path(target).exists()

def test_directory_transaction_recovery_restores_the_original_tree(
    tmp_path: Path,
) -> None:
    target = tmp_path / "game"
    target.mkdir()
    (target / "old.txt").write_text("old", encoding="utf-8")
    stage = tmp_path / ".game.restore-stage-test"
    stage.mkdir()
    (stage / "new.txt").write_text("new", encoding="utf-8")
    journal = directory_transaction_journal_path(target)

    transaction_id = "a" * 32
    backup = tmp_path / f".game.restore-backup-{transaction_id}"
    journal.write_text(
        json.dumps(
            {
                "version": 1,
                "kind": "directory-replacement",
                "state": "prepared",
                "transaction_id": transaction_id,
                "target": str(target.resolve()),
                "staged": str(stage.resolve()),
                "backup": str(backup.resolve()),
                "target_existed": True,
                "marker": ".converter-directory-transaction",
            }
        ),
        encoding="utf-8",
    )

    assert recover_directory_transaction_journal(journal, target)
    assert (target / "old.txt").read_text(encoding="utf-8") == "old"
    assert not journal.exists()

def test_directory_transaction_recovery_rolls_back_a_published_stage(
    tmp_path: Path,
) -> None:
    target = tmp_path / "game"
    target.mkdir()
    (target / "new.txt").write_text("new", encoding="utf-8")
    transaction_id = "b" * 32
    (target / ".converter-directory-transaction").write_text(
        transaction_id,
        encoding="ascii",
    )

    backup = tmp_path / f".game.restore-backup-{transaction_id}"
    backup.mkdir()
    (backup / "old.txt").write_text("old", encoding="utf-8")
    stage = tmp_path / ".game.restore-stage-test"
    journal = directory_transaction_journal_path(target)
    journal.write_text(
        json.dumps(
            {
                "version": 1,
                "kind": "directory-replacement",
                "state": "prepared",
                "transaction_id": transaction_id,
                "target": str(target.resolve()),
                "staged": str(stage.resolve()),
                "backup": str(backup.resolve()),
                "target_existed": True,
                "marker": ".converter-directory-transaction",
            }
        ),
        encoding="utf-8",
    )

    assert recover_directory_transaction_journal(journal, target)
    assert (target / "old.txt").read_text(encoding="utf-8") == "old"
    assert not (target / "new.txt").exists()
    assert not backup.exists()
    assert not journal.exists()

def test_directory_transaction_recovery_finishes_a_committed_publication(
    tmp_path: Path,
) -> None:
    target = tmp_path / "game"
    target.mkdir()
    (target / "new.txt").write_text("new", encoding="utf-8")
    transaction_id = "c" * 32
    marker = target / ".converter-directory-transaction"
    marker.write_text(transaction_id, encoding="ascii")

    backup = tmp_path / f".game.restore-backup-{transaction_id}"
    backup.mkdir()
    (backup / "old.txt").write_text("old", encoding="utf-8")
    stage = tmp_path / ".game.restore-stage-test"
    journal = directory_transaction_journal_path(target)
    journal.write_text(
        json.dumps(
            {
                "version": 1,
                "kind": "directory-replacement",
                "state": "published",
                "transaction_id": transaction_id,
                "target": str(target.resolve()),
                "staged": str(stage.resolve()),
                "backup": str(backup.resolve()),
                "target_existed": True,
                "marker": ".converter-directory-transaction",
            }
        ),
        encoding="utf-8",
    )

    assert recover_directory_transaction_journal(journal, target)
    assert (target / "new.txt").read_text(encoding="utf-8") == "new"
    assert not marker.exists()
    assert not backup.exists()
    assert not journal.exists()

class legacy__FakeArchive:
    """Minimal in-memory Ren'Py archive used by restore regressions."""

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        self.members: dict[str, bytes] = {}

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        return None

    def list(self) -> list[str]:
        return list(self.members)

    def read(self, filename: str) -> bytes:
        return self.members[filename]

def legacy__install_fake_archive(
    monkeypatch: pytest.MonkeyPatch,
    members: dict[str, bytes],
) -> legacy__FakeArchive:
    import rpatool.archive

    archive = legacy__FakeArchive()
    archive.members.update(members)
    monkeypatch.setattr(
        rpatool.archive,
        "RenPyArchive",
        lambda *_args, **_kwargs: archive,
    )
    return archive

def _source_config(
    tmp_path: Path,
    *,
    source_game: Path,
    live_root: Path,
) -> Path:
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "source_path": str(source_game.parent),
                "game_folder": str(live_root),
            }
        ),
        encoding="utf-8",
    )
    return config_path

def test_archive_restore_restores_safe_ren_py_modules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    game_root = tmp_path / "game"
    game_root.mkdir()
    (game_root / "archive.rpa").write_bytes(b"placeholder")
    translation = game_root / "translations" / "labels_ren.py"
    translation.parent.mkdir()
    translation.write_bytes(b"modified translation")
    ordinary = game_root / "ordinary.py"
    ordinary.write_bytes(b"not a Ren'Py translation")
    legacy__install_fake_archive(
        monkeypatch,
        {
            "translations/labels_ren.py": b"archive translation",
            "ordinary.py": b"must not be restored",
        },
    )

    result = restore_rpy_files(game_root)

    assert translation.read_bytes() == b"archive translation"
    assert ordinary.read_bytes() == b"not a Ren'Py translation"
    assert result == {"translations/labels_ren.py": "restored"}

def test_source_restore_publishes_nested_files_and_keeps_composites(
    tmp_path: Path,
) -> None:
    source_game = tmp_path / "source" / "game"
    live_root = tmp_path / "live" / "game"
    nested = source_game / "nested" / "deep"
    nested.mkdir(parents=True)
    (nested / "scene.rpy").write_bytes(b"source nested")
    live_root.mkdir(parents=True)
    live_nested = live_root / "nested" / "deep"
    live_nested.mkdir(parents=True)
    (live_nested / "scene.rpy").write_bytes(b"modified nested")
    (live_root / "live-only.txt").write_bytes(b"preserve live-only")
    composite = live_root / "composites" / "static" / "bg" / "home.png"
    composite.parent.mkdir(parents=True)
    composite.write_bytes(b"composite output")
    declaration = live_root / GENERATED_DECLARATION_NAME
    declaration.write_bytes(b"generated declaration")
    config_path = _source_config(
        tmp_path,
        source_game=source_game,
        live_root=live_root,
    )

    result = restore_compose_from_source(
        config_path,
        allowed_live_root=tmp_path / "live",
        allowed_source_root=tmp_path / "source",
    )

    assert (live_nested / "scene.rpy").read_bytes() == b"source nested"
    assert (live_root / "live-only.txt").read_bytes() == b"preserve live-only"
    assert composite.read_bytes() == b"composite output"
    assert not declaration.exists()
    assert result[str(declaration)] == "removed"
    assert result[str(live_root / "nested")] == "restored"

def test_source_restore_dry_run_keeps_the_generated_declaration(
    tmp_path: Path,
) -> None:
    source_game = tmp_path / "source" / "game"
    live_root = tmp_path / "live" / "game"
    source_game.mkdir(parents=True)
    (source_game / "script.rpy").write_bytes(b"source")
    live_root.mkdir(parents=True)
    (live_root / "script.rpy").write_bytes(b"modified")
    declaration = live_root / GENERATED_DECLARATION_NAME
    declaration.write_bytes(b"generated declaration")
    config_path = _source_config(
        tmp_path,
        source_game=source_game,
        live_root=live_root,
    )

    result = restore_compose_from_source(
        config_path,
        allowed_live_root=tmp_path / "live",
        allowed_source_root=tmp_path / "source",
        dry_run=True,
    )

    assert declaration.read_bytes() == b"generated declaration"
    assert (live_root / "script.rpy").read_bytes() == b"modified"
    assert result[str(declaration)] == "would_remove"

def test_source_restore_rejects_a_windows_junction(
    tmp_path: Path,
) -> None:
    if os.name != "nt":
        pytest.skip("Windows junction creation is not available on this platform")
    source_game = tmp_path / "source" / "game"
    live_root = tmp_path / "live" / "game"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "asset.txt").write_bytes(b"outside")
    source_game.mkdir(parents=True)
    junction = source_game / "linked"
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
        capture_output=True,
        check=False,
        text=True,
    )
    if result.returncode != 0:
        pytest.skip("Windows junction creation is not available")
    live_root.mkdir(parents=True)
    config_path = _source_config(
        tmp_path,
        source_game=source_game,
        live_root=live_root,
    )

    try:
        with pytest.raises(RestoreError, match="symlink or junction"):
            restore_compose_from_source(
                config_path,
                allowed_live_root=tmp_path / "live",
                allowed_source_root=tmp_path / "source",
            )
    finally:
        # Remove the reparse point without traversing the linked directory.
        if junction.exists():
            junction.rmdir()
