"""Read and strictly validate derived character manifests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..errors import ManifestError
from .schema import CharacterManifest
from .validate import validate_character_manifest_payload


def load_character_manifest(path: str | Path) -> CharacterManifest:
    """Load one character manifest from ``path``."""

    source = Path(path)
    try:
        payload: Any = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"could not read character manifest {source}: {exc}") from exc
    return validate_character_manifest_payload(payload)


__all__ = ["load_character_manifest"]
