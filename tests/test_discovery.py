"""Game-folder discovery regressions."""

from __future__ import annotations

from contextvars import Context
from pathlib import Path

from converter.decompile.discovery import (
    find_game_folder,
    get_game_folder_rel_path,
    set_game_folder_rel_path,
)


def test_find_game_folder_excludes_descendants_of_staged_destination(
    tmp_path: Path,
) -> None:
    staged = tmp_path / "staged"
    nested_source = staged / "Nested" / "game"
    nested_source.mkdir(parents=True)

    result = find_game_folder(tmp_path, exclude=staged)

    assert result is None

def test_find_game_folder_excludes_requested_staged_destination(tmp_path: Path) -> None:
    staged = tmp_path / "game"
    source = tmp_path / "ZSource" / "game"
    staged.mkdir(parents=True)
    source.mkdir(parents=True)

    result = find_game_folder(tmp_path, exclude=staged)

    assert result == source

def test_game_folder_path_cache_is_isolated_between_contexts() -> None:
    first_context = Context()
    second_context = Context()

    first_context.run(set_game_folder_rel_path, Path("first/game"))
    second_context.run(set_game_folder_rel_path, Path("second/game"))

    assert first_context.run(get_game_folder_rel_path) == Path("first/game")
    assert second_context.run(get_game_folder_rel_path) == Path("second/game")


# --- basic discovery baseline ---
def test_discovery_finds_a_game_folder(tmp_path: Path) -> None:
    game_folder = tmp_path / "Example" / "game"
    game_folder.mkdir(parents=True)

    result = find_game_folder(tmp_path)

    assert result == game_folder
