"""Constants shared across the decompile subpackage."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

ROOT = Path("src")
RENPY_GAMES = ROOT / "renpy_game"
GAME_FOLDER = RENPY_GAMES / "game"
CONFIG_PATH = ROOT / "converter" / "config.json"

# File kinds we consolidate when staging a game.
COPY_EXTENSIONS: frozenset[str] = frozenset({".rpa", ".rpyc", ".rpymc", ".rpy"})
COPY_FILENAMES: frozenset[str] = frozenset({"_ren.py"})

# Image file extensions we care about for category classification.
IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".webp", ".avif", ".jpeg", ".jpg"}
)

# Ren'Py folder name patterns per image category (matched case-insensitively).
# "images" is deliberately omitted: it is ambiguous (used for both char and
# scene) so it is safer to fall back to mode-based classification when only
# "images" exists.
CATEGORY_FOLDER_PATTERNS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "bg": frozenset({"bgs", "bg", "background", "backgrounds"}),
        "gui": frozenset({"gui", "ui", "interface"}),
        "char": frozenset({"chars", "char", "character", "characters"}),
        "scene": frozenset({"scene", "scenes", "xxx"}),
    }
)
