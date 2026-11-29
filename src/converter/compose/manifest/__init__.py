"""Runtime manifest access for compose and its consumers.

There is no split category bundle, legacy index, or pending-review DTO.  The
runtime manifest is read and written atomically as a single strict JSON object.
"""

from __future__ import annotations

from ..runtime_manifest import (
    MANIFEST_SCHEMA,
    RuntimeManifest,
    load_runtime_manifest,
    write_runtime_manifest,
)
from ..runtime_manifest.validate import (
    validate_runtime_manifest,
    validate_runtime_manifest_payload,
)

__all__ = [
    "MANIFEST_SCHEMA",
    "RuntimeManifest",
    "load_runtime_manifest",
    "validate_runtime_manifest",
    "validate_runtime_manifest_payload",
    "write_runtime_manifest",
]
