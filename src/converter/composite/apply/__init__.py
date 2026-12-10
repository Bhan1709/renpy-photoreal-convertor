"""Downstream composite application support."""

from __future__ import annotations

from .dispatch import (
    DispatchState,
    emit_definition_dispatch,
    load_definition_states,
    state_image_name,
)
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
from .screens import (
    InteractionBody,
    emit_screen_wrapper,
    emit_screen_wrapper_from_body,
    extract_interaction_body,
)
from .verify import missing_outputs, records_for_definition, verify_application_matrix

__all__ = [
    "ApplicationMatrix",
    "DispatchState",
    "InteractionBody",
    "RewriteResult",
    "SubstitutionRecord",
    "SubstitutionStatus",
    "emit_definition_dispatch",
    "emit_direct_site",
    "emit_image_definition",
    "emit_screen_wrapper",
    "emit_screen_wrapper_from_body",
    "emit_site_statement",
    "extract_interaction_body",
    "image_name",
    "load_application_matrix",
    "load_definition_states",
    "missing_outputs",
    "output_relpath",
    "records_for_definition",
    "rewrite_file",
    "rewrite_source",
    "state_image_name",
    "verify_application_matrix",
]
