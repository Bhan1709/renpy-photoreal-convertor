"""Downstream composite application support."""

from __future__ import annotations

from .matrix import ApplicationMatrix, load_application_matrix
from .model import SubstitutionRecord, SubstitutionStatus
from .renpy_emit import (
    emit_direct_site,
    emit_image_definition,
    emit_site_statement,
    image_name,
    output_relpath,
)
from .rewrite import RewriteResult, rewrite_file, rewrite_source
from .verify import missing_outputs, records_for_definition, verify_application_matrix

__all__ = [
    "ApplicationMatrix",
    "RewriteResult",
    "SubstitutionRecord",
    "SubstitutionStatus",
    "emit_direct_site",
    "emit_image_definition",
    "emit_site_statement",
    "image_name",
    "load_application_matrix",
    "missing_outputs",
    "output_relpath",
    "records_for_definition",
    "rewrite_file",
    "rewrite_source",
    "verify_application_matrix",
]
