"""Shared utility modules for the converter subpackage.

Provides tqdm-based progress reporting reused across the subpackage and
shared live-path containment validation.
"""

from __future__ import annotations

from tqdm.rich import tqdm  # type: ignore[import-untyped]

from .immutability import (
    JsonScalar,
    JsonValue,
    freeze_json,
    freeze_mapping,
    thaw_json,
)
from .safe_paths import (
    UnsafePathError,
    resolve_under_root,
    safe_relative_path,
)

__all__ = [
    "JsonScalar",
    "JsonValue",
    "UnsafePathError",
    "freeze_json",
    "freeze_mapping",
    "resolve_under_root",
    "safe_relative_path",
    "thaw_json",
    "tqdm",
]
