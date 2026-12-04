"""Tests for runtime_export host-side helpers (no Ren'Py runtime needed)."""

from __future__ import annotations

import json
from pathlib import Path

from converter.composite.runtime_export import (
    COMMAND_NAME,
    HOOK_FILENAME,
    HOOK_RPY,
    isolate_archives,
    read_shard_summary,
    remove_hook,
    restore_archives,
    write_hook,
)


def test_hook_template_registers_headless_command() -> None:
    assert "init 999 python hide:" in HOOK_RPY
    assert f'register_command("{COMMAND_NAME}", export_introspect)' in HOOK_RPY
    assert "--out" in HOOK_RPY
    assert "RENPY_EXPORT_SAVEDIR" in HOOK_RPY


def test_write_and_remove_hook(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    hook = write_hook(game)
    assert hook == game / HOOK_FILENAME
    assert hook.read_text(encoding="utf-8").startswith("# Temporary composite-export hook.")
    rpyc = hook.with_suffix(".rpyc")
    rpyc.write_bytes(b"x")
    remove_hook(hook)
    assert not hook.exists()
    assert not rpyc.exists()


def test_remove_hook_ignores_missing(tmp_path: Path) -> None:
    remove_hook(tmp_path / "does_not_exist.rpy")


def test_isolate_and_restore_archives(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    (game / "archive.rpa").write_bytes(b"")
    extracted = game / "archive"
    extracted.mkdir()
    (extracted / "social.rpyc").write_bytes(b"")
    holding = tmp_path / "holding"
    holding.mkdir()

    moved = isolate_archives(game, holding)
    assert len(moved) == 1
    assert not extracted.exists()
    assert (holding / "archive").is_dir()

    restored = restore_archives(moved)
    assert restored == [str(extracted)]
    assert (extracted / "social.rpyc").exists()


def test_isolate_archives_skips_missing_dir(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    (game / "only.rpa").write_bytes(b"")
    holding = tmp_path / "holding"
    holding.mkdir()
    assert isolate_archives(game, holding) == []


def test_read_shard_summary(tmp_path: Path) -> None:
    shard = tmp_path / "introspect.ndjson"
    records = [
        {"type": "meta", "renpy_version": "8.3.2", "screen_width": 1920, "screen_height": 1080},
        {"type": "image_def", "name": "ha", "tag": "ha", "attributes": [], "components": []},
        {"type": "usage", "statement": "show", "name": "ha", "tag": "ha"},
        {"type": "character", "variable": "h", "name": "Hazel"},
        {"type": "error", "where": "image:x", "error": "boom"},
        "not-json",
        "{broken",
    ]
    shard.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    counts, meta, errors = read_shard_summary(shard)
    assert counts == {"meta": 1, "image_def": 1, "usage": 1, "character": 1, "error": 1}
    assert meta is not None and meta["renpy_version"] == "8.3.2"
    assert errors == ["image:x: boom"]


def test_read_shard_summary_missing_file(tmp_path: Path) -> None:
    counts, meta, errors = read_shard_summary(tmp_path / "nope.ndjson")
    assert sum(counts.values()) == 0
    assert meta is None
    assert errors == []
