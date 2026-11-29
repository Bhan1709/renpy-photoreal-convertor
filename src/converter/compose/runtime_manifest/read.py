"""Read and strictly validate runtime manifests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..errors import ManifestError
from .schema import RuntimeManifest
from .validate import validate_runtime_manifest_payload


def load_runtime_manifest(path: str | Path) -> RuntimeManifest:
    """Load one runtime manifest from ``path``."""
    source = Path(path)
    try:
        payload: Any = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"could not read runtime manifest {source}: {exc}") from exc
    return validate_runtime_manifest_payload(payload)
