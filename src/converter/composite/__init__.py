"""Composite/sprite generation stage for Ren'Py games.

Downstream of ``converter.decompile``. Reads ``src/converter/config.json``,
discovers image definitions in staged scripts, resolves components, renders
composites, and writes manifests for downstream processing.
"""

from __future__ import annotations

__all__ = ["CompositeGenerator", "load_composite_config"]


def __getattr__(name: str):
    if name == "CompositeGenerator":
        from .generator import CompositeGenerator

        return CompositeGenerator
    if name == "load_composite_config":
        from .config import load_composite_config

        return load_composite_config
    raise AttributeError(name)
