"""Write runtime manifests atomically."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from ...utility.atomic import atomic_write_json
from ...utility.immutability import thaw_json
from .schema import RuntimeManifest


def write_runtime_manifest(path: str | Path, manifest: RuntimeManifest) -> Path:
    """Write ``manifest`` to ``path`` as canonical JSON."""
    payload = thaw_json(manifest.to_dict())
    if not isinstance(payload, dict):
        raise TypeError("runtime manifest did not serialize to an object")
    return atomic_write_json(Path(path), cast(dict[str, Any], payload))
