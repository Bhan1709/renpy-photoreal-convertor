"""Downstream composite application support."""

from __future__ import annotations

from .attributes import emit_attribute_dispatch, emit_static_attribute_dispatch
from .dispatch import (
    DispatchState,
    emit_definition_dispatch,
    load_definition_states,
    state_image_name,
)
from .game import (
    GameApplication,
    GeneratedSource,
    SourceApplication,
    apply_to_game,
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
from .report import record_application_report
from .rewrite import (
    RewriteResult,
    rewrite_file,
    rewrite_screen_file,
    rewrite_screen_source,
    rewrite_source,
)
from .screens import (
    InteractionBody,
    ScreenDefinition,
    emit_screen_wrapper,
    emit_screen_wrapper_from_body,
    extract_interaction_body,
    find_screen_definitions,
)
from .verify import (
    RenpyCompileResult,
    compile_renpy_project,
    missing_outputs,
    records_for_definition,
    verify_application_matrix,
)

__all__ = [
    "ApplicationMatrix",
    "DispatchState",
    "GameApplication",
    "GeneratedSource",
    "InteractionBody",
    "RenpyCompileResult",
    "RewriteResult",
    "ScreenDefinition",
    "SourceApplication",
    "SubstitutionRecord",
    "SubstitutionStatus",
    "apply_to_game",
    "compile_renpy_project",
    "emit_attribute_dispatch",
    "emit_definition_dispatch",
    "emit_direct_site",
    "emit_image_definition",
    "emit_screen_wrapper",
    "emit_screen_wrapper_from_body",
    "emit_site_statement",
    "emit_static_attribute_dispatch",
    "extract_interaction_body",
    "find_screen_definitions",
    "image_name",
    "load_application_matrix",
    "load_definition_states",
    "missing_outputs",
    "output_relpath",
    "record_application_report",
    "records_for_definition",
    "rewrite_file",
    "rewrite_screen_file",
    "rewrite_screen_source",
    "rewrite_source",
    "state_image_name",
    "verify_application_matrix",
]
