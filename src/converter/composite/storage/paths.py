"""Canonical identities for generated output paths.

Paths remain unchanged in manifests and emitted provenance. Only comparisons
use this identity, so slash or Windows-case spelling cannot create a false
visual conflict while two different files remain distinct.
"""

from __future__ import annotations

import os


def output_path_identity(path: str) -> str:
    """Return the host-aware, full-path identity used for output comparisons."""
    normalized = os.path.normpath(path.replace("\\", "/"))
    return os.path.normcase(normalized)
