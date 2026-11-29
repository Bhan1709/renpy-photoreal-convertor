"""Canonical recipe identity, declaration generation, and manifest building."""

from __future__ import annotations

from .build import (
    build_recipe_records,
    generated_declaration_text,
    rendered_declaration_text,
)
from .normalize import (
    declaration_name_for,
    generated_image_relative,
    normalize_layers,
    recipe_id_for,
    source_folder_for,
)

__all__ = [
    "build_recipe_records",
    "declaration_name_for",
    "generated_declaration_text",
    "generated_image_relative",
    "normalize_layers",
    "recipe_id_for",
    "rendered_declaration_text",
    "source_folder_for",
]
