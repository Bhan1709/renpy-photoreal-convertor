"""Hybrid runtime-observation and bounded static candidate generation."""

from __future__ import annotations

from .candidates import collect_store_defaults, generate_candidates
from .dedupe import dedupe_candidates
from .observations import merge_observations
from .report import layer_reuse_report, reachability_report

__all__ = [
    "collect_store_defaults",
    "dedupe_candidates",
    "generate_candidates",
    "layer_reuse_report",
    "merge_observations",
    "reachability_report",
]
