"""Runtime-backed compose orchestration.

Public API
----------

    from converter.compose.compose_pass import Composer, verify_runtime_manifest
"""

from __future__ import annotations

from .orchestrate import (
    ComposeProgress,
    Composer,
    DryRunReport,
    clean_generated_output,
    clean_generated_output_dir,
)
from .verify import VerificationResult, verify_runtime_manifest

__all__ = [
    "ComposeProgress",
    "Composer",
    "DryRunReport",
    "VerificationResult",
    "clean_generated_output",
    "clean_generated_output_dir",
    "verify_runtime_manifest",
]
